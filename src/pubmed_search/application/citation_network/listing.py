"""Citation lists: everything linked to one article, and what a set of papers builds on.

Design:
    :func:`list_linked` pages the union of PubMed's links and NIH iCite's lists
    for one article, so a caller always knows the total behind a page.
    :func:`read_links` reads the same lists for many articles together and
    :func:`select_linked` filters their union once. Years and publication types
    are filtered by PubMed itself over the whole list, never over the page.

    :func:`shared_references` counts, over a set of papers, how many of them
    cite each reference. Versions of one paper published in several journals
    are counted as one work, otherwise a consensus statement splits its votes
    and drops out of the ranking. Title and year alone also match reviews by
    other authors, letters and replies, so versions must be in different
    journals and share a leading author; anything less stays separate. A work
    is shown by the version most of the papers cite, the lowest PMID among
    equals. References with nearly the same title that stay separate, and those
    by the same authors in another journal whose title mostly holds the other,
    are reported with the reason. What of them is one work the reader knows,
    and can say (``same_work``). Versions of a Cochrane review have its number
    in their DOI, so they are named whatever their titles and years are.

Maintenance:
    Provider access goes through :class:`LinkSearcher` and the chronicle's
    ``SearcherCitationSource``; rendering lives in the MCP tools.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.chronicle.citation_source import PublicationTypeLookupError, SearcherCitationSource
from pubmed_search.application.records import (
    Reading,
    citation_count,
    failure_reason,
    found_among,
    most_cited_first,
    read_batches,
    unrecorded_citations,
)
from pubmed_search.application.untagged import MAX_READ, Untagged, stating, wording
from pubmed_search.domain.services.publication_integrity import cochrane_review
from pubmed_search.domain.value_objects.linked_pmids import LINK_SOURCES
from pubmed_search.domain.value_objects.publication_types import book_label, publication_type_terms
from pubmed_search.shared.article_identity import normalize_article_title
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .publication_order import newer_than_citing

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from pubmed_search.application.chronicle.citation_source import CitationLinks
    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation

#: Up to this many papers PubMed's references are added to every iCite list, which takes about 10 s for 200
#: papers. In larger sets they are read only for papers iCite has no list for.
PUBMED_LINKS_LIMIT = 500
#: Articles whose linked lists are read together: what one failed request costs, and what progress is told by.
_LINKED_BATCH = 100
#: Listed references whose citations of each other are reported.
EDGE_REFERENCES = 25
#: Shared references looked up at least, so that co-published versions meet before ranking.
_MERGE_WINDOW = 2_000
#: How the reason ends that keeps two references apart that are likely one work.
SAME_AUTHORS = ", same leading authors"
#: How it begins for two versions of one Cochrane review.
SAME_REVIEW = "version of Cochrane review "
#: Shorter titles ("Postoperative delirium") name different papers of one year.
_MIN_MERGE_WORDS = 5
#: Authors compared between versions; one journal may list a committee before the first author.
_LEADING_AUTHORS = 5
#: Titles are nearly the same when they share this part of their distinct words.
_NEAR_TITLE = 0.85
#: Of the shorter title, for papers of the same leading authors that came out together in two journals.
_HELD_TITLE = 0.9
#: Shorter ones ("Temperature management after cardiac arrest") are in the titles of many papers of one group.
_MIN_HELD_WORDS = 8
#: Shared leading authors that make them the same, or all where a paper has fewer.
_SAME_AUTHORS = 3
_ROMAN = frozenset({"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"})


class LinkSearcher(Protocol):
    """The searcher operations the citation lists need."""

    async def get_linked_pmids(self, pmid: str, relation: LinkRelation) -> LinkedPmids: ...

    async def get_linked_lists(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, LinkedPmids]: ...

    async def get_pubmed_links(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, dict[str, str]]: ...

    async def get_reference_links(
        self, pmids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]: ...

    async def get_recorded_citations(self, citations: Mapping[str, Collection[str]]) -> dict[str, tuple[str, ...]]: ...

    async def fetch_details(
        self, id_list: list[str], *, max_age_seconds: float | None = None
    ) -> list[dict[str, Any]]: ...

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]: ...

    async def esearch_snapshot(
        self,
        query: str,
        *,
        retmax: int,
        min_year: int | None = None,
        max_year: int | None = None,
        use_history: bool = True,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LinkSelection:
    """Which part of a linked list to return, and in what order.

    ``limit=None`` keeps everything from ``offset``; ``records=False`` returns
    PMIDs only and reads no article record. ``publication_type`` may name
    several types (``rct,meta``); a record of any of them passes, and with
    ``include_untagged`` also one whose text states the design. ``match`` is a
    PubMed query a record has to be found by as well.
    """

    min_year: int | None = None
    max_year: int | None = None
    publication_type: str | None = None
    most_cited_first: bool = False
    offset: int = 0
    limit: int | None = None
    records: bool = True
    include_untagged: bool = False
    match: str | None = None

    @property
    def filtered(self) -> bool:
        return any(value is not None for value in (self.min_year, self.max_year, self.publication_type, self.match))


@dataclass(frozen=True)
class LinkedRecord:
    """One listed article: its PubMed record, its iCite row and, for a set, who cites it.

    ``versions`` are the PMIDs of the other versions of a merged work. ``near_identical`` names references
    with nearly the same title that count apart, and why.

    ``in_pubmed=False``: PubMed returned no record and iCite's title stands in,
    so publication type and retraction status were not checked.
    """

    pmid: str
    article: Mapping[str, Any]
    citations: int | None = None
    in_pubmed: bool = True
    cited_by: tuple[str, ...] = ()
    versions: tuple[str, ...] = ()
    merged: MergedVersions | None = None
    near_identical: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MergedVersions:
    """Why several PMIDs count as one work, and which of the papers cite which.

    Attributes:
        cited_by: The citing papers of the set per version, the version shown first.
        journals: iCite's journal per version.
        year: The year all versions have; their titles are the same.
        authors: Surnames of leading authors every version has.
        given: The caller said that they are one work, so title and year may differ.
    """

    cited_by: dict[str, tuple[str, ...]]
    journals: dict[str, str]
    year: int
    authors: tuple[str, ...]
    given: bool = False


@dataclass(frozen=True)
class LinkedList:
    """One article's linked list after filtering, with the requested page of records.

    Attributes:
        linked: The whole list and what each source contributed. Citing articles were looked up in their
            records only when they are on the page.
        pmids: Every PMID that passed the filters, ordered.
        page: The requested part of ``pmids``.
        records: Records of ``page``; empty when only PMIDs were asked for.
        untagged: Records PubMed does not tag with the requested publication type although
            their title or abstract states it (not indexed yet, or typed otherwise). Part of ``pmids``
            only when the selection includes them.
        metrics_unavailable: iCite could not be read, so citation counts are unknown.
        of_book: The articles cite a book or chapter, see :data:`BOOK_CITATIONS`.
        unchecked: The reading of the records of citing articles, with those that could not be read.
        newer: The citations on the page whose cited record is newer than the citing paper: citing to cited.
        undated: The reading of the records that were compared for it. Both only with ``records``.
    """

    linked: LinkedPmids
    pmids: list[str] = field(default_factory=list)
    page: list[str] = field(default_factory=list)
    records: list[LinkedRecord] = field(default_factory=list)
    untagged: Untagged = field(default_factory=Untagged)
    metrics_unavailable: bool = False
    of_book: bool = False
    unchecked: Reading = field(default_factory=Reading)
    newer: dict[str, list[str]] = field(default_factory=dict)
    undated: Reading = field(default_factory=Reading)

    @property
    def title_only(self) -> list[str]:
        """PMIDs of the untagged records."""
        return list(self.untagged.pmids)


@dataclass(frozen=True)
class SharedReferences:
    """What a set of papers cites, most shared first.

    Attributes:
        papers: Papers in the set.
        without_references: Papers neither PubMed nor iCite has a reference list for.
        distinct: Distinct referenced PMIDs.
        works: The same after merging versions; ``None`` when only the most shared were compared.
        records: The requested page of merged references.
        more: Whether references follow after the page.
        edges: Which of the first listed references cite each other.
        set_edges: Which papers of the set cite each other.
        icite_only: Papers whose list is iCite's alone, because their PubMed records were not read.
        links_failed: Those records were asked for, and PubMed did not answer.
        listed: How many references PubMed and iCite list for each paper whose PubMed record was read.
        elink_only: The references of each paper that only ELink lists, see :data:`LINK_SOURCES`.
        set_edge_sources: Who lists each citation of ``set_edges``, some of :data:`LINK_SOURCES`, by citing and cited.
        citing_themselves: The papers that iCite lists as citing themselves, which is left out.
        misnamed: What is not counted for each paper although it has the DOI, see :attr:`LinkedPmids.misnamed`.
        newer: The citations of a listed reference, or between papers of the set, whose cited record is newer than
            the citing paper: citing to cited.
        undated: The reading of the records that were compared for it. Both only when records were asked for.
    """

    papers: int
    without_references: list[str]
    distinct: int
    works: int | None
    records: list[LinkedRecord]
    more: bool
    edges: dict[str, list[str]]
    set_edges: dict[str, list[str]]
    icite_only: int = 0
    links_failed: bool = False
    listed: dict[str, tuple[int, int]] = field(default_factory=dict)
    elink_only: dict[str, list[str]] = field(default_factory=dict)
    set_edge_sources: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    citing_themselves: list[str] = field(default_factory=list)
    misnamed: dict[str, dict[str, str]] = field(default_factory=dict)
    newer: dict[str, list[str]] = field(default_factory=dict)
    undated: Reading = field(default_factory=Reading)

    def likely_versions(self) -> list[tuple[str, str]]:
        """Pairs that count apart although title and leading authors are nearly the same, or the Cochrane review is."""
        lead = {pmid: record.pmid for record in self.records for pmid in (record.pmid, *record.versions)}
        return sorted(
            {
                (min(record.pmid, lead[other], key=int), max(record.pmid, lead[other], key=int))
                for record in self.records
                for other, reason in record.near_identical.items()
                if other in lead and (reason.endswith(SAME_AUTHORS) or reason.startswith(SAME_REVIEW))
            },
            key=lambda pair: (int(pair[0]), int(pair[1])),
        )

    def only_together(self, minimum: int) -> list[tuple[str, str, str]]:
        """Look-alikes counted apart that *minimum* papers cite only when both count: ``(PMID, PMID, why apart)``."""
        by_pmid = {pmid: record for record in self.records for pmid in (record.pmid, *record.versions)}
        return [
            (record.pmid, other, reason)
            for record in self.records
            for other, reason in record.near_identical.items()
            if other in by_pmid
            and int(record.pmid) < int(other)
            and max(len(record.cited_by), len(by_pmid[other].cited_by)) < minimum
            and len({*record.cited_by, *by_pmid[other].cited_by}) >= minimum
        ]


async def _records(
    searcher: LinkSearcher, pmids: Sequence[str], metrics: Mapping[str, Mapping[str, Any]]
) -> list[LinkedRecord]:
    """Records in the order of *pmids*; iCite's row stands in for one PubMed did not return."""
    articles = {str(row.get("pmid")): row for row in await searcher.fetch_details(list(pmids))} if pmids else {}
    return [
        LinkedRecord(
            pmid,
            articles.get(pmid) or metrics.get(pmid) or {},
            citation_count(metrics.get(pmid)),
            in_pubmed=pmid in articles,
        )
        for pmid in pmids
    ]


