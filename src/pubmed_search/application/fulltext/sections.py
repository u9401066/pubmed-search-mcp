"""Outline an article, select what was asked for, and decide what a small reply leaves out.

Every structured source yields ``sections`` (``title``, ``content`` and, when
known, ``path``: the headings above it, ``sec_types``: the JATS section types
from the outermost heading inwards, and ``tables``: the ``text`` of each table
in the content with its ``header``, the caption and heading rows it starts
with, and its ``rows`` of cell texts) and, optionally, ``back_matter`` in the same shape. This module turns
them into one addressable outline in which each table is an entry below the
section it belongs to. Every reported title can be asked for.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.domain.services.sentences import sentence_spans

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

_PATH_SEPARATOR = " > "
BACK_MATTER = "Back matter"
REFERENCES = ("References",)
_NUMBER_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+(?=\S)")
_ITEM_RE = re.compile(
    r"^((?:supplementa\w*|supporting|extended data|appendix)\s+)?(tab(?:le)?|fig(?:ure)?|[表图圖図])s?\.?\s*([a-z]?\d+[a-z]?|[ivx]+)\b",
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
# What a reply that is too long leaves out first (see fit_sections).
_OMISSION_ORDER = ("introduction", "figures", "conclusion", "discussion", "methods", "other", "results")


@dataclass(frozen=True, slots=True)
class FulltextSection:
    """One addressable piece of the article: its heading path and its text."""

    path: tuple[str, ...]
    content: str
    kinds: frozenset[str] = frozenset()
    is_table: bool = False
    part: tuple[int, int] | None = None
    """Position within a section that is too long for one reply."""
    rows: tuple[tuple[str, ...], ...] = ()
    """The cell texts of a table that is in one piece, heading rows first and merged cells repeated."""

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
        return tuple(_request_name(section, self.outline) for section in self.outline)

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
    section that does not fit is passed over, not the smaller ones after it.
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
        for position in group:
            if position not in kept and used + (needed := size(sections[position])) <= room:
                kept.add(position)
                used += needed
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
    missing = set(omitted)
    sizes: dict[str, int] = {}
    for section in omitted:
        if section not in missing:
            continue
        own_name = _request_name(section, outline)
        for name in (*(_PATH_SEPARATOR.join(section.path[:end]) for end in range(1, len(section.path) + 1)), own_name):
            found = _matching(name, outline)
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
    """The selected text as one plain document."""
    return "\n\n".join(f"## {section.title}\n\n{section.content}" for section in sections)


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
        label = str(reference.get("label") or "").strip(" .[]()")
        lines.append(" ".join(filter(None, (f"[{label}]" if label else "", text, *identifiers))))
    return FulltextSection(REFERENCES, "\n".join(lines)) if lines else None


def find_sections(request: str, outline: Sequence[FulltextSection]) -> list[FulltextSection]:
    """The pieces one request names: a heading, a path, an article part (``methods``) or an item (``Table 3``)."""
    return _matching(request, outline)


def find_tables(requests: Sequence[str], outline: Sequence[FulltextSection]) -> tuple[list[FulltextSection], list[str]]:
    """The tables named by number (``2``, ``S1``) or label, in article order, and the labels no table has.

    One request can name several, separated by commas, or ``all``.
    """
    known = frozenset().union(*(_names(section.path) for section in outline)) if outline else frozenset()
    names = [name for request in requests for name in _split_request(request, known)]
    everything = any(_normalize(name) == "all" for name in names)
    chosen = {section for section in outline if everything and section.is_table}
    missing: dict[str, None] = {}
    for name in names:
        if _normalize(name) == "all":
            continue
        label = name if re.match(r"\D{3}", name) else f"Table {name}"
        found = [section for section in _matching(label, outline) if section.is_table]
        chosen.update(found)
        if not found:
            missing[label] = None
    return [section for section in outline if section in chosen], list(missing)


def search_sections(pattern: re.Pattern[str], sections: Iterable[FulltextSection]) -> list[tuple[str, str]]:
    """Every sentence, table line and reference that *pattern* matches, with its place in the article."""
    found: list[tuple[str, str]] = []
    for section in sections:
        if section.is_table:
            pieces = ((f"{section.title}, {where}", line) for where, line in _table_lines(section))
        elif section.path == REFERENCES:
            pieces = ((section.title, line) for line in section.content.splitlines())
        else:
            pieces = (
                (section.title, paragraph[start:end])
                for paragraph in section.content.splitlines()
                for start, end in sentence_spans(paragraph)
            )
        found.extend((where, text) for where, text in pieces if pattern.search(text))
    return found


def _table_lines(section: FulltextSection) -> Iterator[tuple[str, str]]:
    """The lines of a rendered table: ``row 1`` (its first heading row) onwards, or ``text`` around the rows."""
    number = 0
    for line in filter(None, map(str.strip, section.content.splitlines())):
        if number < len(section.rows) and line == " ".join(" | ".join(section.rows[number]).split()):
            number += 1
            yield f"row {number}", line
        else:
            yield "text", line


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


def _request_name(section: FulltextSection, outline: Sequence[FulltextSection]) -> str:
    """The request that returns this piece and nothing else."""
    return section.title if _matching(section.title, outline) == [section] else section.title + _OWN_TEXT


def _item(value: str) -> tuple[str, str] | None:
    """``("table", "3")`` for ``Table 3``, ``Tab. 3`` or a caption that starts with it."""
    match = _ITEM_RE.match(value.strip())
    if match is None:
        return None
    prefix = "supplementary " if match.group(1) else ""
    return prefix + ("table" if match.group(2).lower().startswith(("tab", "表")) else "figure"), match.group(3).lower()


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


def _matching(request: str, outline: Sequence[FulltextSection]) -> list[FulltextSection]:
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
        return [section for section in outline if _item(section.path[-1]) == item]
    kind = _KIND_BY_REQUEST.get(_NUMBER_RE.sub("", wanted))
    return (
        [section for section in outline if kind in section.kinds]
        or [section for section in outline if wanted in _names(section.path)]
        or [section for section in outline if any(wanted in _normalize(heading) for heading in section.path)]
    )


def _with_path(title: str, outline: Sequence[FulltextSection]) -> list[FulltextSection]:
    """The text directly under this path, or else under its last heading alone."""
    wanted = _normalize(title)
    return [section for section in outline if _normalize(_PATH_SEPARATOR.join(section.path)) == wanted] or [
        section for section in outline if _normalize(section.path[-1]) == wanted
    ]


def _outline(parsed: dict[str, Any], max_section_chars: int) -> tuple[FulltextSection, ...]:
    rows: list[tuple[FulltextSection, Sequence[dict[str, Any]]]] = []
    numbered: dict[str, str] = {}
    for raw in parsed.get("sections", []):
        heading = " ".join(str(raw.get("title") or "").split())
        number = _NUMBER_RE.match(heading)
        parents = tuple(raw.get("path") or ())
        if number and not parents:
            # A flat document whose numbers still say which heading this belongs to.
            digits = number.group(1).split(".")
            above = [".".join(digits[:length]) for length in range(1, len(digits))]
            parents = tuple(numbered[key] for key in above if key in numbered)
        if number:
            numbered[number.group(1)] = heading
        path = (*parents, heading) if heading else parents or ("Body",)
        kinds = _declared_kinds(path, raw.get("sec_types") or ())
        rows.append((FulltextSection(path, str(raw.get("content") or "").strip(), kinds), raw.get("tables") or ()))
    if not any(row.content for row, _ in rows):
        return ()
    inferred = _infer_kinds([row for row, _ in rows])
    abstract = str(parsed.get("abstract") or "").strip()
    figures = [
        FulltextSection(("Figures", str(figure.get("label") or "Figure")), caption)
        for figure in parsed.get("figures") or ()
        if (caption := " ".join(filter(None, (figure.get("caption_title"), figure.get("caption_text"))))).strip()
    ]
    back_matter = [
        (
            FulltextSection((BACK_MATTER, *(raw.get("path") or ()), raw["title"]), raw["content"]),
            raw.get("tables") or (),
        )
        for raw in parsed.get("back_matter") or ()
    ]
    whole: list[tuple[FulltextSection, Sequence[dict[str, Any]]]] = [
        (FulltextSection(("Abstract",), abstract), ()),
        *((replace(row, kinds=row.kinds or inferred.get(row.path[0], frozenset())), tables) for row, tables in rows),
        *((figure, ()) for figure in figures),
        *back_matter,
    ]
    pieces: list[FulltextSection] = []
    unlabelled = 0
    for row, tables in whole:
        text = row.content
        for table in tables:
            text = text.replace(table["text"], "", 1)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        pieces.extend(replace(row, content=piece) for piece in _pieces(text, max_section_chars) if piece)
        for table in tables:
            label = table_label(table["text"])
            if not label:
                unlabelled += 1
                label = f"Unnumbered table {unlabelled}"
            parts = _table_pieces(table["text"], table.get("header", ""), max_section_chars)
            cells = tuple(tuple(line) for line in table.get("rows") or ()) if len(parts) == 1 else ()
            pieces.extend(
                FulltextSection((*row.path, label), part, row.kinds, is_table=True, rows=cells) for part in parts
            )
    return _numbered_parts(pieces)


def _numbered_parts(pieces: Sequence[FulltextSection]) -> tuple[FulltextSection, ...]:
    """Tell apart the pieces that share one title, whether split here or printed twice."""
    totals = Counter(_normalize(piece.title) for piece in pieces)
    seen: Counter[str] = Counter()
    numbered: list[FulltextSection] = []
    for piece in pieces:
        title = _normalize(piece.title)
        seen[title] += 1
        numbered.append(replace(piece, part=(seen[title], totals[title])) if totals[title] > 1 else piece)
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


def _declared_kinds(path: Sequence[str], sec_types: Sequence[str]) -> frozenset[str]:
    """The article part named by the outermost heading that names one."""
    if path[0].lower() == "abstract":
        return frozenset()
    for sec_type in sec_types:
        kinds = {_KIND_BY_SEC_TYPE[name] for name in re.split(r"[|\s]+", sec_type.lower()) if name in _KIND_BY_SEC_TYPE}
        if kinds:
            return frozenset(kinds)
    for heading in path:
        title = _NUMBER_RE.sub("", heading)
        kinds = {kind for kind, pattern in _KIND_PATTERNS.items() if pattern.search(title)}
        if kinds:
            return frozenset(kinds)
    return frozenset()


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
    "FulltextSection",
    "SectionSelection",
    "find_sections",
    "fit_sections",
    "reference_section",
    "render_sections",
    "requests_for",
    "search_sections",
    "select_sections",
    "table_label",
]
