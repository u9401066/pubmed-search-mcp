"""unified_search responses fit the host's inline budget instead of spilling to a file.

R1 harness (2026-12-01): 100-record responses of 147-490 KB were saved to files
by Claude Code; agents grepped them for PMIDs, missed the completeness notice at
the top, and re-searched in smaller pieces. A 41,000-character result was shown
inline and a 63,000-character one was not.
"""

from __future__ import annotations

import json
import re
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

from .test_unified_json_record_detail import QUERY, _ComparisonAnalyzer, _NullResolver, _pubmed_item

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


async def test_a_scan_of_more_than_20_records_is_one_line_per_record_with_lean_overhead() -> None:
    raw = await _search(limit=100, title_chars=120)
    payload = json.loads(raw)

    assert len(raw) <= BUDGET and "\n" not in raw  # compact JSON
    assert payload["record_detail"]["level"] == "list"
    assert len(payload["articles"]) == 100 and set(payload["articles"][0]) <= {
        "rank",
        "pmid",
        "doi",
        "year",
        "title",
        "first_author",
        "journal",
        "article_type",
        "broadened",
        "integrity",
    }
    assert payload["completeness"]["total"] == 420  # what the agent needs most is kept
    for heavy in ("section_provenance", "deep_search"):
        assert heavy not in payload and heavy in payload["record_detail"]["trimmed"]
    assert not payload.get("source_metadata")  # only provider warnings would remain
    assert payload["next_commands"] and payload["next_tools"]  # retries lead next_tools after a failure


async def test_summary_detail_steps_down_and_keeps_every_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "20000")
    raw = await _search(limit=20, title_chars=120)
    payload = json.loads(raw)

    assert len(raw) <= 20_000
    budget = payload["response_budget"]
    assert budget["requested_detail"] == "summary" and budget["detail"] in {"compact", "list"}
    assert (budget["shown"], budget["omitted"]) == (20, 0)
    assert budget["compact_json"] is True and "\n" not in raw  # indentation went first


async def test_records_are_omitted_only_after_the_lightest_detail_and_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "30000")
    raw = await _search(limit=100)  # 200-character titles: one-line records still exceed this budget
    budget = json.loads(raw)["response_budget"]

    assert len(raw) <= 30_000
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
    assert "> 100 records, one per line (more than 20 requested" in text
    assert len(re.findall(r"^\d+\. .*PMID 4192\d{4}", text, flags=re.MULTILINE)) == 100


async def test_responses_within_budget_are_unchanged() -> None:
    payload = json.loads(await _search(limit=5))

    assert "response_budget" not in payload
    assert payload["record_detail"]["level"] == "summary"


async def test_a_zero_budget_disables_the_step_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "0")

    raw = await _search(limit=20)  # about 43,000 characters of summary records

    payload = json.loads(raw)
    assert len(raw) > 20_000
    assert "response_budget" not in payload and payload["record_detail"]["level"] == "summary"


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

    text = _format_fetch_article_details_markdown([row["pmid"] for row in rows], rows)

    assert len(text) <= 5_000
    assert text.startswith("**Showing ")
    assert "fetch_article_details(" in text.splitlines()[0]
    rest = text.rsplit('fetch_article_details(pmids="', 1)[1].split('")', 1)[0].split(",")
    assert rest[-1] == rows[-1]["pmid"] and rows[0]["pmid"] not in rest
    assert 'fields="title,year,abstract"' in text.split("\n\n")[1]
    assert "fields=" not in _format_fetch_article_details_markdown([rows[0]["pmid"]], rows[:1])


def test_record_detail_follows_the_options_and_the_scan_size() -> None:
    from pubmed_search.application.unified.request import normalize_unified_search_request

    def detail(**kwargs: object) -> str:
        return normalize_unified_search_request(query="delirium", **kwargs).record_detail  # type: ignore[arg-type]

    assert (detail(limit=20), detail(limit=21), detail(limit=10, options="list")) == ("summary", "list", "list")
    assert (detail(limit=50, options="summary"), detail(limit=50, options="compact")) == ("summary", "compact")
    with pytest.raises(ValueError, match="mutually exclusive"):
        detail(limit=10, options="list,summary")


def _discovery_tools(searcher: AsyncMock) -> dict:
    from unittest.mock import MagicMock

    from pubmed_search.infrastructure.ncbi.icite import ICiteMixin
    from pubmed_search.presentation.mcp_server.tools.discovery import register_discovery_tools

    tools: dict = {}
    mcp = MagicMock()
    mcp.tool = lambda: lambda func: (tools.__setitem__(func.__name__, func), func)[1]
    searcher.filter_by_citations = ICiteMixin.filter_by_citations.__get__(searcher)
    searcher.sort_by_citations = ICiteMixin.sort_by_citations.__get__(searcher)
    register_discovery_tools(mcp, searcher)
    return tools


