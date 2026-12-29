"""The supplementary files of an article among PMC's open-access files, read as sections and tables.

Design:
    A file is fetched from the public bucket of ``pmc_oa_storage.py`` and from nowhere else, up to a size, and read
    in a process of its own (``limited_process.py``) by ``supplement_reader.py`` or ``pdf_reader.py``. This module
    turns what they return into the form that the parsers of articles use: the name of the file is the first
    heading, and a caption that stands above a table of a document goes with the table.
"""

from __future__ import annotations

import asyncio
import logging
import textwrap
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext.coverage import NO_PDF_READER, PDF_READER_MISSING, PdfTextError
from pubmed_search.application.fulltext.sections import table_label
from pubmed_search.application.fulltext.supplements import SupplementText
from pubmed_search.application.fulltext.table_context import HEADING_ROW
from pubmed_search.infrastructure.http.safe_outbound import (
    OutboundResponseTooLargeError,
    SafeFetchPolicy,
    SafeOutboundError,
    fetch_public_url,
)
from pubmed_search.shared.exceptions import PublicRequestError

from . import supplement_reader
from .fulltext_extract import FulltextExtractPhase
from .limited_process import read_in_process
from .pmc_oa_storage import PMC_OA_HOST, parse_pmc_oa_listing, pmc_oa_listing_url
from .table_text import MERGED_CELLS_NOTICE, TableCell, table_row_cells, table_row_lines

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 40_000_000
_MAX_LIST_BYTES = 5_000_000
_FETCH_SECONDS = 60.0
#: The longest one file is read; a sheet of 10 MB takes about 15 s.
READING_SECONDS = 60.0
_READER_KINDS = {"docx": "docx", "xlsx": "xlsx", "csv": "csv", "tsv": "csv", "txt": "txt"}
#: A PDF with fewer letters than this for each of its pages is taken for a scan.
_LEAST_LETTERS = 20
#: The caption of a table can be a line with its number and a line or two with its title.
_CAPTION_LINES = 3
_CAPTION_CHARS = 1_000
#: More rows than this are no headings, whatever part of a sheet stays in view.
_MOST_HEADING_ROWS = 10


async def _fetched(url: str, limit: int) -> bytes:
    """The answer from the bucket, asked for once more after a failure of the moment."""
    policy = SafeFetchPolicy(
        max_bytes=limit, total_timeout=_FETCH_SECONDS, max_redirects=0, allowed_hosts=(PMC_OA_HOST,)
    )
    reason = ""
    for _ in range(2):
        try:
            response = (await fetch_public_url(url, policy=policy)).response
        except OutboundResponseTooLargeError:
            raise PublicRequestError(f"it is larger than {limit // 1_000_000} MB") from None
        except SafeOutboundError as exc:
            logger.warning("Fetching from the PMC Open Access files failed (%s)", type(exc).__name__)
            reason = "no answer from the PMC open-access files"
            continue
        if response.status_code == 200:
            return response.content
        reason = f"the PMC open-access files answered with HTTP {response.status_code}"
        if response.status_code < 500 and response.status_code != 429:
            break
    raise PublicRequestError(reason)


class PMCSupplementFiles:
    """Lists and reads the files of open-access articles in PMC."""

    async def addresses(self, pmcid: str) -> Mapping[str, str]:
        """The address of every file of the article by its name; empty when it is not in the open-access files."""
        files = parse_pmc_oa_listing(await _fetched(pmc_oa_listing_url(pmcid), _MAX_LIST_BYTES), pmcid)
        if files is None:
            raise PublicRequestError("the answer was not a complete list")
        return files

    async def read(self, name: str, address: str) -> SupplementText:
        """The text of one file; its type goes by the ending of *name*, and a PDF also by what it holds."""
        data = await _fetched(address, MAX_FILE_BYTES)
        kind = name.rpartition(".")[2].lower()
        if kind == "pdf" or data.startswith(b"%PDF-"):
            return SupplementText([_section((name,), await _pdf_text(data))], is_structured=False)
        if kind not in _READER_KINDS:
            raise PublicRequestError(f"files of the type .{kind} are not read")
        try:
            status, found, _ = await read_in_process(
                supplement_reader.__file__, data, _READER_KINDS[kind], seconds=READING_SECONDS
            )
        except TimeoutError:
            raise PublicRequestError(f"reading it took more than {READING_SECONDS:.0f} s") from None
        except OSError as exc:
            logger.warning("The reader of supplementary files could not be started (%s)", type(exc).__name__)
            raise PublicRequestError("its reader could not be started") from None
        if status == supplement_reader.TOO_LARGE:
            raise PublicRequestError("unpacked, it holds too much to be read here")
        if status == supplement_reader.UNREADABLE:
            reason = found if isinstance(found, str) else "it is damaged, or something else than its name says"
            raise PublicRequestError(f"it could not be read as .{kind}: {reason}")
        if status or not isinstance(found, dict):
            raise PublicRequestError("its reader stopped, which happens when a file needs too much memory or time")
        return SupplementText(await asyncio.to_thread(_sections, name, found["parts"]), found["notes"])


