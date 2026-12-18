"""Provider-native retrieval stays behind the single unified_search facade."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.query_analyzer import (
    AnalyzedQuery,
    QueryComplexity,
    QueryIntent,
)
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.application.unified.execution import _search_single_source
from pubmed_search.application.unified.helpers import detect_and_expand_icd_codes
from pubmed_search.application.unified.planning import build_unified_search_plan as _build_unified_search_plan
from pubmed_search.application.unified.request import normalize_unified_search_request
from pubmed_search.application.unified.use_case import SourceSelectionError
from pubmed_search.infrastructure.pubtator.semantic_adapter import get_semantic_enhancer
from pubmed_search.infrastructure.sources.registry import get_source_registry
from pubmed_search.infrastructure.sources.unified_broker import (
    _search_europe_pmc_adapter,
    _search_openalex_adapter,
    _search_scopus_adapter,
    _search_semantic_scholar_adapter,
    _search_web_of_science_adapter,
)
from pubmed_search.shared.source_contracts import SourceAdapterError, SourceAdapterResult


async def _ignore_progress(_current: float, _total: float, _message: str) -> None:
    return None


async def build_unified_search_plan(*args, **kwargs):
    """Compose the application planner with concrete adapters for integration tests."""
    kwargs.setdefault("enhancer_factory", get_semantic_enhancer)
    kwargs.setdefault("source_registry_factory", get_source_registry)
    return await _build_unified_search_plan(*args, **kwargs)


class _StaticAnalyzer:
    def __init__(self, analysis: AnalyzedQuery) -> None:
        self._analysis = analysis

    def analyze(self, _query: str) -> AnalyzedQuery:
        return self._analysis


def test_provider_native_options_are_exclusive_and_disable_expansion() -> None:
    semantic = normalize_unified_search_request(query="treatment resistance", options="native_semantic")
    systematic = normalize_unified_search_request(query="melanoma AND immunotherapy", options="systematic")

    assert semantic.retrieval_mode == "semantic"
    assert semantic.deep_search is False
    assert systematic.retrieval_mode == "systematic"
    assert systematic.deep_search is False
    assert systematic.auto_relax is False
    with pytest.raises(ValueError, match="mutually exclusive"):
        normalize_unified_search_request(
            query="treatment resistance",
            options="native_semantic,systematic",
        )


def test_icd_expansion_does_not_log_sensitive_query_values(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO"):
        expanded, matches = detect_and_expand_icd_codes("I10 private treatment details")

    assert matches
    assert "Essential Hypertension" in expanded
    log_text = caplog.text
    assert "I10" not in log_text
    assert "private treatment details" not in log_text


@pytest.mark.asyncio
async def test_auto_native_semantic_selects_capable_source_only() -> None:
    request = normalize_unified_search_request(query="treatment resistance", options="native_semantic")

    plan = await build_unified_search_plan(request, progress=_ignore_progress)

    assert plan.dispatch_sources == ["openalex"]


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["native_semantic", "systematic"])
async def test_explicit_provider_mode_never_calls_pubtator_enhancement(option: str) -> None:
    query = "complex melanoma immunotherapy outcome comparison"
    request = normalize_unified_search_request(query=query, options=option)
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.COMPLEX,
        intent=QueryIntent.SYSTEMATIC,
    )
    enhancer = AsyncMock()

    await build_unified_search_plan(
        request,
        progress=_ignore_progress,
        analyzer_factory=lambda: _StaticAnalyzer(analysis),
        enhancer_factory=lambda: enhancer,
    )

    enhancer.enhance.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_unsupported_native_semantic_source_fails_closed() -> None:
    request = normalize_unified_search_request(
        query="treatment resistance",
        sources="pubmed",
        options="native_semantic",
    )

    with pytest.raises(SourceSelectionError, match="not supported by: pubmed"):
        await build_unified_search_plan(request, progress=_ignore_progress)


@pytest.mark.asyncio
async def test_europe_pmc_does_not_claim_unimplemented_systematic_traversal() -> None:
    request = normalize_unified_search_request(
        query="melanoma AND immunotherapy",
        sources="europe_pmc",
        options="systematic",
    )

    with pytest.raises(SourceSelectionError, match="not supported by: europe_pmc"):
        await build_unified_search_plan(request, progress=_ignore_progress)


@pytest.mark.asyncio
async def test_pubmed_field_tags_fail_before_mixed_provider_dispatch() -> None:
    query = "cancer[MeSH Terms] AND therapy[tiab]"
    request = normalize_unified_search_request(query=query, sources="pubmed,openalex", options="shallow")
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.SIMPLE,
        intent=QueryIntent.EXPLORATION,
    )

    with pytest.raises(SourceSelectionError, match="PubMed field tags cannot be federated"):
        await build_unified_search_plan(
            request,
            progress=_ignore_progress,
            analyzer_factory=lambda: _StaticAnalyzer(analysis),
        )


@pytest.mark.asyncio
async def test_pubmed_field_tags_restrict_automatic_selection_to_pubmed() -> None:
    """A small-model call with [Title] but no sources searched nothing before."""
    query = '"Remimazolam versus propofol for postoperative delirium"[Title]'
    request = normalize_unified_search_request(query=query, options="shallow")
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.COMPLEX,
        intent=QueryIntent.COMPARISON,
    )

    plan = await build_unified_search_plan(
        request,
        progress=_ignore_progress,
        analyzer_factory=lambda: _StaticAnalyzer(analysis),
    )

    registry = get_source_registry()
    primary = [
        source
        for source in plan.dispatch_sources
        if (definition := registry.get(source)) is not None and definition.supports_primary_search
    ]
    assert primary == ["pubmed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", ["native_semantic", "systematic"])
async def test_pubmed_field_tags_with_a_native_mode_fail_instead_of_becoming_keyword_search(options: str) -> None:
    """Narrowing to PubMed would silently drop the explicit retrieval mode."""
    query = "melanoma[tiab] AND immunotherapy[tiab]"
    request = normalize_unified_search_request(query=query, options=options)
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.MODERATE,
        intent=QueryIntent.EXPLORATION,
    )

    with pytest.raises(SourceSelectionError, match="does not support retrieval mode") as raised:
        await build_unified_search_plan(
            request,
            progress=_ignore_progress,
            analyzer_factory=lambda: _StaticAnalyzer(analysis),
        )

    assert raised.value.unavailable_sources == ("pubmed",)


@pytest.mark.asyncio
async def test_pubmed_field_tags_remain_valid_for_pubmed_only() -> None:
    query = "cancer[MeSH Terms] AND therapy[tiab]"
    request = normalize_unified_search_request(query=query, sources="pubmed", options="shallow")
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.SIMPLE,
        intent=QueryIntent.EXPLORATION,
    )

    plan = await build_unified_search_plan(
        request,
        progress=_ignore_progress,
        analyzer_factory=lambda: _StaticAnalyzer(analysis),
    )

    assert plan.dispatch_sources == ["pubmed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "env"),
    [
        ("scopus", {"SCOPUS_ENABLED": "true", "SCOPUS_API_KEY": "licensed"}),
        (
            "web_of_science",
            {"WEB_OF_SCIENCE_ENABLED": "true", "WEB_OF_SCIENCE_API_KEY": "licensed"},
        ),
    ],
)
async def test_licensed_single_page_connectors_do_not_claim_systematic_mode(
    source: str,
    env: dict[str, str],
) -> None:
    request = normalize_unified_search_request(
        query="melanoma AND immunotherapy",
        sources=source,
        options="systematic",
    )

    with patch.dict("os.environ", env, clear=False):
        with pytest.raises(SourceSelectionError, match=f"not supported by: {source}"):
            await build_unified_search_plan(request, progress=_ignore_progress)


@pytest.mark.asyncio
async def test_europe_pmc_adapter_preserves_count_and_continuation() -> None:
    raw_result = SourceAdapterResult(
        source="europe_pmc",
        operation="search",
        items=[{"pmid": "123", "title": "Registry-aware evidence", "authors": ["Ada A"]}],
        total_count=1_234,
        cursor="opaque-next-cursor",
        metadata={"total_available": 1_234},
        provenance={
            "logical_query": "melanoma immunotherapy",
            "physical_query": "melanoma immunotherapy",
            "provider_mode": "keyword",
            "query_executed": True,
        },
    )

    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter",
        new=AsyncMock(return_value=raw_result),
    ) as adapter_search:
        result = await _search_europe_pmc_adapter(
            "melanoma immunotherapy",
            100,
            2020,
            2026,
            {"_retrieval_mode": "auto"},
        )

    assert result.status == "ok"
    assert result.total_count == 1_234
    assert result.metadata["total_available"] == 1_234
    assert result.metadata["continuation_available"] is True
    assert result.cursor == "opaque-next-cursor"
    assert result.metadata["provider_mode"] == "keyword"
    adapter_search.assert_awaited_once_with(
        query="melanoma immunotherapy",
        source="europe_pmc",
        limit=100,
        min_year=2020,
        max_year=2026,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "adapter", "physical_query"),
    [
        (
            "scopus",
            _search_scopus_adapter,
            "TITLE-ABS-KEY(melanoma immunotherapy) AND PUBYEAR > 2019 AND PUBYEAR < 2027",
        ),
        (
            "web_of_science",
            _search_web_of_science_adapter,
            "TS=(melanoma immunotherapy) AND PY=(2020-2026)",
        ),
    ],
)
async def test_licensed_keyword_adapters_preserve_compiled_physical_query(
    source: str,
    adapter,
    physical_query: str,
) -> None:
    raw_result = SourceAdapterResult.empty(source=source, operation="search")
    raw_result.provenance = {
        "logical_query": "melanoma immunotherapy",
        "physical_query": physical_query,
        "provider_mode": "keyword",
        "query_executed": True,
    }

    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter",
        new=AsyncMock(return_value=raw_result),
    ):
        result = await adapter(
            "melanoma immunotherapy",
            25,
            2020,
            2026,
            {"_retrieval_mode": "auto"},
        )

    assert result.source == source
    assert result.status == "empty"
    assert result.metadata["logical_query"] == "melanoma immunotherapy"
    assert result.metadata["physical_query"] == physical_query
    assert result.metadata["provider_mode"] == "keyword"
    assert result.metadata["continuation_available"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "adapter", "physical_query"),
    [
        (
            "scopus",
            _search_scopus_adapter,
            "TITLE-ABS-KEY(private oncology)",
        ),
        (
            "web_of_science",
            _search_web_of_science_adapter,
            "TS=(private oncology)",
        ),
    ],
)
async def test_failed_licensed_keyword_adapter_preserves_attempted_physical_query(
    source: str,
    adapter,
    physical_query: str,
) -> None:
    raw_result = SourceAdapterResult.failure(
        source=source,
        operation="search",
        error=SourceAdapterError(
            source=source,
            operation="search",
            message=f"{source} search failed safely",
            kind="unexpected",
        ),
    )
    raw_result.provenance = {
        "logical_query": "private oncology",
        "physical_query": physical_query,
        "provider_mode": "keyword",
        "query_executed": True,
    }

    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter",
        new=AsyncMock(return_value=raw_result),
    ):
        result = await adapter(
            "private oncology",
            25,
            None,
            None,
            {"_retrieval_mode": "auto"},
        )

    assert result.status == "error"
    assert len(result.errors) == 1
    assert "private oncology" not in result.errors[0].message
    assert result.metadata["physical_query"] == physical_query
    assert result.metadata["query_executed"] is True


@pytest.mark.asyncio
async def test_icd_expansion_keeps_pubmed_syntax_out_of_provider_query() -> None:
    request = normalize_unified_search_request(
        query="I10 treatment",
        sources="semantic_scholar",
        options="systematic",
    )
    plan = await build_unified_search_plan(request, progress=_ignore_progress)
    runner = AsyncMock(return_value=SourceAdapterResult.empty(source="semantic_scholar", operation="search"))

    await _search_single_source("semantic_scholar", plan, {"semantic_scholar": runner})

    assert "[MeSH]" in plan.query
    assert plan.provider_neutral_query == '("Essential Hypertension" OR I10) treatment'
    assert runner.await_args.args[0] == plan.provider_neutral_query


class _EmptyPreprintSearcher:
    async def search(self, *, sources: list[str], **_kwargs: object) -> dict[str, object]:
        return {"by_source": {source: [] for source in sources}, "total": 0}

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_non_pubmed_filters_are_never_silently_discarded() -> None:
    """Every canonical non-PubMed runner reports the PubMed-only filters it did not apply."""
    from pubmed_search.infrastructure.sources.unified_broker import build_default_search_functions

    async def alternate(**kwargs: object) -> SourceAdapterResult[dict[str, object]]:
        return SourceAdapterResult.empty(source=str(kwargs["source"]), operation="search")

    runners = build_default_search_functions(AsyncMock())
    with (
        patch("pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter", alternate),
        patch("pubmed_search.infrastructure.sources.preprints.PreprintSearcher", _EmptyPreprintSearcher),
    ):
        for source, runner in runners.items():
            if source == "pubmed":
                continue
            result = await runner(
                "hypertension", 5, None, None, {"_retrieval_mode": "auto", "language": "english", "sex": "female"}
            )
            assert result.status != "error", source
            assert f"{source} does not apply PubMed-only filter(s): language, sex" in result.metadata["warnings"], (
                source
            )


@pytest.mark.asyncio
async def test_deep_search_with_preprints_reports_unapplied_filters() -> None:
    """Deep search copies only runner warnings, so the preprint runners must report the filters themselves."""
    import json

    from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
    from pubmed_search.infrastructure.sources.unified_broker import (
        _search_arxiv_adapter,
        _search_biorxiv_adapter,
        _search_medrxiv_adapter,
    )
    from pubmed_search.presentation.mcp_server.tools.tool_session import (
        ToolSessionRuntime,
        bind_tool_session_runtime,
    )
    from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

    class _NoEntities:
        async def resolve_entity(self, _text: str) -> None:
            return None

    query = "remimazolam sedation delirium"
    analysis = AnalyzedQuery(
        original_query=query,
        normalized_query=query,
        complexity=QueryComplexity.MODERATE,
        intent=QueryIntent.EXPLORATION,
    )
    with (
        bind_tool_session_runtime(ToolSessionRuntime()),
        patch("pubmed_search.infrastructure.sources.preprints.PreprintSearcher", _EmptyPreprintSearcher),
    ):
        raw = await run_unified_search(
            searcher=AsyncMock(),
            query=query,
            sources="pubmed",
            filters="language:english",
            output_format="json",
            options="preprints,no_oa",
            analyzer_factory=lambda: _StaticAnalyzer(analysis),
            enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NoEntities()),
            search_functions={
                "pubmed": AsyncMock(return_value=SourceAdapterResult.empty(source="pubmed", operation="search")),
                "arxiv": _search_arxiv_adapter,
                "medrxiv": _search_medrxiv_adapter,
                "biorxiv": _search_biorxiv_adapter,
            },
        )

    metadata = json.loads(raw)["source_metadata"]
    for source in ("arxiv", "medrxiv", "biorxiv"):
        assert metadata[source]["provider_mode"] == "deep_strategy", source
        assert f"{source} does not apply PubMed-only filter(s): language" in metadata[source]["warnings"], source


@pytest.mark.asyncio
async def test_openalex_native_semantic_adapter_retains_mode_provenance() -> None:
    client = AsyncMock()
    client.search_semantic_page.return_value = SourceSearchPage(
        source="openalex",
        items=[
            {
                "id": "https://openalex.org/W1",
                "title": "Mechanistic evidence",
                "authorships": [{"author": {"display_name": "Ada Author"}}],
                "ids": {"doi": "https://doi.org/10.1000/example"},
            }
        ],
        total=12,
        query="title.search:mechanistic evidence",
        cost=0.001,
        mode="semantic",
    )

    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.get_openalex_client",
        return_value=client,
    ):
        result = await _search_openalex_adapter(
            "mechanistic evidence",
            10,
            None,
            None,
            {"_retrieval_mode": "semantic"},
        )

    assert result.total_count == 12
    assert result.items[0].openalex_id == "W1"
    assert result.metadata["requested_mode"] == "semantic"
    assert result.metadata["provider_mode"] == "semantic"
    assert result.metadata["canonical_query"] == "title.search:mechanistic evidence"
    assert result.metadata["cost_usd"] == 0.001
    client.search_semantic_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_semantic_scholar_systematic_adapter_uses_bounded_bulk() -> None:
    client = AsyncMock()
    client.bulk_search.return_value = SourceSearchPage(
        source="semantic_scholar",
        items=[
            {
                "paperId": "s2-1",
                "title": "Systematic evidence",
                "authors": [{"name": "Grace Author"}],
                "externalIds": {"PubMed": "123"},
            }
        ],
        total=2_000,
        next_token="next",
        query="melanoma AND immunotherapy",
        mode="bulk",
        metadata={"pages_fetched": 1, "bounded": True, "sort": "paperId"},
    )

    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.get_semantic_scholar_client",
        return_value=client,
    ):
        result = await _search_semantic_scholar_adapter(
            "melanoma AND immunotherapy",
            100,
            2020,
            2026,
            {"_retrieval_mode": "systematic"},
        )

    assert result.total_count == 2_000
    assert result.items[0].s2_id == "s2-1"
    assert result.metadata["requested_mode"] == "systematic"
    assert result.metadata["provider_mode"] == "bulk"
    assert result.metadata["continuation_available"] is True
    assert result.metadata["logical_query"] == "melanoma AND immunotherapy"
    assert result.metadata["physical_query"] == "melanoma + immunotherapy"
    client.bulk_search.assert_awaited_once_with(
        "melanoma + immunotherapy",
        max_results=100,
        max_pages=1,
        min_year=2020,
        max_year=2026,
        sort="paperId",
    )


@pytest.mark.asyncio
async def test_s2_systematic_field_tags_fail_closed_before_network() -> None:
    client = AsyncMock()
    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.get_semantic_scholar_client",
        return_value=client,
    ):
        with pytest.raises(ValueError, match="field tags"):
            await _search_semantic_scholar_adapter(
                'cancer[MeSH Terms] OR "targeted therapy"',
                25,
                None,
                None,
                {"_retrieval_mode": "systematic"},
            )

    client.bulk_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_preprint_option_does_not_override_explicit_exclusion() -> None:
    request = normalize_unified_search_request(query="sepsis", sources="auto,-arxiv", options="preprints,shallow")
    plan = await build_unified_search_plan(request, progress=_ignore_progress)
    assert "arxiv" not in plan.dispatch_sources
    assert "medrxiv" in plan.dispatch_sources