def _thousand_pmids() -> list[str]:
    return [str(30_000_000 + index) for index in range(1_000)]


async def test_fetch_article_details_of_1000_pmids_keeps_records_not_hints() -> None:
    """Next-tool hints used to repeat all 1,000 PMIDs six times and leave one record."""
    pmids = _thousand_pmids()
    searcher = AsyncMock()
    searcher.fetch_details.return_value = [
        {"pmid": pmid, "title": "T" * 120, "abstract": "A" * 1_500, "journal": "J", "year": "2020"} for pmid in pmids
    ]

    raw = await _discovery_tools(searcher)["fetch_article_details"](pmids=",".join(pmids), output_format="json")
    payload = json.loads(raw)

    assert len(raw) <= BUDGET
    assert len(payload["articles"]) > 1
    assert payload["response_budget"]["omitted"] == 1_000 - len(payload["articles"])
    assert 'fields="title,year,abstract"' in payload["response_budget"]["shorter"]
    for command in payload["next_commands"]:
        assert pmids[20] not in command  # at most the first 20 PMIDs are spelled out
    metrics_hint = next(tool for tool in payload["next_tools"] if tool["tool"] == "get_citation_metrics")
    assert "first 20 of 1000 PMIDs" in metrics_hint["reason"] and "pmids_requested" in metrics_hint["reason"]


async def test_article_fields_have_entry_dates_and_the_dates_of_notices() -> None:
    retraction = {"ref_type": "RetractionIn", "pmid": "23977712", "ref_source": ""}
    trial = {"pmid": "22980306", "title": "A trial", "comments_corrections": [retraction], "crdt": "2012-09-18"}
    records = {"22980306": trial, "23977712": {"pmid": "23977712", "title": "Notice", "crdt": "2013-08-28"}}
    searcher = AsyncMock()
    searcher.fetch_details = AsyncMock(side_effect=lambda ids, **_: [records[pmid] for pmid in ids if pmid in records])
    fetch = _discovery_tools(searcher)["fetch_article_details"]

    text = await fetch(pmids="22980306", fields="crdt,notice_dates")
    assert "| 22980306 | 2012-09-18 | 23977712:2013-08-28 |" in text
    del records["23977712"]
    assert "23977712:unknown" in await fetch(pmids="22980306", fields="crdt,notice_dates")


async def test_authors_with_their_orcid_and_manuscript_dates_come_only_on_request() -> None:
    old = {
        "pmid": "1",
        "title": "A trial",
        "authors": ["Lee Ann"],
        "authors_full": [{"last_name": "Lee", "fore_name": "Ann", "affiliations": ["Unit A | B."]}],
    }
    new = {**old, "orcids": ["0000-0002-1825-0097"], "received": "2023-01-07", "accepted": ""}
    searcher = AsyncMock()
    # A record that an earlier version cached lacks the new keys and is read again.
    searcher.fetch_details = AsyncMock(side_effect=lambda ids, **fresh: [new if fresh else old])
    fetch = _discovery_tools(searcher)["fetch_article_details"]

    asked = json.loads(await fetch(pmids="1", fields="author_details,orcids,received,accepted", output_format="json"))
    author = {"name": "Lee Ann", "group": False, "orcid": "0000-0002-1825-0097", "affiliations": ["Unit A | B."]}
    (row,) = asked["articles"]
    assert (row["author_details"], row["orcids"]) == ([author], ["Lee Ann:0000-0002-1825-0097"])
    assert (row["received"], row["accepted"] or None) == ("2023-01-07", None)
    assert '"orcid": "0000-0002-1825-0097"' in await fetch(pmids="1", fields="author_details")

    searcher.fetch_details = AsyncMock(return_value=[new])
    (full,) = json.loads(await fetch(pmids="1", output_format="json"))["articles"]
    assert not {"orcids", "received", "accepted"} & set(full)


