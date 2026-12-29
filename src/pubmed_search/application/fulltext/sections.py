"""Outline an article, select what was asked for, and decide what a small reply leaves out.

Every structured source yields ``sections`` (``title``, ``content`` and, when
known, ``path``: the headings above it, ``sec_types``: the JATS section types
from the outermost heading inwards, ``running_text``: true for the text of
printed pages, ``part_of``: how many titles of articles within the record its
path starts with, and ``tables``: the ``text`` of each table in the content with
its ``header``, the caption and heading rows it starts with, its ``rows`` of
cell texts, the ``row_levels`` of these (see :mod:`.table_context`) and, when it
has several, its ``panels``, each with a ``text`` and ``header``; ``id`` is by what the ``links`` of a section name
it; ``lead``, as in a figure, is what a correction notice says above the table
of its version) and, optionally, ``back_matter`` in the same
shape. A text with links to the reference list has its ``citations``, as :mod:`.citations`
describes them. This module turns them into one addressable outline in which each table
is an entry below the section it belongs to. Every reported title can be asked for.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import groupby, takewhile
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

from pubmed_search.domain.services.sentences import sentence_spans
from pubmed_search.domain.services.typography import as_digits, as_typed, with_decimal_points

from .citations import Citations, cited_between, cut_out, listed_name, printed_length
from .table_context import HEADING_ROW, TableContext, column_headings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

_PATH_SEPARATOR = " > "
BACK_MATTER = "Back matter"
REFERENCES = ("References",)
_NUMBER_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+(?=\S)")
#: How a correction says which version of a table or figure it speaks of.
VERSION_WORDS = (
    r"(?:before|after)\s+correction|original(?:ly)?|(?:in)?correct(?:ed)?|erroneous|wrong|previous(?:ly)?|published|"
    r"revised|updated|amended|edited|modified|current|former|old|new|appear(?:s|ed)|should"
)
_ITEM_RE = re.compile(
    rf"^(?:(?:{VERSION_WORDS})\s+)?((?:suppl(?:ement\w*)?\.?|supporting|extended data|appendix)\s+|e(?=tab|fig))?"
    r"(tab(?:le|la|elle|leau)?|fig(?:ure)?|[表图圖図])s?\.?\s*([a-z]?\d+[a-z]?|s?[ivx]+)\b",
    re.IGNORECASE,
)
_KIND_PATTERNS = {
    "introduction": re.compile(r"^(introduction|background)\b", re.IGNORECASE),
    "methods": re.compile(r"\b(methods?|methodology|experimental (?:section|procedures?))\b", re.IGNORECASE),
    "results": re.compile(r"\b(results?|findings)\b", re.IGNORECASE),
    "discussion": re.compile(r"\bdiscussion\b", re.IGNORECASE),
    "conclusion": re.compile(r"\bconclusions?\b", re.IGNORECASE),
}
_KIND_BY_SEC_TYPE = {
    "intro": "introduction",
    "introduction": "introduction",
    "background": "introduction",
    "materials": "methods",
    "methods": "methods",
    "results": "results",
    "discussion": "discussion",
    "conclusion": "conclusion",
    "conclusions": "conclusion",
}
_KIND_BY_REQUEST = {
    **{kind: kind for kind in _KIND_PATTERNS},
    "intro": "introduction",
    "background": "introduction",
    "method": "methods",
    "methodology": "methods",
    "materials and methods": "methods",
    "patients and methods": "methods",
    "result": "results",
    "findings": "results",
    "conclusions": "conclusion",
}
#: What stands beside the methods in a heading that is wholly a name of theirs, such as "Patients and methods".
_METHODS_TOO = frozenset(
    {
        *("material", "materials", "patients", "subjects", "participants", "design", "study design", "research design"),
        *("analysis", "experimental section", "experimental procedure", "experimental procedures"),
        *("experimental methods", "online methods", "star methods", "star\u2605methods"),
    }
)
_METHODS_HINT_RE = re.compile(r"\b(statistical analys[ei]s|study design|randomi[sz]ation|sample size)\b", re.IGNORECASE)
_BACK_MATTER_RE = re.compile(
    r"\b(funding|acknowledge?ments?|contributions?|conflicts? of interest|competing interests?|disclosures?|"
    r"disclaimer|consent|ethic(?:s|al) (?:statement|approval)|publisher.s note|abbreviations|footnotes|"
    r"additional points|appendix|appendices|supplementa\w+|supporting information|"
    r"data (?:availability|sharing)|availability of data)\b",
    re.IGNORECASE,
)
# "Results (part 2/3)" is one piece of a long section; "Results (own text)" is what stands
# directly under a heading, without its subsections and tables.
_OWN_TEXT = " (own text)"
_SUFFIX_RE = re.compile(r"\s*\((?:part (\d+)/(\d+)|own text)\)$", re.IGNORECASE)
#: A longer sentence in the text around a table is a list, as of abbreviations, and is searched item by item.
_LONG_SENTENCE = 200
# ``[1]``, ``(Lee 2019)``, ``1,2`` or several of them, but no bracketed sentence, ...
_LINK = r"(?:\[[^\[\]]{1,80}\]|\([^()]{1,80}(?<![.!?])\)|\d+(?:\s*[\u2013-]\s*\d+)?)"
# ... in front of what can start a sentence, or at the end.
_LEADING_LINKS_RE = re.compile(rf"{_LINK}(?:[,;]?\s*{_LINK})*[.,;]?(?=\s+[^\sa-z]|\s*$)")
#: How much of the sentence that a notice has before a table stands in its title.
_LEAD_CHARS = 120
_LEAD_RE = re.compile(r' \(after ".*"\)$')
#: Letters of a sentence that is looked for in printed pages; a heading such as "Results" is anywhere.
_WHOLE_SENTENCE = 40
#: A pipe within the cell of a Markdown table.
_PIPE = r"\|"
#: Stands for the caption of a figure that has none, such as a graphical abstract.
_NO_CAPTION = "[no caption]"
# What a reply that is too long leaves out first (see fit_sections).
_OMISSION_ORDER = ("introduction", "figures", "conclusion", "discussion", "methods", "other", "results")


@dataclass(frozen=True, slots=True)
class FulltextSection:
    """One addressable piece of the article: its heading path and its text."""

    path: tuple[str, ...]
    content: str
    kinds: frozenset[str] = frozenset()
    named_kinds: frozenset[str] = frozenset()
    """Those of the kinds that the source or a whole heading states: "Discussion topics" need not be a discussion."""
    is_table: bool = False
    part: tuple[int, int] | None = None
    """Position within a section that is too long for one reply."""
    rows: tuple[tuple[str, ...], ...] = ()
    """The cell texts of a table that is in one piece, heading rows first and merged cells repeated."""
    row_levels: tuple[float, ...] = ()
    """What the source says about the order of these rows (see :class:`TableContext`)."""
    images: tuple[str, ...] | None = None
    """The image files the source names for a figure; ``None`` when this is no figure, or they are at its parts."""
    table_id: str = ""
    """The id of a table, by which the links of the source name it."""
    links: frozenset[str] = frozenset()
    """The ids that this text links to, such as those of tables."""
    is_running_text: bool = False
    """The text of printed pages, as from a PDF, which holds the abstract once more."""
    citations: Citations = ()
    """Where the source links this text to its reference list."""
    is_from_file: bool = False
    """A table of a supplementary file: the programs that write them hardly ever mark a heading row."""

    @property
    def title(self) -> str:
        suffix = f" (part {self.part[0]}/{self.part[1]})" if self.part else ""
        return _PATH_SEPARATOR.join(self.path) + suffix

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "content": self.content}


@dataclass(frozen=True)
class SectionSelection:
    """Selection facts remain separate from upstream coverage and rendered text."""

    status: Literal["not_requested", "matched", "partial", "not_found", "unavailable"]
    requested: tuple[str, ...]
    unmatched: tuple[str, ...]
    outline: tuple[FulltextSection, ...]
    """The whole article, abstract first; empty when the source has no body."""
    sections: tuple[FulltextSection, ...]
    structured: bool = True
    """False for running text, for example from a PDF: its headings and tables cannot be told apart."""

    @property
    def body_available(self) -> bool:
        return bool(self.outline)

    @property
    def returned_whole(self) -> bool:
        """The text has no headings to filter by, so all of it is returned."""
        return bool(self.unmatched) and self.sections == self.outline

    @property
    def available(self) -> tuple[str, ...]:
        """For every piece of the article, the request that returns exactly that piece."""
        named = _by_name(self.outline)
        return tuple(_request_name(section, self.outline, named) for section in self.outline)

    @property
    def not_selected(self) -> tuple[str, ...]:
        """Top-level headings of the article with no text in this selection."""
        with_text = {row.path[0] for row in self.outline if not row.is_table}
        shown = {row.path[0] for row in self.sections if not row.is_table or row.path[0] not in with_text}
        return tuple(dict.fromkeys(row.path[0] for row in self.outline if row.path[0] not in shown))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requested": list(self.requested),
            "available": list(self.available),
            "unmatched": list(self.unmatched),
        }


def select_sections(
    parsed: dict[str, Any],
    sections_filter: str | None,
    *,
    structured: bool = True,
    max_section_chars: int = 0,
) -> SectionSelection:
    """Select sections by heading, path, article part (``methods``) or item (``Table 3``).

    The abstract is a section of its own and never stands in for a missing
    one. Text without headings (``structured=False``) cannot be filtered, so
    it is returned whole and the request is still reported as unmatched. A
    section longer than ``max_section_chars`` is split into numbered parts.
    """
    outline = _outline(parsed, max_section_chars)
    known = frozenset().union(*(_names(section.path) for section in outline)) if outline else frozenset()
    requested = _split_request(sections_filter or "", known)
    if any(_normalize(request) == "all" for request in requested):
        requested = ()
    if not outline:
        return SectionSelection("unavailable", requested, requested, (), ())
    if not requested:
        return SectionSelection("not_requested", (), (), outline, outline, structured)

    status: Literal["matched", "partial", "not_found"]
    chosen: set[FulltextSection] = set()
    unmatched: list[str] = []
    for request in requested:
        found = _matching(request, outline)
        chosen.update(found)
        if not found:
            unmatched.append(request)
    selected = [section for section in outline if section in chosen]
    if unmatched and not structured:
        status = "partial" if selected else "not_found"
        return SectionSelection(status, requested, tuple(unmatched), outline, outline, structured)
    status = "not_found" if not selected else "partial" if unmatched else "matched"
    return SectionSelection(status, requested, tuple(unmatched), outline, tuple(selected), structured)


def fit_sections(
    sections: Sequence[FulltextSection],
    limit: int,
    size: Callable[[FulltextSection], int],
) -> tuple[list[FulltextSection], list[FulltextSection]]:
    """Choose the whole sections that fit ``limit``; at least one stays.

    The abstract comes first, then tables in up to half of the room, then text
    by how informative its part of the article is, then further tables. A
    section that does not fit is passed over, not the smaller ones after it;
    the later parts of a long section are, since it is read from its start.
    """

    def rank(section: FulltextSection) -> int:
        if section.path[0] == BACK_MATTER or _BACK_MATTER_RE.search(section.path[0]):
            return -1
        kinds = section.kinds or ({"figures"} if section.path[0] == "Figures" else {"other"})
        return max(_OMISSION_ORDER.index(kind) for kind in kinds)

    order = sorted(range(len(sections)), key=lambda position: (-rank(sections[position]), position))
    abstract = [position for position in order if sections[position].path == ("Abstract",)]
    tables = [position for position in order if sections[position].is_table]
    # Half a table is no use beside the text, and an appendix table is no better than its appendix.
    leading = [position for position in tables if not sections[position].part and rank(sections[position]) >= 0]
    text = [position for position in order if not sections[position].is_table]
    kept: set[int] = set()
    used = 0
    for group, room in ((abstract, limit), (leading, limit // 2), (text, limit), (tables, limit)):
        cut: set[tuple[str, ...]] = set()
        for position in group:
            section = sections[position]
            if position in kept or (section.part and section.path in cut):
                continue
            if used + (needed := size(section)) <= room:
                kept.add(position)
                used += needed
            else:
                cut.add(section.path)
    if not kept and order:
        kept.add((abstract or order)[0])
    return (
        [section for position, section in enumerate(sections) if position in kept],
        [section for position, section in enumerate(sections) if position not in kept],
    )


def requests_for(
    omitted: Sequence[FulltextSection],
    outline: Sequence[FulltextSection],
    *,
    max_text_chars: int,
    max_request_chars: int,
) -> list[dict[str, int]]:
    """A few ``sections`` requests that return each of ``omitted`` once, as ``{title: characters}``.

    Each request is sized for one reply. A heading is named instead of its
    subsections when asking for it returns nothing but omitted text.
    """
    named = _by_name(outline)
    missing = set(omitted)
    sizes: dict[str, int] = {}
    for section in omitted:
        if section not in missing:
            continue
        own_name = _request_name(section, outline, named)
        for name in (*(_PATH_SEPARATOR.join(section.path[:end]) for end in range(1, len(section.path) + 1)), own_name):
            found = _matching(name, outline, named)
            chars = sum(len(row.content) for row in found)
            if name == own_name or (section in found and missing.issuperset(found) and chars <= max_text_chars):
                sizes[name] = chars
                missing.difference_update(found)
                break
    requests: list[dict[str, int]] = []
    for name, chars in sizes.items():
        batch = {**requests[-1], name: chars} if requests else {}
        if batch and sum(batch.values()) <= max_text_chars and len(", ".join(batch)) <= max_request_chars:
            requests[-1] = batch
        else:
            requests.append({name: chars})
    return requests


def render_sections(sections: Iterable[FulltextSection]) -> str:
    """The selected text as one Markdown document."""
    return "\n\n".join(f"## {section.title}\n\n{_markdown(section)}" for section in sections)


def _markdown(section: FulltextSection) -> str:
    """The text of a section, each row of a table between pipes and apart from the text around it.

    The line ``|---|---|`` follows the rows that the source marks as column headings. Where it marks none there
    is no such line, because the first row can as well be data.
    """
    if not section.rows:
        return section.content
    blocks = []
    for is_row, group in groupby(_table_lines(section), key=lambda item: item[1] is not None):
        lines, numbers = zip(*group, strict=True)
        if is_row:
            lines = tuple(_markdown_rows(section, [number for number in numbers if number is not None]))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _markdown_rows(section: FulltextSection, numbers: Sequence[int]) -> list[str]:
    rows = [section.rows[number] for number in numbers]
    lines = [" ".join(f"| {' | '.join(cell.replace('|', _PIPE) for cell in row)} |".split()) for row in rows]
    # A title across the table can stand above the headings.
    titles = len(list(takewhile(lambda row: len(row) == 1, rows)))
    marked = [number < len(section.row_levels) and section.row_levels[number] == HEADING_ROW for number in numbers]
    if headings := len(list(takewhile(bool, marked[titles:]))):
        below = titles + headings
        lines.insert(below, f"|{'---|' * len(rows[below - 1])}")
    return lines


def reference_section(references: Iterable[Mapping[str, Any]]) -> FulltextSection | None:
    """The reference list as one section, one work per line with the identifiers its text lacks."""
    lines = []
    for reference in references:
        text = str(reference.get("text") or "")
        identifiers = [
            f"{name} {value}"
            for name, value in (("doi", reference.get("doi")), ("PMID", reference.get("pmid")))
            # Whole identifiers only; a DOI is the same in any letter case.
            if value and not re.search(rf"(?<!\d){re.escape(str(value))}(?!\d)", text, re.IGNORECASE)
        ]
        label = listed_name(str(reference.get("label") or ""))
        lines.append(" ".join(filter(None, (f"[{label}]" if label else "", text, *identifiers))))
    return FulltextSection(REFERENCES, "\n".join(lines)) if lines else None


def find_sections(request: str, outline: Sequence[FulltextSection]) -> list[FulltextSection]:
    """The pieces one request names: a heading, a path, an article part (``methods``) or an item (``Table 3``)."""
    return _matching(request, outline)


def without_sections(
    requests: Sequence[str], outline: Sequence[FulltextSection]
) -> tuple[list[FulltextSection], list[str]]:
    """*outline* without the pieces that *requests* name, and the names that left something out.

    One request can name several, separated by commas. More is not left out than was named: a section that is of two
    parts, such as ``Results and discussion``, goes only when both are named, and a word within a heading does not
    name it.
    """
    names = _requests(requests, outline)
    kinds = {name: kind for name in names if (kind := _kind_of(name))}
    parts = frozenset(kinds.values())
    gone = {name: _matching(name, outline, loose=False) for name in names if name not in kinds}
    for name, kind in kinds.items():
        gone[name] = [section for section in outline if kind in section.named_kinds and section.named_kinds <= parts]
    left_out = {section for sections in gone.values() for section in sections}
    return [section for section in outline if section not in left_out], [name for name in names if gone[name]]


def caption(section: FulltextSection) -> str:
    """The caption of a table or figure without its label; empty when it has none, and for other sections."""
    if section.is_table:
        lines = takewhile(lambda item: item[1] is None and " | " not in item[0], _table_lines(section))
        text = " ".join(line for line, _ in lines)
        return _ITEM_RE.sub("", text, count=1).lstrip(" .:|\u2013\u2014-")
    text = section.content.partition("\n")[0] if section.images is not None else ""
    return "" if text == _NO_CAPTION else text


def _has_words(words: str, text: str) -> bool:
    text = as_typed(text)
    return all(re.search(rf"(?<!\w){re.escape(word)}", text, re.IGNORECASE) for word in as_typed(words).split())


def find_tables(
    requests: Sequence[str], outline: Sequence[FulltextSection]
) -> tuple[list[FulltextSection], list[str], dict[str, list[FulltextSection]]]:
    """The tables named by number (``2``, ``S1``), label or heading, or by words of their caption, in article order.

    One request can name several, separated by commas, or ``all``.

    Returns:
        The tables, the names no table has, and for words the tables that have them in their caption or a heading.
    """
    names = _requests(requests, outline)
    everything = any(_normalize(name) == "all" for name in names)
    chosen = {section for section in outline if everything and section.is_table}
    missing: dict[str, None] = {}
    by_words: dict[str, list[FulltextSection]] = {}
    for name in names:
        if _normalize(name) == "all":
            continue
        label = name if re.match(r"\D{3}", name) else f"Table {name}"
        found = [section for section in _matching(label, outline, loose=False) if section.is_table]
        if not found:
            words = label == name and not _ITEM_RE.match(name)
            found = [
                section
                for section in outline
                if words
                and section.is_table
                and any(_has_words(name, text) for text in (caption(section), *section.path))
            ] or [section for section in _matching(label, outline) if section.is_table]
            if words and found:
                by_words[name] = found
        chosen.update(found)
        if not found:
            missing[label] = None
    return [section for section in outline if section in chosen], list(missing), by_words


def search_pattern(text: str, *, literal: bool = False) -> re.Pattern[str]:
    """What to look for: a regular expression, or with *literal* plain texts separated by ``|``.

    Letter case counts only when *text* has a capital, as in ripgrep. Only what a keyboard writes
    counts, so a word copied with a typographic hyphen, or a micro sign, finds the others too.

    Raises:
        re.error: *text* is not a regular expression.
    """
    if literal:
        wanted = [r"\s+".join(map(re.escape, item.split())) for item in as_typed(text).split("|") if item.strip()]
        exact = any(char.isupper() for char in text)
        return re.compile("|".join(wanted) or r"(?!)", 0 if exact else re.IGNORECASE)
    # The letter of an escape such as \S is not a capital.
    exact = any(char.isupper() for char in re.sub(r"\\.", "", text))
    return re.compile(_typed_pattern(text), 0 if exact else re.IGNORECASE)


#: One part of a regular expression: a set of characters, an escape or a character outside ASCII.
_PATTERN_PART_RE = re.compile(r"(\[\^?)(\]?(?:\\.|[^\]\\])*)\]|\\?([^\x00-\x7f])|\\.", re.DOTALL)


def _typed_pattern(regex: str) -> str:
    """*regex* with its typographic characters as a keyboard writes them, each still a literal one."""

    def typed(match: re.Match[str]) -> str:
        opening, members, char = match.groups()
        if opening is None:
            return re.escape(as_typed(char)) if char and as_typed(char) != char else match[0]
        # Of a set, the members stay, because they can be the ends of a range.
        plain = {as_typed(member) for member in members if not member.isascii()}
        added = "".join(re.escape(member) for member in sorted(plain) if len(member) == 1)
        return f"{opening}{added}{chr(92) if added and members[0] in '-]' else ''}{members}]"

    return _PATTERN_PART_RE.sub(typed, unicodedata.normalize("NFC", regex))


class Passage(NamedTuple):
    """A piece of the article that was looked for."""

    where: str
    """The section, and of a table row its number and the row above it that the source shows."""
    text: str
    columns: tuple[str, ...] = ()
    """For each cell of a table row the headings above it."""
    cites: tuple[str, ...] = ()
    """The references that the source links in it, as ``12:31452104``: number in the list and PMID."""

    def to_dict(self) -> dict[str, str | None]:
        """The passage as an output row; what it cites is left to who asks for it."""
        return {"where": self.where, "text": self.text, "columns": column_headings(self.columns) or None}


class Searchable(Protocol):
    """What passages are looked for with: a compiled pattern, or :class:`AnyPattern`."""

    def search(self, string: str, /) -> object: ...


@dataclass(frozen=True)
class AnyPattern:
    """Several patterns of which one is enough; each keeps its own rule for letter case."""

    patterns: tuple[re.Pattern[str], ...]

    def search(self, string: str, /) -> bool:
        return any(pattern.search(string) for pattern in self.patterns)


def search_sections(pattern: Searchable, sections: Iterable[FulltextSection]) -> list[Passage]:
    """Every sentence, table line and reference that *pattern* matches, with its place in the article.

    A table row comes with its column headings, because its numbers mean nothing without them. A pattern also matches what typesetting only makes look different: "follow-up" finds the word with
    a non-breaking hyphen. The text is returned as published. What printed pages repeat of an abstract
    among *sections* is not found twice.
    """
    found: list[Passage] = []
    sections = list(sections)
    abstract = next((section.content for section in sections if section.path == ("Abstract",)), "")
    for section in sections:
        if section.is_table:
            found.extend(_table_passages(pattern, section))
            continue
        if section.is_running_text and abstract:
            pieces: Iterable[tuple[str, str]] = _passages_beside(abstract, pattern, section)
        elif section.path == REFERENCES:
            pieces = ((section.title, line) for line in section.content.splitlines())
        else:
            found.extend(_sentences(pattern, section))
            continue
        found.extend(Passage(where, text) for where, text in pieces if _is_match(pattern, text))
    return found


def _sentences(pattern: Searchable, section: FulltextSection) -> Iterator[Passage]:
    """The matching sentences of a section, each with the references it cites.

    A caption begins with a title, as in "E2027. (A) Single doses", so it is given whole for a match across two.
    """
    before = 0
    for paragraph in section.content.splitlines():
        spans = _cited_sentences(paragraph, section.citations, before)
        if section.path[0] == "Figures" and not any(_is_match(pattern, paragraph[start:end]) for start, end in spans):
            spans = [(0, len(paragraph))]
        for start, end in spans:
            if _is_match(pattern, text := paragraph[start:end]):
                place = before + printed_length(paragraph[:start])
                cites = cited_between(section.citations, place, place + printed_length(text))
                yield Passage(section.title, text, cites=cites)
        before += printed_length(paragraph)


def _cited_sentences(text: str, citations: Citations, before: int) -> list[tuple[int, int]]:
    """The sentences of *text*, which stands behind *before* characters.

    Links between two sentences go with the first, which they support: ``Pain fell. [1] Costs rose.``
    """
    spans: list[tuple[int, int]] = []
    for start, end in sentence_spans(text):
        begin = start
        if spans and (links := _LEADING_LINKS_RE.match(text, start, end)):
            place = before + printed_length(text[:start])
            if cited_between(citations, place, place + printed_length(links[0])):
                spans[-1] = spans[-1][0], links.end()
                begin = end - len(text[links.end() : end].lstrip())
        spans += [(begin, end)] if begin < end else []
    return spans


def _passages_beside(abstract: str, pattern: Searchable, section: FulltextSection) -> Iterator[tuple[str, str]]:
    """The matching sentences of printed pages, without those that match only in a sentence of the abstract."""
    text = section.content
    repeated: list[tuple[int, int]] | None = None
    line_start = 0
    for line in text.splitlines(keepends=True):
        for start, end in sentence_spans(text, line_start, line_start + len(line)):
            if not _is_match(pattern, text[start:end]):
                continue
            if repeated is None:
                repeated = _repeated_sentences(abstract, text)
            new = []
            position = start
            for first, last in repeated:
                if last > position and first < end:
                    new.append(text[position:first])
                    position = max(position, last)
            new.append(text[position:end])
            if any(_is_match(pattern, part) for part in new):
                yield section.title, text[start:end]
        line_start += len(line)


def _repeated_sentences(abstract: str, text: str) -> list[tuple[int, int]]:
    """Where *text* first prints each sentence of *abstract*, however lines, hyphens and spaces fall."""

    def letters(value: str) -> tuple[str, list[int]]:
        found = [(char, at) for at, raw in enumerate(value) for char in as_typed(raw).casefold() if char.isalnum()]
        return "".join(char for char, _ in found), [at for _, at in found]

    printed, places = letters(text)
    spans: list[tuple[int, int]] = []
    for paragraph in abstract.splitlines():
        for start, end in sentence_spans(paragraph):
            sentence, _ = letters(paragraph[start:end])
            if len(sentence) >= _WHOLE_SENTENCE and (at := printed.find(sentence)) >= 0:
                spans.append((places[at], places[at + len(sentence) - 1] + 1))
    return sorted(spans)


def _is_match(pattern: Searchable, text: str) -> bool:
    typed = as_typed(text)
    forms = dict.fromkeys((text, typed, with_decimal_points(typed), with_decimal_points(as_digits(typed)[0])))
    return any(map(pattern.search, forms))


def _table_lines(section: FulltextSection) -> Iterator[tuple[str, int | None]]:
    """The lines of a rendered table, each with the number of the row it holds, or ``None`` for the text around them."""
    number = 0
    for line in filter(None, map(str.strip, section.content.splitlines())):
        is_row = number < len(section.rows) and line == " ".join(" | ".join(section.rows[number]).split())
        yield line, number if is_row else None
        number += is_row


def _table_passages(pattern: Searchable, section: FulltextSection) -> Iterator[Passage]:
    """The matching rows of a rendered table, and of the text around them the matching sentences or list items."""
    context = TableContext(section.rows, section.row_levels, is_from_file=section.is_from_file)
    at = 0
    for line, number in _table_lines(section):
        before, at = at, at + printed_length(line)
        cites = cited_between(section.citations, before, at)
        if number is not None:
            if _is_match(pattern, line):
                place = context.place(number)
                where = f"{section.title}, row {number + 1}" + (f", {place}" if place else "")
                columns = context.columns(number)
                # The empty cells at the end of a row of a file are not in it, but the reader of one row must see them.
                empty = (len(columns) - len(section.rows[number])) if section.is_from_file else 0
                yield Passage(where, line + " |" * empty, columns, cites)
            continue
        if not _is_match(pattern, line):
            continue
        pieces = [line]
        if " | " not in line:
            sentences = [line[start:end] for start, end in _cited_sentences(line, section.citations, before)]
            pieces = [
                piece
                for text in sentences
                for piece in (re.split(r"(?<=;)\s+", text) if len(text) > _LONG_SENTENCE else [text])
            ]
        if not any(_is_match(pattern, piece) for piece in pieces):
            pieces = [line]  # A match across two pieces is still a match.
        for piece in pieces:
            start, before = before, before + printed_length(piece)
            if _is_match(pattern, piece):
                yield Passage(f"{section.title}, text", piece, cites=cited_between(section.citations, start, before))


def _normalize(value: str) -> str:
    return re.sub(r"\s*([,>])\s*", r"\1", " ".join(value.split()).lower())


@lru_cache(maxsize=4096)
def _names(path: tuple[str, ...]) -> frozenset[str]:
    """Every heading of a path, with or without its parents and numbers."""
    return frozenset(
        _normalize(_PATH_SEPARATOR.join(headings[start:end]))
        for headings in (path, tuple(_NUMBER_RE.sub("", heading) for heading in path))
        for end in range(1, len(headings) + 1)
        for start in range(end)
    )


def _by_name(outline: Sequence[FulltextSection]) -> dict[str, list[FulltextSection]]:
    """The sections under each heading: a meeting report has thousands, too many to go through for each."""
    named: dict[str, list[FulltextSection]] = {}
    for section in outline:
        for name in _names(section.path):
            named.setdefault(name, []).append(section)
    return named


def _request_name(
    section: FulltextSection,
    outline: Sequence[FulltextSection],
    named: Mapping[str, list[FulltextSection]] | None = None,
) -> str:
    """The request that returns this piece and nothing else."""
    return section.title if _matching(section.title, outline, named) == [section] else section.title + _OWN_TEXT


def _item(value: str) -> tuple[str, str] | None:
    """``("table", "3")`` for ``Table 3``, ``Tab. 3`` or a caption that starts with it."""
    match = _ITEM_RE.match(value.strip())
    if match is None:
        return None
    prefix = "supplementary " if match.group(1) else ""
    return prefix + ("table" if match.group(2).lower().startswith(("tab", "表")) else "figure"), match.group(3).lower()


def item_of(section: FulltextSection) -> tuple[str, str] | None:
    """What *section* is when it is a table or a figure with a number: ``("table", "3")``."""
    return _item(section.path[-1])


def _bare(item: tuple[str, str]) -> tuple[str, str]:
    """The kind and number of a table or figure without the words and the ``S`` that call it supplementary."""
    kind, number = item
    return kind.removeprefix("supplementary "), number.removeprefix("s")


def _requests(values: Sequence[str], outline: Sequence[FulltextSection]) -> list[str]:
    """The names in *values*, which commas separate."""
    known = frozenset().union(*(_names(section.path) for section in outline)) if outline else frozenset()
    return list(dict.fromkeys(name for value in values for name in _split_request(value, known)))


def _split_request(value: str, known: frozenset[str]) -> tuple[str, ...]:
    """Split at commas, keeping together a title that contains one."""
    pieces = value.split(",")
    requests: dict[str, str] = {}
    start = 0
    while start < len(pieces):
        end = next(
            (
                stop
                for stop in range(len(pieces), start + 1, -1)
                if _SUFFIX_RE.sub("", _normalize(",".join(pieces[start:stop]))) in known
            ),
            start + 1,
        )
        request = ",".join(pieces[start:end]).strip()
        if request:
            requests.setdefault(_normalize(request), request)
        start = end
    return tuple(requests.values())


def _kind_of(request: str) -> str | None:
    """The article part that *request* names, such as ``methods``."""
    return _KIND_BY_REQUEST.get(_NUMBER_RE.sub("", _normalize(request)))


def _matching(
    request: str,
    outline: Sequence[FulltextSection],
    named: Mapping[str, list[FulltextSection]] | None = None,
    *,
    loose: bool = True,
) -> list[FulltextSection]:
    """What *request* names.

    Args:
        request: A heading, a path, an article part or an item.
        outline: The article.
        named: The sections of *outline* by every name of theirs, when that is known.
        loose: Take a request that is only a part of a heading for its name when nothing else has it.
    """
    suffix = _SUFFIX_RE.search(request)
    if suffix:
        request = request[: suffix.start()]
        exact = _with_path(request, outline)
        if suffix.group(1):
            # Another copy of the article may be divided differently; then the whole section answers.
            part = (int(suffix.group(1)), int(suffix.group(2)))
            exact = [section for section in exact if section.part == part] or exact
        if exact:
            return exact
    wanted = _normalize(request)
    if wanted in {"table", "tables"}:
        return [section for section in outline if section.is_table]
    if wanted in {"figure", "figures"}:
        return [section for section in outline if section.path[0] == "Figures"]
    item = _item(request)
    if item is not None and _ITEM_RE.fullmatch(request.strip().rstrip(".:")):
        return [section for section in outline if _item(section.path[-1]) == item] or [
            # In a supplementary file, "Table 2" can only be its Supplementary Table 2 or Table S2.
            section
            for section in outline
            if section.is_from_file and (found := item_of(section)) and _bare(found) == _bare(item)
        ]
    kind = _kind_of(request)
    return (
        [section for section in outline if kind in section.kinds]
        or (
            [section for section in outline if wanted in _names(section.path)]
            if named is None
            else named.get(wanted, [])
        )
        or [section for section in outline if loose and any(wanted in _normalize(head) for head in section.path)]
    )


def _with_path(title: str, outline: Sequence[FulltextSection]) -> list[FulltextSection]:
    """The text directly under this path, or else under its last heading alone."""
    wanted = _normalize(title)
    return [section for section in outline if _normalize(_PATH_SEPARATOR.join(section.path)) == wanted] or [
        section for section in outline if _normalize(section.path[-1]) == wanted
    ]


def _outline(parsed: dict[str, Any], max_section_chars: int) -> tuple[FulltextSection, ...]:
    rows: list[tuple[FulltextSection, Sequence[dict[str, Any]]]] = []
    own: list[FulltextSection] = []
    numbered: dict[str, str] = {}
    for raw in parsed.get("sections", []):
        heading = " ".join(str(raw.get("title") or "").split())
        number = _NUMBER_RE.match(heading)
        parents = tuple(raw.get("path") or ())
        # An abstract of a meeting or a chapter of a report, whose title says nothing about its kind of text.
        titles = int(raw.get("part_of") or 0)
        if number and not (parents or titles):
            # A flat document whose numbers still say which heading this belongs to.
            digits = number.group(1).split(".")
            above = [".".join(digits[:length]) for length in range(1, len(digits))]
            parents = tuple(numbered[key] for key in above if key in numbered)
        if number and not titles:
            numbered[number.group(1)] = heading
        path = (*parents, heading) if heading else parents or ("Body",)
        kinds = _declared_kinds(path[titles:], raw.get("sec_types") or ())
        row = FulltextSection(
            path,
            str(raw.get("content") or "").strip(),
            kinds,
            _declared_kinds(path[titles:], raw.get("sec_types") or (), whole=True),
            links=frozenset(raw.get("links") or ()),
            is_running_text=bool(raw.get("running_text")),
            citations=tuple(raw.get("citations") or ()),
        )
        rows.append((row, raw.get("tables") or ()))
        if not titles:
            own.append(row)
    if not any(row.content for row, _ in rows):
        return ()
    inferred = _infer_kinds(own) if own else {}
    abstract = str(parsed.get("abstract") or "").strip()
    figures = [
        FulltextSection(
            ("Figures", *(figure.get("path") or ()), _with_lead(str(figure.get("label") or "Figure"), figure)),
            _figure_text(figure),
            images=tuple(figure.get("graphic_hrefs") or ()) or (None if figure.get("parts") else ()),
            citations=tuple(figure.get("citations") or ()),
        )
        for figure in parsed.get("figures") or ()
    ]
    back_matter = [
        (
            FulltextSection(
                (BACK_MATTER, *(raw.get("path") or ()), raw["title"]),
                raw["content"],
                citations=tuple(raw.get("citations") or ()),
            ),
            raw.get("tables") or (),
        )
        for raw in parsed.get("back_matter") or ()
    ]
    whole: list[tuple[FulltextSection, Sequence[dict[str, Any]]]] = [
        (FulltextSection(("Abstract",), abstract, citations=tuple(parsed.get("abstract_citations") or ())), ()),
        *((_with_kinds(row, inferred.get(row.path[0], frozenset())), tables) for row, tables in rows),
        *((figure, ()) for figure in figures),
        *back_matter,
    ]
    pieces: list[FulltextSection] = []
    unlabelled = 0
    for row, tables in whole:
        text, citations = row.content, row.citations
        for table in tables:
            before, found, after = text.partition(table["text"])
            text = before + after
            citations = cut_out(citations, printed_length(before), printed_length(found))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        # Only a reply that is too long for one piece is cut, and it does not show what it cites.
        whole_text = not max_section_chars or len(text) <= max_section_chars
        own_text = replace(row, citations=citations if whole_text else ())
        pieces.extend(replace(own_text, content=piece) for piece in _pieces(text, max_section_chars) if piece)
        for table in tables:
            label = table.get("label") or table_label(table["text"])
            if not label:
                unlabelled += 1
                label = f"Unnumbered table {unlabelled}"
            label = _with_lead(label, table)
            whole_table = not max_section_chars or len(table["text"]) <= max_section_chars
            panels = [table] if whole_table else table.get("panels") or [table]
            parts = [
                part
                for panel in panels
                for part in _table_pieces(panel["text"], panel.get("header", ""), max_section_chars)
            ]
            cells = tuple(tuple(line) for line in table.get("rows") or ()) if len(parts) == 1 else ()
            levels = tuple(table.get("row_levels") or ()) if cells else ()
            whole_row = FulltextSection(
                (*row.path, label),
                "",
                row.kinds,
                row.named_kinds,
                is_table=True,
                rows=cells,
                row_levels=levels,
                table_id=str(table.get("id") or ""),
                citations=tuple(table.get("citations") or ()) if len(parts) == 1 else (),
                is_from_file=bool(table.get("from_file")),
            )
            pieces.extend(replace(whole_row, content=part) for part in parts)
    return _numbered_parts(pieces)


def _figure_text(figure: Mapping[str, Any]) -> str:
    """The caption, and for a group of figures the labels under which its images are when a request misses them."""
    caption = " ".join(filter(None, (figure.get("caption_title"), figure.get("caption_text")))).strip() or _NO_CAPTION
    label = _item(str(figure.get("label") or ""))
    parts = [] if figure.get("graphic_hrefs") else figure.get("parts") or []
    elsewhere = [name for name in parts if name and _item(name) != label]
    return "\n".join([caption, *([f"Images: under {'; '.join(elsewhere)}"] if elsewhere else [])])


def _with_kinds(row: FulltextSection, inferred: frozenset[str]) -> FulltextSection:
    """*row* with the kinds that its place suggests, unless it has some; no heading speaks against those of a body."""
    if row.kinds:
        return row
    return replace(row, kinds=inferred, named_kinds=inferred if row.path[0] == "Body" else row.named_kinds)


def _with_lead(label: str, item: Mapping[str, Any]) -> str:
    """The label with the words that a notice has before the item, so that no list or cell shows one without them."""
    lead = " ".join(str(item.get("lead") or "").split())
    if len(lead) > _LEAD_CHARS:
        # Its beginning names the item, and its end can be what says which version comes next.
        start, end = lead[: _LEAD_CHARS // 2].rpartition(" ")[0], lead[-_LEAD_CHARS // 2 :].partition(" ")[2]
        lead = f"{start} ... {end}"
    return f'{label} (after "{lead}")' if lead else label


def _numbered_parts(pieces: Sequence[FulltextSection]) -> tuple[FulltextSection, ...]:
    """Tell apart the pieces that share one title, whether split here or printed twice.

    The words that a notice has before one of two tables do not count: the other one must not look like the only one.
    """
    names = [_normalize(_LEAD_RE.sub("", piece.title)) for piece in pieces]
    totals = Counter(names)
    seen: Counter[str] = Counter()
    numbered: list[FulltextSection] = []
    for piece, name in zip(pieces, names, strict=True):
        seen[name] += 1
        numbered.append(replace(piece, part=(seen[name], totals[name])) if totals[name] > 1 else piece)
    return tuple(numbered)


def table_label(text: str) -> str:
    """``Table 3`` when the first line of a rendered table says so."""
    match = _ITEM_RE.match(text)
    return " ".join(match.group(0).split()) if match else ""


def _table_pieces(text: str, header: str, max_chars: int) -> list[str]:
    """A table too long for one reply as several, each with the caption and the heading rows."""
    if not max_chars or len(text) <= max_chars:
        return [text]
    if not header or len(header) > max_chars // 2 or not text.startswith(header):
        header = text.partition("\n")[0][: max_chars // 2]
    rows = text[len(header) :].strip("\n")
    return [f"{header}\n{piece}" for piece in _pieces(rows, max_chars - len(header) - 1)]


def _pieces(text: str, max_chars: int) -> list[str]:
    """Cut a long text between blocks (paragraphs, lists), or else between lines, or else between words."""
    pieces: list[str] = []
    while max_chars and len(text) > max_chars:
        cut = next((at for mark in ("\n\n", "\n", " ") if (at := text.rfind(mark, max_chars // 2, max_chars)) > 0), 0)
        pieces.append(text[: cut or max_chars].rstrip())
        text = text[cut or max_chars :].lstrip()
    return [*pieces, text]


def _declared_kinds(path: Sequence[str], sec_types: Sequence[str], *, whole: bool = False) -> frozenset[str]:
    """The article part named by the outermost heading that names one, with *whole* by all of its words."""
    if not path or path[0].lower() == "abstract":
        return frozenset()
    for sec_type in sec_types:
        kinds = {_KIND_BY_SEC_TYPE[name] for name in re.split(r"[|\s]+", sec_type.lower()) if name in _KIND_BY_SEC_TYPE}
        if kinds:
            return frozenset(kinds)
    for heading in path:
        title = _NUMBER_RE.sub("", heading)
        kinds = {kind for kind, pattern in _KIND_PATTERNS.items() if pattern.search(title)}
        if kinds and (not whole or _part_names(title) <= kinds):
            return frozenset(kinds)
    return frozenset()


def _part_names(title: str) -> set[str]:
    """The article parts that a heading lists, and those of its words that name none."""
    names = re.split(r"\s*(?:[,/&]|\band\b)\s*", _normalize(title).rstrip(" .:"))
    return {_KIND_BY_REQUEST.get(name, "methods" if name in _METHODS_TOO else name) for name in names if name}


def _infer_kinds(rows: Sequence[FulltextSection]) -> dict[str, frozenset[str]]:
    """Article parts of top-level headings that name none, from order and numbering only."""
    kinds: dict[str, frozenset[str]] = {}
    for row in rows:
        kinds[row.path[0]] = kinds.get(row.path[0], frozenset()) | row.kinds
    headings = list(kinds)
    declared = frozenset().union(*kinds.values())
    inferred: dict[str, frozenset[str]] = {}
    if headings[0] == "Body" and "introduction" not in declared and len(declared) > 1:
        # Journals such as NEJM print the introduction without a heading.
        inferred["Body"] = frozenset({"introduction"})

    # "2.1 Study design" without a "2 Methods" heading.
    major: dict[str, int] = {}
    for heading in headings:
        number = _NUMBER_RE.match(heading)
        if number:
            major[heading] = int(number.group(1).split(".")[0])
    first = next((major[heading] for heading in major if "introduction" in kinds[heading]), None)
    last = next((major[heading] for heading in major if "discussion" in kinds[heading]), None)
    by_number: dict[int, str] = {}
    if first is not None and last == first + 3:
        by_number = {first + 1: "methods", first + 2: "results"}
    elif hinted := next((major[heading] for heading in major if _METHODS_HINT_RE.search(heading)), None):
        by_number = {hinted: "methods"}
    for heading, number_ in major.items():
        if not kinds[heading] and number_ in by_number:
            inferred[heading] = frozenset({by_number[number_]})

    # A heading between Results and Discussion that names neither belongs to Results.
    current: frozenset[str] = frozenset()
    pending: list[str] = []
    for heading in headings:
        own = kinds[heading] or inferred.get(heading, frozenset())
        if own:
            if current <= {"methods", "results"}:
                inferred.update(dict.fromkeys(pending, current))
            current, pending = own, []
        elif current and not _BACK_MATTER_RE.search(heading):
            pending.append(heading)
    return inferred


__all__ = [
    "BACK_MATTER",
    "VERSION_WORDS",
    "FulltextSection",
    "Passage",
    "SectionSelection",
    "caption",
    "find_sections",
    "fit_sections",
    "reference_section",
    "render_sections",
    "requests_for",
    "search_pattern",
    "search_sections",
    "select_sections",
    "table_label",
    "without_sections",
]
