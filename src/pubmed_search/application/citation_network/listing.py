"""Citation lists: everything linked to one article, and what a set of papers builds on.

Design:
    :func:`list_linked` pages the union of PubMed's links and NIH iCite's lists
    for one article, so a caller always knows the total behind a page. Years
    and publication types are filtered by PubMed itself over the whole list,
    never over the page.

    :func:`shared_references` counts, over a set of papers, how many of them
    cite each reference. Versions of one paper published in several journals
    are counted as one work, otherwise a consensus statement splits its votes
    and drops out of the ranking. Title and year alone also match reviews by
    other authors, letters and replies, so versions must be in different
    journals and share a leading author; anything less stays separate. A work
    is shown by the version most of the papers cite, the lowest PMID among
    equals. References with nearly the same title that stay separate are
    reported with the reason, so a reader can judge what the rule missed.

Maintenance:
    Provider access goes through :class:`LinkSearcher` and the chronicle's
    ``SearcherCitationSource``; rendering lives in the MCP tools.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.chronicle.citation_source import PublicationTypeLookupError, SearcherCitationSource
from pubmed_search.application.records import citation_count, failure_reason, found_among, most_cited_first
from pubmed_search.application.untagged import MAX_READ, Untagged, stating, wording
from pubmed_search.domain.value_objects.publication_types import publication_type_terms
from pubmed_search.shared.article_identity import normalize_article_title
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from pubmed_search.application.chronicle.citation_source import CitationLinks
    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation

#: Up to this many papers PubMed's reference links are added to every iCite list; one request reads 20
#: papers and takes about a second. In larger sets they are read only for papers iCite has no list for.
PUBMED_LINKS_LIMIT = 200
#: Listed references whose citations of each other are reported.
EDGE_REFERENCES = 25
#: Shared references looked up at least, so that co-published versions meet before ranking.
_MERGE_WINDOW = 2_000
#: Shorter titles ("Postoperative delirium") name different papers of one year.
_MIN_MERGE_WORDS = 5
#: Authors compared between versions; one journal may list a committee before the first author.
_LEADING_AUTHORS = 5
#: Titles are nearly the same when they share this part of their distinct words.
_NEAR_TITLE = 0.85
_ROMAN = frozenset({"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"})


class LinkSearcher(Protocol):
    """The searcher operations the citation lists need."""

    async def get_linked_pmids(self, pmid: str, relation: LinkRelation) -> LinkedPmids: ...

    async def get_pubmed_links(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, tuple[str, ...]]: ...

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
    """

    cited_by: dict[str, tuple[str, ...]]
    journals: dict[str, str]
    year: int
    authors: tuple[str, ...]


@dataclass(frozen=True)
class LinkedList:
    """One article's linked list after filtering, with the requested page of records.

    Attributes:
        linked: The whole list and what each source contributed.
        pmids: Every PMID that passed the filters, ordered.
        page: The requested part of ``pmids``.
        records: Records of ``page``; empty when only PMIDs were asked for.
        untagged: Records PubMed does not tag with the requested publication type although
            their title or abstract states it (not indexed yet, or typed otherwise). Part of ``pmids``
            only when the selection includes them.
        metrics_unavailable: iCite could not be read, so citation counts are unknown.
    """

    linked: LinkedPmids
    pmids: list[str] = field(default_factory=list)
    page: list[str] = field(default_factory=list)
    records: list[LinkedRecord] = field(default_factory=list)
    untagged: Untagged = field(default_factory=Untagged)
    metrics_unavailable: bool = False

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
        icite_only: Papers whose list is iCite's alone, because PubMed's links were not read for them.
        links_failed: Those links were asked for, and PubMed did not answer.
        listed: How many references PubMed and iCite list for each paper whose PubMed links were read.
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


async def _untagged(
    searcher: LinkSearcher, pmids: Sequence[str], terms: Collection[str], selection: LinkSelection
) -> Untagged:
    """The *pmids* whose text states one of the types *terms*, dated by the rule the listing uses."""
    clause = f"({wording(terms)}) AND ({selection.match})" if selection.match else wording(terms)
    try:
        worded = await found_among(searcher, pmids, clause, min_year=selection.min_year, max_year=selection.max_year)
    except PubMedSearchError as exc:
        return Untagged(unread=None, reason=failure_reason(exc))
    if len(worded) > MAX_READ and not selection.include_untagged:
        return Untagged(unread=len(worded), reason=f"more than {MAX_READ:,}")
    return await stating(searcher, [item for item in pmids if item in worded], terms)


