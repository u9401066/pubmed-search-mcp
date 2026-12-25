"""ranking="impact" compares the matches, says how many, and never reads a missing count as zero."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

from pubmed_search.application.records import citation_count, read_metrics
from pubmed_search.application.search.result_aggregator import RankingConfig, ResultAggregator
from pubmed_search.application.unified.search_notes import (
    citation_ranking_note,
    executed_query_note,
    query_reading_note,
    unsaid_warnings,
)
from pubmed_search.domain.entities.article import CitationMetrics, UnifiedArticle
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi import search as ncbi_search
from pubmed_search.presentation.mcp_server.tools.unified_formatting import _markdown_list_lines

if TYPE_CHECKING:
    import pytest


def _article(pmid: str, count: int | None = None, **fields: Any) -> UnifiedArticle:
    metrics = None if count is None else CitationMetrics(citation_count=count, count_source=fields.pop("source", None))
    return UnifiedArticle(
        title=fields.pop("title", f"Record {pmid}"),
        primary_source="pubmed",
        pmid=pmid,
        citation_metrics=metrics,
        **fields,
    )


async def test_the_most_cited_match_is_found_outside_the_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = {str(pmid): pmid for pmid in range(1, 451)}
    counts["7"] = 9_000
    del counts["8"]
    searcher = LiteratureSearcher(email="tests@example.org")
    asked: list[int] = []

    async def search_ids(_query: str, retmax: int, _sort: str) -> Any:
        asked.append(retmax)
        return [str(pmid) for pmid in range(450, 0, -1)], 8_206, "W", "1"

    async def icite(pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        if "300" in pmids:
            raise RuntimeError("iCite unavailable")
        return {pmid: {"citation_count": counts[pmid]} for pmid in pmids if pmid in counts}

    async def details(pmids: list[str]) -> list[dict[str, Any]]:
        return [{"pmid": pmid, "title": pmid} for pmid in pmids]

    monkeypatch.setattr(searcher, "_search_ids", search_ids)
    monkeypatch.setattr(searcher, "get_citation_metrics", icite)
    monkeypatch.setattr(searcher, "fetch_details", details)

    page = await searcher.search_page("delirium", limit=3, strategy="most_cited")

    assert asked == [ncbi_search.CITATION_POOL_LIMIT]
    assert [row["pmid"] for row in page.items] == ["7", "250", "249"]
    # One of three lookups failed: its 200 counts are unknown, and one PMID has no iCite record.
    assert page.metadata["citation_pool"] == {
        "matches": 8_206,
        "compared": 450,
        "with_counts": 249,
        "lookup_failed": 200,
    }
    note = citation_ranking_note({"pubmed": {"physical_query": "q", "provider_metadata": page.metadata}}, ["pubmed"])
    assert note == (
        "Ranked by iCite citations among the most relevant 450 of 8,206 PubMed matches; 1 without a count are "
        "listed last; the iCite lookup failed for 200, so their counts are unknown, not zero."
    )


async def test_without_any_count_the_order_is_not_called_a_citation_ranking() -> None:
    pool = {"matches": 40, "compared": 40, "with_counts": 0, "lookup_failed": 40}
    note = citation_ranking_note({"pubmed": {"physical_query": "q", "provider_metadata": {"citation_pool": pool}}}, [])
    assert note == "iCite did not answer: this order is by relevance, not by citations."


def test_records_outside_the_compared_pool_are_named() -> None:
    pool = {"matches": 7, "compared": 7, "with_counts": 7, "lookup_failed": 0}
    attempts = [
        {
            "query_executed": True,
            "metadata": {"physical_query": "exact", "provider_metadata": {"citation_pool": pool}},
        },
        {"query_executed": True, "metadata": {"physical_query": "broader", "provider_metadata": {}}},
    ]
    note = citation_ranking_note({"pubmed": {"attempts": attempts}}, ["pubmed", "openalex"])
    assert note == (
        "Ranked by iCite citations among 7 of 7 PubMed matches; "
        "broadened queries, openalex: only the returned page is ranked, not every match."
    )


async def test_impact_sorts_by_count_with_unknown_after_zero() -> None:
    articles = [_article("1"), _article("2", 0), _article("3", 12), _article("4", 219)]
    ranked = ResultAggregator().rank(articles, RankingConfig.impact_focused(), query="sugammadex")
    assert [article.pmid for article in ranked] == ["4", "3", "2", "1"]


async def test_a_slow_lookup_keeps_the_answered_counts() -> None:
    searcher = AsyncMock()
    searcher.get_citation_metrics.side_effect = [{"1": {"citation_count": 4}}, TimeoutError()]
    counts = await read_metrics(searcher, [str(pmid) for pmid in range(1, 301)], budget_seconds=5)
    assert citation_count(counts.rows.get("1")) == 4 and citation_count(counts.rows.get("2")) is None
    assert len(counts.failed) == 100


async def test_the_budget_ends_a_lookup_that_never_answers() -> None:
    async def icite(pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        if "300" in pmids:
            await asyncio.Event().wait()
        # iCite rows also hold a bibliography, which must not replace PubMed's.
        return {pmid: {"pmid": int(pmid), "title": "iCite title", "citation_count": 0} for pmid in pmids}

    searcher = AsyncMock()
    searcher.get_citation_metrics = icite
    counts = await read_metrics(searcher, [str(pmid) for pmid in range(1, 301)], budget_seconds=0.05)
    assert len(counts.failed) == 100 and counts.reason == "timeout"
    assert citation_count(counts.rows["1"]) == 0 and "title" not in counts.rows["1"]


def test_every_row_shows_its_count_its_source_or_unknown() -> None:
    lines = _markdown_list_lines([_article("1", 3, source="icite"), _article("2", 5, source="openalex"), _article("3")])
    assert lines[0].endswith("· citations: 3")
    assert lines[1].endswith("· citations: 5 (openalex)")
    assert lines[2].endswith("· citations: unknown")


async def test_protocols_rank_below_completed_studies() -> None:
    protocol = _article("1", title="Dexmedetomidine to prevent delirium: study protocol for a randomized trial")
    trial = _article("2", title="Sedation after surgery")
    ranked = ResultAggregator().rank([protocol, trial], query="dexmedetomidine prevent delirium trial")
    assert [article.pmid for article in ranked] == ["2", "1"]
    asked_for = ResultAggregator().rank([protocol, trial], query="dexmedetomidine delirium study protocol")
    assert asked_for[0].pmid == "1"


def test_the_executed_query_is_shown_only_when_it_differs_or_found_nothing() -> None:
    def pubmed(executed: str) -> dict[str, Any]:
        diagnostics = {"query_translation": "30721296[UID]", "error_list": {"fields_not_found": ["cites"]}}
        return {"physical_query": executed, "provider_metadata": {"query_diagnostics": diagnostics}}

    plain = {"physical_query": "q[tiab]"}
    assert executed_query_note("q[tiab]", plain) is None
    assert executed_query_note("q", plain) == "q[tiab]"
    assert query_reading_note("q", plain, zero_hits=True) is None
    # An ignored tag changes what the matches mean, so it is named whether or not there are any.
    assert query_reading_note("1[cites]", pubmed("1[cites]"), zero_hits=False) == (
        "[cites] is not a PubMed field tag, so PubMed ignored it"
    )
    assert query_reading_note("1[cites]", pubmed("1[cites]"), zero_hits=True) == (
        "PubMed read it as: 30721296[UID]. [cites] is not a PubMed field tag, so PubMed ignored it"
    )
    # A problem is not part of the query that ran, and the provider's own warning says it no second time.
    assert executed_query_note("1[cites]", pubmed("1[cites]")) is None
    unknown_tag = PubMedQueryDiagnostics(fields_not_found=("cites",)).issue_messages()
    reading = query_reading_note("1[cites]", pubmed("1[cites]"), zero_hits=False)
    assert unsaid_warnings([*unknown_tag, "another"], reading) == ["another"]
