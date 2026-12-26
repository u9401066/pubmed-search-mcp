"""The links from the text of a JATS article to its reference list, carried through the rendering of the text.

Before the text is rendered, :func:`link_citations` notes on each ``<xref>`` which references it cites. The
renderer collects its text in :class:`RenderedParts`, which writes them behind the link as a mark. The marks move
with the text into cells and lines, and :func:`read_marks` takes them out again and says where they stood.

Only what the source links is a citation. Of a range or list ("3-5", "7,8") it links one reference or the two ends
and prints the others, so these are read from the print, but only where what is linked has the number printed for
it. Any other range of numbers of the list is named as printed, with :data:`_UNREAD`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pubmed_search.application.fulltext.citations import Citations, printed_length
from pubmed_search.domain.services.typography import drop_invisible

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from xml.etree.ElementTree import Element

#: The attribute of a link that has the names of what it cites.
CITES = "cites"
# Characters that no text has: Unicode keeps them for use within a program.
_START, _BETWEEN, _END = "\ufdd0", "\ufdd1", "\ufdd2"
_MARK_RE = re.compile(f"{_START}([^{_END}]*){_END}")
_SPACED_MARKS_RE = re.compile(rf"\s(?:\s*{_START}[^{_END}]*{_END})+\s*")
_DASH = "[-\u2010-\u2015\u2212]"
_NUMBERS_RE = re.compile(rf"[\[(]?\d{{1,4}}(?:(?:\s*{_DASH}\s*|[\s,;]+)\d{{1,4}})*[\])]?")
_RANGE_RE = re.compile(rf"(\d+)(?:\s*{_DASH}\s*(\d+))?")
# An entry can have a sign for its importance beside the number.
_LISTED_NUMBER_RE = re.compile(r"\W*(\d{1,4})\W*")
# In the text between links the same characters stand for the start and end of raised text, and for another element.
_UP, _APART, _DOWN = _START, _BETWEEN, _END
_LEVEL_RE = re.compile(f"[{_UP}{_DOWN}]")
_JOINED_RE = re.compile(rf"\s*[\])]?\s*{_DASH}\s*[\[(]?\s*")
# A range of which one end is no link: both ends are raised, or neither.
_JOIN = rf"(?:\s*{_DASH}\s*|{_DOWN}\s*{_DASH}\s*{_UP})"
_RANGE_BEFORE_RE = re.compile(rf"(?<![\w.])(\d{{1,4}}){_JOIN}$")
_RANGE_BEHIND_RE = re.compile(rf"{_JOIN}(\d{{1,4}})(?![%\d]|[.,]\d)")
_STYLES = frozenset(
    {
        *("bold", "fixed-case", "italic", "monospace", "named-content", "overline", "roman", "sans-serif", "sc"),
        *("strike", "styled-content", "sub", "sup", "underline", "x"),
    }
)
#: What stands behind a printed range or list whose numbers are not all known to be those of the reference list.
_UNREAD = "(only the linked ones listed)"


@dataclass(frozen=True, slots=True)
class ListedWork:
    """An entry of the reference list: the ids a link can name it by, its number and what is cited.

    The reports of a study, which one link cites together, are listed once more behind the entries, without a number.
    """

    ids: tuple[str, ...]
    label: str | None
    names: tuple[str, ...]


@dataclass(slots=True)
class _Link:
    """A link to the reference list: what it cites, the numbers it prints and whether these are those of the list."""

    node: Element
    cites: list[int]
    printed: list[int]
    is_known: bool = False
    unread: list[str] = field(default_factory=list)


def link_citations(nodes: Iterable[Element], works: Sequence[ListedWork]) -> None:
    """Note on every link among *nodes* that leads to one of *works* what it cites."""
    if not works:
        return
    by_id: dict[str, int] = {}
    for index, work in enumerate(works):
        for name in work.ids:
            by_id.setdefault(name, index)
    by_number = _numbered(works)
    for parent in nodes:
        # What only styles its text is read with the element it stands in.
        if parent.tag in _STYLES or not isinstance(parent.tag, str):
            continue
        for link in _read_line(_in_line(parent), by_id, by_number):
            names = [name for index in dict.fromkeys(link.cites) for name in works[index].names]
            link.node.set(CITES, _BETWEEN.join([*names, *(f"{numbers} {_UNREAD}" for numbers in link.unread)]))


def _numbered(works: Sequence[ListedWork]) -> dict[int, int | None]:
    """The place in *works* of each number of the list; None when several have it: two lists may both start at 1."""
    labels = [work.label for work in works if work.label is not None]
    if not any(labels):
        return dict(enumerate(range(len(labels)), start=1))
    found: dict[int, int | None] = {}
    signed: dict[int, int | None] = {}
    for index, label in enumerate(labels):
        if match := _LISTED_NUMBER_RE.fullmatch(label):
            numbers = found if match[0] == match[1] else signed
            number = int(match[1])
            numbers[number] = None if number in numbers else index
    return {**signed, **found}


def _in_line(node: Element) -> Iterator[Element | str]:
    """The links and the text of *node* in order, also in what only styles them; another element parts them."""
    yield node.text or ""
    for child in node:
        if child.tag == "xref":
            yield child
        elif child.tag in _STYLES:
            is_raised = child.tag == "sup"
            yield _UP if is_raised else ""
            yield from _in_line(child)
            yield _DOWN if is_raised else ""
        elif isinstance(child.tag, str):
            yield _APART
        yield child.tail or ""


def _read_line(
    line: Iterable[Element | str], by_id: dict[str, int], by_number: dict[int, int | None]
) -> Iterator[_Link]:
    """The links of one line to the reference list, each with the numbers that it or a dash behind it stands for."""
    before: _Link | None = None
    between = ""
    for piece in line:
        text = piece if isinstance(piece, str) else "".join(piece.itertext())
        link = None if isinstance(piece, str) else _read_link(piece, text.strip(), by_id, by_number)
        if link and link.printed:
            _read_range(before, between, link, by_number)
            if before:
                yield before
            before, between = link, ""
            continue
        # The dash of a range can itself be a link.
        between += text
        if link:
            yield link
    if before:
        _read_range(before, between, None, by_number)
        yield before


def _read_link(node: Element, text: str, by_id: dict[str, int], by_number: dict[int, int | None]) -> _Link | None:
    linked = [by_id[name] for name in (node.get("rid") or "").split() if name in by_id]
    if not linked:
        return None
    ranges = [
        (int(first), int(last or first)) for first, last in _RANGE_RE.findall(text) if _NUMBERS_RE.fullmatch(text)
    ]
    printed = [number for first, last in ranges for number in range(first, last + 1)]
    cited = [by_number.get(number) for number in printed]
    link = _Link(node, [*linked], printed, is_known=linked[0] in cited)
    if not link.is_known and not all(number in by_number for ends in ranges for number in ends):
        # A year or another number that is no name of a reference.
        link.printed = []
        return link
    if link.is_known:
        link.cites += [index for index in cited if index is not None]
    if len(printed) > len(linked) and (None in cited or not link.is_known):
        link.unread.append(text.strip("[]()"))
    return link


def _read_range(before: _Link | None, between: str, after: _Link | None, by_number: dict[int, int | None]) -> None:
    """Add the numbers of a range that a link ends or starts, where *between* is the text before, behind or between."""
    between = drop_invisible(between)
    if before and after and _JOINED_RE.fullmatch(_LEVEL_RE.sub("", between)):
        first, last = before.printed[-1], after.printed[0]
        cited = [by_number.get(number) for number in range(first + 1, last)]
        if before.is_known and after.is_known:
            before.cites += [index for index in cited if index is not None]
        if None in cited or (cited and not (before.is_known and after.is_known)):
            before.unread.append(f"{first}-{last}")
        return
    if before and (match := _RANGE_BEHIND_RE.match(between)):
        first, last = before.printed[-1], int(match[1])
        # The end can be missing in the list, which may be why it is no link.
        if first < last < first + len(by_number):
            before.unread.append(f"{first}-{last}")
    if after and (match := _RANGE_BEFORE_RE.search(between)):
        first, last = int(match[1]), after.printed[0]
        if 0 < first < last < first + len(by_number):
            after.unread.append(f"{first}-{last}")


class RenderedParts(list[str]):
    """Pieces of rendered text, and apart from them, so that who looks back sees only text, the links among them."""

    def __init__(self) -> None:
        super().__init__()
        self._citations: dict[int, str] = {}

    def add_citations(self, element: Element) -> None:
        """The pieces so far end with *element*, a link or a raised group of links."""
        if names := _BETWEEN.join(filter(None, (link.get(CITES) for link in element.iter("xref")))):
            before = self._citations.get(len(self), "")
            self._citations[len(self)] = f"{before}{_START}{names}{_END}"

    def marked(self) -> str:
        """The whole text, with a mark behind each link that cites something."""
        if not self._citations:
            return "".join(self)
        return self._citations.get(0, "") + "".join(
            part + self._citations.get(position, "") for position, part in enumerate(self, start=1)
        )


def unmarked(text: str) -> str:
    return _MARK_RE.sub("", text) if _START in text else text


def before_space(text: str) -> str:
    """*text* with each mark right behind what is printed, so that the white space around it can be collapsed."""
    if _START not in text:
        return text

    def marks_first(found: re.Match[str]) -> str:
        return "".join(mark[0] for mark in _MARK_RE.finditer(found[0])) + unmarked(found[0])

    return _SPACED_MARKS_RE.sub(marks_first, text)


def read_marks(text: str) -> tuple[str, Citations]:
    """*text* without its marks, and what they say."""
    if _START not in text:
        return text, ()
    found: list[tuple[int, str]] = []
    place = end = 0
    for match in _MARK_RE.finditer(text):
        place += printed_length(text[end : match.start()])
        end = match.end()
        found += [(place, name) for name in match[1].split(_BETWEEN)]
    return unmarked(text), tuple(found)


__all__ = [
    "ListedWork",
    "RenderedParts",
    "before_space",
    "link_citations",
    "read_marks",
    "unmarked",
]
