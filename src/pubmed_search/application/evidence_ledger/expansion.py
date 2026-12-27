"""Recall completion: follow the ledger's own includes to the studies its searches missed.

Design:
    An agent cannot know what its query missed, but a ledger that holds
    confirmed includes knows where to look: papers they cite, papers citing
    them, and PubMed's similar articles. Unranked, that neighbourhood is
    thousands of records per question. :func:`rank_candidates` orders it by
    fusing (reciprocal rank fusion) two signals:

    * citation links (the union of NIH iCite and PubMed), each include's vote divided by the square root of its
      own neighbourhood size, so one heavily cited include cannot fill the
      list; and
    * the summed PubMed similarity scores.

    One round adds the best ``limit`` records to the ledger as ordinary
    records to screen. Newly confirmed includes become seeds of the next
    round. Two rounds in a row without an include end the search.

Why these numbers:
    Replayed on 40 published systematic reviews, one Boolean query per review
    written from its title alone
    (``docs/reports/recall_completion_2026-12-23.md``). The ranking, 50 records
    a round and stopping after two empty rounds were chosen on 25 CLEF TAR
    diagnostic reviews (mean recall 0.904 -> 0.973) and then confirmed,
    unchanged, on 15 SYNERGY reviews of other types (0.675 -> 0.839; reading as
    many records of a broader query reached 0.703). The screener in the replay
    was the published inclusion list, so an agent's result will be lower. The
    replay used iCite's links, and PubMed's only for includes iCite has no
    references for (``recall-expand/1``). Since version 2 PubMed's links are
    always added, because a link only PubMed has was silently missing; version 3
    reads references from the PubMed record too, which alone names most books.

Maintenance:
    :func:`find_candidates` is stateless: seeds and known records in, ranked
    candidates out. The shell command calls it as is, and :func:`expand_ledger`
    adds one round of it to a ledger, whose bookkeeping (rounds, seeds, what is
    open) lives in ``service``. The server never includes or excludes: it only
    proposes records to screen.
"""

from __future__ import annotations

import asyncio
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.records import HitSource, RecordedCitations, found_among, unrecorded_citations
from pubmed_search.domain.value_objects.article_identifiers import try_normalize_pmid
from pubmed_search.domain.value_objects.linked_pmids import LINK_SOURCES
from pubmed_search.shared.progress import report_progress, rows_known

from .service import MAX_BATCH, EvidenceLedgerError, EvidenceLedgerService, agent_of, ledger_id_of, title_line

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence

    from pubmed_search.application.records import Reading
    from pubmed_search.domain.value_objects.linked_pmids import LinkRelation

#: Version of the ranking and round policy, recorded with every round.
EXPANSION_VERSION = "recall-expand/3"
DEFAULT_EXPANSION = 50
MAX_EXPANSION = MAX_BATCH
#: Includes used as seeds in one round; the similarity lookup reads 20 per request.
MAX_EXPANSION_SEEDS = 500
#: Similar articles read per include (PubMed returns them best first).
SIMILAR_PER_SEED = 100
_RRF_K = 60
#: A citation that only NCBI's link service has.
_ELINK = frozenset({"elink"})
#: Seeds whose PubMed links are read before the progress is told again.
_SEEDS_AT_ONCE = 200


class NeighbourSource(HitSource, RecordedCitations, Protocol):
    """What the searcher must offer: citation links of iCite and PubMed, and PubMed similarity scores."""

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]: ...

    async def get_similar_article_scores(
        self, pmids: Sequence[str], *, per_article: int = 100
    ) -> dict[str, dict[str, int]]: ...

    async def get_pubmed_links(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, dict[str, str]]: ...


@dataclass(frozen=True)
class SeedNeighbours:
    """What one include cites, what cites it, and its scored similar articles."""

    references: frozenset[str]
    cited_by: frozenset[str]
    similar: Mapping[str, int]
    #: Who lists each of ``references`` and of ``cited_by``, some of :data:`LINK_SOURCES`. Two papers can be
    #: linked both ways, and a source of the one citation says nothing about the other.
    reference_sources: Mapping[str, frozenset[str]] = field(default_factory=dict)
    citing_sources: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @property
    def linked(self) -> frozenset[str]:
        return self.references | self.cited_by


@dataclass(frozen=True)
class Candidate:
    """A record outside the ledger, its rank-fusion score and how many includes tie it in each way.

    ``links`` counts the includes it cites or is cited by, each once; a similar article is no link.
    """

    pmid: str
    score: float
    links: int
    cites: int
    cited_by: int
    similar_to: int

    @property
    def relation(self) -> str:
        ties = (("cites", self.cites), ("cited by", self.cited_by), ("similar to", self.similar_to))
        return ", ".join(f"{name} {count}" for name, count in ties if count)