def _read(records: Sequence[LinkedRecord]) -> dict[str, Mapping[str, Any]]:
    """The PubMed records among *records*, by PMID."""
    return {record.pmid: record.article for record in records if record.in_pubmed}


async def _untagged(
    searcher: LinkSearcher, pmids: Sequence[str], terms: Collection[str], selection: LinkSelection, maximum: int
) -> Untagged:
    """The *pmids* whose text states one of the types *terms*, dated by the rule the listing uses."""
    clause = f"({wording(terms)}) AND ({selection.match})" if selection.match else wording(terms)
    try:
        worded = await found_among(searcher, pmids, clause, min_year=selection.min_year, max_year=selection.max_year)
    except PubMedSearchError as exc:
        return Untagged(unread=None, reason=failure_reason(exc))
    if len(worded) > maximum and not selection.include_untagged:
        return Untagged(unread=len(worded), reason=f"more than {maximum:,}")
    return await stating(searcher, [item for item in pmids if item in worded], terms)


async def read_links(searcher: LinkSearcher, pmids: Sequence[str], relation: LinkRelation) -> Reading:
    """Everything linked to each of many articles, as :class:`LinkedPmids` by PMID, and those not answered for."""
    return await read_batches(
        pmids,
        lambda batch: searcher.get_linked_lists(batch, relation),
        what=f"lists of {relation} articles" if relation != "references" else "reference lists",
        size=_LINKED_BATCH,
    )


