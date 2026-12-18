"""Pipeline search steps reach providers through unified_search's own runners.

The MCP server injects the broker's canonical runners into the pipeline
executor, so a saved strategy and a normal search share provider code, mapping
and provenance. The runners are the only search route, and the PRISMA-S search
record of a step is frozen: the same provider pages give the same record.
"""

from __future__ import annotations

import json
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


# The record each source produced before the pipeline lost its separate
# search path; the canonical runners must keep producing it byte for byte.
FROZEN_RECORDS: list[dict[str, Any]] = [
    {
        "bounded_limit": 20,
        "database": "PubMed",
        "exhaustive": False,
        "filters": {"min_year": 2015, "species": "humans"},
        "interface": "pubmed-search-mcp 0.16.0",
        "limits_text": "publication year 2015\u2013\u2026; species=humans",
        "logical_query": "remimazolam sedation",
        "mesh_correction": None,
        "notes": "Bounded relevance window; not a complete record set.",
        "physical_query": "remimazolam sedation AND humans[mh]",
        "platform": "NCBI E-utilities (ESearch + EFetch)",
        "provider_notes": {},
        "query_sha256": "c5b9b49a8df4",
        "query_translation": None,
        "retrieval_mode": "bounded",
        "retrieved_count": 1,
        "source": "pubmed",
        "status": "ok",
        "step_id": "search",
        "total_count": 37,
        "translation_set": [],
    },
    {
        "bounded_limit": 20,
        "database": "OpenAlex",
        "exhaustive": False,
        "filters": {"min_year": 2015, "species": "humans"},
        "interface": "pubmed-search-mcp 0.16.0",
        "limits_text": "publication year 2015\u2013\u2026; species=humans",
        "logical_query": "remimazolam sedation",
        "mesh_correction": None,
        "notes": "Bounded relevance window; not a complete record set.",
        "physical_query": "remimazolam sedation",
        "platform": "OpenAlex API",
        "provider_notes": {},
        "query_sha256": "3068bf848639",
        "query_translation": None,
        "retrieval_mode": "bounded",
        "retrieved_count": 1,
        "source": "openalex",
        "status": "ok",
        "step_id": "search",
        "total_count": 12,
        "translation_set": [],
    },
]


def _without_timestamp(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in record.items() if key != "executed_at"} for record in records]


async def test_canonical_runners_keep_prisma_s_records_unchanged() -> None:
    searcher = Searcher()
    with patch("pubmed_search.infrastructure.sources.unified_broker.search_alternate_source_adapter", openalex_adapter):
        executor = PipelineExecutor(searcher=searcher, source_runners=build_default_search_functions(searcher))
        result = await executor._action_search(STEP, {})

    assert result.ok
    assert searcher.calls == [{"query": QUERY, "limit": 20, "min_year": 2015, "species": "humans"}]
    assert [(a.pmid, a.title) for a in result.articles] == [
        ("31000001", "Remimazolam trial"),
        ("31000002", "OpenAlex work"),
    ]
    records = _without_timestamp(build_search_records({"search": result}, server_version="0.16.0"))
    assert json.dumps(records, sort_keys=True) == json.dumps(FROZEN_RECORDS, sort_keys=True)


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
