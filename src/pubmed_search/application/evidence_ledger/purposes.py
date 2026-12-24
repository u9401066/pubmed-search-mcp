"""Purpose recipes: the searches a question's purpose calls for, recorded in the ledger.

Design:
    Agents search for support. A purpose turns "why am I searching" into the
    searches that answer it, so the ones agents skip (counter-evidence above
    all) are run and recorded. Each recipe arm is one PubMed query built from
    the agent's ``base`` query; its count, retrieved and added records go into
    the ledger's search log, so "searched, none found" is a recorded result.

    * ``counter``: negated-result wording; comments, letters and editorials;
      retraction, concern and erratum notices; trials stopped early.
    * ``conflict``: the primary studies (trials, cohort and case-control).
    * ``consensus``: systematic reviews, meta-analyses and guidelines; trials.
    * ``evolution``: everything since a year, and the syntheses.
    * ``related``: PubMed similar articles, citing articles and references of
      seed PMIDs.
    * ``gap``: count-only searches over a rows x columns grid; nothing is added.
      Each non-empty cell is also counted for secondary literature, so a cell
      holding only reviews and comments shows as ``review_only``.

    The server never labels a record as supporting or contradicting: the arm
    that found a record is a lead, and the agent's findings carry the judgment.

Maintenance:
    Field tags and publication types are PubMed syntax; keep arms short enough
    that PubMed's translation stays inspectable in the search log.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.value_objects.publication_types import (
    SECONDARY_FILTER,
    SECONDARY_PUBLICATION_TYPES,
    filter_not_run,
)

from .service import EvidenceLedgerError, EvidenceLedgerService, agent_of, ledger_id_of

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation

PURPOSES = ("counter", "conflict", "consensus", "evolution", "related", "gap")
MAX_GRID_CELLS = 60
MAX_RELATED_SEEDS = 10
#: Arm name, relation and records added per seed.
_RELATED_ARMS: tuple[tuple[str, LinkRelation, int], ...] = (
    ("similar", "related", 50),
    ("citing", "citing", 50),
    ("references", "references", 100),
)

_NEGATED = (
    '"no effect"[tiab] OR "no significant"[tiab] OR "not significant"[tiab] OR "no difference"[tiab] '
    'OR "did not reduce"[tiab] OR "did not improve"[tiab] OR "no benefit"[tiab] OR ineffective[tiab] '
    'OR harm[tiab] OR harmful[tiab] OR "increased risk"[tiab] OR "failed to"[tiab]'
)
_COMMENTARY = "comment[pt] OR letter[pt] OR editorial[pt]"
_NOTICES = (
    '"retracted publication"[pt] OR "retraction notice"[pt] OR "expression of concern"[pt] OR "published erratum"[pt]'
)
_STOPPED = '"stopped early"[tiab] OR "terminated early"[tiab] OR futility[tiab]'
_PRIMARY = (
    '"randomized controlled trial"[pt] OR "controlled clinical trial"[pt] OR "cohort studies"[mh] '
    'OR "case-control studies"[mh]'
)
_SYNTHESIS = '"systematic review"[pt] OR "meta-analysis"[pt] OR guideline[pt] OR "practice guideline"[pt]'
_TRIALS = '"randomized controlled trial"[pt]'


class PubMedSearch(Protocol):
    async def esearch_snapshot(
        self,
        query: str,
        *,
        retmax: int,
        min_year: int | None = None,
        max_year: int | None = None,
        use_history: bool = True,
    ) -> dict[str, Any]: ...

    async def get_linked_pmids(self, pmid: str, relation: LinkRelation) -> LinkedPmids: ...


@dataclass(frozen=True)
class Arm:
    name: str
    query: str
    retmax: int


def recipe(purpose: str, base: str) -> list[Arm]:
    """The PubMed arms of a search purpose for a base query."""
    base = f"({base.strip()})"
    arms = {
        "counter": [
            Arm("negative_results", f"{base} AND ({_NEGATED})", 100),
            Arm("commentary", f"{base} AND ({_COMMENTARY})", 50),
            Arm("notices", f"{base} AND ({_NOTICES})", 50),
            Arm("stopped_early", f"{base} AND ({_STOPPED})", 50),
        ],
        "conflict": [Arm("primary_studies", f"{base} AND ({_PRIMARY})", 500)],
        "consensus": [
            Arm("syntheses", f"{base} AND ({_SYNTHESIS})", 100),
            Arm("trials", f"{base} AND {_TRIALS}", 100),
        ],
        "evolution": [Arm("all", base, 500), Arm("syntheses", f"{base} AND ({_SYNTHESIS})", 50)],
    }
    if purpose not in arms:
        raise EvidenceLedgerError(f"purpose must be one of {', '.join(PURPOSES)}")
    return arms[purpose]


def _search_id(purpose: str, arm: str, query: str) -> str:
    return f"{purpose}:{arm}:{hashlib.sha256(query.encode()).hexdigest()[:10]}"


async def run_purpose(
    service: EvidenceLedgerService,
    pubmed: PubMedSearch,
    ledger_id: str,
    *,
    agent: str,
    purpose: str,
    query: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    seed_pmids: Sequence[str] = (),
    rows: dict[str, str] | None = None,
    columns: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a purpose's searches and add what they find to the ledger, logging every arm."""
    ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
    if purpose == "gap":
        return await _grid(service, pubmed, ledger_id, query, rows or {}, columns or {}, min_year, max_year)
    if purpose == "related":
        return await _related(service, pubmed, ledger_id, agent, seed_pmids)
    if not query or not query.strip():
        raise EvidenceLedgerError(f"purpose {purpose!r} needs a query")
    arms = recipe(purpose, query)
    log = []
    for arm in arms:
        snapshot = await pubmed.esearch_snapshot(
            arm.query, retmax=arm.retmax, min_year=min_year, max_year=max_year, use_history=False
        )
        pmids = [str(pmid) for pmid in snapshot.get("pmids") or []]
        total = int(snapshot.get("count") or 0)
        search = {
            "search_id": _search_id(purpose, arm.name, arm.query),
            "purpose": purpose,
            "arm": arm.name,
            "query": snapshot.get("query_translation") or arm.query,
            "total": total,
        }
        result = await asyncio.to_thread(
            service.add_records,
            ledger_id,
            pmids,
            found_by={"source": f"{purpose}:{arm.name}", "agent": agent},
            search=search,
        )
        log.append(
            {
                "arm": arm.name,
                "query": arm.query,
                "total": total,
                "retrieved": len(pmids),
                "added": result["added"],
                "result": "searched, none found" if total == 0 else "found",
                "complete": len(pmids) >= total,
            }
        )
    return {"ledger": ledger_id, "purpose": purpose, "searches": log}


