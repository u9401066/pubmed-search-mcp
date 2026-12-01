"""An incomplete PubMed result names the exhaustive pipeline that completes it."""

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
    assert handoff.calls()[1] == f'unified_search(pipeline="saved:{handoff.pipeline_name}")'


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
    assert calls[0] == f'save_pipeline(name="{completeness["full_set"]["pipeline_name"]}", config=full_set.config)'
    assert json.dumps(payload).count("retrieval: exhaustive") == 1  # the config appears once
    assert payload["next_tools"][0]["tool"] == "save_pipeline"
    assert not any("limit=50" in tool.get("example", "") for tool in payload["next_tools"])

    markdown = await _search(limit=100, total=300, output_format="markdown")
    assert markdown.startswith("> **Not the complete set.** PubMed matched 300 records; 100 are shown.")
    assert "config=<the YAML below>" in markdown and "```yaml\nsteps:" in markdown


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
    with pytest.raises(SourceSelectionError, match=r'save_pipeline\(name="full-[0-9a-f]+"') as raised:
        await build_unified_search_plan(
            request,
            progress=ignore,
            analyzer_factory=_Analyzer,
            enhancer_factory=get_semantic_enhancer,
            source_registry_factory=get_source_registry,
        )
    assert "retrieval: exhaustive" in str(raised.value)