async def list_linked(
    searcher: LinkSearcher,
    pmid: str,
    relation: LinkRelation,
    selection: LinkSelection,
    *,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> LinkedList:
    """Filter, order and page everything linked to one article.

    *check* sees PubMed's replies to ``selection.match`` first and may refuse them.
    """
    terms = publication_type_terms(selection.publication_type) if selection.publication_type else ()
    linked = await searcher.get_linked_pmids(pmid, relation)
    pmids = list(linked.pmids)
    if not pmids:
        return LinkedList(linked)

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
    untagged = Untagged()
    if terms or selection.min_year is not None or selection.max_year is not None:
        try:
            kept = await SearcherCitationSource(searcher).matching_among(
                pmids, types=terms, min_year=selection.min_year, max_year=selection.max_year
            )
        except PublicationTypeLookupError:
            named = " or ".join(repr(term) for term in terms)
            raise PublicRequestError(f"PubMed has no publication type {named}") from None
        if wording(terms):
            untagged = await _untagged(searcher, [item for item in pmids if item not in kept], terms, selection)
            if selection.include_untagged:
                kept |= set(untagged.pmids)
        pmids = [item for item in pmids if item in kept]
    if selection.match and pmids:
        matching = await found_among(searcher, pmids, selection.match, check=check)
        pmids = [item for item in pmids if item in matching]
    if selection.most_cited_first:
        pmids = most_cited_first(pmids, metrics)
    end = None if selection.limit is None else selection.offset + selection.limit
    page = pmids[selection.offset : end]
    if not selection.records:
        return LinkedList(linked, pmids, page, [], untagged, metrics_unavailable)
    if not metrics and not metrics_unavailable:
        await read_metrics(page, required=False)
    records = await _records(searcher, page, metrics)
    return LinkedList(linked, pmids, page, records, untagged, metrics_unavailable)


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


def _near_titles(titles: Mapping[str, str]) -> list[tuple[str, str]]:
    """Pairs of PMIDs whose titles share :data:`_NEAR_TITLE` of their words, the lower PMID first.

    Titles that differ in a number name parts or editions, which are different works. Two sets that share
    so many words share one of their rarest, so only papers that do are compared.
    """
    words = {pmid: frozenset(title.split()) for pmid, title in titles.items() if title}
    frequency = Counter(word for own in words.values() for word in own)
    holders: dict[str, list[str]] = defaultdict(list)
    pairs = []
    for pmid in sorted(words, key=int):
        own = words[pmid]
        rarest = sorted(own, key=lambda word: (frequency[word], word))
        rarest = rarest[: len(own) - math.ceil(_NEAR_TITLE * len(own)) + 1]
        for other in dict.fromkeys(item for word in rarest for item in holders[word]):
            differing = own ^ words[other]
            near = len(own & words[other]) >= _NEAR_TITLE * len(own | words[other])
            if near and not any(word in _ROMAN or any(map(str.isdigit, word)) for word in differing):
                pairs.append((other, pmid))
        for word in rarest:
            holders[word].append(pmid)
    return pairs


@dataclass(frozen=True)
class _Works:
    """The references of a set as works, most shared first, and the look-alikes that stayed apart."""

    works: list[tuple[list[str], set[str]]]
    bylines: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    near: Mapping[str, dict[str, str]] = field(default_factory=dict)


async def _merge_versions(
    searcher: LinkSearcher, cited_by: Mapping[str, Collection[str]], links: Mapping[str, CitationLinks]
) -> _Works:
    """Group co-published versions; each work is ``(versions, citing papers)``.

    The first version of a group is the one most of the set cites, the lowest PMID among equals.
    """
    titles = {pmid: _title(links.get(pmid)) for pmid in cited_by}
    pairs = _near_titles(titles)
    bylines = await searcher.get_citation_metrics(
        sorted({pmid for pair in pairs for pmid in pair}, key=int), fields=["authors", "journal"]
    )

    def why_apart(one: str, other: str) -> str | None:
        """What keeps two references apart; ``None`` when they are one work."""
        years = links[one].year, links[other].year
        if years[0] != years[1] or years[0] is None:
            return f"year {years[0] or 'unknown'} and {years[1] or 'unknown'}"
        return _difference(bylines.get(one, {}), bylines.get(other, {})) or (
            None if titles[one] == titles[other] else "title differs"
        )

    apart = {pair: why_apart(*pair) for pair in pairs}
    versions: dict[str, list[str]] = {pmid: [pmid] for pmid in cited_by}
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
            joined = versions[one] + versions[other]
            versions.update(dict.fromkeys(joined, joined))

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
    return _Works(works, bylines, near)


def _merged(
    group: Sequence[str],
    papers: Sequence[str],
    cited_by: Mapping[str, Collection[str]],
    links: Mapping[str, CitationLinks],
    bylines: Mapping[str, Mapping[str, Any]],
) -> MergedVersions:
    names = [_surnames(bylines[pmid]) for pmid in group]
    return MergedVersions(
        cited_by={pmid: tuple(paper for paper in papers if paper in cited_by[pmid]) for pmid in group},
        journals={pmid: str(bylines[pmid]["journal"]) for pmid in group},
        year=links[group[0]].year or 0,
        authors=tuple(name for key, name in names[0].items() if all(key in other for other in names)),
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
) -> SharedReferences:
    """Rank the references of *papers* by how many of them cite each one.

    With ``merge_versions=False`` every PMID counts for itself.

    Raises:
        PubMedSearchError: iCite could not be read, or PubMed for the papers iCite has no list for.
            A paper whose list was not read must not count as one without references.
    """
    source = SearcherCitationSource(searcher)
    listed = await source.citation_links(papers, with_cited_by=False)
    references = {pmid: listed[pmid].references if pmid in listed else () for pmid in papers}
    # iCite has no list yet for the newest papers, and for some a shorter one than PubMed.
    unlisted = [pmid for pmid in papers if not references[pmid]]
    linked = await searcher.get_pubmed_links(unlisted, "references") if unlisted else {}
    icite_only = len(papers) - len(unlisted)
    links_failed = False
    if icite_only and len(papers) <= PUBMED_LINKS_LIMIT:
        try:
            linked |= await searcher.get_pubmed_links([pmid for pmid in papers if references[pmid]], "references")
            icite_only = 0
        except PubMedSearchError:
            links_failed = True
    contributed = {pmid: (len(found), len(references[pmid])) for pmid, found in linked.items()}
    for pmid, found in linked.items():
        references[pmid] = tuple(dict.fromkeys((*found, *references[pmid])))

    cited_by: dict[str, list[str]] = defaultdict(list)
    for pmid in papers:
        for reference in references.get(pmid, ()):
            cited_by[reference].append(pmid)
    window = sorted(cited_by, key=lambda pmid: (-len(cited_by[pmid]), int(pmid)))
    window = window[: max(_MERGE_WINDOW, 2 * (offset + limit))]
    links = await source.citation_links(window, with_cited_by=False)
    if merge_versions:
        merging = await _merge_versions(searcher, {pmid: cited_by[pmid] for pmid in window}, links)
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
            total = len({citer for pmid in group if pmid in citers for citer in citers[pmid].cited_by})
        rows.append(
            LinkedRecord(
                record.pmid,
                record.article or ({"title": known.title, "year": known.year} if known else {}),
                total,
                in_pubmed=record.in_pubmed,
                cited_by=tuple(pmid for pmid in papers if pmid in citing),
                versions=tuple(group[1:]),
                merged=_merged(group, papers, cited_by, links, merging.bylines) if len(group) > 1 else None,
                near_identical={
                    other: reason for pmid in group for other, reason in merging.near.get(pmid, {}).items()
                },
            )
        )
    top = [group for group, _ in page[:EDGE_REFERENCES]]
    return SharedReferences(
        papers=len(papers),
        without_references=[pmid for pmid in papers if not references.get(pmid)],
        distinct=len(cited_by),
        works=len(works) if len(window) == len(cited_by) else None,
        records=rows,
        more=len(works) > offset + limit or len(window) < len(cited_by),
        edges=_edges_among(top, {pmid: item.references for pmid, item in links.items()}),
        set_edges=_edges_among([[pmid] for pmid in papers], references),
        icite_only=icite_only,
        links_failed=links_failed,
        listed=contributed,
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
    "shared_references",
]