async def test_grants_subheadings_and_notice_titles_come_only_on_request() -> None:
    grant = {"id": "R01 HL066391", "acronym": "HL", "agency": "NHLBI NIH HHS", "country": "United States"}
    old = {"pmid": "1", "title": "A", "comments_corrections": [{"ref_type": "ErratumIn", "pmid": "2"}], "crdt": "2020"}
    new = {**old, "grants": [grant], "mesh_full": ["*Asthma/etiology"], "substances": ["Insulin [D007328]"]}
    notice = {"pmid": "2", "title": "Editor's Note: A", "crdt": "2023-04-04"}
    searcher = AsyncMock()
    searcher.fetch_details = AsyncMock(
        side_effect=lambda ids, **fresh: [notice if pmid == "2" else new if fresh else old for pmid in ids]
    )
    fetch = _discovery_tools(searcher)["fetch_article_details"]
    asked = await fetch(pmids="1", fields="grants,notice_titles,mesh_full", output_format="json")
    assert json.loads(asked)["articles"] == [
        {"pmid": "1", "grants": [grant], "notice_titles": ["2:Editor's Note: A"], "mesh_full": ["*Asthma/etiology"]}
    ]
    assert '"id": "R01 HL066391"' in await fetch(pmids="1", fields="grants")

    searcher.fetch_details = AsyncMock(return_value=[new])
    (full,) = json.loads(await fetch(pmids="1", output_format="json"))["articles"]
    assert not {"grants", "mesh_full", "substances"} & set(full)


async def test_article_fields_have_both_dates_and_the_article_a_comment_is_about() -> None:
    comment = {
        "pmid": "21813310",
        "title": "An editorial",
        "epub_date": "2011-08-02",
        "issue_date": "2011 Sep-Oct",
        "comments_corrections": [{"ref_type": "CommentOn", "pmid": "21807543", "ref_source": "Farm Hosp. 2011"}],
    }
    searcher = AsyncMock()
    searcher.fetch_details = AsyncMock(return_value=[comment])
    fetch = _discovery_tools(searcher)["fetch_article_details"]
    text = await fetch(pmids="21813310", fields="epub_date,issue_date,refers_to,integrity")
    assert "| 21813310 | 2011-08-02 | 2011 Sep-Oct | comment_on:21807543 | no notices |" in text


@pytest.mark.parametrize("output_format", ["json", "markdown"])
async def test_citation_metrics_of_1000_pmids_stay_within_the_budget(output_format: str) -> None:
    pmids = _thousand_pmids()
    searcher = AsyncMock()
    searcher.get_citation_metrics.return_value = {
        pmid: {
            "pmid": pmid,
            "title": "A trial of processed EEG guidance " * 4,
            "journal": "Anesthesiology",
            "year": 2020,
            "citation_count": index,
            "relative_citation_ratio": 1.5,
            "nih_percentile": 60.0,
            "citations_per_year": 2.0,
            "apt": 0.25,
        }
        for index, pmid in enumerate(pmids)
    }

    raw = await _discovery_tools(searcher)["get_citation_metrics"](
        pmids=",".join(pmids), sort_by="citation_count", min_citations=1, output_format=output_format
    )

    assert len(raw) <= BUDGET
    if output_format == "json":
        payload = json.loads(raw)
        shown = len(payload["articles"])
        assert 1 < shown < 999
        rest = payload["next"]
        assert rest == payload["response_budget"]["rest"]
        assert "min_citations=1" in rest and f"offset={shown}" in rest and pmids[200] not in raw.split('"articles"')[0]
        assert all(pmids[200] not in command for command in payload["next_commands"])
    else:
        shown = raw.count(" | Anesthesiology | ")
        assert shown > 100
        assert f"Showing 1-{shown} of 999" in raw and f"offset={shown})" in raw


@pytest.mark.parametrize("tool", ["find_citing_articles", "get_article_references", "find_related_articles"])
async def test_citation_lists_cut_by_the_budget_continue_at_the_first_record_left_out(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids

    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "2000")
    rows = {row["pmid"]: row for row in _detail_rows(50)}
    searcher = AsyncMock()
    searcher.get_linked_pmids.return_value = LinkedPmids(tuple(rows), pubmed=50, icite=40)
    searcher.get_citation_metrics.return_value = {}
    searcher.fetch_details.side_effect = lambda pmids: [rows[pmid] for pmid in pmids if pmid in rows]
    call = _discovery_tools(searcher)[tool]
    argument = {"pmids" if tool == "get_article_references" else "pmid": "12345678"}

    text = await call(**argument, limit=50)

    assert len(text) <= 2_000
    shown = [pmid for pmid in rows if f"\n{pmid} | " in text]
    assert 1 < len(shown) < 50
    assert f"Showing 1-{len(shown)} of 50" in text.splitlines()[0]
    assert text.endswith(f"offset={len(shown)})`")
    rest = await call(**argument, limit=50, offset=len(shown))
    assert rest.split("title\n", 1)[1].startswith(f"{list(rows)[len(shown)]} | ")
