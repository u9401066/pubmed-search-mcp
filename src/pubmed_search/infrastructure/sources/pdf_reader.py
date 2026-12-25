"""Reads one PDF: the bytes on standard input, the number of pages and the text below it on standard output.

Design:
    A PDF comes from an arbitrary host, and neither the time nor the memory a parser needs for it can be
    foreseen; a thread that hangs in one cannot be stopped. ``fulltext_extract`` therefore runs this file as
    a program of its own, which it can kill, and which limits its memory and processor time itself where
    the system allows. The first argument is the import path of the caller, the second the seconds allowed.

    The text comes block by block in reading order, one paragraph per line, so that columns are not mixed
    and a sentence can be searched for. Nothing else is recovered: no headings, no table structure.

Maintenance:
    Import only the standard library and the PDF readers here: every import adds to each PDF read.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

NO_READER = 3
UNREADABLE = 4
#: More text than any article has; a larger result is a damaged or hostile file.
_MAX_CHARS = 20_000_000
_MAX_MEMORY = 2 * 1024**3
#: A line shorter than this share of the longest one of its block ends a paragraph.
_FULL_LINE = 0.6


def paragraphs(block: str) -> str:
    """The lines of one text block, joined where the text only wraps."""
    lines = [line for line in (" ".join(line.split()) for line in block.splitlines()) if line]
    full = _FULL_LINE * max(map(len, lines), default=0)
    text = ""
    for line, before in zip(lines, ["", *lines], strict=False):
        # A hyphen at the end of a line may belong to the word, so it stays.
        text += ("" if not text or before.endswith("-") else " ") if len(before) >= full else "\n"
        text += line
    return text.strip()


def joined(blocks: Iterable[str]) -> str:
    """The paragraphs of all blocks; one that a column, page or wide line spacing cut in two is put together."""
    found: list[list[str]] = []
    for block in filter(None, map(paragraphs, blocks)):
        if found and block[0].islower() and found[-1][-1][-1] not in ".!?:;":
            found[-1].append(block)
        else:
            found.append([block])
    return "\n\n".join(map(" ".join, found))


def _with_pymupdf(data: bytes) -> tuple[int, list[str]]:
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf  # the name before release 1.24.3

    with pymupdf.open(stream=data, filetype="pdf") as document:
        # The seventh field is 0 for text and 1 for an image.
        blocks = [block[4] for page in document for block in page.get_text("blocks") if block[6] == 0]
        return len(document), blocks


def _with_pdfplumber(data: bytes) -> tuple[int, list[str]]:
    import io

    import pdfplumber

    blocks: list[str] = []
    with pdfplumber.open(io.BytesIO(data), laparams={}) as document:
        for page in document.pages:
            # Without its layout analysis pdfplumber reads across columns and loses the spaces of tight lines.
            found = [box["text"] for box in page.objects.get("textboxhorizontal", ())]
            blocks += found or [page.extract_text() or ""]
            page.close()
        return len(document.pages), blocks


def read(data: bytes) -> tuple[int, int, str]:
    """An exit status, the number of pages and the text; no text with status 0 means that the pages have none."""
    installed = readable = False
    pages = 0
    for reader in (_with_pymupdf, _with_pdfplumber):
        try:
            pages, blocks = reader(data)
        except ImportError:
            continue
        except Exception:
            installed = True
            continue
        installed = readable = True
        text = joined(blocks)
        if len(text) > _MAX_CHARS:
            return UNREADABLE, pages, ""
        if text:
            return 0, pages, text
    return (0 if readable else UNREADABLE if installed else NO_READER), pages, ""


def _limit_resources(seconds: int) -> None:
    try:
        import resource
    except ImportError:  # not on Windows, where only the caller's time limit holds
        return
    for name, limit in (("RLIMIT_AS", _MAX_MEMORY), ("RLIMIT_CPU", seconds)):
        try:
            resource.setrlimit(getattr(resource, name), (limit, limit))
        except (AttributeError, OSError, ValueError):
            continue


def main() -> int:
    sys.path[:] = json.loads(sys.argv[1])
    _limit_resources(int(sys.argv[2]))
    # A reader may print its complaints; only the text goes to the caller.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    status, pages, text = read(sys.stdin.buffer.read())
    with output:
        output.write(f"{pages}\n{text}".encode("utf-8", errors="replace"))
    return status


if __name__ == "__main__":
    sys.exit(main())
