"""unified_search responses fit the host's inline budget instead of spilling to a file.

R1 harness (2026-12-01): 100-record responses of 147-490 KB were saved to files
by Claude Code; agents grepped them for PMIDs, missed the completeness notice at
the top, and re-searched in smaller pieces. A 41,000-character result was shown
inline and a 63,000-character one was not.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

from .test_unified_json_record_detail import QUERY, _ComparisonAnalyzer, _NullResolver, _pubmed_item

if TYPE_CHECKING:
    import pytest

BUDGET = 45_000


async def _search(
    *, limit: int, output_format: str = "json", options: str | None = None, title_chars: int | None = None
) -> str:
    items = [_pubmed_item(index) for index in range(limit)]
    if title_chars is not None:  # the fixture titles are ~210 characters; PubMed's median is about 120
        for item in items:
            item["title"] = item["title"][:title_chars]
    searcher = AsyncMock()
    searcher.search_page.return_value = SourceSearchPage(source="pubmed", items=items, total=420, query=QUERY)
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new_callable=AsyncMock,
        return_value=[],
    ):
        return await run_unified_search(
            searcher=searcher,
            query=QUERY,
            sources="pubmed",
            limit=limit,
            output_format=output_format,  # type: ignore[arg-type]
            options=options,
            analyzer_factory=_ComparisonAnalyzer,
            enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NullResolver()),
        )


async def test_default_response_steps_detail_down_and_keeps_every_record() -> None:
    raw = await _search(limit=100, title_chars=120)
    payload = json.loads(raw)

    assert len(raw) <= BUDGET
    budget = payload["response_budget"]
    assert budget["requested_detail"] == "summary" and budget["detail"] in {"compact", "list"}
    assert (budget["shown"], budget["omitted"]) == (100, 0)
    assert budget["compact_json"] is True and "\n" not in raw  # indentation went first
    assert len(payload["articles"]) == 100
    assert payload["completeness"]["total"] == 420  # what the agent needs most survives every step


async def test_records_are_omitted_only_after_the_lightest_detail_and_say_so() -> None:
    raw = await _search(limit=100)  # 200-character titles: one-line records still exceed the budget
    budget = json.loads(raw)["response_budget"]

    assert len(raw) <= BUDGET
    assert budget["detail"] == "list"
    assert budget["omitted"] > 0 and budget["shown"] + budget["omitted"] == 100


async def test_explicit_full_records_stay_full_and_only_the_tail_is_omitted() -> None:
    raw = await _search(limit=100, options="full_records")
    payload = json.loads(raw)

    assert len(raw) <= BUDGET
    budget = payload["response_budget"]
    assert budget["detail"] == "full"
    assert budget["omitted"] > 0 and budget["shown"] + budget["omitted"] == 100
    assert all("identifiers" in record for record in payload["articles"])
    assert [record["identifiers"]["pmid"] for record in payload["articles"]][:3] == ["41926003", "41926004", "41926005"]
    assert "fetch_article_details" in budget["more_detail"]


async def test_markdown_lists_every_record_on_one_line() -> None:
    text = await _search(limit=100, output_format="markdown", title_chars=120)

    assert len(text) <= BUDGET
    assert "**Response budget:** 100 of 100 records listed one per line" in text
    assert len(re.findall(r"^\d+\. .*PMID 4192\d{4}", text, flags=re.MULTILINE)) == 100


async def test_responses_within_budget_are_unchanged() -> None:
    payload = json.loads(await _search(limit=5))

    assert "response_budget" not in payload
    assert payload["record_detail"]["level"] == "summary"


async def test_a_zero_budget_disables_the_step_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "0")

    raw = await _search(limit=100)

    assert len(raw) > BUDGET
    assert "response_budget" not in json.loads(raw)


def _detail_rows(count: int) -> list[dict]:
    return [
        {
            "pmid": str(30_000_000 + index),
            "title": f"Trial {index} of processed EEG guidance",
            "authors": ["Smith J", "Jones K"],
            "journal": "Anesthesiology",
            "year": "2020",
            "abstract": "Background and methods of a randomized trial. " * 80,  # ~3,900 characters
        }
        for index in range(count)
    ]


def test_detail_records_stay_whole_and_the_rest_is_one_call() -> None:
    from pubmed_search.presentation.mcp_server.tools.agent_output import fit_record_list_to_budget

    rows = _detail_rows(20)
    raw = fit_record_list_to_budget(
        {"tool": "fetch_article_details", "articles": rows},
        key="articles",
        output_format="json",
        budget_chars=BUDGET,
        remainder_call=lambda rest: 'fetch_article_details(pmids="' + ",".join(row["pmid"] for row in rest) + '")',
    )
    payload = json.loads(raw)

    assert len(raw) <= BUDGET
    shown = payload["response_budget"]["shown"]
    assert 1 <= shown < 20 and payload["response_budget"]["omitted"] == 20 - shown
    assert payload["articles"] == rows[:shown]  # records are never shortened
    assert payload["response_budget"]["rest"] == (
        'fetch_article_details(pmids="' + ",".join(row["pmid"] for row in rows[shown:]) + '")'
    )


def test_fetch_article_details_markdown_names_the_remaining_pmids(monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.presentation.mcp_server.tools.discovery import _format_fetch_article_details_markdown

    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "5000")
    rows = _detail_rows(20)

    text = _format_fetch_article_details_markdown(rows)

    assert len(text) <= 5_000
    assert "**Response budget:**" in text
    rest = text.rsplit('fetch_article_details(pmids="', 1)[1].split('")', 1)[0].split(",")
    assert rest[-1] == rows[-1]["pmid"] and rows[0]["pmid"] not in rest