@dataclass(frozen=True)
class Expansion:
    """The records tied to a set of seeds, best first.

    Attributes:
        chosen: The candidates asked for, inside the years asked for.
        candidates: How many records outside the known set are tied to the seeds, after every filter.
        outside_years: How many more are tied to them but published in other years.
        linked_to: For each chosen candidate the seeds it is tied to: ``(relation, seed)`` in the words of
            :class:`Candidate`.
        filtered_out: How many more, inside those years, the caller's own filter did not keep.
        fewer_links: How many tied records had fewer links than asked for.
        known_linked: Records already known that have as many links as asked for.
        listed_by: For each chosen candidate who lists its citation links.
        among_seeds: How many citations there are between two seeds; no seed is a candidate.
        elink_only: The citations by or of the chosen that only ELink lists, often wrong matches: citing
            article to the articles cited. Those by a chosen record are told only when asked for.
        unchecked: The reading of the records that tell those, with the citing articles that could not be read.
        without_links: Seeds that no source links to any other record.
        without_icite_references: Seeds iCite lists no references for (new papers); the links PubMed
            has stand in, which can be fewer.
    """

    chosen: list[Candidate]
    candidates: int
    outside_years: int
    without_links: tuple[str, ...]
    without_icite_references: tuple[str, ...] = ()
    linked_to: Mapping[str, list[tuple[str, str]]] = field(default_factory=dict)
    filtered_out: int = 0
    fewer_links: int = 0
    known_linked: tuple[str, ...] = ()
    listed_by: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    among_seeds: int = 0
    elink_only: Mapping[str, list[str]] = field(default_factory=dict)
    unchecked: Reading | None = None


def _ranks(scores: Mapping[str, float]) -> dict[str, int]:
    ordered = sorted(scores, key=lambda pmid: (-scores[pmid], -int(pmid)))
    return {pmid: rank for rank, pmid in enumerate(ordered, start=1)}


def rank_candidates(neighbours: Mapping[str, SeedNeighbours], known: Collection[str]) -> list[Candidate]:
    """Records tied to the seeds and not in *known*, best first; newer PMIDs win ties."""
    citation: dict[str, float] = defaultdict(float)
    similarity: dict[str, float] = defaultdict(float)
    ties: dict[str, Counter[str]] = {name: Counter() for name in ("links", "cites", "cited_by", "similar_to")}
    known = set(known)
    for seed in neighbours.values():
        weight = 1 / math.sqrt(len(seed.linked)) if seed.linked else 0.0
        for pmid in seed.linked - known:
            citation[pmid] += weight
        ties["links"].update(seed.linked - known)
        ties["cites"].update(seed.cited_by - known)
        ties["cited_by"].update(seed.references - known)
        ties["similar_to"].update(seed.similar.keys() - known)
        for pmid, score in seed.similar.items():
            if pmid not in known:
                similarity[pmid] += score
    rankings = [_ranks(citation), _ranks(similarity)]
    fused = {
        pmid: sum(1 / (_RRF_K + ranks[pmid]) for ranks in rankings if pmid in ranks)
        for pmid in {*citation, *similarity}
    }
    return [
        Candidate(pmid, fused[pmid], **{name: counts[pmid] for name, counts in ties.items()})
        for pmid in sorted(fused, key=lambda pmid: (-fused[pmid], -int(pmid)))
    ]


