"""Hand an incomplete PubMed search over to exhaustive retrieval.

Design:
    ``unified_search`` returns at most 100 records, and agents asked to find
    every eligible study kept reading that ranked sample as if it were the
    whole set (R1 harness smoke run, 2026-12-01: PubMed reported 455 matches,
    the agent screened about 100, and every missed included study ranked
    below them). The complete set already exists as a saved pipeline with
    ``retrieval: exhaustive``. When PubMed reports more matches than were
    returned and the caller asked for many, the response names that pipeline
    for the caller's own query and how to page through it, so completeness no
    longer depends on the agent discovering the pipeline path.

Maintenance:
    The generated config must stay valid for ``save_pipeline``; the tests parse
    it with the same validator. The pipeline name is a stable hash of the query
    and year range, so repeating the handoff reuses one saved pipeline.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import yaml

from .budgets import PIPELINE_EXHAUSTIVE_RECORD_LIMIT

# Below this many requested records the caller wanted a sample, not the set.
# 20, not 50: agents whose large outputs were spilled to files by the host
# re-ran several 30-40 record searches and never saw a notice at 50.
FULL_SET_MIN_REQUESTED = 20
FULL_SET_PAGE_SIZE = 100


def full_set_call(query: str, *, min_year: int | None = None, max_year: int | None = None) -> str:
    """The one unified_search call that retrieves and pages every PubMed record of ``query``."""
    year_filter = ""
    if min_year is not None or max_year is not None:
        year_filter = f', filters="year:{min_year or ""}-{max_year or ""}"'
    return (
        f'unified_search(query={json.dumps(query, ensure_ascii=False)}, sources="pubmed"{year_filter}, options="all")'
    )


@dataclass(frozen=True)
class FullSetHandoff:
    """The way to every PubMed record of one search, when the response holds a sample."""

    total: int
    returned: int
    pipeline_name: str
    config: str
    call: str

    def calls(self) -> list[str]:
        """One call: it saves and runs the exhaustive pipeline and returns the first page."""
        return [self.call]

    def to_dict(self) -> dict[str, object]:
        return {
            "complete": False,
            "source": "pubmed",
            "total": self.total,
            "returned": self.returned,
            "full_set": {
                "calls": self.calls(),
                "pipeline_name": self.pipeline_name,
                "returns": (
                    f"every record in pages of {FULL_SET_PAGE_SIZE} one-line records, the call for the next "
                    "page, and the screening queue"
                ),
            },
        }


def full_set_handoff(
    *,
    query: str,
    total: int | None,
    returned: int,
    requested_limit: int,
    systematic_requested: bool = False,
    min_year: int | None = None,
    max_year: int | None = None,
) -> FullSetHandoff | None:
    """The exhaustive-retrieval handoff for an incomplete PubMed result, or ``None``.

    ``None`` when the set is already complete, larger than the exhaustive cap
    (narrowing the query is the honest next step there), or the caller asked
    for a small sample.
    """
    if total is None or total <= returned or total > PIPELINE_EXHAUSTIVE_RECORD_LIMIT.maximum:
        return None
    if requested_limit < FULL_SET_MIN_REQUESTED and not systematic_requested:
        return None
    name, config = exhaustive_pipeline(query, min_year=min_year, max_year=max_year)
    return FullSetHandoff(
        total=total,
        returned=returned,
        pipeline_name=name,
        config=config,
        call=full_set_call(query, min_year=min_year, max_year=max_year),
    )


def exhaustive_pipeline(query: str, *, min_year: int | None = None, max_year: int | None = None) -> tuple[str, str]:
    """A saved-pipeline name and YAML config that retrieve every PubMed record of ``query``."""
    params: dict[str, object] = {"query": query, "sources": ["pubmed"], "retrieval": "exhaustive"}
    if min_year is not None:
        params["min_year"] = min_year
    if max_year is not None:
        params["max_year"] = max_year
    config = yaml.safe_dump(
        {
            "steps": [{"id": "pubmed", "action": "search", "params": params}],
            "output": {"format": "json", "limit": 20},
        },
        sort_keys=False,
        allow_unicode=True,
        width=100_000,
    ).strip()
    digest = hashlib.sha256(f"{query}\0{min_year}\0{max_year}".encode()).hexdigest()[:10]
    return f"full-{digest}", config


def exhaustive_pipeline_hint(query: str, *, min_year: int | None = None, max_year: int | None = None) -> str:
    """One sentence with the exact call, for errors that refuse a PubMed systematic search."""
    return (
        "PubMed's complete result set comes from one call that saves and pages an exhaustive pipeline: "
        f"{full_set_call(query, min_year=min_year, max_year=max_year)}."
    )


__all__ = [
    "FULL_SET_MIN_REQUESTED",
    "FULL_SET_PAGE_SIZE",
    "FullSetHandoff",
    "exhaustive_pipeline",
    "exhaustive_pipeline_hint",
    "full_set_call",
    "full_set_handoff",
]