async def select_linked(
    searcher: LinkSearcher,
    pmids: Sequence[str],
    selection: LinkSelection,
    *,
    articles: int = 1,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[str], Untagged]:
    """The *pmids* that pass the filters of *selection*, in their order, and those of the type without its tag.

    The *pmids* are linked to so many *articles*: for each of them up to :data:`MAX_READ` untagged records are read.
    *check* sees PubMed's replies to ``selection.match`` first and may refuse them.
    """
    kept = list(pmids)
    terms = publication_type_terms(selection.publication_type) if selection.publication_type else ()
    untagged = Untagged()
    if kept and (terms or selection.min_year is not None or selection.max_year is not None):
        try:
            matching = await SearcherCitationSource(searcher).matching_among(
                kept, types=terms, min_year=selection.min_year, max_year=selection.max_year
            )
        except PublicationTypeLookupError:
            named = " or ".join(repr(term) for term in terms)
            raise PublicRequestError(f"PubMed has no publication type {named}") from None
        if wording(terms):
            others = [item for item in kept if item not in matching]
            untagged = await _untagged(searcher, others, terms, selection, articles * MAX_READ)
            if selection.include_untagged:
                matching |= set(untagged.pmids)
        kept = [item for item in kept if item in matching]
    if selection.match and kept:
        matching = await found_among(searcher, kept, selection.match, check=check)
        kept = [item for item in kept if item in matching]
    return kept, untagged


