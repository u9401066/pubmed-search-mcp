"""PubMed counts for a Boolean strategy: every block alone, cumulated and dropped, and the known papers it misses."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from pubmed_search.application.search.pubmed_query import (
    pubmed_query,
    require_operators_read,
    reread_query,
)
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.shared.credential_sanitizer import contains_credential_material
from pubmed_search.shared.exceptions import APIError

BlockId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,15}$")]
BlockText = Annotated[str, Field(min_length=1, max_length=4_000)]
SeedPmid = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$", max_length=20)]
Probe = Callable[[str, int], Awaitable[dict[str, Any]]]
TitleLookup = Callable[[list[str]], Awaitable[dict[str, str]]]

SAMPLE_SIZE = 3
MAX_ATTEMPTS = 3
RETRY_DELAY = 1.0
MAX_WARNINGS_PER_BLOCK = 3
#: How a probe names a term PubMed did not find.
_UNFOUND = "PhraseNotFound: "
#: Name of the optional fixed clause in ``lost_by`` and ``warnings``; no block may take it.
SCOPE = "scope"


class QueryComparison(BaseModel):
    """Named clauses of one strategy, all ANDed."""

    model_config = ConfigDict(extra="forbid", strict=True)
    blocks: Annotated[dict[BlockId, BlockText], Field(min_length=2, max_length=5)]
    seed_pmids: Annotated[list[SeedPmid], Field(max_length=100)] = Field(
        default_factory=list, description="Known relevant papers."
    )


def _checked_clause(clause: str) -> str:
    """One bracketed clause, as PubMed has to be given it."""
    if contains_credential_material(clause):
        raise ValueError("A comparison clause contains credential material")
    if not clause.strip():
        raise ValueError("A comparison clause is empty")
    return pubmed_query(f"({clause.strip()})")


def _failure(exc: Exception) -> str:
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout"
    status = getattr(exc, "status_code", None)
    return f"HTTP {status}" if status else str(getattr(exc, "failure_kind", None) or "unreadable response")


class _Meter:
    """Count probes with retries, inside one deadline; remembers what could not be counted and why."""

    def __init__(self, probe: Probe, timeout: float) -> None:
        self._probe = probe
        self._deadline = asyncio.get_running_loop().time() + timeout
        self.counted = 0
        self.missing: list[str] = []
        self.reasons: dict[str, None] = {}

    async def measure(self, name: str, query: str, limit: int) -> dict[str, Any]:
        observed: dict[str, Any] = {"query": query, "observed_at": datetime.now(timezone.utc).isoformat()}
        status = "deadline"
        for attempt in range(MAX_ATTEMPTS):
            remaining = self._deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                self.reasons["time limit of this call"] = None
                break
            try:
                result = await asyncio.wait_for(self._probe(query, limit), remaining)
            except (asyncio.TimeoutError, APIError) as exc:
                status = "unavailable"
                if attempt + 1 < MAX_ATTEMPTS:
                    await asyncio.sleep(max(0.0, min(RETRY_DELAY * 2**attempt, remaining)))
                    continue
                self.reasons[_failure(exc)] = None
                break
            self.counted += 1
            require_operators_read(query, result["warnings"], result["translation"])
            unfound = (value.removeprefix(_UNFOUND) for value in result["warnings"] if value.startswith(_UNFOUND))
            read = PubMedQueryDiagnostics(query_translation=result["translation"], phrases_not_found=tuple(unfound))
            if reread := reread_query(query, result["count"], read):
                raise ValueError(
                    f"PubMed took plain words of {query} for an author's name, or searched only a part of one. "
                    f"Tag the terms, or write: {reread}"
                )
            return {**observed, **result, "status": "warning" if result["warnings"] else "ok"}
        self.missing.append(name)
        return {**observed, "status": status}


def _seed_report(seeds: list[str], matched: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Which seeds the whole strategy finds; a miss names every clause that does not match it."""
    found_by = {name: set(item["pmids"]) for name, item in matched.items() if "pmids" in item}
    lost_by = {seed: [name for name, pmids in found_by.items() if seed not in pmids] for seed in seeds}
    missed = [{"pmid": seed, "lost_by": names} for seed, names in lost_by.items() if names]
    complete = len(found_by) == len(matched)
    return {"found": len(seeds) - len(missed) if complete else None, "of": len(seeds), "missed": missed}


