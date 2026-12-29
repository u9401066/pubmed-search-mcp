"""The text of one PDF, in reading order, one paragraph or table row per line.

Design:
    PDFium gives the characters in the order of the file, which is the reading order as a rule, and with each
    its place on the page. The lines are put together from these: a paragraph ends where the first word of the
    next line would still have fitted, at an indentation, or at a gap. A sentence that a column, a page or a
    figure cuts in two becomes one again, and what stands at the edge of page after page is given once, so that
    a sentence can be searched for. Nothing else is recovered: no headings, and of a table only its rows, with a
    bar where the gap between two words is that of two columns. An empty cell leaves no trace in a PDF.

Maintenance:
    This file runs in a process of its own (see ``limited_process``). Import only the standard library and
    pypdfium2 here. Measure a change of the rules on articles of several publishers against their XML.
"""

from __future__ import annotations

import re
from collections import Counter
from statistics import median
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

NO_READER = 3
UNREADABLE = 4
#: More text than any article has; a larger result is a damaged or hostile file.
_MAX_CHARS = 20_000_000
#: PDFium's sign for a hyphen at the end of a line that continues on the next one.
_WRAP_HYPHEN = 2
#: Stands for a character whose font does not say which it is.
_UNKNOWN = "\ufffd"
#: Ligatures of the typesetting system of several publishers, which has no standard code for them.
_LIGATURES = {"\ue103": "fi", "\ue104": "fl", "\ue09d": "ft"}
_BAR = " | "
_RAISED_NUMBER_RE = re.compile(r"[+\-\u2212\u2013]?\d+(?:[.,;/\u2013-]\d+)*")
#: The dash of a raised number whose own place does not show that it is raised too: "33-^36", "mL\u2212^1".
_RAISED_RANGE_RE = re.compile(r"(\^[\d,]+[\u2013-])\^(?=\d)")
_RAISED_SIGN_RE = re.compile(r"(?<=\w)([\u2212\u2013-])\^(?=\d)")
#: The same where the dash is a character that is raised by itself: "mL\u207b^1".
_RAISED_DASH = "\u207b"
#: A sentence may end in a citation: "in mice.12", "in mice. [3]".
_SENTENCE_END_RE = re.compile(r"[.!?:;][\"\u201d\u2019)\]]*(?:\^?[\d,\u2013-]+|\s?\[[\d,\u2013 -]+\])?$")
#: A footnote with its number or mark: "4To illustrate", "* Corresponding author".
_FOOTNOTE_RE = re.compile(r"(?:\^?\d{1,2}|[*\u2020\u2021\u00a7\u00b6]+)\s?[A-Z]")
_WORD_RE = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
_OPEN_ADDRESS_RE = re.compile(r"(?:https?://|www\.|doi\.org/)\S*[./_=?&]$")
#: In some fonts the equals sign has the code of this fraction.
_FALSE_EQUALS_RE = re.compile(r"(?<=\w) \u00bc (?=[\d.\u2212\ufffd-])")
#: So many of the paragraphs before are looked at for the one that a figure or a footnote interrupted.
_INTERRUPTED = 12
#: Columns of text that stand beside each other are wider than this many times the height of a line.
_COLUMN_WIDTH = 10
#: Half of a word is kept apart from the other by its hyphen when both are words of this length.
_WHOLE_WORD = 4

#: So many lines at the top and at the bottom of a page can be a running head, and the outermost of them can be one
#: even where a line that is no part of it stands outside it.
_EDGE_LINES = 8
_ALWAYS_EDGE = 3

#: A line with no height at all is taken for one of this size, in points.
_LEAST_SIZE = 0.01

_Box = tuple[float, float, float, float]  # left, bottom, right, top
_Char = tuple[str, "_Box | None"]


class _Line(NamedTuple):
    text: str
    left: float
    right: float
    base: float
    size: float
    """The height of its characters, about 1.2 times the size of the font."""
    is_cut: bool
    """The last word continues on the next line."""
    is_row: bool = False
    """It has the cells of a table row, or other text apart from each other."""
    gutter: tuple[float, float] | None = None
    """Where the gap between its cells begins and ends when there are two."""