def unconfirmed(linked: LinkedPmids, shown: Collection[str]) -> list[str]:
    """The citing articles among *shown* that only PubMed's link service lists, whose records have to be read."""
    return [pmid for pmid in linked.pmids if pmid in shown and linked.sources.get(pmid) == ("pubmed",)]


async def _is_book(searcher: LinkSearcher, pmid: str) -> bool:
    try:
        return any(book_label(row) for row in await searcher.fetch_details([pmid]))
    except PubMedSearchError:
        return False


async def list_linked(
    searcher: LinkSearcher,
    pmid: str,
    relation: LinkRelation,
    selection: LinkSelection,
) -> LinkedList:
    """Filter, order and page everything linked to one article."""
    linked = await searcher.get_linked_pmids(pmid, relation)
    pmids = list(linked.pmids)
    if not pmids:
        return LinkedList(linked)
    of_book = relation == "citing" and await _is_book(searcher, pmid)

    metrics: dict[str, dict[str, Any]] = {}
    metrics_unavailable = False

    async def read_metrics(wanted: list[str], *, required: bool) -> None:
        nonlocal metrics, metrics_unavailable
        try:
            metrics = await searcher.get_citation_metrics(wanted)
        except PubMedSearchError:
            if required:
                raise
            metrics_unavailable = True

    if selection.most_cited_first:
        await read_metrics(pmids, required=True)
    pmids, untagged = await select_linked(searcher, pmids, selection)
    if selection.most_cited_first:
        pmids = most_cited_first(pmids, metrics)
    end = None if selection.limit is None else selection.offset + selection.limit
    page = pmids[selection.offset : end]
    unchecked = Reading()
    if relation == "citing" and (doubtful := unconfirmed(linked, frozenset(page))):
        missing, unchecked = await unrecorded_citations(searcher, {item: [pmid] for item in doubtful})
        linked = linked.without_record(missing)
    if not selection.records:
        return LinkedList(linked, pmids, page, [], untagged, metrics_unavailable, of_book, unchecked)
    if not metrics and not metrics_unavailable:
        await read_metrics(page, required=False)
    records = await _records(searcher, page, metrics)
    newer: dict[str, list[str]] = {}
    undated = Reading()
    if relation != "related":
        citations = {pmid: page} if relation == "references" else {item: [pmid] for item in page}
        newer, undated = await newer_than_citing(searcher, citations, _read(records))
    return LinkedList(linked, pmids, page, records, untagged, metrics_unavailable, of_book, unchecked, newer, undated)


