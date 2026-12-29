"""Text rendering of HTML-model tables, superscripts and citation numbers, shared by the JATS and PMC page parsers.

Values are read by position, so merged cells are expanded: the text of a
spanning data cell is repeated in every column and row it covers. A heading over
several columns is written once and :data:`COVERED_COLUMN` stands in the others:
repeated, a unit would claim a column the authors gave another meaning
("no./total no. (%)" over the risk ratio).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pubmed_search.application.fulltext.explain import COVERED_COLUMN
from pubmed_search.application.fulltext.table_context import HEADING_ROW
from pubmed_search.domain.services.typography import drop_invisible

if TYPE_CHECKING:
    from collections.abc import Sequence

MERGED_CELLS_NOTICE = "[Merged cells in this table could not be expanded; values may not line up with their headers.]"
_MAX_COLSPAN = 100
_MAX_ROWSPAN = 65_534  # The HTML limit; a span ends with its row group anyway.
_MAX_EXPANDED_CHARS = 2_000_000
#: How wide a space is, in quarters of an em.
_SPACE_WIDTHS = {" ": 1, "\u00a0": 1, "\u2002": 2, "\u2003": 4, "\u2004": 1.3, "\u2005": 1, "\u2009": 0.8, "\u3000": 4}
_INDENT_STYLE_RE = re.compile(r"(?:padding-left|text-indent)\s*:\s*(\d+(?:\.\d+)?)\s*(em|rem|px|pt)?")
_STYLE_UNITS = {"em": 4, "rem": 4, "px": 0.25, "pt": 0.33}
_NUMERIC_SUPERSCRIPT_RE = re.compile(r"[+\-\u2212\u2013]?\d+(?:(?:\s*[.,;/\u2013-]\s*|\s+)\d+)*")
#: One reference number or several, as a journal prints them: "16 18 25 26", "14\u201319", "3, 7-9".
_REFERENCE_NUMBERS_RE = re.compile(r"\d+(?:(?:\s*[,;\-\u2010-\u2015\u2212]\s*|\s+)\d+)*")
#: Text in a round bracket that a number would run into, and the start of a list that was set off itself ("[8]," + "9").
_RUNS_ON_RE = re.compile(r"(?:[^\W_]|[%)\"\u201d\u2019]|\](?:\s*[,;\-\u2010-\u2015\u2212]\s*)?)$")
#: Behind the comma of a word a number would be read with what follows ("diseases,14 < 30 days"), but not a year.
_WORD_COMMA_RE = re.compile(r"(?:[^\W\d_]|[%)\"\u201d\u2019])[,;]$")
_YEAR_RE = re.compile(r"(?:18|19|20)\d\d")
#: So many of the last parts rendered are looked at for a bracket that is still open.
_BRACKET_PARTS = 12
#: And so many for a long list of citations: one can name 270 works.
_LIST_PARTS = 1000
_NUMBER_LIST_RE = re.compile(r"[\d\s.,;\-\u2010-\u2015\u2212]*")
_NOTE_LETTERS_RE = re.compile(r"[A-Za-z]{1,2}")


@dataclass(frozen=True, slots=True)
class TableCell:
    """One ``<td>`` or ``<th>``: its text, its raw span attributes, whether it heads columns, and its indentation."""

    text: str
    colspan: str | None = None
    rowspan: str | None = None
    heading: bool = False
    indent: float = 0


def superscript_text(text: str, *, is_reference: bool) -> str:
    """Keep a raised citation, footnote mark or exponent apart from the number it follows ("2020" + "2", "10" + "5").

    Other raised text is read as people type it ("BRAFV600E", "H-2Kb"): the source does not say what it is.
    """
    text = text.strip()
    if is_reference and text and text[0] not in "[(":
        return f"[{text}]"
    return f"^{text}" if _NUMERIC_SUPERSCRIPT_RE.fullmatch(text) else text


def _in_bracket(before: Sequence[str], opening: str, closing: str) -> bool:
    """Whether the text rendered so far, the parts *before*, ends within a bracket.

    Some are never closed. One that opened further back therefore counts only where a number cannot run into the
    text: after a space ("(Smith 2010; ...; Jones 2018") and in a list of nothing but numbers.
    """
    near = "".join(before[-_BRACKET_PARTS:])
    if opening in near or closing in near:
        return near.rfind(opening) > near.rfind(closing)
    _, found, inside = "".join(before[-_LIST_PARTS:]).rpartition(opening)
    if not found or closing in inside:
        return False
    return inside[-1:].isspace() or _NUMBER_LIST_RE.fullmatch(inside) is not None


def in_square_bracket(before: Sequence[str]) -> bool:
    """Whether the text rendered so far, the parts *before*, ends within a square bracket."""
    return _in_bracket(before, "[", "]")


def citation_text(text: str, before: Sequence[str]) -> str:
    """The reference numbers of a link, set off in brackets from the text that they follow ("ASAS40" + "14\u201319").

    Some journals raise them by style only, so the markup has nothing between them and the word or number before.
    What is no number, such as "Smith 2019", stays as it is, and so do numbers in a bracket of the journal itself.
    In a round one these are set off where they would run into the text: "(eg, ROBIS" + "9", but not "(refs. " + "9".
    """
    number = text.strip()
    if not _REFERENCE_NUMBERS_RE.fullmatch(number) or in_square_bracket(before):
        return text
    if _in_bracket(before, "(", ")"):
        behind = "".join(before[-_BRACKET_PARTS:])
        follows_comma = _WORD_COMMA_RE.search(behind) and not _YEAR_RE.fullmatch(number)
        if not (follows_comma or _RUNS_ON_RE.search(behind)):
            return text
    return f"[{number}]"


def joined_citations(before: Sequence[str], following: str) -> str:
    """What separates two links to references that have nothing between them ("[13" + "14]"): "," or nothing."""
    return "," if "".join(before[-1:])[-1:].isdigit() and following[:1].isdigit() else ""


def note_letters(text: str) -> frozenset[str]:
    """The letters in *text* when it is nothing but footnote letters ("a", "a, b"); empty for anything else."""
    letters = [part for part in re.split(r"[\s,]+", text) if part]
    return frozenset(letters) if all(map(_NOTE_LETTERS_RE.fullmatch, letters)) else frozenset()


def footnote_mark(text: str) -> str:
    """The mark of a note as it stands in the cells: letters and numbers in brackets, symbols as they are."""
    bare = text.strip("^[] ")
    return f"[{bare}]" if len(bare) <= 2 and bare.isalnum() else text


def cell_indent(text: str, style: str | None) -> float:
    """How far a row whose first cell holds *text* is indented, by its spaces or its style, in quarters of an em.

    A cell without a label has no indentation. Some journals indent by the space of the keyboard, but beside
    a line break it only lays out the markup.
    """
    label = drop_invisible(text).lstrip()
    if not label:
        return 0
    lead = text[: text.index(label[0])]
    shown = sum(_SPACE_WIDTHS.get(char, 0) for char in lead if char != " " or "\n" not in lead)
    styled = _INDENT_STYLE_RE.search(style or "")
    return shown or (float(styled[1]) * _STYLE_UNITS.get(styled[2] or "px", 0.25) if styled else 0)


def table_row_lines(rows: list[list[TableCell]]) -> list[str]:
    """Render one row group (``thead``, ``tbody``, ``tfoot``), cells joined by `` | ``.

    A row that is a single cell, such as a sub-heading across the table, is
    written once. Empty cells stay, so that every value keeps its column. A
    group whose spans are invalid is written unexpanded under a notice.
    """
    grid = _expand(rows)
    lines = [MERGED_CELLS_NOTICE] if grid is None else []
    return lines + [" ".join(" | ".join(texts).split()) for texts in _filled(rows, grid)]


def table_row_cells(rows: list[list[TableCell]]) -> tuple[list[list[str]], list[float]]:
    """The same rows as lists of cell texts, for output that separates columns itself, and the level of each.

    The level is :data:`HEADING_ROW` for a row of column headings, and else how far its label is indented. A label
    that covers several rows is the first cell of only one of them. Among rows of data, a label in ``<th>`` with
    nothing beside it heads rows, not columns ("Sex | | | 0.507").
    """
    levels: list[float] = []
    has_data = any(not cell.heading for row in rows for cell in row)
    covered = 0
    for row in rows:
        is_heading = len(row) > 1 and all(cell.heading for cell in row)
        is_heading = is_heading and not (has_data and row[0].text and not row[1].text)
        indent = max(levels[-1], 0) if covered else row[0].indent if row else 0
        levels.append(HEADING_ROW if is_heading else indent)
        covered = covered - 1 if covered else (_span(row[0].rowspan, _MAX_ROWSPAN) or 1) - 1 if row else 0
    found = _filled_rows(rows, _expand(rows))
    return [[" ".join(text.split()) for text in texts] for _, texts in found], [levels[index] for index, _ in found]


def _filled(rows: list[list[TableCell]], grid: list[list[str]] | None) -> list[list[str]]:
    return [texts for _, texts in _filled_rows(rows, grid)]


def _filled_rows(rows: list[list[TableCell]], grid: list[list[str]] | None) -> list[tuple[int, list[str]]]:
    """The index and the texts of each row that holds any text, expanded when *grid* could be computed.

    A row that holds nothing but the start of a label which also covers the next row is left out:
    expanded, that label stands beside the values of the next row.
    """
    texts = grid if grid is not None else [[cell.text for cell in row] for row in rows]
    return [
        (index, line)
        for index, (row, line) in enumerate(zip(rows, texts, strict=True))
        if any(cell.text for cell in row)
        and not (grid is not None and _only_starts_a_label(rows[index : index + 2], grid[index : index + 2]))
    ]


def _only_starts_a_label(rows: list[list[TableCell]], lines: list[list[str]]) -> bool:
    """Whether the first of two *rows* does; *lines* are both expanded."""
    if len(rows) < 2 or any(cell.heading or (cell.text and _span(cell.rowspan, 1) == 1) for cell in rows[0]):
        return False
    if not any(cell.text for cell in rows[1]):
        return False  # The next row is left out itself.
    line, below = lines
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


__all__ = [
    "MERGED_CELLS_NOTICE",
    "TableCell",
    "cell_indent",
    "citation_text",
    "footnote_mark",
    "in_square_bracket",
    "joined_citations",
    "note_letters",
    "superscript_text",
    "table_row_cells",
    "table_row_lines",
]
