"""What MeSH calls a term: its heading, where the heading stands in the tree, or the headings that come close.

PubMed finds nothing for ``"Clostridioides difficile Infections"[Mesh]``: that
is an entry term of the heading Clostridium Infections, and a query needs the
heading. Only a term that equals a preferred or entry term gets a heading here
(the rules of :mod:`pubmed_search.domain.services.mesh_phrase_matching`): the
spelling as given, else without diacritics and with Greek letters spelled out as
PubMed reads it, else another plural, hyphen or punctuation. Anything weaker is a
list of candidates, never a choice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

from pubmed_search.domain.services.mesh_correction import (
    find_mesh_terms,
    qualifier_allowed,
    qualifier_spelling,
    subheading,
)
from pubmed_search.domain.services.mesh_phrase_matching import (
    is_literal,
    matches_for,
    parse_topic,
    plain_spelling,
    resolve_matches,
    select_mappings,
    term_key,
    word_distance,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from pubmed_search.domain.services.mesh_correction import TaggedMeshTerm
    from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, TermMatch

#: Candidates that hold every word and stand before the headings of parts.
_FIRST = 5

_YEARS = r"(?:\d{4}|[6-9]\d)(?!\d)(?:-(?:\d{4}|[6-9]\d)(?!\d))?"
_DATED = rf"(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+)?{_YEARS}"
_IN_BRACKETS = rf"\({_DATED}(?:,\s*{_DATED})*(?:\s+only)?\)"
#: The years a history note of NLM begins with: ``2008(1963); for ...``, ``2004, 1963-1993; use ...``, abbreviated in
#: older ones: ``91(86)63; was ...``, ``90(Aug 77); was ...``. Those behind a semicolon count when nothing else is there.
_INTRODUCED = re.compile(
    rf"{_YEARS}(?:\s*{_IN_BRACKETS}|,\s*{_YEARS}|(?<=\)){_YEARS}"
    rf"|;\s*(?:{_YEARS}|{_IN_BRACKETS})(?=\s*(?:;|$)))*"
)

MeshMatch = Literal["heading", "entry_term", "partial", "ambiguous", "none"]


@dataclass(frozen=True)
class MeshNeighbours:
    """What a vocabulary knows about a record beyond its names; ``None`` where it does not hold the value.

    Attributes:
        broader: Headings one step up, by tree number; none for the top of a tree.
        narrower: Headings one step down, by name.
        all_narrower: Headings on every step down, by name.
        year_introduced: As :func:`introduced_year` gives it.
        previous_indexing: What NLM indexed the concept with before, with the years, as NLM writes it.
        mapped_to: Headings a record gets that is indexed with this supplementary concept.
        pharmacological_actions: Headings of what the substance does.
    """

    mesh_ui: str | None = None
    year_introduced: str | None = None
    broader: tuple[str, ...] = ()
    narrower: tuple[str, ...] = ()
    all_narrower: tuple[str, ...] | None = None
    previous_indexing: tuple[str, ...] | None = None
    mapped_to: tuple[str, ...] | None = None
    pharmacological_actions: tuple[str, ...] | None = None


def introduced_year(history: str) -> str | None:
    """``1991(1975)`` of a history note that begins with ``91(75)``; ``None`` when it begins with no year.

    Years in brackets are those of an earlier form of the heading, and years after a comma or a bracket those when it
    was a heading before: ``2004, 1963-1993``, ``1991(1986)1963``. Only years of the 1900s are abbreviated.
    """
    if not (match := _INTRODUCED.match(history.strip())):
        return None
    return re.sub(r"(?<!\d)\d\d(?!\d)", r"19\g<0>", re.sub(r"(?<=[\d)])\s+\(", "(", match[0]))


def without_reordered(heading: str, entry_terms: Iterable[str]) -> list[str]:
    """*entry_terms* without those that have the words of the heading or of another one in another order.

    Of ``Malignant Neoplasm`` and ``Neoplasm, Malignant`` the one without the comma stays, as papers write it.
    """
    chosen: dict[tuple[str, ...], str] = {}
    for term in (heading, *entry_terms):
        words = tuple(sorted(re.sub(r",(?=\s)", " ", term).casefold().split()))
        if words not in chosen or (", " in chosen[words] and ", " not in term):
            chosen[words] = term
    return [term for term in chosen.values() if term != heading]


class MeshSource(Protocol):
    """One vocabulary; a term is answered from one source only, because their record IDs differ."""

    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]: ...

    async def neighbours(self, records: Sequence[MeshRecord]) -> Mapping[str, MeshNeighbours]:
        """By ``MeshRecord.uid``."""
        ...

    async def records_with_words(self, phrase: str) -> tuple[Sequence[MeshRecord], int]:
        """Records that may hold every word of *phrase* in their terms, and how many more were not read."""
        ...


@dataclass(frozen=True)
class MeshEntry:
    """The answer for one term.

    Attributes:
        term: The term as given.
        matched_term: The vocabulary's own spelling of it.
        candidates: For a term without a heading: records whose terms hold all its words, closest
            first, then the headings of parts of it. For an ambiguous one: the records that claim it.
        close: How many candidates there are, of which ``candidates`` may be the first.
        unread: Records the source found for the words and did not hand over; candidates may be among them.
    """

    term: str
    match: MeshMatch
    record: MeshRecord | None = None
    matched_term: str | None = None
    neighbours: MeshNeighbours = field(default_factory=MeshNeighbours)
    candidates: tuple[MeshRecord, ...] = ()
    close: int = 0
    unread: int = 0

    @property
    def subheading(self) -> str | None:
        """The MeSH subheading the term names; only set for a term that is no heading."""
        return None if self.record else subheading(plain_term(self.term))

    @property
    def clause(self) -> str | None:
        """The PubMed clause that finds the records indexed with it."""
        return f'"{self.record.preferred}"[{self.record.search_field}]' if self.record else None


def plain_term(text: str) -> str:
    """The words of ``"Heading/qualifier"[Mesh]`` or of a quoted term."""
    tagged = find_mesh_terms(text)
    return tagged[0].descriptor if len(tagged) == 1 else text.strip().strip('"').strip()


def _spellings(words: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((words, plain_spelling(words))))


def _best_matches(words: str, records: Mapping[str, Sequence[MeshRecord]]) -> list[TermMatch]:
    """The matches of the spelling the vocabulary has as written, or else of the first that is found folded."""
    found = [
        (spelling, matches)
        for spelling in _spellings(words)
        if (matches := matches_for(spelling, records.get(term_key(spelling), ())))
    ]
    literal = [matches for spelling, matches in found if is_literal(spelling, matches[0])]
    return next(iter([*literal, *(matches for _spelling, matches in found)]), [])


async def look_up_terms(source: MeshSource, terms: Sequence[str], *, candidates: int = 10) -> list[MeshEntry]:
    """One entry per term, in the order given."""
    plain = {term: plain_term(term) for term in terms}
    records = await source.lookup_mesh_records([form for words in plain.values() for form in _spellings(words)])
    entries: dict[str, MeshEntry] = {}
    for term, words in plain.items():
        matches = _best_matches(words, records)
        chosen = resolve_matches(matches)
        if chosen is not None:
            match: MeshMatch = "heading" if chosen.matched_on == "preferred" else "entry_term"
            entries[term] = MeshEntry(term, match, chosen.record, chosen.matched_term)
        elif matches:
            claimed = tuple({found.record.uid: found.record for found in matches}.values())
            entries[term] = MeshEntry(term, "ambiguous", candidates=claimed, close=len(claimed))
        else:
            close, unread = await _close_to(source, words)
            entries[term] = MeshEntry(
                term,
                "partial" if close else "none",
                candidates=tuple(close[:candidates]),
                close=len(close),
                unread=unread,
            )
    exact = {entry.record.uid: entry.record for entry in entries.values() if entry.record is not None}
    known = await source.neighbours(list(exact.values())) if exact else {}
    return [
        MeshEntry(
            entry.term,
            entry.match,
            entry.record,
            entry.matched_term,
            known.get(entry.record.uid, entry.neighbours) if entry.record else entry.neighbours,
            entry.candidates,
            entry.close,
            entry.unread,
        )
        for entry in (entries[term] for term in terms)
    ]


async def _close_to(source: MeshSource, words: str) -> tuple[list[MeshRecord], int]:
    """Records holding all the words, then the headings of parts of the term, and how many more were not read."""
    if not term_key(words):
        return [], 0
    ranked: dict[str, tuple[tuple[bool, bool, int, bool, str], MeshRecord]] = {}
    unread = 0
    for spelling in _spellings(words):
        holding, more = await source.records_with_words(spelling)
        unread = max(unread, more)
        for record in holding:
            distances = [
                (*distance, index > 0)
                for index, term in enumerate(record.terms)
                if (distance := word_distance(plain_spelling(words), plain_spelling(term))) is not None
            ]
            if distances:
                rank = (record.record_type == "supplementary_concept", *min(distances), record.preferred)
                ranked[record.uid] = rank, record
    whole = [record for _rank, record in sorted(ranked.values(), key=lambda item: item[0])]
    phrases = parse_topic(plain_spelling(words))
    parts = select_mappings(phrases, await source.lookup_mesh_records([item.text for item in phrases.candidates]))
    of_parts = [mapping.match.record for mapping in parts.confirmed if mapping.match.record.uid not in ranked]
    # Many names can hold the words; the headings of the parts must not disappear behind them.
    return [*whole[:_FIRST], *of_parts, *whole[_FIRST:]], unread


def advice_terms(clause: TaggedMeshTerm) -> tuple[str, ...]:
    """What to look up for :func:`heading_advice`: the heading as written, and without what may be a wrong qualifier."""
    head = clause.descriptor.rpartition("/")[0].strip()
    return (clause.descriptor, head) if head else (clause.descriptor,)


def heading_advice(clause: TaggedMeshTerm, entries: Mapping[str, MeshEntry]) -> str:
    """What to write instead of a MeSH clause PubMed did not find; *entries* answer its :func:`advice_terms`."""
    entry, *shorter = (entries[term] for term in advice_terms(clause))
    if entry.record is not None:
        heading = entry.record.preferred
        if entry.record.record_type == "descriptor":
            readable = clause.qualifier is None or qualifier_spelling(clause.qualifier) == clause.qualifier
            same = heading.casefold() == clause.descriptor.casefold()
            if clause.qualifier and qualifier_allowed(clause.qualifier, entry.record.allowed_qualifiers) is False:
                named = (
                    "the heading exists" if same else f"the heading is {clause.render(heading, keep_qualifier=False)}"
                )
                return f"{clause.clause}: {named}, but MeSH does not allow the qualifier {clause.qualifier!r} with it"
            if same and readable:
                return f"{clause.clause}: the heading exists, so PubMed may not allow its qualifier or spelling"
            return f"{clause.clause} is not a heading; MeSH has it as {clause.render(heading)}"
        return f"{clause.clause} is not a heading; MeSH has it as {entry.clause}"
    if shorter and shorter[0].record is not None:
        unknown = clause.descriptor.rpartition("/")[2].strip()
        return f"{clause.clause}: the heading {shorter[0].clause} exists, but {unknown!r} is not a MeSH qualifier"
    if entry.subheading:
        return f"{clause.clause} is a subheading, not a heading: {subheading_clause(entry.subheading)}"
    if entry.candidates:
        # Headings have commas themselves.
        close = "; ".join(record.preferred for record in entry.candidates)
        return f"{clause.clause} is not a heading; " + (
            f"several records claim it: {close}" if entry.match == "ambiguous" else f"the closest are: {close}"
        )
    return f"{clause.clause} is not a heading, and no MeSH term has its words"


def subheading_clause(name: str) -> str:
    """The PubMed clause for a subheading with any heading."""
    return f'"{qualifier_spelling(name)}"[Subheading]'


__all__ = [
    "MeshEntry",
    "MeshNeighbours",
    "MeshSource",
    "advice_terms",
    "heading_advice",
    "introduced_year",
    "look_up_terms",
    "plain_term",
    "subheading_clause",
    "without_reordered",
]
