"""Text rendering of HTML-model tables, shared by the JATS and PMC page parsers.

Values are read by position, so merged cells are expanded: the text of a
spanning cell is repeated in every column and row it covers.
"""

from __future__ import annotations

from dataclasses import dataclass

MERGED_CELLS_NOTICE = "[Merged cells in this table could not be expanded; values may not line up with their headers.]"
_MAX_COLSPAN = 100
_MAX_ROWSPAN = 65_534  # The HTML limit; a span ends with its row group anyway.
_MAX_EXPANDED_CHARS = 2_000_000


@dataclass(frozen=True, slots=True)
class TableCell:
    """One ``<td>`` or ``<th>``: its text and its raw span attributes."""

    text: str
    colspan: str | None = None
    rowspan: str | None = None


def table_row_lines(rows: list[list[TableCell]]) -> list[str]:
    """Render one row group (``thead``, ``tbody``, ``tfoot``), cells joined by `` | ``.

    A row that is a single cell, such as a sub-heading across the table, is
    written once. Empty cells stay, so that every value keeps its column. A
    group whose spans are invalid is written unexpanded under a notice.
    """
    grid = _expand(rows)
    if grid is None:
        grid = [[cell.text for cell in row] for row in rows]
        lines = [MERGED_CELLS_NOTICE]
    else:
        lines = []
    for row, texts in zip(rows, grid, strict=True):
        if any(cell.text for cell in row):
            lines.append(" ".join(" | ".join(texts).split()))
    return lines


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
                filled[position] = cell.text
                if covered > 1:
                    carried[position] = (covered - 1, cell.text)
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


__all__ = ["MERGED_CELLS_NOTICE", "TableCell", "table_row_lines"]
