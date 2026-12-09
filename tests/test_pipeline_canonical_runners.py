"""Pipeline search steps reach providers through unified_search's own runners.

The MCP server injects the broker's canonical runners into the pipeline
executor, so a saved strategy and a normal search share provider code, mapping
and provenance. The PRISMA-S search record of a step must not change by moving
onto them: the same provider pages give the same record either way.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from pubmed_search.application.pipeline.executor import PipelineExecutor
from pubmed_search.application.pipeline.prisma_s import build_search_records
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.domain.entities.pipeline import PipelineStep
from pubmed_search.infrastructure.sources import _page_adapter_result
from pubmed_search.infrastructure.sources.unified_broker import build_default_search_functions
from pubmed_search.presentation.mcp_server.tools.unified_pipeline import _execute_pipeline_mode_outcome

QUERY = "remimazolam sedation"


class Searcher:
    """PubMed page provider standing in for the NCBI client."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def search_page(self, *, query: str, limit: int, **filters: Any) -> SourceSearchPage[dict[str, Any]]:
        self.calls.append({"query": query, "limit": limit, **filters})
        return SourceSearchPage(
            source="pubmed",
            items=[{"pmid": "31000001", "title": "Remimazolam trial", "year": "2020"}],
            total=37,
            query=f"{query} AND humans[mh]",
            mode="keyword",
            metadata={"physical_query": f"{query} AND humans[mh]", "query_translation": "remimazolam[tiab]"},
        )


async def openalex_adapter(**kwargs: Any) -> Any:
    page = SourceSearchPage(
        source="openalex",
        items=[
            {
                "id": "https://openalex.org/W1",
                "doi": "https://doi.org/10.1000/w1",
                "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/31000002/"},
                "display_name": "OpenAlex work",
                "publication_year": 2021,
                "type": "article",
            }
        ],
        total=12,
        query=kwargs["query"],
        mode="relevance",
        metadata={"physical_query": f"search={kwargs['query']}"},
    )
    return _page_adapter_result(source="openalex", logical_query=kwargs["query"], page=page)


STEP = PipelineStep(
    id="search",
    action="search",
    params={"query": QUERY, "sources": ["pubmed", "openalex"], "limit": 20, "min_year": 2015, "species": "humans"},
)


def _set(call: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in call.items() if value is not None}


def _comparable(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in record.items() if key != "executed_at"} for record in records]


async def test_canonical_runners_keep_prisma_s_records_unchanged() -> None:
    legacy_searcher, canonical_searcher = Searcher(), Searcher()
    legacy = PipelineExecutor(searcher=legacy_searcher, alternate_search_adapter=openalex_adapter)
    with patch("pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter", openalex_adapter):
        canonical = PipelineExecutor(
            searcher=canonical_searcher,
            alternate_search_adapter=AsyncMock(side_effect=AssertionError("legacy adapter used")),
            source_runners=build_default_search_functions(canonical_searcher),
        )
        canonical_result = await canonical._action_search(STEP, {})
    legacy_result = await legacy._action_search(STEP, {})

    assert canonical_result.ok and legacy_result.ok
    # The broker passes an unset year bound as None; the old path omitted it.
    assert [_set(call) for call in canonical_searcher.calls] == [_set(call) for call in legacy_searcher.calls]
    assert canonical_searcher.calls[0]["species"] == "humans"
    assert [(a.pmid, a.title) for a in canonical_result.articles] == [(a.pmid, a.title) for a in legacy_result.articles]
    assert _comparable(build_search_records({"search": canonical_result}, server_version="0.16.0")) == _comparable(
        build_search_records({"search": legacy_result}, server_version="0.16.0")
    )


async def test_canonical_runners_count_against_the_run_budget() -> None:
    searcher = Searcher()
    executor = PipelineExecutor(searcher=searcher, source_runners=build_default_search_functions(searcher))
    reserve = AsyncMock()

    with patch.object(executor, "_reserve_external_call", reserve):
        await executor._action_search(
            PipelineStep(id="search", action="search", params={"query": QUERY, "sources": ["pubmed"]}), {}
        )

    reserve.assert_awaited_once()


async def test_field_tags_never_reach_a_non_pubmed_runner() -> None:
    openalex = AsyncMock()
    executor = PipelineExecutor(source_runners={"openalex": openalex})

    result = await executor._action_search(
        PipelineStep(id="search", action="search", params={"query": "remimazolam[tiab]", "sources": ["openalex"]}),
        {},
    )

    openalex.assert_not_awaited()
    assert result.error == "All selected search sources failed"


async def test_the_mcp_pipeline_path_injects_the_canonical_runners() -> None:
    config = '{"name": "n", "steps": [{"id": "s", "action": "search", "params": {"query": "q"}}]}'
    with patch("pubmed_search.application.pipeline.executor.PipelineExecutor") as executor_cls:
        executor_cls.return_value.execute = AsyncMock(return_value=([], {}))
        await _execute_pipeline_mode_outcome(config, "json", MagicMock(), pipeline_store=None)

    runners = executor_cls.call_args.kwargs["source_runners"]
    assert set(runners) >= {"pubmed", "openalex", "europe_pmc", "semantic_scholar"}
