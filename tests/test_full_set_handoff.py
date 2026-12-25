"""An incomplete PubMed result names the one call that returns the complete set, and that call works."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.pipeline.config_parser import parse_pipeline_config_text
from pubmed_search.application.pipeline.full_set import full_set_handoff
from pubmed_search.application.pipeline.validator import parse_and_validate_config
from pubmed_search.application.search.empty_result import why_nothing
from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.domain.value_objects.publication_types import count_publication_types
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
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


async def _search(limit: int, total: int, output_format: str = "json", filters: str = "year:-2014") -> str:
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
            filters=filters,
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
    assert (
        payload["next_tools"][0]["tool"] == "unified_search" and 'options="all"' in payload["next_tools"][0]["example"]
    )
    assert not any("limit=50" in tool.get("example", "") for tool in payload["next_tools"])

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
    name, run_id = payload["pipeline"], payload["run_id"]
    assert payload["next_page"] == (
        f'get_pipeline_history(name="{name}", run_id="{run_id}", view="records", offset=100, limit=100)'
    )  # pinned: another run of the same query cannot change the set mid-paging
    assert payload["screen"].startswith(
        f'pipeline_screening(request={{"action":"queue","pipeline":"{name}","run_id":"{run_id}"'
    )
    last = json.loads(
        _get_pipeline_history_impl(
            runtime=runtime,  # type: ignore[arg-type]
            tool_name="get_pipeline_history",
            name=name,
            limit=100,
            run_id=run_id,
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


async def _full_set(tmp_path: Any, pmids: list[str], **kwargs: Any) -> str:
    from pubmed_search.application.pipeline.store import PipelineStore

    from .test_pipeline_exhaustive import FakeHistorySearcher

    runtime = _Runtime(PipelineStore(global_data_dir=tmp_path / "global", workspace_dir=tmp_path / "workspace"))
    return await run_unified_search(
        searcher=FakeHistorySearcher(pmids),
        query=QUERY,
        sources="pubmed",
        options="all",
        pipeline_runtime=runtime,  # type: ignore[arg-type]
        **kwargs,
    )


async def test_a_budget_trimmed_page_points_the_next_page_after_the_records_shown(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "6000")
    payload = json.loads(await _full_set(tmp_path, [str(5_000_000 + n) for n in range(250)], output_format="json"))

    shown = len(payload["records"])
    assert 0 < shown < 100 and payload["response_budget"]["shown"] == shown
    assert payload["next_offset"] == shown  # following next_page skips nothing
    assert f"offset={shown}," in payload["next_page"]


async def test_a_refused_complete_set_stays_valid_json(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.application.session.manager import SessionManager
    from pubmed_search.presentation.mcp_server.tools import search_run_journal

    manager = SessionManager(data_dir=tmp_path / "sessions")
    monkeypatch.setattr(search_run_journal, "get_session_manager", lambda: manager)
    raw = await _full_set(tmp_path, [str(5_000_000 + n) for n in range(10_001)], output_format="json")

    payload = json.loads(raw)  # the cap refusal must parse, with its recovery information
    assert "10,000" in raw or "10000" in raw
    assert payload["search_run"]  # attached to the payload, not appended as Markdown


def test_option_all_and_purposes_refuse_filters_they_cannot_apply() -> None:
    from pubmed_search.application.unified.request import normalize_unified_search_request

    for options in ("all", "purpose:counter"):
        with pytest.raises(ValueError, match=r"keeps only year filters; express species"):
            normalize_unified_search_request(query=QUERY, options=options, filters="species:humans")
        assert normalize_unified_search_request(query=QUERY, options=options, filters="year:2010-2020").min_year == 2010


async def test_markdown_pages_fit_the_budget_and_continue_after_the_records_shown(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "4000")
    text = await _full_set(tmp_path, [str(5_000_000 + n) for n in range(250)], output_format="markdown")

    shown = len(re.findall(r"^\d+\. ", text, flags=re.MULTILINE))
    assert len(text) <= 4000 and 0 < shown < 100
    assert f"offset={shown}," in text


async def test_modes_whose_follow_up_tools_are_unpublished_refuse_up_front(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.presentation.mcp_server.tools import agent_output

    monkeypatch.setattr(agent_output, "_PUBLISHED_TOOLS", frozenset({"unified_search", "fetch_article_details"}))
    text = await _full_set(tmp_path, ["5000000"], output_format="json")
    assert "does not publish" in text and "PUBMED_TOOL_PROFILE=full" in text


async def test_a_filtered_search_hands_off_a_complete_set_with_the_same_scope() -> None:
    from pubmed_search.application.unified.request import normalize_unified_search_request

    payload = json.loads(await _search(limit=100, total=300, filters="species:humans,language:english"))

    (call,) = payload["completeness"]["full_set"]["calls"]
    assert '\\"Humans\\"[MeSH]' in call and "eng[la]" in call  # the filters travel inside the query
    query = json.loads(call[len("unified_search(query=") : call.index(", sources=")])
    assert normalize_unified_search_request(query=query, options="all").all_records  # and the call is accepted


def test_publication_types_are_counted_as_pubmeds_pt_search_counts_them() -> None:
    from pubmed_search.application.pipeline.record_set import record_set_summary
    from pubmed_search.presentation.mcp_server.tools.unified_full_set import _summary_lines

    kinds = [["Meta-Analysis"], ["Network Meta-Analysis"], ["Network Meta-Analysis", "Meta-Analysis"], ["Letter"]]
    records = [{"pmid": str(n), "publication_types": types} for n, types in enumerate(kinds, start=1)]
    summary = record_set_summary(records)

    assert summary["publication_types"] == {"Meta-Analysis": 3, "Network Meta-Analysis": 2, "Letter": 1}
    assert summary["publication_types_include"] == {"Meta-Analysis": ["Network Meta-Analysis"]}
    # PubMed's review[pt] does not find a record tagged Network Meta-Analysis alone.
    assert count_publication_types([["Network Meta-Analysis"], ["Meta-Analysis"], ["Review"]])[0]["Review"] == 2
    assert "Meta-Analysis 3 (with Network Meta-Analysis)" in "\n".join(_summary_lines(summary, len(records)))


class _Counts:
    """PubMed's counts for one query without hits (tirzepatide AND osteopetrosis[mh], 2026-12-25)."""

    hits = {"tirzepatide": 3010, "osteopetrosis[mh]": 2883}

    async def esearch_snapshot(self, query: str, **_: Any) -> dict[str, Any]:
        return {"count": self.hits.get(query, 0), "query_translation": query}