def _title(links: CitationLinks | None) -> str:
    """The title in one spelling; empty when it is too short to tell papers apart."""
    if links is None:
        return ""
    # British and American journals spell the same title differently.
    title = normalize_article_title(links.title).replace("ae", "e").replace("oe", "e").replace("isation", "ization")
    return title if len(title.split()) >= _MIN_MERGE_WORDS else ""


def _surnames(row: Mapping[str, Any]) -> dict[str, str]:
    """Surnames of the leading authors in iCite's ``"Surname, Given"`` form; group names have no comma."""
    authors = row.get("authors")
    names = [str(item.get("fullName") or "") for item in authors or () if isinstance(item, dict)]
    surnames = [name.split(",")[0].strip() for name in names[:_LEADING_AUTHORS] if "," in name]
    return {name.casefold(): name for name in surnames}


def _letters(title: str) -> str:
    """A title without the breaks between words: ``health care`` is ``healthcare``."""
    return re.sub(r"(?<=[^\W\d_]) (?=[^\W\d_])", "", title)


def _difference(row: Mapping[str, Any], other: Mapping[str, Any]) -> str | None:
    """Why two papers with one title and year are not one work in two journals; unknown means they are not."""
    journals = row.get("journal"), other.get("journal")
    if not all(journals):
        return "journal unknown"
    if journals[0] == journals[1]:
        return "same journal"
    names = _surnames(row), _surnames(other)
    if not all(names):
        return "authors unknown"
    return None if names[0].keys() & names[1].keys() else "other authors"


def _near_titles(titles: Mapping[str, str]) -> dict[tuple[str, str], bool]:
    """Pairs of PMIDs with similar titles, the lower PMID first, and whether they are nearly the same.

    That is when they share :data:`_NEAR_TITLE` of their words, or have the same letters. Of the other pairs one
    title holds :data:`_HELD_TITLE` of the other: ``Guidelines for X 2015`` and ``Guidelines for X 2015: section 5
    of ...``. Titles that each have a number of their own name parts or editions, which are different works, and so
    is ``part 2`` of one. A title of which another holds so much shares one of its rarest words with it, so only
    papers that do are compared.
    """
    words = {pmid: frozenset(title.split()) for pmid, title in titles.items() if title}
    holders: dict[str, list[str]] = defaultdict(list)
    spelled: dict[str, list[str]] = defaultdict(list)
    for pmid in sorted(words, key=int):
        spelled[_letters(titles[pmid])].append(pmid)
        for word in words[pmid]:
            holders[word].append(pmid)
    pairs = {(one, other): True for same in spelled.values() for one, other in combinations(same, 2)}
    for pmid, own in words.items():
        rarest = sorted(own, key=lambda word: (len(holders[word]), word))
        rarest = rarest[: len(own) - math.ceil(_NEAR_TITLE * len(own)) + 1]
        for other in {item for word in rarest for item in holders[word]} - {pmid}:
            pair = (min(pmid, other, key=int), max(pmid, other, key=int))
            shared = len(own & words[other])
            differing = own ^ words[other]
            near = shared >= _NEAR_TITLE * len(own | words[other])
            numbers = [_has_number(own - words[other]), _has_number(words[other] - own)]
            if near and not any(numbers):
                pairs[pair] = True
            elif (
                len(own) >= _MIN_HELD_WORDS
                and shared >= _HELD_TITLE * len(own)
                and not all(numbers)
                and not (any(numbers) and "part" in differing)
            ):
                pairs.setdefault(pair, False)
    return pairs


def _has_number(words: Collection[str]) -> bool:
    return any(word in _ROMAN or any(map(str.isdigit, word)) for word in words)