class _Paragraph:
    """The lines read so far, and whether the last one leaves the sentence open."""

    def __init__(self, line: _Line, *, below_row: bool) -> None:
        self.text = line.text.strip()
        self.last = line
        self.lines = 1
        self.below_row = below_row
        self.fills_line = False

    @property
    def is_open(self) -> bool:
        return self.last.is_cut or not (self.last.is_row or _SENTENCE_END_RE.search(self.text))

    def add(self, line: _Line, words: _Words) -> None:
        self.text = words.joined(self.text, line.text.strip(), is_cut=self.last.is_cut)
        self.last = line
        self.lines += 1


class _Words:
    """The words of the document that no line end cuts, by which one that is cut can be put together."""

    def __init__(self, pages: Iterable[Sequence[_Line]]) -> None:
        whole: set[str] = set()
        for lines in pages:
            follows = False
            for line in lines:
                words = line.text.split()
                whole.update(words[follows : len(words) - line.is_cut])
                follows = line.is_cut or line.text.rstrip().endswith("-")
        self._known = {word.lower() for text in whole for word in _WORD_RE.findall(text)}
        self._firsts = {part for word in self._known for part in word.split("-")[:-1]}

    def joined(self, text: str, following: str, *, is_cut: bool) -> str:
        """*text* and the line *following* it."""
        if is_cut:
            return text + ("-" if self._keeps_hyphen(text, following) else "") + following
        end, start = text[-1:], following[:1]
        is_range = end == "\u2013" and text[-2:-1].isdigit() and start.isdigit()
        if end == "-" or is_range:
            apart = re.match(r"(?:and|or|to)\b", following) or text[-2:-1].isspace()
            return f"{text} {following}" if apart else text + following
        if (end == "/" and not text[-2:-1].isspace()) or min(end, start) >= "\u2e80":
            return text + following
        if _OPEN_ADDRESS_RE.search(text) and (start.islower() or start.isdigit()):
            return text + following
        return f"{text} {following}"

    def _keeps_hyphen(self, text: str, following: str) -> bool:
        """Whether the hyphen at the end of *text* belongs to the word: "dose-dependent", but not "treat-ment"."""
        before = re.search(r"[^\W\d_]+$", text)
        after = re.match(r"[^\W\d_]+", following)
        if not before or not after:
            return True
        first, second = before[0].lower(), after[0].lower()
        if f"{first}-{second}" in self._known:
            return True
        if first + second in self._known:
            return False
        if len(first) == 1 or before[0][-1].isupper() or not after[0].islower():
            return True
        if re.search(r"-\s(?:and|or|to)\s$", text[: before.start()]):  # "short- and long-term"
            return True
        compound = text[: before.start()].endswith("-") or first in self._firsts
        long = min(len(first), len(second)) >= _WHOLE_WORD
        return first in self._known and second in self._known and (compound or long)


def _page_lines(page: Any, pdfium: Any) -> list[_Line]:
    """The lines of a page as PDFium parts them; one that ends in a hyphen is a line too."""
    box = pdfium.FS_RECTF()
    lines: list[_Line] = []
    chars: list[_Char] = []

    def end(*, is_cut: bool = False) -> None:
        if line := _line(chars, is_cut=is_cut):
            lines.append(line)
        chars.clear()

    for index in range(pdfium.FPDFText_CountChars(page)):
        code = pdfium.FPDFText_GetUnicode(page, index)
        char = chr(code)
        if char == "\n":
            end()
        elif code == _WRAP_HYPHEN and pdfium.FPDFText_IsHyphen(page, index) == 1:
            end(is_cut=True)
        elif char in "\r\u200b":  # The second is a place where a long word may break.
            continue
        elif pdfium.FPDFText_IsGenerated(page, index) == 1:
            chars.append((char, None))
        else:
            if code < 32 or 0xE000 <= code <= 0xF8FF or 0xD800 <= code <= 0xDFFF:
                char = " " if char == "\t" else _LIGATURES.get(char, _UNKNOWN)
            known = pdfium.FPDFText_GetLooseCharBox(page, index, box)
            chars.append((char, (box.left, box.bottom, box.right, box.top) if known else None))
    end()
    return lines