async def _related(
    service: EvidenceLedgerService, pubmed: PubMedSearch, ledger_id: str, agent: str, seeds: Sequence[str]
) -> dict[str, Any]:
    seeds = list(dict.fromkeys(str(seed).strip() for seed in seeds if str(seed).strip()))
    if not seeds or len(seeds) > MAX_RELATED_SEEDS:
        raise EvidenceLedgerError(f"purpose 'related' needs 1-{MAX_RELATED_SEEDS} seed PMIDs")
    log = []
    for seed in seeds:
        for name, relation, limit in _RELATED_ARMS:
            linked = await pubmed.get_linked_pmids(seed, relation)
            pmids, total = list(linked.pmids[:limit]), len(linked.pmids)
            search = {
                "search_id": _search_id("related", name, seed),
                "purpose": "related",
                "arm": f"{name}:{seed}",
                "query": f"{name} of PMID {seed}",
                "total": total,
            }
            result = await asyncio.to_thread(
                service.add_records,
                ledger_id,
                pmids,
                found_by={"source": f"related:{name}:{seed}", "agent": agent},
                search=search,
            )
            log.append(
                {
                    "arm": f"{name}:{seed}",
                    "total": total,
                    "retrieved": len(pmids),
                    "added": result["added"],
                    # Without NIH iCite the list itself may be short.
                    "complete": len(pmids) >= total and not linked.icite_unavailable,
                }
            )
    return {"ledger": ledger_id, "purpose": "related", "searches": log}


async def _grid(
    service: EvidenceLedgerService,
    pubmed: PubMedSearch,
    ledger_id: str,
    query: str | None,
    rows: dict[str, str],
    columns: dict[str, str],
    min_year: int | None,
    max_year: int | None,
) -> dict[str, Any]:
    if not query or not rows or not columns:
        raise EvidenceLedgerError("purpose 'gap' needs a query, rows and columns ({label: PubMed clause})")
    if len(rows) * len(columns) > MAX_GRID_CELLS:
        raise EvidenceLedgerError(f"At most {MAX_GRID_CELLS} grid cells")
    cells: list[dict[str, Any]] = []
    for row_label, row_clause in rows.items():
        for column_label, column_clause in columns.items():
            cell_query = f"({query}) AND ({row_clause}) AND ({column_clause})"
            snapshot = await pubmed.esearch_snapshot(
                cell_query, retmax=0, min_year=min_year, max_year=max_year, use_history=False
            )
            count = int(snapshot.get("count") or 0)
            cell: dict[str, Any] = {"row": row_label, "column": column_label, "count": count}
            if count:
                split = await pubmed.esearch_snapshot(
                    f"{cell_query} AND ({SECONDARY_FILTER})",
                    retmax=0,
                    min_year=min_year,
                    max_year=max_year,
                    use_history=False,
                )
                # A filter PubMed did not run as written gives a count of something
                # else; report the split as unavailable rather than infer a gap.
                dropped = filter_not_run(split, SECONDARY_PUBLICATION_TYPES)
                if dropped:
                    cell.update(secondary=None, primary_estimate=None, split_unavailable=", ".join(dropped))
                else:
                    secondary = min(int(split.get("count") or 0), count)
                    cell.update(secondary=secondary, primary_estimate=count - secondary)
            else:
                cell.update(secondary=0, primary_estimate=0)
            cell["query"] = cell_query
            cells.append(cell)
            search = {
                "search_id": _search_id("gap", f"{row_label}|{column_label}", cell_query),
                "purpose": "gap",
                "arm": f"{row_label} x {column_label}",
                "query": cell_query,
                "total": count,
            }
            await asyncio.to_thread(service.add_records, ledger_id, [], found_by={"source": "gap"}, search=search)
    return {
        "ledger": ledger_id,
        "purpose": "gap",
        "cells": cells,
        "empty_cells": [{"row": c["row"], "column": c["column"]} for c in cells if c["count"] == 0],
        "sparse_cells": [
            {"row": c["row"], "column": c["column"], "count": c["count"]} for c in cells if 0 < c["count"] <= 2
        ],
        "review_only_cells": [
            {"row": c["row"], "column": c["column"], "secondary": c["secondary"]}
            for c in cells
            if c["count"] and c["primary_estimate"] == 0
        ],
        "split_unavailable_cells": [
            {"row": c["row"], "column": c["column"], "reason": c["split_unavailable"]}
            for c in cells
            if c.get("split_unavailable")
        ],
        "secondary_basis": "PubMed publication types (reviews, letters, comments, editorials, guidelines, protocols)",
    }


__all__ = ["MAX_GRID_CELLS", "PURPOSES", "Arm", "PubMedSearch", "recipe", "run_purpose"]
