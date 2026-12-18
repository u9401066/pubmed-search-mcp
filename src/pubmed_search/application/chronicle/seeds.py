"""Seed-paper expansion: the papers most related to a few known ones.

Starting from one to :data:`MAX_SEEDS` papers, the neighbourhood is ranked by
the two classic citation similarities, read from iCite:

- **Co-citation** (Small 1973): a paper scores one point each time a paper
  citing a seed also cites it.
- **Bibliographic coupling** (Kessler 1963): a paper scores one point for
  each reference it shares with a seed. References cited more than
  :data:`MAX_REFERENCE_CITATIONS` times (statistics methods, classic
  guidelines) say little about a topic and are skipped.
- A direct citation to or from a seed adds one point per seed.

The highest-scoring papers, with the seeds, become the chronicle's population;
the knowledge-flow structure is then computed on it exactly as for a topic.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .citation_source import CitationLinks

#: Seeds accepted in one expansion.
MAX_SEEDS = 20

#: Default and largest number of related papers kept besides the seeds.
DEFAULT_SEED_LIMIT = 300
MAX_SEED_LIMIT = 500

#: Most recent citing papers whose references are read for co-citation.
MAX_CITERS_READ = 600

#: References whose citing papers are read for coupling.
MAX_REFERENCES_READ = 400

#: References cited more often than this are too generic to couple papers.
MAX_REFERENCE_CITATIONS = 1_000

#: Lowest score a non-seed paper needs to be kept.
MIN_SCORE = 2


class SeedLinkSource(Protocol):
    """The citation reads seed expansion needs."""

    async def citation_links(self, pmids: Sequence[str], *, with_cited_by: bool) -> dict[str, CitationLinks]:
        """Return iCite references (and citing PMIDs when asked) keyed by PMID."""
        ...


@dataclass(frozen=True)
class SeedExpansion:
    """The ranked neighbourhood of a seed set.

    Attributes:
        seeds: The seeds iCite knows, in the order given.
        related: Kept related papers, highest score first.
        scores: Score parts per kept paper (``co_citation``, ``coupling``, ``direct``).
        provenance: What was read and skipped, for the population record.
    """

    seeds: list[str]
    related: list[str]
    scores: dict[str, dict[str, int]] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def population(self) -> list[str]:
        """Return the seeds followed by the related papers."""
        return [*self.seeds, *self.related]


def rank_neighbourhood(
    seeds: Sequence[str],
    seed_links: dict[str, CitationLinks],
    citer_links: dict[str, CitationLinks],
    reference_links: dict[str, CitationLinks],
    *,
    limit: int,
) -> tuple[list[str], dict[str, dict[str, int]], int]:
    """Rank the papers around *seeds* by co-citation, coupling and direct links.

    Args:
        seeds: Seed PMIDs.
        seed_links: The seeds' references and citing papers.
        citer_links: References of the papers citing a seed.
        reference_links: Citing papers of the seeds' (non-generic) references.
        limit: Related papers to keep.

    Returns:
        The kept PMIDs, highest score first (ties: more co-citation, then
        lower PMID), each kept paper's score parts, and how many papers
        reached :data:`MIN_SCORE`.
    """
    seed_set = set(seeds)
    co_citation: Counter[str] = Counter()
    coupling: Counter[str] = Counter()
    direct: Counter[str] = Counter()
    for seed in seeds:
        links = seed_links.get(seed)
        if links is None:
            continue
        for pmid in {*links.references, *links.cited_by}:
            direct[pmid] += 1
        # A seed citing (or cited by) another seed is read with the seeds, not
        # as a citer or reference, so its own links stand in for those reads.
        for citer in links.cited_by:
            citer_record = citer_links.get(citer) or seed_links.get(citer)
            if citer_record is not None:
                co_citation.update(set(citer_record.references))
        for reference in links.references:
            reference_record = reference_links.get(reference) or seed_links.get(reference)
            if reference_record is not None:
                coupling.update(set(reference_record.cited_by))
    scores: dict[str, dict[str, int]] = {}
    for pmid in {*co_citation, *coupling, *direct} - seed_set:
        parts = {"co_citation": co_citation[pmid], "coupling": coupling[pmid], "direct": direct[pmid]}
        if sum(parts.values()) >= MIN_SCORE:
            scores[pmid] = parts
    ranked = sorted(scores, key=lambda pmid: (-sum(scores[pmid].values()), -scores[pmid]["co_citation"], int(pmid)))
    kept = ranked[:limit]
    return kept, {pmid: scores[pmid] for pmid in kept}, len(ranked)


async def expand_seeds(source: SeedLinkSource, seeds: Sequence[str], *, limit: int) -> SeedExpansion:
    """Read the seeds' citation neighbourhood from iCite and rank it.

    Three to six iCite reads: the seeds with their citing papers, the
    references of the most recent citing papers, the seeds' references (for
    their citation counts) and the citing papers of the non-generic ones.
    """
    ordered = list(dict.fromkeys(seeds))
    seed_links = await source.citation_links(ordered, with_cited_by=True)
    known = [pmid for pmid in ordered if pmid in seed_links]
    citers = sorted({pmid for seed in known for pmid in seed_links[seed].cited_by} - set(known), key=int)
    citers_read = citers[-MAX_CITERS_READ:]
    references = sorted({pmid for seed in known for pmid in seed_links[seed].references} - set(known), key=int)
    # The citing papers' references and the seeds' references are independent reads.
    citer_read = asyncio.ensure_future(source.citation_links(citers_read, with_cited_by=False))
    try:
        reference_counts = await source.citation_links(references, with_cited_by=False)
        citer_links = await citer_read
    finally:
        citer_read.cancel()  # no-op once it finished; stops it when the other read failed
    specific = [pmid for pmid in references if pmid in reference_counts]
    generic = {pmid for pmid in specific if reference_counts[pmid].citation_count > MAX_REFERENCE_CITATIONS}
    readable = [pmid for pmid in specific if pmid not in generic]
    readable.sort(key=lambda pmid: (reference_counts[pmid].citation_count, int(pmid)))
    references_read = readable[:MAX_REFERENCES_READ]
    reference_links = await source.citation_links(references_read, with_cited_by=True)
    related, scores, qualifying = rank_neighbourhood(known, seed_links, citer_links, reference_links, limit=limit)
    candidates = len(
        {pmid for links in citer_links.values() for pmid in links.references}
        | {pmid for links in reference_links.values() for pmid in links.cited_by}
        | {pmid for seed in known for pmid in (*seed_links[seed].references, *seed_links[seed].cited_by)}
    ) - len(set(known))
    return SeedExpansion(
        seeds=known,
        related=related,
        scores=scores,
        provenance={
            "mode": "seeds",
            "method": "co-citation + bibliographic coupling + direct citation (iCite)",
            "seeds": ordered,
            "seeds_without_icite": [pmid for pmid in ordered if pmid not in seed_links],
            "citing_papers": len(citers),
            "citing_papers_read": len(citers_read),
            "references": len(references),
            "references_read": len(references_read),
            "generic_references_skipped": len(generic),
            "max_reference_citations": MAX_REFERENCE_CITATIONS,
            "min_score": MIN_SCORE,
            "limit": limit,
            "candidates": max(candidates, 0),
            "available": len(known) + qualifying,
            "retrieved": len(known) + len(related),
            "truncated": qualifying > limit,
        },
    )


__all__ = [
    "DEFAULT_SEED_LIMIT",
    "MAX_SEEDS",
    "MAX_SEED_LIMIT",
    "SeedExpansion",
    "SeedLinkSource",
    "expand_seeds",
    "rank_neighbourhood",
]