def _line(chars: list[_Char], *, is_cut: bool) -> _Line | None:
    boxes = [box for char, box in chars if box and not char.isspace()]
    # Some characters that are not to be seen have no height.
    boxes = [box for box in boxes if box[3] > box[1]] or boxes
    if not boxes:
        return None
    left, low = min(box[0] for box in boxes), min(box[1] for box in boxes)
    right, high = max(box[2] for box in boxes), max(box[3] for box in boxes)
    if len(boxes) > 2 and high - low > max(right - left, 2 * median(box[3] - box[1] for box in boxes)):
        # The line runs up the page, as in a table that is printed sideways.
        chars = [(char, box and (box[1], -box[2], box[3], -box[0])) for char, box in chars]
        boxes = [(box[1], -box[2], box[3], -box[0]) for box in boxes]
        left, right = low, high
    base, size = median(box[1] for box in boxes), median(box[3] - box[1] for box in boxes)
    size = max(size, _LEAST_SIZE)
    chars, columns = _with_bars(chars, size)
    text = _with_raised_numbers(chars, base, size)
    return _Line(text, left, right, base, size, is_cut, bool(columns), columns[0] if len(columns) == 1 else None)


def _with_bars(chars: list[_Char], size: float) -> tuple[list[_Char], list[tuple[float, float]]]:
    """The characters with a bar in each gap that is one of columns, and where these gaps begin and end."""
    gaps: list[tuple[float, int, float]] = []
    last: tuple[int, float] | None = None
    for place, (char, box) in enumerate(chars):
        if box is None or char.isspace():
            continue
        if last and place - last[0] > 1:
            gaps.append((box[0] - last[1], last[0] + 1, last[1]))
        last = place, box[2]
    if not gaps:
        return chars, []
    # The words of a justified line can stand far apart too, but then all of them do.
    usual = min(gaps)[0]
    widest = min(max(0.9 * size, 3 * usual), 1.8 * size) if len(gaps) > 1 else 2.2 * size
    columns = {place: (begin, begin + gap) for gap, place, begin in gaps if gap > widest}
    return [(_BAR, None) if place in columns else char for place, char in enumerate(chars)], [*columns.values()]


def _with_raised_numbers(chars: list[_Char], base: float, size: float) -> str:
    """The text, with ``^`` before a number that is raised: "10^6 cells" is not 106 of them."""
    written: list[str] = []
    raised = ""
    for char, box in [*chars, ("", None)]:
        if box and not char.isspace() and box[1] > base + 0.15 * size and box[3] - box[1] < 0.85 * size:
            raised += char
            continue
        if raised:
            follows = bool(written) and not written[-1][-1:].isspace()
            written.append(f"^{raised}" if follows and _RAISED_NUMBER_RE.fullmatch(raised) else raised)
            raised = ""
        written.append(char)
    return _RAISED_SIGN_RE.sub(r"^\1", _RAISED_RANGE_RE.sub(r"\1", "".join(written)))


def _whole_lines(lines: Iterable[_Line]) -> list[_Line]:
    """The lines with those put together that stand beside each other, as raised characters part them."""
    whole: list[_Line] = []
    for line in lines:
        if whole and not (before := whole[-1]).is_cut:
            size = max(line.size, before.size)
            gap = line.left - before.right
            if _is_raised_number(line, before):
                sign = before.text.endswith(_RAISED_DASH)
                text = f"{before.text[:-1]}^\u2212" if sign else f"{before.text}^"
                whole[-1] = before._replace(text=text + line.text, right=line.right, is_cut=line.is_cut)
                continue
            if abs(line.base - before.base) < 0.3 * size and -0.2 * size < gap < 3 * size:
                is_apart = gap > size
                spaced = gap < 0.12 * size or before.text[-1:].isspace() or line.text[:1].isspace()
                between = _BAR if is_apart else "" if spaced else " "
                is_row = before.is_row or line.is_row or is_apart
                text = before.text + between + line.text
                whole[-1] = _Line(text, before.left, line.right, before.base, size, line.is_cut, is_row)
                continue
        whole.append(line)
    return whole


def _is_raised_number(line: _Line, before: _Line) -> bool:
    """Whether *line* is only the raised number at the end of the one *before*, as the 1 in "cm\u207b^1"."""
    return (
        0.15 * before.size < line.base - before.base < 0.6 * before.size
        and line.size < 0.85 * before.size
        and abs(line.left - before.right) < 0.1 * before.size
        and not before.text[-1:].isspace()
        and _RAISED_NUMBER_RE.fullmatch(line.text.strip()) is not None
    )


