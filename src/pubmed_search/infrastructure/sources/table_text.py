"""Text rendering of HTML-model tables and superscripts, shared by the JATS and PMC page parsers.

Values are read by position, so merged cells are expanded: the text of a
spanning data cell is repeated in every column and row it covers. A heading over
several columns is written once and :data:`COVERED_COLUMN` stands in the others:
repeated, a unit would claim a column the authors gave another meaning
("no./total no. (%)" over the risk ratio).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pubmed_search.application.fulltext.explain import COVERED_COLUMN

MERGED_CELLS_NOTICE = "[Merged cells in this table could not be expanded; values may not line up with their headers.]"
_MAX_COLSPAN = 100
_MAX_ROWSPAN = 65_534  # The HTML limit; a span ends with its row group anyway.
_MAX_EXPANDED_CHARS = 2_000_000


_NUMERIC_SUPERSCRIPT_RE = re.compile(r"[+\-\u2212\u2013]?\d+(?:\.\d+)?")


@dataclass(frozen=True, slots=True)
class TableCell:
    """One ``<td>`` or ``<th>``: its text, its raw span attributes and whether it heads columns."""

    text: str
    colspan: str | None = None
    rowspan: str | None = None
    heading: bool = False


def superscript_text(text: str, *, is_reference: bool) -> str:
    """Keep a raised citation or exponent apart from the number it follows ("2020" + "2", "10" + "5")."""
    text = text.strip()
    if is_reference and text and text[0] not in "[(":
        return f"[{text}]"
    return f"^{text}" if _NUMERIC_SUPERSCRIPT_RE.fullmatch(text) else text


def table_row_lines(rows: list[list[TableCell]]) -> list[str]:
    """Render one row group (``thead``, ``tbody``, ``tfoot``), cells joined by `` | ``.

    A row that is a single cell, such as a sub-heading across the table, is
    written once. Empty cells stay, so that every value keeps its column. A
    group whose spans are invalid is written unexpanded under a notice.
    """
    grid = _expand(rows)
    lines = [MERGED_CELLS_NOTICE] if grid is None else []
    return lines + [" ".join(" | ".join(texts).split()) for texts in _filled(rows, grid)]


def table_row_cells(rows: list[list[TableCell]]) -> list[list[str]]:
    """The same rows as lists of cell texts, for output that separates columns itself."""
    return [[" ".join(text.split()) for text in texts] for texts in _filled(rows, _expand(rows))]


def _filled(rows: list[list[TableCell]], grid: list[list[str]] | None) -> list[list[str]]:
    """The rows that hold any text, expanded when *grid* could be computed.

    A row that holds nothing but the start of a label which also covers the next row is left out:
    expanded, that label stands beside the values of the next row.
    """
    texts = grid if grid is not None else [[cell.text for cell in row] for row in rows]
    return [
        line
        for index, (row, line) in enumerate(zip(rows, texts, strict=True))
        if any(cell.text for cell in row) and not (grid is not None and _only_starts_a_label(row, grid[index:]))
    ]


def _only_starts_a_label(row: list[TableCell], following: list[list[str]]) -> bool:
    if len(following) < 2 or any(cell.heading or (cell.text and _span(cell.rowspan, 1) == 1) for cell in row):
        return False
    line, below = following[0], following[1]
    return len(below) >= len(line) and all(text in ("", there) for text, there in zip(line, below, strict=False))


def _expand(rows: list[list[TableCell]]) -> list[list[str]] | None:
    grid: list[list[str]] = []
    carried: dict[int, tuple[int, str]] = {}  # column -> (rows still covered, text)
    size = 0
    for index, row in enumerate(rows):
        filled = {column: text for column, (_, text) in carried.items()}
        carried = {column: (left - 1, text) for column, (left, text) in carried.items() if left > 1}
        single = len(row) == 1 and not filled
        column = 0
        for cell in row:
            colspan, rowspan = _span(cell.colspan, _MAX_COLSPAN), _span(cell.rowspan, _MAX_ROWSPAN)
            if single and rowspan == 1:
                colspan = 1  # Written once, so its width does not matter ("100%" is common here).
            if colspan is None or rowspan is None:
                return None
            while column in filled:
                column += 1
            # rowspan="0" reaches the end of the row group.
            covered = min(rowspan or len(rows), len(rows) - index)
            size += (len(cell.text) + 1) * colspan * covered  # An empty cell takes room too.
            for position in range(column, column + colspan):
                if position in filled or size > _MAX_EXPANDED_CHARS:
                    return None
                text = COVERED_COLUMN if cell.heading and cell.text and position > column else cell.text
                filled[position] = text
                if covered > 1:
                    carried[position] = (covered - 1, text)
            column += colspan
        width = max(filled, default=-1) + 1
        grid.append([filled.get(position, "") for position in range(width)])
    return grid


def _span(value: str | None, limit: int) -> int | None:
    """The span as a number, 1 when absent, or ``None`` when it is unusable."""
    if value is None or not value.strip():
        return 1
    text = value.strip()
    if not text.isascii() or not text.isdigit():
        return None
    number = int(text) if len(text) <= len(str(limit)) else limit + 1
    return number if number <= limit else None


__all__ = ["MERGED_CELLS_NOTICE", "TableCell", "superscript_text", "table_row_cells", "table_row_lines"]