async def compare_queries(
    fixed: str | None,
    spec: QueryComparison,
    probe: Probe,
    *,
    titles: TitleLookup | None = None,
    timeout: float = 45.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Count the all-block set, each block alone, cumulated and dropped, and place every seed.

    Returns the table for the caller and the evidence files behind it
    (``plan.json`` and one ``drop-<block>.json`` per block).
    """
    scope = [_checked_clause(fixed)] if fixed and fixed.strip() else []
    blocks = {key: _checked_clause(value) for key, value in spec.blocks.items()}
    if len({key.casefold() for key in (*blocks, SCOPE)}) != len(blocks) + 1:
        raise ValueError(f"Block identifiers must be distinct ignoring case, and none may be {SCOPE!r}")
    if len({value.casefold() for value in blocks.values()}) != len(blocks):
        raise ValueError("Blocks must be distinct")
    seeds = list(dict.fromkeys(spec.seed_pmids))
    meter = _Meter(probe, timeout)

    baseline = " AND ".join([*scope, *blocks.values()])
    total = await meter.measure("total", baseline, SAMPLE_SIZE)
    names = list(blocks)
    alone: dict[str, dict[str, Any]] = {}
    dropped: dict[str, dict[str, Any]] = {}
    files: dict[str, Any] = {}
    for key, block in blocks.items():
        alone[key] = await meter.measure(f"{key}:count", " AND ".join([*scope, block]), 0)
        relaxed = " AND ".join([*scope, *(term for label, term in blocks.items() if label != key)])
        dropped[key] = await meter.measure(f"{key}:added_if_dropped", f"({relaxed}) NOT {block}", SAMPLE_SIZE)
        files[f"drop-{key}.json"] = {"relaxed_query": relaxed, "difference": dropped[key]}
    cumulative = {names[0]: alone[names[0]], names[-1]: total}
    for position, key in enumerate(names[1:-1], start=2):
        clause = " AND ".join([*scope, *list(blocks.values())[:position]])
        cumulative[key] = await meter.measure(f"{key}:cumulative", clause, 0)

    summary: dict[str, Any] = {"status": "ok", "total": total.get("count")}
    matched: dict[str, dict[str, Any]] = {}
    if seeds:
        seed_clause = "(" + " OR ".join(f"{pmid}[uid]" for pmid in seeds) + ")"
        for name, clause in {**({SCOPE: scope[0]} if scope else {}), **blocks}.items():
            matched[name] = await meter.measure(f"{name}:seeds", f"{clause} AND {seed_clause}", len(seeds))
        summary["seeds"] = _seed_report(seeds, matched)
        missed = summary["seeds"]["missed"]
        if missed and titles is not None:
            try:
                known = await titles([item["pmid"] for item in missed])
            except APIError:
                meter.missing.append("titles of missed seeds")
            else:
                for item in missed:
                    item["title"] = known.get(item["pmid"]) or "(PubMed returned no record)"
    summary["blocks"] = [
        {
            "block": key,
            "count": alone[key].get("count"),
            "cumulative": cumulative[key].get("count"),
            "added_if_dropped": dropped[key].get("count"),
            "sample_added": dropped[key].get("pmids", []),
        }
        for key in names
    ]

    warnings = {key: item["warnings"] for key, item in alone.items() if item.get("warnings")}
    attributed = {warning for values in warnings.values() for warning in values}
    if rest := [warning for warning in total.get("warnings", []) if warning not in attributed]:
        warnings[SCOPE] = rest
    if warnings:
        summary["warnings"] = {
            key: [" ".join(str(value).split())[:120] for value in values[:MAX_WARNINGS_PER_BLOCK]]
            + ([f"{len(values) - MAX_WARNINGS_PER_BLOCK} more"] if len(values) > MAX_WARNINGS_PER_BLOCK else [])
            for key, values in warnings.items()
        }
    if meter.missing:
        summary["status"] = "partial"
        summary["not_counted"] = meter.missing
        summary["reason"] = (
            f"PubMed did not answer every request, retries included ({', '.join(meter.reasons) or 'record lookup'}). "
            "null means unknown, not zero. Repeat this call."
        )
    files["plan.json"] = {
        "source": "pubmed",
        "fixed": scope[0] if scope else None,
        "blocks": blocks,
        "seed_pmids": seeds,
        "baseline": total,
        "alone": alone,
        "cumulative": cumulative,
        "seed_probes": matched,
        "calls": meter.counted,
        "difference_files": list(files),
        "summary": dict(summary),
    }
    return summary, files
