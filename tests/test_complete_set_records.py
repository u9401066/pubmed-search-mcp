"""The complete set answers what it holds: types, retractions, citations, every PMID, and what failed."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.pipeline.full_set import exhaustive_pipeline
from pubmed_search.application.pipeline.store import PipelineStore
from pubmed_search.application.session.manager import SessionManager
from pubmed_search.domain.value_objects.article_identifiers import IdentifierValidationError
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.presentation.mcp_server.tools.pipeline_tools import _get_pipeline_history_impl
from pubmed_search.presentation.mcp_server.tools.tool_session import (
    ToolSessionRuntime,
    bind_tool_session_runtime,
    resolve_pmid_selection,
)
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

from .test_full_set_handoff import _Runtime
from .test_pipeline_exhaustive import FakeHistorySearcher

if TYPE_CHECKING:
    from pathlib import Path

QUERY = "sugammadex[tiab]"
RETRACTED, UNCOUNTED = "5000002", "5000003"


def _pmids(count: int) -> list[str]:
    return [str(5_000_000 + index) for index in range(count)]


class _Searcher(FakeHistorySearcher):
    async def fetch_details(self, pmids: list[str]) -> list[dict[str, Any]]:
        rows = await super().fetch_details(pmids)
        for row in rows:
            # JSON leaves this line separator unescaped; it must not split a stored record.
            row["abstract"] = "Methods.\u2028Results."
            if row["pmid"] == RETRACTED:
                row["publication_types"] = ["Journal Article", "Retracted Publication"]
        return rows

    async def get_citation_metrics(self, pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        # iCite answers with an integer pmid and its own bibliography.
        return {
            pmid: {"pmid": int(pmid), "journal": "iCite J", "citation_count": int(pmid) - 5_000_000}
            for pmid in pmids
            if pmid != UNCOUNTED
        }


@pytest.fixture
def store(tmp_path: Path) -> PipelineStore:
    return PipelineStore(global_data_dir=tmp_path / "global", workspace_dir=tmp_path / "workspace")


async def _complete_set(store: PipelineStore, searcher: Any, **kwargs: Any) -> str:
    arguments = {"query": QUERY, "sources": "pubmed", "options": "all", **kwargs}
    return await run_unified_search(searcher=searcher, pipeline_runtime=_Runtime(store), **arguments)  # type: ignore[arg-type]


async def test_records_and_summary_carry_types_integrity_and_citations(store: PipelineStore) -> None:
    payload = json.loads(await _complete_set(store, _Searcher(_pmids(120)), output_format="json"))

    summary = payload["summary"]
    assert summary["publication_types"] == {"Randomized Controlled Trial": 119, "Retracted Publication": 1}
    assert summary["retracted"] == [RETRACTED]
    assert summary["citation_counts_known"] == 119
    assert next(iter(summary["most_cited"].items())) == ("5000119", 119)
    rows = {row["pmid"]: row for row in payload["records"]}
    assert rows[RETRACTED]["integrity"] == "retracted"
    assert rows["5000000"]["citation_count"] == 0
    assert "citation_count" not in rows[UNCOUNTED]  # unknown, not zero
    assert rows["5000005"]["journal"] == "Journal of Testing"
    assert payload["retrieval"]["identified_count"] == 120
    # 20 records beyond the page size do not cost a second call.
    assert len(rows) == 120 and payload["next_offset"] is None and payload["next_page"] is None

    markdown = await _complete_set(store, _Searcher(_pmids(120)))
    assert markdown.index(f"Retracted: {RETRACTED}") < markdown.index("Records 1-120 of 120")
    assert next(line for line in markdown.splitlines() if line.endswith(f"PMID {RETRACTED}")).count("⚠️ retracted")


async def test_pmid_view_returns_a_set_of_thousands_in_one_call(store: PipelineStore) -> None:
    pmids = _pmids(4_000)
    payload = json.loads(await _complete_set(store, _Searcher(pmids), options="all,pmids", output_format="json"))
    assert payload["pmids"].split(",") == pmids and payload["next_offset"] is None

    paged = json.loads(
        _get_pipeline_history_impl(
            runtime=_Runtime(store),  # type: ignore[arg-type]
            tool_name="get_pipeline_history",
            name=payload["pipeline"],
            view="pmids",
        )
    )
    assert paged["pmids"].split(",") == pmids

    markdown = await _complete_set(store, _Searcher(pmids), options="pmids")
    assert ",".join(pmids) in markdown


async def test_a_pmid_list_beyond_the_budget_continues_where_it_stopped(
    store: PipelineStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "6000")
    pmids = _pmids(1_500)
    text = await _complete_set(store, _Searcher(pmids), options="pmids", output_format="json")
    payload = json.loads(text)
    seen = payload["pmids"].split(",")
    assert len(text) <= 6000
    while payload["next_offset"] is not None:
        assert f'view="pmids", offset={payload["next_offset"]})' in payload["next_page"]
        payload = json.loads(
            _get_pipeline_history_impl(
                runtime=_Runtime(store),  # type: ignore[arg-type]
                tool_name="get_pipeline_history",
                name=payload["pipeline"],
                view="pmids",
                offset=payload["next_offset"],
            )
        )
        seen += payload["pmids"].split(",")
    assert seen == pmids


@pytest.mark.parametrize(("count", "whole_set"), [(150, True), (1_200, False)])
async def test_last_means_the_complete_set_or_says_why_not(
    store: PipelineStore, tmp_path: Path, count: int, whole_set: bool
) -> None:
    runtime = ToolSessionRuntime(session_manager=SessionManager(data_dir=str(tmp_path / "sessions")))
    with bind_tool_session_runtime(runtime):
        await _complete_set(store, _Searcher(_pmids(count)))
        if whole_set:
            assert resolve_pmid_selection(["last"]) == _pmids(count)
        else:
            with pytest.raises(IdentifierValidationError, match=r"complete set of 1,200 PMIDs") as refusal:
                resolve_pmid_selection(["last"])
            name, _config = exhaustive_pipeline(QUERY)
            run_id = store.get_run(name).run_id
            assert f'prepare_export(pipeline_run="{name}@{run_id}")' in str(refusal.value)
            assert f'get_pipeline_history(name="{name}", run_id="{run_id}", view="pmids")' in str(refusal.value)


async def test_a_failed_retrieval_names_its_step_and_keeps_the_pmids(
    store: PipelineStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pubmed_search.application.pipeline.executor.PIPELINE_EXHAUSTIVE_PAGE_SIZE", 100)

    class _StopsAfterOnePage(_Searcher):
        async def esearch_snapshot(self, query: str, **kwargs: Any) -> dict[str, Any]:
            return {**await super().esearch_snapshot(query, **kwargs), "pmids": self.pmids[:100]}

        async def fetch_history_pmids(self, *_args: Any, **_kwargs: Any) -> list[str]:
            raise RuntimeError("http://provider.example/?api_key=secret")

    payload = json.loads(await _complete_set(store, _StopsAfterOnePage(_pmids(250)), output_format="json"))
    assert payload["success"] is False and payload["retryable"] is True
    assert "paging PMIDs, after 100 of 250" in payload["error"] and "secret" not in payload["error"]
    assert payload["obtained_pmids"].split(",") == _pmids(100)


async def test_a_malformed_query_is_named_and_not_called_retryable(store: PipelineStore) -> None:
    searcher = LiteratureSearcher(email="tests@example.org")
    payload = json.loads(await _complete_set(store, searcher, query="(delirium AND pain", output_format="json"))
    assert "retryable" not in payload
    assert "1 opening '(' without matching closing ')'" in payload["error"]
    assert "Correct the argument" in payload["suggestion"]
    ranked = await run_unified_search(searcher=searcher, query="(delirium AND pain", sources="pubmed")
    assert "Unbalanced parentheses" in ranked


async def test_an_ignored_field_tag_is_named_above_the_records(store: PipelineStore) -> None:
    class _IgnoresTag(_Searcher):
        async def esearch_snapshot(self, query: str, **kwargs: Any) -> dict[str, Any]:
            snapshot = await super().esearch_snapshot(query, **kwargs)
            return {**snapshot, "provider_errors": {"fields_not_found": ["foo"], "phrases_not_found": []}}

    text = await _complete_set(store, _IgnoresTag(_pmids(3)), query="delirium[foo]")
    assert "[foo] is not a PubMed field tag, so PubMed ignored it" in text


async def test_unreadable_saved_records_still_return_the_pmids(
    store: PipelineStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_args: Any) -> list[dict[str, Any]]:
        raise ValueError("broken artifact")

    monkeypatch.setattr(store, "load_run_records", unreadable)
    text = await _complete_set(store, _Searcher(_pmids(30)))
    assert "reading its saved records failed" in text
    assert ",".join(_pmids(30)) in text


async def test_an_empty_set_explains_the_query_and_offers_no_queue(store: PipelineStore) -> None:
    class _Empty(_Searcher):
        async def esearch_snapshot(self, query: str, **kwargs: Any) -> dict[str, Any]:
            snapshot = await super().esearch_snapshot(query, **kwargs)
            return {**snapshot, "provider_errors": {"fields_not_found": ["cites"], "phrases_not_found": []}}

    text = await _complete_set(store, _Empty([]), query="30721296[cites]")
    assert "PubMed read it as: translated: 30721296[cites]" in text
    assert "[cites] is not a PubMed field tag" in text and "PubMed query: `" not in text
    assert "pipeline_screening" not in text and "1-0" not in text
    text = await _complete_set(store, _Empty([]), query="pain[ti] AND delirium[ti]")
    assert "Why nothing matched: hits of each part: pain[ti] 0; delirium[ti] 0" in text


async def test_all_with_full_records_names_the_route_that_works() -> None:
    text = await run_unified_search(searcher=None, query=QUERY, options="all,full_records")  # type: ignore[arg-type]
    assert "fetch_article_details(pmids=...)" in text and "prepare_export(pipeline_run=...)" in text
    assert "machine learning" not in text