async def _pdf_text(data: bytes) -> str:
    try:
        pages, text = await FulltextExtractPhase().read_pdf(data)
    except PdfTextError as exc:
        reason = NO_PDF_READER if str(exc) == PDF_READER_MISSING else str(exc)
        raise PublicRequestError(reason) from None
    if text and sum(map(str.isalpha, text)) < _LEAST_LETTERS * pages:
        # Of a scanned form only a sign or a page number is text. As a text that was read, it would answer every search.
        shown = textwrap.shorten(text, 100, placeholder=" ...")
        raise PublicRequestError(f"its {pages} pages are pictures with almost no text ({shown!r})")
    return text


def _section(path: Sequence[str], text: str) -> dict[str, Any]:
    return {"title": "", "path": list(path), "content": text, "tables": []}


def _table_section(path: Sequence[str], table: dict[str, Any]) -> dict[str, Any]:
    return {**_section(path, table["text"]), "tables": [table] if table["text"] else []}


def _sections(name: str, parts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    unnumbered = 0
    for part in parts:
        path = [name, *part["heading"]]
        if "rows" not in part:
            found.append(_section(path, part["text"]))
        elif "headings" in part:
            # A sheet has the name of its tab, and a file of plain text is one table.
            table = _sheet(part["rows"], part["headings"])
            label = path.pop() if len(path) > 1 else "Table"
            found.append(_table_section(path, {**table, "label": label}))
        else:
            caption: list[str] = []
            if _is_table_caption(path[-1]):
                caption = [path.pop()]
            elif found and found[-1]["path"] == path and not found[-1]["tables"]:
                found[-1]["content"], caption = _without_caption(found[-1]["content"])
            table = _table(caption, part["rows"])
            if not table_label(table["text"]):
                unnumbered += 1
                table["label"] = f"Unnumbered table {unnumbered}"
            found.append(_table_section(path, table))
    return [part for part in found if part["content"]]


def _is_table_caption(text: str) -> bool:
    """Whether *text* begins with the label of a table; that of a figure can stand above a table of its legend."""
    return "tab" in table_label(text).lower()


def _without_caption(text: str) -> tuple[str, list[str]]:
    """The text above a table without its last lines, where they are the caption of this table; and the caption."""
    lines = text.split("\n\n")
    for count in range(1, min(_CAPTION_LINES, len(lines)) + 1):
        last = lines[-count:]
        if _is_table_caption(last[0]) and sum(map(len, last)) <= _CAPTION_CHARS:
            return "\n\n".join(lines[:-count]), last
    return text, []


def _table(caption: list[str], rows: Sequence[Sequence[Any]]) -> dict[str, Any]:
    """A table of a document, whose merged cells are expanded like those of an article."""
    cells = [
        [
            TableCell(text, colspan=str(columns), rowspan=str(count), heading=heading, indent=indent)
            for text, columns, count, heading, indent in row
        ]
        for row in rows
    ]
    texts, levels = table_row_cells(cells)
    notice = [line for line in table_row_lines(cells)[:1] if line == MERGED_CELLS_NOTICE]
    return _rendered([*(" ".join(line.split()) for line in caption), *notice], texts, levels)


def _sheet(rows: Sequence[Sequence[str]], headings: int) -> dict[str, Any]:
    texts = [[" ".join(cell.split()) for cell in row] for row in rows]
    is_marked = 0 < headings <= min(_MOST_HEADING_ROWS, len(rows) - 1)
    levels: list[float] = [
        HEADING_ROW if is_marked and number < headings and len(row) > 1 else 0 for number, row in enumerate(texts)
    ]
    return _rendered([], texts, levels)


def _rendered(above: list[str], rows: list[list[str]], levels: list[float]) -> dict[str, Any]:
    lines = [" ".join(" | ".join(row).split()) for row in rows]
    headings = next((number for number, level in enumerate(levels) if level != HEADING_ROW), len(levels))
    return {
        "text": "\n".join([*above, *lines]),
        "header": "\n".join([*above, *lines[:headings]]) if headings else "",
        "rows": rows,
        "row_levels": levels,
        "from_file": True,
    }


__all__ = ["MAX_FILE_BYTES", "PMCSupplementFiles"]
