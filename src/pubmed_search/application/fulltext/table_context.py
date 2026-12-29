"""What a table row needs around it to be read alone: its column headings and where it stands.

Design:
    A parser gives every row its level: :data:`HEADING_ROW`, or how far its label is indented. Nothing else in
    the source says how rows belong together, and which variable a row belongs to is not guessed. The place of a
    row is a fact that can be seen: the row it is indented under, or else the last row above that leaves cells
    empty which this one fills. That is mostly its variable ("Sex | | | 0.71"), but can be the reference group
    before it. A table whose source marks no heading row has no column headings here: its first row can as well
    be data.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import TYPE_CHECKING

from .explain import COVERED_COLUMN

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The level of a row of column headings.
HEADING_ROW = -1
#: Rows whose labels start closer together than this, in quarters of an em, can differ by a stray space.
_CLEAR_INDENT = 2
#: A cell that names a group and gives its size, and nothing else ("Placebo (n = 100)").
_GROUP_SIZE_RE = re.compile(r"(?!\W*\d).*\bn\s*=\s*\d[\d,\s]*\W*", re.IGNORECASE)
_JOINT = " > "
#: What stands for the headings of a row whose table has none.
NO_HEADING_ROW = "(the source marks no heading row)"
#: A longer label is cut here; the table has the whole one.
_LABEL_CHARS = 100
#: So much of the first row is shown for the headings that are missing.
_FIRST_ROW_CHARS = 500
#: In a long sheet the place of a row is looked for no further up than this.
_ROWS_ABOVE = 200


class TableContext:
    """The headings of a table and the order of its rows, to describe one row at a time."""

    def __init__(self, rows: Sequence[Sequence[str]], levels: Sequence[float], *, is_from_file: bool = False) -> None:
        """With *is_from_file*, the table is a supplementary file: hardly ever marked, and up to a million rows long."""
        self._rows = rows
        self._is_from_file = is_from_file
        self._levels = levels if len(levels) == len(rows) else [0] * len(rows)
        self._has_headings = HEADING_ROW in self._levels
        self._columns: list[tuple[str, ...] | None] = []
        """The headings above each row; ``None`` for a row that is one of them."""
        headings: list[Sequence[str]] = []
        sizes: list[Sequence[str]] = []
        columns: tuple[str, ...] = ()
        after_data = starts_part = False
        for row, level in zip(rows, self._levels, strict=True):
            values = [cell for cell in row[1:] if cell]
            is_heading = level == HEADING_ROW
            is_sizes = not is_heading and starts_part and values and all(map(_GROUP_SIZE_RE.fullmatch, values))
            if is_heading:
                # Headings below data begin a new part of the table.
                headings, sizes = [*([] if after_data else headings), row], []
                after_data = False
            elif is_sizes:
                sizes = [row]
            if is_heading or is_sizes:
                columns = _joined([*headings, *sizes])
            self._columns.append(None if is_heading or is_sizes else columns)
            after_data = after_data or (bool(values) and not (is_heading or is_sizes))
            starts_part = is_heading or _is_sub_heading(row)
        self._least_step = self._smallest_step()

    def _smallest_step(self) -> float:
        """How much further a row must be indented than another to stand under it.

        Less than :data:`_CLEAR_INDENT` can be a stray space. It counts when it is the only indentation of the
        table and every sub-heading has a row directly below it that is indented so, twice at least.
        """
        body = [
            (row, level)
            for row, level, columns in zip(self._rows, self._levels, self._columns, strict=True)
            if columns is not None
        ]
        steps = {level for _, level in body} - {0}
        first = [
            level
            for (above, above_level), (row, level) in pairwise(body)
            if above_level == 0 and _is_sub_heading(above) and not _is_sub_heading(row)
        ]
        return min(steps) if len(steps) == 1 and len(first) > 1 and all(first) else _CLEAR_INDENT

    def columns(self, index: int) -> tuple[str, ...]:
        """The heading of each cell; of several heading rows all, joined with ``_JOINT``.

        When a row has more or fewer cells than there are headings, which belongs to which is not known. Only
        that is said then: headings listed beside the values would be read as theirs. In a supplementary file
        every cell stands in its column, and only empty cells are missing at the end of a row.
        """
        cells = len(self._rows[index])
        if cells == 1:
            return ()
        if not self._has_headings:
            return (self._first_row(index),)
        columns = self._columns[index] or ()
        if columns and self._is_from_file:
            return columns + ("",) * (cells - len(columns))
        if len(columns) in {0, cells}:
            return columns
        return (f"{len(columns)} headings for {cells} cells: not aligned in the source",)

    def _first_row(self, index: int) -> str:
        """What a reader of an unmarked table looks at: its first row with several values, called nothing else."""
        if not self._is_from_file:
            return NO_HEADING_ROW
        first = next((number for number, row in enumerate(self._rows) if sum(map(bool, row)) > 1), index)
        if first >= index:
            return NO_HEADING_ROW
        cells = " | ".join(self._rows[first])
        cells = cells if len(cells) <= _FIRST_ROW_CHARS else f"{cells[:_FIRST_ROW_CHARS].rstrip()}..."
        return f"{NO_HEADING_ROW[:-1]}; row {first + 1}: {cells})"

    def place(self, index: int) -> str:
        """Where the source shows the row to stand, such as ``indented under Infections``; empty when it does not.

        Going up, everything that can be seen is said of the nearest row it is true of: no older row is named
        instead of a nearer one, which can be of another variable. Beyond a row of headings only the title over
        them counts.
        """
        row, level = self._rows[index], self._levels[index]
        gap = ""
        below_headings = False
        last = max(index - _ROWS_ABOVE, 0) if self._is_from_file else 0
        for above in range(index - 1, last - 1, -1) if self._columns[index] is not None else ():
            other = self._rows[above]
            if self._columns[above] is None:
                below_headings = True
                continue
            if below_headings and not _is_sub_heading(other):
                break
            if not other[0]:
                continue
            if not row[0]:
                return f"below {_label(other)}"
            if (step := level - self._levels[above]) >= self._least_step:
                return f"indented under {_label(other)}{gap and ', '}{gap}"
            if step > 0:
                level = 0  # Perhaps a stray space, perhaps not: no row can be named by the indentation.
            if not gap and any(cell and not "".join(other[column : column + 1]) for column, cell in enumerate(row)):
                gap = f"last labelled row above with cells empty that this one fills: {_label(other)}"
        return gap


def column_headings(columns: Sequence[str]) -> str:
    """The headings of a row as one text, divided as its cells are; one over all values follows once.

    ``Outcome | Placebo (n = 100) | Drug (n = 407) [all values: No. (%) of patients]``
    """
    values = [column.split(_JOINT) for column in columns[1:]]
    shared = 0
    while len(values) > 1 and all(len(value) > shared + 1 and value[shared] == values[0][shared] for value in values):
        shared += 1
    common = f" [all values: {_JOINT.join(values[0][:shared])}]" if shared else ""
    return " | ".join([*columns[:1], *(_JOINT.join(value[shared:]) for value in values)]) + common


def _is_sub_heading(row: Sequence[str]) -> bool:
    return bool(row and row[0]) and not any(row[1:])


def _joined(rows: Sequence[Sequence[str]]) -> tuple[str, ...]:
    """For each column the headings above it, a spanning one in every column that it covers."""
    columns: list[list[str]] = [[] for _ in range(max(map(len, rows), default=0))]
    for row in rows:
        covering = ""
        for column, text in enumerate(row if len(row) > 1 else ()):
            covering = covering if text == COVERED_COLUMN else text
            if covering and covering not in columns[column][-1:]:
                columns[column].append(covering)
    return tuple(_JOINT.join(column) for column in columns)


def _label(row: Sequence[str]) -> str:
    text = row[0] if row else ""
    return text if len(text) <= _LABEL_CHARS else f"{text[:_LABEL_CHARS].rstrip()}..."


__all__ = ["HEADING_ROW", "TableContext", "column_headings"]