def _pmids(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    found = (try_normalize_pmid(str(item)) for item in value if isinstance(item, (int, str)))
    return {pmid for pmid in found if pmid is not None}


def _linked_to(neighbours: Mapping[str, SeedNeighbours], pmid: str) -> list[tuple[str, str]]:
    """Which seeds *pmid* is tied to, and how."""
    ties = []
    for seed, item in neighbours.items():
        for relation, found in (("cites", item.cited_by), ("cited_by", item.references), ("similar_to", item.similar)):
            if pmid in found:
                ties.append((relation, seed))
    return ties


def _listed_by(neighbours: Mapping[str, SeedNeighbours], pmid: str) -> tuple[str, ...]:
    names = {
        name
        for item in neighbours.values()
        for sources in (item.reference_sources, item.citing_sources)
        for name in sources.get(pmid, ())
    }
    return tuple(name for name in LINK_SOURCES if name in names)


def _elink_only(neighbours: Mapping[str, SeedNeighbours], pmids: Sequence[str]) -> dict[str, list[str]]:
    """The citations between a seed and one of *pmids* that only ELink lists: citing article to those cited."""
    found: dict[str, list[str]] = {}
    for seed, item in neighbours.items():
        for pmid in pmids:
            if item.reference_sources.get(pmid) == _ELINK:
                found.setdefault(seed, []).append(pmid)
            if item.citing_sources.get(pmid) == _ELINK:
                found.setdefault(pmid, []).append(seed)
    return found


async def _checked(
    source: NeighbourSource, neighbours: Mapping[str, SeedNeighbours], pmids: Sequence[str]
) -> tuple[dict[str, SeedNeighbours], Reading]:
    """The neighbours with the citations by *pmids* as ELink's alone that the citing record does not have."""
    citations = {
        pmid: [seed for seed, item in neighbours.items() if item.citing_sources.get(pmid) == frozenset({"pubmed"})]
        for pmid in pmids
    }
    missing, reading = await unrecorded_citations(source, {pmid: seeds for pmid, seeds in citations.items() if seeds})
    wrong: dict[str, dict[str, frozenset[str]]] = {}
    for pmid, seeds in missing.items():
        for seed in seeds:
            wrong.setdefault(seed, {})[pmid] = _ELINK
    return {
        seed: replace(item, citing_sources={**item.citing_sources, **wrong[seed]}) if seed in wrong else item
        for seed, item in neighbours.items()
    }, reading


async def _neighbours(
    source: NeighbourSource, seeds: Sequence[str], *, similar: bool
) -> tuple[dict[str, SeedNeighbours], tuple[str, ...]]:
    """The neighbours of each seed, and the seeds whose references only PubMed could give."""

    async def no_scores() -> dict[str, dict[str, int]]:
        return {}

    rows, scores = await asyncio.gather(
        source.get_citation_metrics(list(seeds), fields=["pmid", "references", "cited_by"]),
        source.get_similar_article_scores(seeds, per_article=SIMILAR_PER_SEED) if similar else no_scores(),
    )
    references, citing = (
        {seed: _pmids((rows.get(seed) or {}).get(key)) for seed in seeds} for key in ("references", "cited_by")
    )
    # iCite has no row yet for the newest papers, or a row without their references.
    unlisted = tuple(seed for seed in seeds if not references[seed])
    listed: dict[LinkRelation, dict[str, dict[str, frozenset[str]]]] = {}
    both: tuple[tuple[LinkRelation, dict[str, set[str]]], ...] = (("references", references), ("citing", citing))
    for relation, links in both:
        sources = listed[relation] = {seed: dict.fromkeys(links[seed], frozenset({"icite"})) for seed in seeds}
        for start in range(0, len(seeds), _SEEDS_AT_ONCE):
            report_progress(f"{relation} of the included records", start, len(seeds))
            batch = seeds[start : start + _SEEDS_AT_ONCE]
            for seed, found in (await source.get_pubmed_links(batch, relation)).items():
                links[seed].update(found)
                sources[seed].update(
                    {pmid: sources[seed].get(pmid, frozenset()) | {name} for pmid, name in found.items()}
                )
        report_progress(f"{relation} of the included records", len(seeds), len(seeds))
    neighbours = {
        seed: SeedNeighbours(
            frozenset(references[seed] - {seed}),
            frozenset(citing[seed] - {seed}),
            scores.get(seed) or {},
            listed["references"][seed],
            listed["citing"][seed],
        )
        for seed in seeds
    }
    return neighbours, unlisted


async def find_candidates(
    source: NeighbourSource,
    seeds: Sequence[str],
    known: Collection[str],
    *,
    limit: int | None = DEFAULT_EXPANSION,
    years: tuple[int | None, int | None] = (None, None),
    min_links: int = 0,
    similar: bool = True,
    check_citing: bool = False,
    keep: Callable[[Sequence[str]], Awaitable[Collection[str]]] | None = None,
) -> Expansion:
    """Rank the records tied to *seeds* that are not in *known*; ``limit=None`` returns all of them.

    PubMed itself decides about *years*, by print or electronic date as in every other list. With
    *min_links* only records that cite or are cited by so many seeds are kept; ``similar=False`` leaves
    PubMed's similar articles out of the candidates and of the ranking. *check_citing* reads the records of
    the chosen that iCite does not list as citing a seed, to tell the wrong matches of PubMed's link service.
    *keep* says which of the PMIDs left pass a filter of the caller, before *limit* is applied.
    """
    neighbours, unlisted = await _neighbours(source, seeds, similar=similar)
    ranked = await asyncio.to_thread(rank_candidates, neighbours, known)
    every = len(ranked)
    ranked = [item for item in ranked if item.links >= min_links]
    tied = len(ranked)
    links = Counter(pmid for seed in neighbours.values() for pmid in seed.linked) if min_links else Counter()
    known_linked = sorted((pmid for pmid in {*known} if min_links and links[pmid] >= min_links), key=int)
    if any(year is not None for year in years):
        dated = await found_among(source, [item.pmid for item in ranked], min_year=years[0], max_year=years[1])
        ranked = [item for item in ranked if item.pmid in dated]
    in_years = len(ranked)
    if keep is not None:
        kept = await keep([item.pmid for item in ranked])
        ranked = [item for item in ranked if item.pmid in kept]
    among = {(seed, pmid) for seed, item in neighbours.items() for pmid in item.references & neighbours.keys()}
    among |= {(pmid, seed) for seed, item in neighbours.items() for pmid in item.cited_by & neighbours.keys()}
    unlinked = tuple(seed for seed, item in neighbours.items() if not item.linked and not item.similar)
    chosen = ranked[:limit]
    unchecked = None
    if check_citing:
        rows_known()
        neighbours, unchecked = await _checked(source, neighbours, [item.pmid for item in chosen])
    return Expansion(
        chosen,
        len(ranked),
        tied - in_years,
        unlinked,
        unlisted,
        linked_to={item.pmid: _linked_to(neighbours, item.pmid) for item in chosen},
        filtered_out=in_years - len(ranked),
        fewer_links=every - tied,
        known_linked=tuple(known_linked),
        listed_by={item.pmid: _listed_by(neighbours, item.pmid) for item in chosen},
        among_seeds=len(among),
        elink_only=_elink_only(neighbours, [item.pmid for item in chosen]),
        unchecked=unchecked,
    )


async def expand_ledger(
    service: EvidenceLedgerService,
    source: NeighbourSource,
    ledger_id: str,
    *,
    agent: str,
    limit: int = DEFAULT_EXPANSION,
    min_year: int | None = None,
    max_year: int | None = None,
) -> dict[str, Any]:
    """Run one recall-completion round: add the records best tied to the ledger's includes."""
    ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
    if not 1 <= limit <= MAX_EXPANSION:
        raise EvidenceLedgerError(f"limit must be between 1 and {MAX_EXPANSION}")
    if min_year is not None and max_year is not None and min_year > max_year:
        raise EvidenceLedgerError("min_year is later than max_year")
    plan = await asyncio.to_thread(service.expansion_plan, ledger_id)
    if plan.open_records:
        return {
            "ledger": ledger_id,
            "expanded": False,
            "recall": plan.describe(),
            "note": f"{len(plan.open_records)} records of round {plan.rounds[-1].number} still need a decision; "
            "screen them first (next_batch returns them first), because their includes are the next round's seeds.",
        }
    if not plan.seeds:
        raise EvidenceLedgerError("expand needs at least one included record in the ledger to start from")
    seeds = plan.seeds[:MAX_EXPANSION_SEEDS]
    found = await find_candidates(source, seeds, plan.known, limit=limit, years=(min_year, max_year))
    details = await service.fetch([item.pmid for item in found.chosen])
    number = len(plan.rounds) + 1
    result = await asyncio.to_thread(
        service.add_expansion_round,
        ledger_id,
        [item.pmid for item in found.chosen],
        agent=agent,
        number=number,
        candidates=found.candidates,
        query=f"{EXPANSION_VERSION}: cited by, citing or similar to {len(seeds)} included records"
        + (f", published from {min_year}" if min_year is not None else "")
        + (f", published by {max_year}" if max_year is not None else ""),
    )
    added = set(result.pop("added_pmids", ()))
    response: dict[str, Any] = {"ledger": ledger_id, **result, "seeds": len(seeds), "candidates": found.candidates}
    if found.without_links:
        response["seeds_without_links"] = len(found.without_links)
    if found.without_icite_references:
        response["seeds_without_icite_references"] = list(found.without_icite_references)
    if len(plan.seeds) > len(seeds):
        response["seeds_not_used"] = len(plan.seeds) - len(seeds)
    if found.outside_years:
        response["outside_years"] = found.outside_years
    if added:
        response["columns"] = "pmid | year | score | tie to your includes (number of them) | title"
        response["records"] = [
            title_line(
                item.pmid,
                details.get(item.pmid, {}).get("year"),
                details.get(item.pmid, {}).get("title"),
                f"{item.score:.4f}",
                item.relation,
            )
            for item in found.chosen
            if item.pmid in added
        ]
    return response


__all__ = [
    "DEFAULT_EXPANSION",
    "EXPANSION_VERSION",
    "MAX_EXPANSION",
    "MAX_EXPANSION_SEEDS",
    "Candidate",
    "Expansion",
    "NeighbourSource",
    "SeedNeighbours",
    "expand_ledger",
    "find_candidates",
    "rank_candidates",
]