async def test_a_search_without_hits_says_which_part_empties_it() -> None:
    query = "tirzepatide AND osteopetrosis[mh]"

    async def nothing(*_: Any) -> SourceAdapterResult[UnifiedArticle]:
        metadata = {"total_available": 0, "physical_query": query, "query_executed": True}
        return SourceAdapterResult.empty(source="pubmed", operation="search", metadata=metadata)

    async def search(output_format: str) -> str:
        return await run_unified_search(
            searcher=_Counts(),
            query=query,
            sources="pubmed",
            output_format=output_format,
            options="shallow,no_relax",
            analyzer_factory=_Analyzer,
        )

    why = (
        "hits of each part: tirzepatide 3,010; osteopetrosis[mh] 2,883; "
        "no record has osteopetrosis[mh] together with tirzepatide"
    )
    with patch(
        "pubmed_search.infrastructure.sources.unified_broker.build_default_search_functions",
        return_value={"pubmed": nothing},
    ):
        assert json.loads(await search("json"))["no_hits"] == why
        assert f"**Why nothing matched**: {why}" in await search("markdown")


async def test_a_failing_explanation_leaves_the_empty_search_as_it_is() -> None:
    async def never(*_: Any, **__: Any) -> dict[str, Any]:
        await asyncio.Event().wait()
        return {}

    lines = await why_nothing(AsyncMock(esearch_snapshot=never), "a AND b", budget_seconds=0.01)
    assert lines == ["which part of the query has no hits could not be counted in time"]
    broken = AsyncMock()
    broken.esearch_snapshot.side_effect = KeyError("count")
    assert await why_nothing(broken, "a AND b") == [
        "which part of the query has no hits could not be counted (KeyError)"
    ]


async def test_a_short_tag_is_said_once_and_not_as_the_query() -> None:
    query = "kangaroo care fathers cortisol[ti]"
    short = '[ti] applies only to "cortisol"; PubMed searched "kangaroo care fathers" without a field. Tag every term'

    async def one(*_: Any) -> SourceAdapterResult[UnifiedArticle]:
        diagnostics = PubMedQueryDiagnostics(
            query_translation='"kangaroo"[All Fields] AND "care"[All Fields] AND "fathers"[MeSH Terms] '
            'AND "cortisol"[Title]'
        )
        metadata = {
            "total_available": 1,
            "logical_query": query,
            "physical_query": query,
            "query_executed": True,
            "warnings": diagnostics.issue_messages(query),
            "provider_metadata": {"query_diagnostics": diagnostics.to_dict()},
        }
        article = UnifiedArticle(title="Skin-to-skin contact", primary_source="pubmed", pmid="25545453")
        return SourceAdapterResult(
            source="pubmed", operation="search", items=[article], total_count=1, metadata=metadata
        )

    text = await run_unified_search(
        searcher=AsyncMock(),
        query=query,
        sources="pubmed",
        options="shallow,no_relax",
        analyzer_factory=_Analyzer,
        search_functions={"pubmed": one},
    )
    assert text.count("applies only to") == 1 and f"**PubMed note**: {short}" in text
    assert "**PubMed query**" not in text and "capability notes" not in text