def _in_columns(lines: Sequence[_Line]) -> list[_Line]:
    """The lines, with columns of text that the file gives line by line across both read one after the other."""
    ordered: list[_Line] = []
    halves: tuple[list[_Line], list[_Line]] = ([], [])
    gutter: tuple[float, float] | None = None
    across: list[_Line] = []

    def end() -> None:
        nonlocal gutter
        both = [line for line in across if line.gutter]
        # The cells of a table are narrower as a rule, or hold numbers.
        wide = all(
            median(line.right - line.left for line in half) > _COLUMN_WIDTH * half[0].size for half in halves if half
        )
        ordered.extend([*halves[0], *halves[1]] if len(both) > 1 and wide else across)
        halves[0].clear()
        halves[1].clear()
        across.clear()
        gutter = None

    for line in lines:
        if gutter and not (line.gutter or line.right <= gutter[1] or line.left >= gutter[1] - 1):
            end()
        if line.gutter:
            if gutter and abs(line.gutter[1] - gutter[1]) > line.size:
                end()
            gutter = gutter or line.gutter
            left, _, right = line.text.partition(_BAR)
            halves[0].append(line._replace(text=left, right=line.gutter[0], is_cut=False, is_row=False, gutter=None))
            halves[1].append(line._replace(text=right, left=line.gutter[1], is_row=False, gutter=None))
        elif gutter:
            halves[line.left >= gutter[1] - 1].append(line)
        else:
            ordered.append(line)
            continue
        across.append(line)
    end()
    return ordered


def _blocks(lines: Iterable[_Line]) -> Iterator[list[_Line]]:
    """The lines that stand below each other at an even distance and in one size."""
    block: list[_Line] = []
    for line in lines:
        if block:
            before = block[-1]
            drop = before.base - line.base
            usual = block[-2].base - before.base if len(block) > 1 else 1.5 * max(before.size, line.size)
            if not (
                0 < drop < min(1.3 * usual + 0.5, 1.9 * max(before.size, line.size))
                and line.left < before.right
                and before.left < line.right
                and 0.85 < line.size / before.size < 1.18
            ):
                yield block
                block = []
        block.append(line)
    if block:
        yield block


def _starts_paragraph(block: Sequence[_Line], number: int) -> bool:
    line, before = block[number], block[number - 1]
    text = line.text.strip()
    if before.is_cut:
        return line.is_row and not text[0].islower()
    if line.is_row or before.is_row:
        return True
    if re.search(r"\S-$", before.text.rstrip()):
        return False
    has_ended = _SENTENCE_END_RE.search(before.text.rstrip()) is not None
    # The first word of the line, had it fitted, would stand at the end of the line before.
    width = (line.right - line.left) / len(text) * (len(text.split()[0]) + 1)
    had_room = before.right + width < max(row.right for row in block) - 0.5
    below = block[number + 1].left if number + 1 < len(block) else before.left
    is_indented = line.left - max(before.left, below) > 0.4 * line.size
    return (had_room and (has_ended or not text[0].islower())) or (is_indented and has_ended)


def _paragraphs(pages: Sequence[Sequence[_Line]]) -> str:
    words = _Words(pages)
    found: list[_Paragraph] = []
    for lines in pages:
        for block in _blocks(_in_columns(_whole_lines(lines))):
            of_block: list[_Paragraph] = []
            for number, line in enumerate(block):
                if number and not _starts_paragraph(block, number):
                    of_block[-1].add(line, words)
                else:
                    is_below = bool(number) and line.is_row and block[number - 1].is_row
                    of_block.append(_Paragraph(line, below_row=is_below))
            edge = max(line.right for line in block)
            for paragraph in of_block:
                paragraph.fills_line = paragraph.lines > 1 and paragraph.last.right > edge - 3 * paragraph.last.size
            first = of_block[0]
            if begun := _interrupted(found, first):
                begun.text = words.joined(begun.text, first.text, is_cut=begun.last.is_cut)
                begun.last, begun.lines, begun.fills_line = first.last, first.lines, first.fills_line
                del of_block[0]
            found += of_block
    text = ""
    for paragraph in found:
        # A word whose other half was not found keeps its hyphen.
        text += ("\n" if paragraph.below_row else "\n\n") + _tidy(paragraph.text) + "-" * paragraph.last.is_cut
    return text.strip()