@dataclass(frozen=True)
class _Works:
    """The references of a set as works, most shared first, and the look-alikes that stayed apart."""

    works: list[tuple[list[str], set[str]]]
    bylines: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    near: Mapping[str, dict[str, str]] = field(default_factory=dict)
    given: frozenset[str] = frozenset()


async def _merge_versions(
    searcher: LinkSearcher,
    cited_by: Mapping[str, Collection[str]],
    links: Mapping[str, CitationLinks],
    same_work: Sequence[Sequence[str]] = (),
) -> _Works:
    """Group co-published versions and what the caller calls the *same_work*; each work is ``(versions, citing papers)``.

    The first version of a group is the one most of the set cites, the lowest PMID among equals.
    """
    titles = {pmid: _title(links.get(pmid)) for pmid in cited_by}

    def together(one: str, other: str) -> bool:
        """Whether two papers came out in one year or in the next one; editions lie further apart."""
        years = links[one].year, links[other].year
        return years[0] is not None and years[1] is not None and abs(years[0] - years[1]) <= 1

    similar = _near_titles(titles)
    versions_of: dict[str, list[str]] = defaultdict(list)
    for pmid in sorted(cited_by, key=int):
        if review := cochrane_review({"doi": links[pmid].doi if pmid in links else ""}):
            versions_of[review[0]].append(pmid)
    reviews = {pair: number for number, group in versions_of.items() for pair in combinations(group, 2)}
    pairs = [pair for pair, near in similar.items() if (near or together(*pair)) and pair not in reviews]
    bylines = await searcher.get_citation_metrics(
        sorted({pmid for group in (*pairs, *same_work) for pmid in group}, key=int), fields=["authors", "journal"]
    )

    def why_apart(one: str, other: str) -> str | None:
        """What keeps two references apart; ``None`` when they are one work."""
        difference = _difference(bylines.get(one, {}), bylines.get(other, {}))
        years = links[one].year, links[other].year
        if years[0] != years[1] or years[0] is None:
            reason = f"year {years[0] or 'unknown'} and {years[1] or 'unknown'}"
        elif difference:
            return difference
        elif _letters(titles[one]) == _letters(titles[other]):
            return None
        else:
            reason = "title differs"
        names = _surnames(bylines.get(one, {})), _surnames(bylines.get(other, {}))
        enough = min(_SAME_AUTHORS, *map(len, names))
        same = difference is None and together(one, other) and len(names[0].keys() & names[1].keys()) >= enough
        return f"{reason}{SAME_AUTHORS if same else ''}"

    apart: dict[tuple[str, str], str | None] = {pair: f"{SAME_REVIEW}{number}" for pair, number in reviews.items()}
    apart |= {
        pair: reason
        for pair in sorted(pairs, key=lambda pair: (int(pair[1]), int(pair[0])))
        for reason in [why_apart(*pair)]
        if similar[pair] or (reason and reason.endswith(SAME_AUTHORS))
    }
    versions: dict[str, list[str]] = {pmid: [pmid] for pmid in cited_by}

    def join(one: str, other: str) -> None:
        joined = versions[one] + versions[other]
        versions.update(dict.fromkeys(joined, joined))

    for (one, other), reason in apart.items():
        # A version has to match every other one of its work, not only the nearest.
        if (
            reason is None
            and versions[one] is not versions[other]
            and all(
                apart.get((min(a, b, key=int), max(a, b, key=int)), "") is None
                for a in versions[one]
                for b in versions[other]
            )
        ):
            join(one, other)
    # What the caller says adds whole works to each other, so no version leaves the one it was in.
    for first, *others in same_work:
        for other in others:
            if versions[first] is not versions[other]:
                join(first, other)

    def citations(pmid: str) -> int:
        return links[pmid].citation_count if pmid in links else 0

    works = []
    for group in {id(group): group for group in versions.values()}.values():
        ordered = sorted(group, key=lambda pmid: (-len(cited_by[pmid]), int(pmid)))
        works.append((ordered, set().union(*(cited_by[pmid] for pmid in ordered))))
    works.sort(key=lambda item: (-len(item[1]), -max(citations(pmid) for pmid in item[0]), int(item[0][0])))
    near: dict[str, dict[str, str]] = defaultdict(dict)
    for (one, other), reason in apart.items():
        if versions[one] is not versions[other]:
            near[one][other] = near[other][one] = reason or "another version differs"
    return _Works(works, bylines, near, frozenset(pmid for group in same_work for pmid in group))


