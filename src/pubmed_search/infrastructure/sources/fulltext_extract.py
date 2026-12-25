"""Fulltext extract phase for turning retrieved payloads into usable text.

Design:
    This module is the terminal phase of the downloader pipeline. It converts
    retrieved PDF or XML content into normalized text and section structures
    without knowing how the content was discovered or fetched.

Maintenance:
    Keep extraction backends and XML parsing adapters isolated here. If a new
    parser is added, preserve the current best-effort fallback behavior rather
    than leaking parser-specific logic back into the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import subprocess
import sys
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext.coverage import (
    PDF_NOT_READABLE,
    PDF_READER_MISSING,
    PDF_TOO_SLOW,
    PdfTextError,
)

from . import pdf_reader

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

#: The longest one PDF is read, also when the request has more time left.
PDF_READING_SECONDS = 60.0
#: Of the neighbouring words of a title, the share the text of its article has at least, and the fewest to judge by.
_TITLE_SHARE = 0.7
_MIN_TITLE_PAIRS = 4


def is_text_of_article(text: str, *, titles: Iterable[str], doi: str | None) -> bool:
    """Whether a PDF is the article that a page calls by one of *titles*.

    It is when the text has the DOI, or most pairs of neighbouring words of a title. Single words do not
    tell: a report the article cites is about the same subject.
    """
    if doi and doi.casefold() in re.sub(r"\s", "", text).casefold():
        return True

    def pairs(words: str) -> set[tuple[str, str]]:
        found = re.findall(r"\w+", words.casefold())
        return set(pairwise(found))

    there = pairs(text)
    # A name of a few words may be that of the journal, which its instructions for authors have too.
    wanted = [title for title in map(pairs, titles) if len(title) >= _MIN_TITLE_PAIRS]
    return any(len(title & there) >= _TITLE_SHARE * len(title) for title in wanted)


def _start_reader(seconds: float) -> subprocess.Popen[bytes]:
    try:
        return subprocess.Popen(  # noqa: S603 - this interpreter and a file of this package
            [sys.executable, "-I", pdf_reader.__file__, json.dumps(sys.path), str(math.ceil(seconds))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        logger.warning("The PDF reader could not be started (%s)", type(exc).__name__)
        raise PdfTextError(PDF_NOT_READABLE) from None


class FulltextExtractPhase:
    """Extract phase for structured XML and PDF text content."""

    def __init__(self, europe_pmc_client_factory: Callable[[], Any] | None = None) -> None:
        self._europe_pmc_client_factory = europe_pmc_client_factory

    async def extract_pdf_text(self, pdf_bytes: bytes | None, *, timeout: float | None = None) -> str | None:
        """The text of a PDF as :meth:`read_pdf` finds it; ``None`` when it has none."""
        return (await self.read_pdf(pdf_bytes, timeout=timeout))[1] or None if pdf_bytes else None

    async def read_pdf(self, pdf_bytes: bytes, *, timeout: float | None = None) -> tuple[int, str]:
        """Read a PDF in a process of its own, for at most *timeout* seconds: how many pages, and the text.

        The text is empty when the PDF has none, as a scan has none.

        Raises:
            PdfTextError: No PDF reader is installed, the PDF is damaged or encrypted, or it took too long.
        """
        seconds = PDF_READING_SECONDS if timeout is None else min(timeout, PDF_READING_SECONDS)
        if seconds <= 0:
            raise PdfTextError(PDF_TOO_SLOW)
        process = _start_reader(seconds)
        try:
            output, _ = await asyncio.wait_for(asyncio.to_thread(process.communicate, pdf_bytes), seconds)
        except (asyncio.TimeoutError, TimeoutError):
            raise PdfTextError(PDF_TOO_SLOW) from None
        finally:
            # Also when the caller stops waiting: the process must not outlive the request.
            if process.poll() is None:
                process.kill()
        if process.returncode:
            raise PdfTextError(PDF_READER_MISSING if process.returncode == pdf_reader.NO_READER else PDF_NOT_READABLE)
        pages, _, text = output.decode("utf-8").partition("\n")
        return int(pages), text

    async def get_structured_fulltext(self, pmcid: str) -> dict[str, Any] | None:
        try:
            if self._europe_pmc_client_factory is None:
                from pubmed_search.infrastructure.sources import get_europe_pmc_client

                client = get_europe_pmc_client()
            else:
                client = self._europe_pmc_client_factory()

            xml = await client.get_fulltext_xml(pmcid)
            if not xml:
                return None

            parsed = client.parse_fulltext_xml(xml)
            if not parsed:
                return None

            text_parts: list[str] = []
            sections: dict[str, str] = {}
            if parsed.get("abstract"):
                text_parts.append(f"ABSTRACT\n{parsed['abstract']}")
                sections["abstract"] = parsed["abstract"]

            for section in parsed.get("sections", []):
                title = section.get("title", "")
                content = section.get("content", "")
                if not content:
                    continue
                text_parts.append(f"{title.upper()}\n{content}")
                key = title.lower()
                sections[key] = "\n\n".join(part for part in (sections.get(key, ""), content) if part)

            return {
                "text": "\n\n".join(text_parts),
                "sections": sections,
                "title": parsed.get("title"),
                "references": parsed.get("references"),
            }
        except Exception as exc:
            logger.debug("Structured fulltext failed (%s)", type(exc).__name__)
            return None


__all__ = ["FulltextExtractPhase"]
