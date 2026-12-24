"""Recall completion: follow the ledger's own includes to the studies its searches missed.

Design:
    An agent cannot know what its query missed, but a ledger that holds
    confirmed includes knows where to look: papers they cite, papers citing
    them, and PubMed's similar articles. Unranked, that neighbourhood is
    thousands of records per question. :func:`rank_candidates` orders it by
    fusing (reciprocal rank fusion) two signals:

    * citation links, each include's vote divided by the square root of its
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
    was the published inclusion list, so an agent's result will be lower.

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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.records import HitSource, found_among
from pubmed_search.domain.value_objects.article_identifiers import try_normalize_pmid

from .service import MAX_BATCH, EvidenceLedgerError, EvidenceLedgerService, agent_of, ledger_id_of, title_line

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from pubmed_search.domain.value_objects.linked_pmids import LinkRelation

#: Version of the ranking and round policy, recorded with every round.
EXPANSION_VERSION = "recall-expand/1"
DEFAULT_EXPANSION = 50
MAX_EXPANSION = MAX_BATCH
#: Includes used as seeds in one round; the similarity lookup reads 20 per request.
MAX_EXPANSION_SEEDS = 500
#: Similar articles read per include (PubMed returns them best first).
SIMILAR_PER_SEED = 100
_RRF_K = 60


class NeighbourSource(HitSource, Protocol):
    """What the searcher must offer: citation links of iCite and PubMed, and PubMed similarity scores."""

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]: ...

    async def get_similar_article_scores(
        self, pmids: Sequence[str], *, per_article: int = 100
    ) -> dict[str, dict[str, int]]: ...

    async def get_pubmed_links(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, tuple[str, ...]]: ...


@dataclass(frozen=True)
class SeedNeighbours:
    """What one include cites, what cites it, and its scored similar articles."""

    references: frozenset[str]
    cited_by: frozenset[str]
    similar: Mapping[str, int]

    @property
    def linked(self) -> frozenset[str]:
        return self.references | self.cited_by


@dataclass(frozen=True)
class Candidate:
    """A record outside the ledger, its rank-fusion score and how many includes tie it in each way."""

    pmid: str
    score: float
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
        candidates: How many records outside the known set are tied to the seeds, inside those years.
        outside_years: How many more are tied to them but published in other years.
        without_links: Seeds that no source links to any other record.
        without_icite_references: Seeds iCite lists no references for (new papers); the links PubMed
            has stand in, which can be fewer.
    """

    chosen: list[Candidate]
    candidates: int
    outside_years: int
    without_links: tuple[str, ...]
    without_icite_references: tuple[str, ...] = ()


def _ranks(scores: Mapping[str, float]) -> dict[str, int]:
    ordered = sorted(scores, key=lambda pmid: (-scores[pmid], -int(pmid)))
    return {pmid: rank for rank, pmid in enumerate(ordered, start=1)}


def rank_candidates(neighbours: Mapping[str, SeedNeighbours], known: Collection[str]) -> list[Candidate]:
    """Records tied to the seeds and not in *known*, best first; newer PMIDs win ties."""
    citation: dict[str, float] = defaultdict(float)
    similarity: dict[str, float] = defaultdict(float)
    ties: dict[str, Counter[str]] = {name: Counter() for name in ("cites", "cited_by", "similar_to")}
    known = set(known)
    for seed in neighbours.values():
        weight = 1 / math.sqrt(len(seed.linked)) if seed.linked else 0.0
        for pmid in seed.linked - known:
            citation[pmid] += weight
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


async def _neighbours(
    source: NeighbourSource, seeds: Sequence[str]
) -> tuple[dict[str, SeedNeighbours], tuple[str, ...]]:
    """The neighbours of each seed, and the seeds whose references only PubMed could give."""
    rows, similar = await asyncio.gather(
        source.get_citation_metrics(list(seeds), fields=["pmid", "references", "cited_by"]),
        source.get_similar_article_scores(seeds, per_article=SIMILAR_PER_SEED),
    )
    references, citing = (
        {seed: _pmids((rows.get(seed) or {}).get(key)) for seed in seeds} for key in ("references", "cited_by")
    )
    # iCite has no row yet for the newest papers, or a row without their references.
    unlisted = tuple(seed for seed in seeds if not references[seed])
    if unlisted:
        for seed, found in (await source.get_pubmed_links(unlisted, "references")).items():
            references[seed].update(found)
        for seed, found in (await source.get_pubmed_links(unlisted, "citing")).items():
            citing[seed].update(found)
    neighbours = {
        seed: SeedNeighbours(
            frozenset(references[seed] - {seed}), frozenset(citing[seed] - {seed}), similar.get(seed) or {}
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
) -> Expansion:
    """Rank the records tied to *seeds* that are not in *known*; ``limit=None`` returns all of them.

    PubMed itself decides about *years*, by print or electronic date as in every other list.
    """
    neighbours, unlisted = await _neighbours(source, seeds)
    ranked = await asyncio.to_thread(rank_candidates, neighbours, known)
    tied = len(ranked)
    if any(year is not None for year in years):
        dated = await found_among(source, [item.pmid for item in ranked], min_year=years[0], max_year=years[1])
        ranked = [item for item in ranked if item.pmid in dated]
    unlinked = tuple(seed for seed, item in neighbours.items() if not item.linked and not item.similar)
    return Expansion(ranked[:limit], len(ranked), tied - len(ranked), unlinked, unlisted)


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
