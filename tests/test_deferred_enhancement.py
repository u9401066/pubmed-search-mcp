"""PubTator3 entity resolution overlaps the exact tier instead of delaying it.

Only provider I/O is replaced: the real planner, SemanticEnhancer, tiered
broker, aggregation and formatting run.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock, patch

from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
from pubmed_search.application.search.semantic_enhancer import ResolvedEntity, SemanticEnhancer
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
from pubmed_search.shared.source_contracts import SourceAdapterResult

QUERY = "propofol sedation delirium"
RESOLUTION_SECONDS = 0.3


class _SlowResolver:
    """Resolves 'propofol' and 'delirium', after a fixed delay, and records when it finished."""

    def __init__(self) -> None:
        self.finished_at: float | None = None

    async def resolve_entity(self, text: str) -> ResolvedEntity | None:
        await asyncio.sleep(RESOLUTION_SECONDS)
        self.finished_at = time.monotonic()
        return {
            "propofol": ResolvedEntity("propofol", "Propofol", "chemical", "@CHEMICAL_Propofol", mesh_id="D015742"),
            "delirium": ResolvedEntity("delirium", "Delirium", "disease", "@DISEASE_Delirium", mesh_id="D003693"),
        }.get(text.lower())


class _ModerateAnalyzer:
    def analyze(self, query: str) -> AnalyzedQuery:
        return AnalyzedQuery(
            original_query=query,
            normalized_query=query,
            complexity=QueryComplexity.MODERATE,
            intent=QueryIntent.COMPARISON,
        )


class _PubMed:
    def __init__(self, exact_hits: int) -> None:
        self.exact_hits = exact_hits
        self.calls: list[tuple[str, float]] = []

    async def __call__(
        self, query: str, limit: int, _min: int | None, _max: int | None, _options: dict[str, Any]
    ) -> SourceAdapterResult[UnifiedArticle]:
        self.calls.append((query, time.monotonic()))
        count = self.exact_hits if query == QUERY else limit
        offset = 0 if query == QUERY else 500
        items = [
            UnifiedArticle(title=f"Record {offset + index}", primary_source="pubmed", pmid=str(1000 + offset + index))
            for index in range(min(count, limit))
        ]
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=items,
            total_count=count,
            metadata={"total_available": count, "physical_query": query, "query_executed": True},
        )


async def _search(fake: _PubMed, resolver: _SlowResolver, limit: int) -> dict[str, Any]:
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new_callable=AsyncMock,
        return_value=[],
    ):
        raw = await run_unified_search(
            searcher=AsyncMock(),
            query=QUERY,
            limit=limit,
            sources="pubmed",
            output_format="json",
            analyzer_factory=_ModerateAnalyzer,
            enhancer_factory=lambda: SemanticEnhancer(entity_resolver=resolver),
            search_functions={"pubmed": fake},
        )
    payload: dict[str, Any] = json.loads(raw)
    return payload


async def test_exact_query_starts_before_entity_resolution_finishes() -> None:
    resolver = _SlowResolver()
    fake = _PubMed(exact_hits=20)

    payload = await _search(fake, resolver, limit=10)

    assert resolver.finished_at is not None
    first_query, first_started = fake.calls[0]
    assert first_query == QUERY
    assert first_started < resolver.finished_at
    # Filled by the exact tier: entity-derived fill tiers are reported as skipped.
    skipped = {row["strategy"] for row in payload["broadening"]["attempts"] if row.get("skip_reason")}
    assert "entity_semantic" in skipped
    assert [query for query, _started in fake.calls] == [QUERY]


async def test_entity_fill_tiers_still_run_when_the_exact_query_under_fills() -> None:
    resolver = _SlowResolver()
    fake = _PubMed(exact_hits=2)

    payload = await _search(fake, resolver, limit=10)

    queries = [query for query, _started in fake.calls]
    assert queries[0] == QUERY
    assert any("Propofol" in query for query in queries[1:])
    assert payload["broadening"]["applied"] is True


async def test_deferred_fill_only_reaches_sources_the_deep_search_runs() -> None:
    """Hybrid search sends only PubMed through the broker; other channels get no fill tiers."""
    from types import SimpleNamespace

    from pubmed_search.application.search.semantic_enhancer import EnhancedQuery, SearchPlan
    from pubmed_search.application.unified.execution import _deferred_fill
    from pubmed_search.application.unified.planning import DeferredEnhancement

    pubmed_fill = SearchPlan(name="entity_semantic", query='"Propofol"[MeSH Terms]', source="pubmed", tier="semantic")
    other_fill = SearchPlan(name="broad", query="propofol", source="openalex", tier="broad")
    resolved = DeferredEnhancement(
        enhanced_query=EnhancedQuery(original_query=QUERY),
        matched_entity_names=("Propofol",),
        fill_strategies=(pubmed_fill, other_fill),
    )

    async def done() -> DeferredEnhancement:
        return resolved

    plan = SimpleNamespace(resolve_enhancement=done)
    result = await _deferred_fill(plan, {"pubmed"})()  # type: ignore[arg-type]

    assert result is not None
    assert result[1] == [pubmed_fill]


async def test_resolved_fill_tiers_join_the_persisted_strategy_inventory() -> None:
    """query_strategy.json lists the fill tiers that resolved after planning, once."""
    from pubmed_search.application.session.artifact_envelope import _deep_search_payload
    from pubmed_search.application.unified.planning import build_unified_search_plan
    from pubmed_search.application.unified.request import normalize_unified_search_request
    from pubmed_search.infrastructure.sources.registry import get_source_registry

    async def ignore(_current: float, _total: float, _message: str) -> None:
        return None

    resolver = _SlowResolver()
    plan = await build_unified_search_plan(
        normalize_unified_search_request(query=QUERY, sources="pubmed", limit=10),
        progress=ignore,
        analyzer_factory=_ModerateAnalyzer,
        enhancer_factory=lambda: SemanticEnhancer(entity_resolver=resolver),
        source_registry_factory=get_source_registry,
    )
    assert plan.pending_enhancement is not None
    exact_only = plan.deep_strategies

    resolved = await plan.resolve_enhancement()
    await plan.resolve_enhancement()

    assert resolved is not None and resolved.fill_strategies
    assert exact_only == [strategy for strategy in exact_only if strategy.tier == "exact"]
    assert plan.deep_strategies == [*exact_only, *resolved.fill_strategies]
    generated = _deep_search_payload(plan, None)["generated_strategies"]
    assert [row["query"] for row in generated] == [strategy.query for strategy in plan.deep_strategies]
    assert any("Propofol" in row["query"] for row in generated)