def _interrupted(found: Sequence[_Paragraph], first: _Paragraph) -> _Paragraph | None:
    """The paragraph that the *first* one of a block goes on with, across a column, a page or a figure."""
    continues = first.text[:1].islower()
    if first.last.is_row and first.lines == 1 and not (continues and found and found[-1].last.is_cut):
        return None
    for distance, paragraph in enumerate(reversed(found[-_INTERRUPTED:])):
        if not paragraph.is_open or abs(paragraph.last.size / first.last.size - 1) > 0.1:
            continue
        if paragraph.last.size < 0.95 * first.last.size and _FOOTNOTE_RE.match(paragraph.text):
            continue
        if paragraph.last.is_cut or (continues and (first.lines > 1 or not distance)):
            return paragraph
        if not distance and paragraph.fills_line and first.lines > 1:
            return paragraph
    return None


def _tidy(text: str) -> str:
    return _FALSE_EQUALS_RE.sub(" = ", " ".join(text.split()).strip("| "))


def _without_repeated_edges(pages: Sequence[Sequence[_Line]]) -> list[list[_Line]]:
    """The pages, with the lines at their top and bottom that several have, such as the name of the journal, once."""

    def forms(text: str, page: int) -> set[str]:
        """The text, and what it is on every page when one of its numbers is that of the page."""
        text = "".join(text.split())
        numbers = re.finditer(r"\d{1,5}", text)
        return {text} | {f"{text[: at.start()]}<{int(at[0]) - page}>{text[at.end() :]}" for at in numbers}

    edges: list[dict[int, set[str]]] = []
    for page, lines in enumerate(pages):
        # Lines that run up the page have a base below zero. Beside others they are the axis labels of figures.
        upright = [line for line in lines if line.base >= 0]
        level = upright if 2 * len(upright) > len(lines) else lines
        heights = sorted({round(line.base) for line in level})
        outer = {*heights[:_EDGE_LINES], *heights[-_EDGE_LINES:]}
        edges.append({place: forms(line.text, page) for place, line in enumerate(lines) if round(line.base) in outer})
    count = Counter(form for edge in edges for form in set().union(*edge.values()))
    repeated = {form for form, pages_with_it in count.items() if pages_with_it > 2}
    usual = {form for form in repeated if 2 * count[form] > len(pages)}
    for lines, edge in zip(pages, edges, strict=True):
        # A line further in is of the edge only when all lines outside it are, and most pages have it: the headings
        # of a table that goes on for some pages are not.
        by_height: dict[int, list[int]] = {}
        for place in edge:
            by_height.setdefault(round(lines[place].base), []).append(place)
        upward = sorted(by_height)
        inside = set(upward)
        for heights in (upward, upward[::-1]):
            is_head = True
            for number, height in enumerate(heights):
                is_head = is_head and all(edge[place] & usual for place in by_height[height])
                if number >= _ALWAYS_EDGE and not is_head:
                    break
                inside.discard(height)
        for height in inside:
            for place in by_height[height]:
                del edge[place]
    seen: set[str] = set()
    kept: list[list[_Line]] = []
    for lines, edge in zip(pages, edges, strict=True):
        gone = {place for place, found in edge.items() if found & repeated & seen}
        seen.update(*edge.values())
        kept.append([line for place, line in enumerate(lines) if place not in gone])
    return kept


def _read_pages(data: bytes) -> list[list[_Line]]:
    import pypdfium2
    import pypdfium2.raw as pdfium

    pages: list[list[_Line]] = []
    with pypdfium2.PdfDocument(data) as document:
        for number in range(len(document)):
            try:
                page = document[number]
                text = page.get_textpage()
                pages.append(_page_lines(text.raw, pdfium))
                text.close()
                page.close()
            except pypdfium2.PdfiumError:
                pages.append([_Line(f"[Page {number + 1} of the PDF could not be read.]", 0, 1, 0, 1, is_cut=False)])
    return pages


def read(data: bytes) -> tuple[int, int, str]:
    """An exit status, the number of pages and the text; no text with status 0 means that the pages have none."""
    try:
        pages = _read_pages(data)
    except (ImportError, OSError):  # no build of PDFium for this system, or one that does not load
        return NO_READER, 0, ""
    except Exception:
        return UNREADABLE, 0, ""
    if sum(len(line.text) for lines in pages for line in lines) > _MAX_CHARS:
        return UNREADABLE, len(pages), ""
    try:
        return 0, len(pages), _paragraphs(_without_repeated_edges(pages))
    except Exception:  # A page that no rule foresees costs the paragraphs, not the text.
        return 0, len(pages), "\n".join(line.text.strip() for lines in pages for line in lines)
