"""Every choice a unified search makes is recorded, attributed and changeable.

Only provider I/O is replaced: the real planner, registry, request
normalization and dry-run rendering run.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
from pubmed_search.application.session.artifact_envelope import build_unified_search_query_strategy
from pubmed_search.application.unified.decisions import DECISION_POINTS
from pubmed_search.application.unified.planning import build_unified_search_plan
from pubmed_search.application.unified.request import normalize_unified_search_request
from pubmed_search.infrastructure.sources.registry import get_source_registry
from pubmed_search.presentation.mcp_server.tools.search_run_journal import _plan_snapshot
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

QUERY = "propofol versus remimazolam sedation delirium"


class _NoEntities:
    async def resolve_entity(self, _text: str) -> None:
        return None


class _Analyzer:
    def __init__(self, *, intent: QueryIntent = QueryIntent.COMPARISON, year_from: int | None = None) -> None:
        self._intent = intent
        self._year_from = year_from

    def analyze(self, query: str) -> AnalyzedQuery:
        return AnalyzedQuery(
            original_query=query,
            normalized_query=query,
            complexity=QueryComplexity.MODERATE,
            intent=self._intent,
            year_from=self._year_from,
        )


async def _ignore_progress(_current: float, _total: float, _message: str) -> None:
    return None


async def _plan(analyzer: _Analyzer | None = None, **request_args: Any) -> Any:
    request = normalize_unified_search_request(query=QUERY, **request_args)
    return await build_unified_search_plan(
        request,
        progress=_ignore_progress,
        analyzer_factory=lambda: analyzer or _Analyzer(),
        enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NoEntities()),
        source_registry_factory=get_source_registry,
    )


def _by_point(plan: Any) -> dict[str, Any]:
    return {decision.point: decision for decision in plan.decisions}


async def test_default_plan_attributes_every_choice_to_the_server() -> None:
    plan = await _plan()
    decisions = _by_point(plan)

    assert [decision.point for decision in plan.decisions] == [point for point in DECISION_POINTS if point in decisions]
    assert {"sources", "semantic_enhancement", "deep_search", "broadening", "ranking"} <= set(decisions)
    assert all(decision.decided_by == "default" for decision in plan.decisions)
    assert decisions["sources"].value == tuple(plan.dispatch_sources)
    assert "profile 'moderate'" in decisions["sources"].basis
    assert decisions["semantic_enhancement"].value == "deferred"
    assert decisions["broadening"].value == "precision_first"
    assert decisions["broadening"].override == 'options="no_relax"'
    # Strict citation order buries recent trials, so only the caller chooses it.
    assert decisions["ranking"].value == "balanced"
    assert "year_range" not in decisions


async def test_arguments_the_agent_passed_are_attributed_to_the_agent() -> None:
    plan = await _plan(
        sources="pubmed",
        ranking="recency",
        options="no_relax,shallow,no_mesh_correction",
        filters="year:2018-2020",
    )
    decisions = _by_point(plan)

    for point in ("sources", "year_range", "deep_search", "broadening", "mesh_correction", "ranking"):
        assert decisions[point].decided_by == "agent", point
    assert decisions["sources"].value == ("pubmed",)
    assert decisions["year_range"].value == {"min_year": 2018, "max_year": 2020}
    assert decisions["ranking"].value == "recency"
    assert decisions["broadening"].value == "off"
    assert decisions["mesh_correction"].value == "off"


async def test_year_read_out_of_the_query_text_is_disclosed_as_a_server_choice() -> None:
    plan = await _plan(_Analyzer(intent=QueryIntent.EXPLORATION, year_from=2020))
    decisions = _by_point(plan)

    assert decisions["year_range"].decided_by == "default"
    assert decisions["year_range"].basis == "read from the query text"
    assert decisions["year_range"].override == 'filters="year:2015-2024"'
    # An exploratory query with a year bound ranks by recency.
    assert decisions["ranking"].value == "recency"


async def test_hybrid_plan_discloses_channel_weights() -> None:
    plan = await _plan(options="hybrid")
    weights = _by_point(plan)["channel_weights"].value

    assert weights["pubmed"] == 2.0
    assert all(value == 1.0 for source, value in weights.items() if source != "pubmed")


async def test_decisions_are_kept_in_the_journal_and_the_search_artifact() -> None:
    plan = await _plan(options="no_relax")

    snapshot = _plan_snapshot(plan)
    strategy = build_unified_search_query_strategy(
        request=plan.request,
        plan=plan,
        execution=SimpleNamespace(ranked=[], source_api_counts={}, source_errors=[]),
    )

    assert snapshot["decisions"] == [decision.to_dict() for decision in plan.decisions]
    assert strategy["decisions"] == snapshot["decisions"]
    broadening = next(row for row in snapshot["decisions"] if row["point"] == "broadening")
    assert broadening == {"point": "broadening", "value": "off", "decided_by": "agent", "basis": "options no_relax"}


class _PubMedThatMustNotRun:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        self.calls += 1
        raise AssertionError("a dry run searched a source")


async def _dry_run(output_format: str = "json", **arguments: Any) -> tuple[str, _PubMedThatMustNotRun]:
    pubmed = _PubMedThatMustNotRun()
    raw = await run_unified_search(
        searcher=AsyncMock(),
        query=QUERY,
        sources="pubmed",
        output_format=output_format,
        dry_run=True,
        analyzer_factory=_Analyzer,
        enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NoEntities()),
        search_functions={"pubmed": pubmed},
        **arguments,
    )
    return raw, pubmed


async def test_dry_run_proposes_the_plan_without_searching() -> None:
    raw, pubmed = await _dry_run()
    payload = json.loads(raw)

    assert pubmed.calls == 0
    assert payload["dry_run"] is True
    assert payload["searched"] is False
    assert payload["sources"] == ["pubmed"]
    assert {"source": "pubmed", "tier": "exact", "query": QUERY} in payload["strategies"]
    points = [decision["point"] for decision in payload["decisions"]]
    assert points[0] == "sources"
    assert "unified_search again without dry_run" in payload["next"]


async def test_dry_run_round_trip_applies_an_amended_decision() -> None:
    proposal = json.loads((await _dry_run())[0])
    broadening = next(row for row in proposal["decisions"] if row["point"] == "broadening")
    assert broadening["value"] == "precision_first"
    assert broadening["override"] == 'options="no_relax"'

    amended = json.loads((await _dry_run(options="no_relax"))[0])
    broadening = next(row for row in amended["decisions"] if row["point"] == "broadening")

    assert broadening["value"] == "off"
    assert broadening["decided_by"] == "agent"


async def test_markdown_dry_run_is_a_decision_table() -> None:
    raw, pubmed = await _dry_run(output_format="markdown")

    assert pubmed.calls == 0
    assert "nothing was searched" in raw
    assert "| Decision | Value | By | Basis | Change with |" in raw
    assert "| broadening | precision_first | default |" in raw


@pytest.mark.parametrize("intent", list(QueryIntent))
async def test_ranking_mode_names_the_configuration_planning_uses(intent: QueryIntent) -> None:
    from pubmed_search.application.unified.helpers import DispatchStrategy, ranking_config_for

    analysis = _Analyzer(intent=intent, year_from=2020).analyze(QUERY)

    assert ranking_config_for(DispatchStrategy.get_ranking_mode(analysis)) == DispatchStrategy.get_ranking_config(
        analysis
    )


@pytest.mark.parametrize("query", ["propofol", "PMID 31000001"])
async def test_deep_search_decision_reports_off_when_the_plan_runs_a_single_pass(query: str) -> None:
    """Simple and lookup queries skip enhancement, so no fill tier exists and deep search cannot run."""
    plan = await build_unified_search_plan(
        normalize_unified_search_request(query=query),
        progress=_ignore_progress,
        enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NoEntities()),
        source_registry_factory=get_source_registry,
    )
    decision = _by_point(plan)["deep_search"]

    assert plan.request.deep_search is True
    assert plan.runs_deep is False
    assert decision.value == "off"
    assert decision.decided_by == "default"
    assert "runs the query once" in decision.basis


async def test_deep_search_decision_reports_on_when_the_plan_runs_tiers() -> None:
    plan = await _plan()

    assert plan.runs_deep is True
    assert _by_point(plan)["deep_search"].value == "on"