def _merged(
    group: Sequence[str],
    papers: Sequence[str],
    cited_by: Mapping[str, Collection[str]],
    links: Mapping[str, CitationLinks],
    merging: _Works,
) -> MergedVersions:
    bylines = {pmid: merging.bylines.get(pmid, {}) for pmid in group}
    names = [_surnames(bylines[pmid]) for pmid in group]
    return MergedVersions(
        cited_by={pmid: tuple(paper for paper in papers if paper in cited_by[pmid]) for pmid in group},
        journals={pmid: str(bylines[pmid].get("journal") or "") for pmid in group},
        # iCite has no row for books and the newest papers, which only the caller can merge.
        year=next((year for pmid in group if pmid in links and (year := links[pmid].year)), 0),
        authors=tuple(name for key, name in names[0].items() if all(key in other for other in names)),
        given=not merging.given.isdisjoint(group),
    )


def _edges_among(works: Sequence[Sequence[str]], references: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Which works cite which, each work named by its first version."""
    lead = {pmid: versions[0] for versions in works for pmid in versions}
    edges: dict[str, list[str]] = {}
    for versions in works:
        cited = {lead[item] for pmid in versions for item in references.get(pmid, ()) if item in lead}
        cited.discard(versions[0])
        if cited:
            edges[versions[0]] = [other[0] for other in works if other[0] in cited]
    return edges


async def shared_references(
    searcher: LinkSearcher,
    papers: Sequence[str],
    *,
    offset: int = 0,
    limit: int = 100,
    records: bool = True,
    merge_versions: bool = True,
    same_work: Sequence[Sequence[str]] = (),
) -> SharedReferences:
    """Rank the references of *papers* by how many of them cite each one.

    With ``merge_versions=False`` every PMID counts for itself. Each group of PMIDs in *same_work* counts as one
    reference, whatever their titles and years are, together with the versions that each of them was merged with.

    Raises:
        PublicRequestError: *same_work* names a PMID that none of the papers cites.
        PubMedSearchError: iCite could not be read, or PubMed for the papers iCite has no list for.
            A paper whose list was not read must not count as one without references.
    """
    source = SearcherCitationSource(searcher)
    listed = await source.citation_links(papers, with_cited_by=False)
    references = {pmid: listed[pmid].references if pmid in listed else () for pmid in papers}
    # iCite has no list yet for the newest papers, and for some a shorter one than PubMed.
    unlisted = [pmid for pmid in papers if not references[pmid]]
    linked, misnamed = await searcher.get_reference_links(unlisted) if unlisted else ({}, {})
    icite_only = len(papers) - len(unlisted)
    links_failed = False
    if icite_only and len(papers) <= PUBMED_LINKS_LIMIT:
        try:
            more = await searcher.get_reference_links([pmid for pmid in papers if references[pmid]])
            linked, misnamed = linked | more[0], misnamed | more[1]
            icite_only = 0
        except PubMedSearchError:
            links_failed = True
    contributed = {pmid: (len(found), len(references[pmid])) for pmid, found in linked.items()}
    elink_only = {
        pmid: [item for item, name in found.items() if name == "elink" and item not in references[pmid]]
        for pmid, found in linked.items()
    }
    for pmid, found in linked.items():
        references[pmid] = tuple(dict.fromkeys((*found, *references[pmid])))
    misnamed = {
        pmid: {item: doi for item, doi in found.items() if item not in references[pmid]}
        for pmid, found in misnamed.items()
    }

    cited_by: dict[str, list[str]] = defaultdict(list)
    for pmid in papers:
        for reference in references.get(pmid, ()):
            cited_by[reference].append(pmid)
    if unknown := [pmid for group in same_work for pmid in group if pmid not in cited_by]:
        raise PublicRequestError(f"no paper of the set cites {', '.join(dict.fromkeys(unknown))}")
    window = sorted(cited_by, key=lambda pmid: (-len(cited_by[pmid]), int(pmid)))
    window = window[: max(_MERGE_WINDOW, 2 * (offset + limit))]
    window += {pmid for group in same_work for pmid in group}.difference(window)
    links = await source.citation_links(window, with_cited_by=False)
    if merge_versions:
        merging = await _merge_versions(searcher, {pmid: cited_by[pmid] for pmid in window}, links, same_work)
        works = merging.works
    else:
        works = [([pmid], set(cited_by[pmid])) for pmid in window]
        merging = _Works(works)
        works.sort(
            key=lambda item: (
                -len(item[1]),
                -(links[item[0][0]].citation_count if item[0][0] in links else 0),
                int(item[0][0]),
            )
        )
    page = works[offset : offset + limit]

    # Papers citing two versions must count once, so the merged total needs both lists of citers.
    versions = [pmid for group, _ in page if len(group) > 1 for pmid in group]
    citers = await source.citation_links(versions, with_cited_by=True)
    leads = [group[0] for group, _ in page]
    articles = await _records(searcher, leads, {}) if records else [LinkedRecord(pmid, {}) for pmid in leads]
    rows = []
    for record, (group, citing) in zip(articles, page, strict=True):
        known = links.get(record.pmid)
        total = known.citation_count if known else None
        if len(group) > 1:
            counted = [citers[pmid].cited_by for pmid in group if pmid in citers]
            total = len(set().union(*counted)) if counted else None
        rows.append(
            LinkedRecord(
                record.pmid,
                record.article or ({"title": known.title, "year": known.year} if known else {}),
                total,
                in_pubmed=record.in_pubmed,
                cited_by=tuple(pmid for pmid in papers if pmid in citing),
                versions=tuple(group[1:]),
                merged=_merged(group, papers, cited_by, links, merging) if len(group) > 1 else None,
                near_identical={
                    other: reason for pmid in group for other, reason in merging.near.get(pmid, {}).items()
                },
            )
        )
    top = [group for group, _ in page[:EDGE_REFERENCES]]
    set_edges = _edges_among([[pmid] for pmid in papers], references)

    def listed_by(citing: str, cited: str) -> tuple[str, ...]:
        names = {linked.get(citing, {}).get(cited)}
        if citing in listed and cited in listed[citing].references:
            names.add("icite")
        return tuple(name for name in LINK_SOURCES if name in names)

    newer: dict[str, list[str]] = {}
    undated = Reading()
    if records:
        shown = {pmid for group, _ in page for pmid in group}.union(*set_edges.values())
        newer, undated = await newer_than_citing(
            searcher, {paper: [item for item in references[paper] if item in shown] for paper in papers}, _read(rows)
        )
    return SharedReferences(
        papers=len(papers),
        without_references=[pmid for pmid in papers if not references.get(pmid)],
        distinct=len(cited_by),
        works=len(works) if len(window) == len(cited_by) else None,
        records=rows,
        more=len(works) > offset + limit or len(window) < len(cited_by),
        edges=_edges_among(top, {pmid: item.references for pmid, item in links.items()}),
        set_edges=set_edges,
        icite_only=icite_only,
        links_failed=links_failed,
        listed=contributed,
        set_edge_sources={
            citing: {cited: listed_by(citing, cited) for cited in found} for citing, found in set_edges.items()
        },
        citing_themselves=[pmid for pmid in papers if pmid in listed and listed[pmid].cites_itself],
        elink_only={pmid: found for pmid, found in elink_only.items() if found},
        misnamed={pmid: found for pmid, found in misnamed.items() if found},
        newer=newer,
        undated=undated,
    )


__all__ = [
    "EDGE_REFERENCES",
    "PUBMED_LINKS_LIMIT",
    "LinkSearcher",
    "LinkSelection",
    "LinkedList",
    "LinkedRecord",
    "MergedVersions",
    "SharedReferences",
    "list_linked",
    "read_links",
    "select_linked",
    "shared_references",
    "unconfirmed",
]
