"""An incomplete PubMed result names the one call that returns the complete set, and that call works."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.pipeline.config_parser import parse_pipeline_config_text
from pubmed_search.application.pipeline.full_set import full_set_handoff
from pubmed_search.application.pipeline.validator import parse_and_validate_config
from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
from pubmed_search.shared.source_contracts import SourceAdapterResult

QUERY = '("Aspergillosis"[MeSH] OR aspergill*[tiab]) AND (PCR[tiab] OR "polymerase chain reaction"[tiab])'


def test_handoff_config_is_a_valid_exhaustive_pipeline_for_the_same_query() -> None:
    handoff = full_set_handoff(query=QUERY, total=455, returned=100, requested_limit=100, max_year=2014)

    assert handoff is not None
    parsed = parse_and_validate_config(parse_pipeline_config_text(handoff.config))
    assert parsed.valid, parsed.errors
    params = parsed.config.steps[0].params
    assert params["query"] == QUERY and params["retrieval"] == "exhaustive" and params["max_year"] == 2014
    assert (
        handoff.pipeline_name
        == full_set_handoff(query=QUERY, total=9, returned=1, requested_limit=50, max_year=2014).pipeline_name
    )
    assert handoff.calls() == [
        f'unified_search(query={json.dumps(QUERY)}, sources="pubmed", filters="year:-2014", options="all")'
    ]


@pytest.mark.parametrize(
    ("total", "returned", "requested", "systematic"),
    [
        (100, 100, 100, False),  # already complete
        (None, 100, 100, False),  # size unknown
        (10_001, 100, 100, False),  # above the exhaustive cap: narrow the query instead
        (455, 10, 10, False),  # a sample was asked for
        (455, 19, 19, False),
    ],
)
def test_no_handoff_when_the_set_is_complete_unknown_too_large_or_a_sample(
    total: int | None, returned: int, requested: int, systematic: bool
) -> None:
    assert (
        full_set_handoff(
            query=QUERY, total=total, returned=returned, requested_limit=requested, systematic_requested=systematic
        )
        is None
    )
    assert full_set_handoff(query=QUERY, total=455, returned=10, requested_limit=10, systematic_requested=True)


class _Analyzer:
    def analyze(self, query: str) -> AnalyzedQuery:
        return AnalyzedQuery(
            original_query=query,
            normalized_query=query,
            complexity=QueryComplexity.SIMPLE,
            intent=QueryIntent.EXPLORATION,
        )


def _pubmed(total: int):
    async def search(
        query: str, limit: int, _min: int | None, _max: int | None, _options: dict[str, Any]
    ) -> SourceAdapterResult[UnifiedArticle]:
        items = [
            UnifiedArticle(title=f"Record {index}", primary_source="pubmed", pmid=str(1000 + index))
            for index in range(min(limit, total))
        ]
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=items,
            total_count=total,
            metadata={"total_available": total, "physical_query": query, "query_executed": True},
        )

    return search


async def _search(limit: int, total: int, output_format: str = "json") -> str:
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new_callable=AsyncMock,
        return_value=[],
    ):
        return await run_unified_search(
            searcher=AsyncMock(),
            query=QUERY,
            limit=limit,
            sources="pubmed",
            filters="year:-2014",
            output_format=output_format,
            options="shallow,no_relax",
            analyzer_factory=_Analyzer,
            search_functions={"pubmed": _pubmed(total)},
        )


async def test_incomplete_pubmed_result_leads_with_the_full_set_calls() -> None:
    payload = json.loads(await _search(limit=100, total=300))

    assert next(iter(payload)) == "tool" and list(payload)[1] == "completeness"
    completeness = payload["completeness"]
    assert (completeness["total"], completeness["returned"], completeness["complete"]) == (300, 100, False)
    calls = completeness["full_set"]["calls"]
    assert calls == [
        f'unified_search(query={json.dumps(QUERY)}, sources="pubmed", filters="year:-2014", options="all")'
    ]
    # A 100-record scan is one line per record; its next calls lead with the complete set.
    assert 'options="all"' in payload["next_commands"][0]
    assert not any("limit=50" in command for command in payload["next_commands"])

    markdown = await _search(limit=100, total=300, output_format="markdown")
    assert markdown.startswith("> **Not the complete set.** PubMed matched 300 records; 100 are shown.")
    assert 'options="all")`' in markdown


async def test_samples_and_complete_sets_carry_no_handoff() -> None:
    assert "completeness" not in json.loads(await _search(limit=10, total=300))
    assert "completeness" not in json.loads(await _search(limit=100, total=80))


@pytest.mark.parametrize("query", ["aspergillosis PCR", "aspergillosis[tiab] AND PCR[tiab]"])
async def test_refused_pubmed_systematic_search_names_the_exhaustive_pipeline(query: str) -> None:
    from pubmed_search.application.unified.planning import build_unified_search_plan
    from pubmed_search.application.unified.request import normalize_unified_search_request
    from pubmed_search.application.unified.use_case import SourceSelectionError
    from pubmed_search.infrastructure.pubtator.semantic_adapter import get_semantic_enhancer
    from pubmed_search.infrastructure.sources.registry import get_source_registry

    async def ignore(_current: float, _total: float, _message: str) -> None:
        return None

    sources = "pubmed" if "[tiab]" not in query else None
    request = normalize_unified_search_request(query=query, sources=sources, options="systematic")
    with pytest.raises(SourceSelectionError, match=r'unified_search\(query=.*options="all"\)') as raised:
        await build_unified_search_plan(
            request,
            progress=ignore,
            analyzer_factory=_Analyzer,
            enhancer_factory=get_semantic_enhancer,
            source_registry_factory=get_source_registry,
        )
    assert "exhaustive pipeline" in str(raised.value)


# ---------------------------------------------------------------------------
# options="all": the complete set in one call (offline, History Server fake)
# ---------------------------------------------------------------------------


class _Runtime:
    def __init__(self, store: Any) -> None:
        self.store = store

    def store_for_current_tenant(self) -> Any:
        return self.store


async def test_option_all_returns_the_complete_set_in_pages_with_a_screening_queue(tmp_path) -> None:
    from pubmed_search.application.pipeline.store import PipelineStore
    from pubmed_search.presentation.mcp_server.tools.pipeline_tools import _get_pipeline_history_impl

    from .test_pipeline_exhaustive import FakeHistorySearcher

    runtime = _Runtime(PipelineStore(global_data_dir=tmp_path / "global", workspace_dir=tmp_path / "workspace"))
    pmids = [str(5_000_000 + index) for index in range(250)]

    payload = json.loads(
        await run_unified_search(
            searcher=FakeHistorySearcher(pmids),
            query=QUERY,
            sources="pubmed",
            filters="year:-2014",
            options="all",
            output_format="json",
            pipeline_runtime=runtime,  # type: ignore[arg-type]
        )
    )

    assert (payload["mode"], payload["complete"], payload["total"]) == ("all", True, 250)
    assert [row["pmid"] for row in payload["records"]] == pmids[:100]
    name = payload["pipeline"]
    assert payload["next_page"] == f'get_pipeline_history(name="{name}", view="records", offset=100, limit=100)'
    assert payload["screen"].startswith(f'pipeline_screening(request={{"action":"queue","pipeline":"{name}"')
    last = json.loads(
        _get_pipeline_history_impl(
            runtime=runtime,  # type: ignore[arg-type]
            tool_name="get_pipeline_history",
            name=name,
            limit=100,
            view="records",
            offset=200,
        )
    )
    assert [row["pmid"] for row in last["records"]] == pmids[200:] and last["next_offset"] is None


@pytest.mark.parametrize(
    ("options", "sources", "message"),
    [
        ("all,hybrid", None, "cannot be combined with hybrid"),
        ("all,compact", None, "cannot be combined with compact"),
        ("all", "openalex", "use sources='pubmed' or omit sources"),
    ],
)
def test_option_all_is_pubmed_only_and_exclusive(options: str, sources: str | None, message: str) -> None:
    from pubmed_search.application.unified.request import normalize_unified_search_request

    with pytest.raises(ValueError, match=message):
        normalize_unified_search_request(query=QUERY, options=options, sources=sources)


async def test_option_all_without_pipeline_persistence_says_why() -> None:
    text = await run_unified_search(searcher=AsyncMock(), query=QUERY, options="all", pipeline_runtime=None)

    assert "needs pipeline persistence" in text
