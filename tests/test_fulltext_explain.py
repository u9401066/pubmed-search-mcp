"""What a reader is told when there is no text, or when the text is another version than the PubMed record."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pubmed_search.application.fulltext import FulltextRequest, FulltextService
from pubmed_search.application.fulltext.coverage import FulltextSkippedSource, FulltextSourceError, make_notice
from pubmed_search.application.fulltext.explain import version_note, why_no_text
from pubmed_search.application.fulltext.service import FulltextServiceResult
from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
from pubmed_search.infrastructure.sources.table_text import TableCell, table_row_lines

RECORD = {"title": "Dexamethasone in Hospitalized Patients with Covid-19.", "year": "2021", "volume": "384"}


def test_absent_refused_failed_and_unasked_are_told_apart() -> None:
    result = FulltextServiceResult(
        deadline_seconds=60.0,
        sources_tried=["crossref", "pmc_html", "semantic_scholar", "doaj", "ncbi_pmc", "europe_pmc"],
        sources_without_copy=["unpaywall", "core"],
        sources_completed=["doaj"],
        source_notices=[make_notice("ncbi_pmc", "front_matter_only"), make_notice("europe_pmc", "no_body")],
        source_errors=[
            FulltextSourceError("crossref", "timeout"),
            FulltextSourceError("pmc_html", "upstream_http_error", status_code=403),
            FulltextSourceError("semantic_scholar", "rate_limited", status_code=429),
            FulltextSourceError("doaj", "upstream_http_error", status_code=404),
        ],
        failed_links=[
            ("https://a.example/x.pdf", "HTTP 403"),
            ("https://b.example/x.pdf", "Download timeout"),
            ("https://c.example/x.pdf", "Download timeout"),
            ("https://d.example/x.pdf", "not reached in time"),
        ],
        sources_skipped=[FulltextSkippedSource("zenodo")],
    )
    assert why_no_text(result) == [
        "the publisher does not allow text download from PMC",
        "no copy at core, doaj, europe_pmc, unpaywall",
        "refused by a.example (HTTP 403), pmc_html",
        "rate limited, retry later: semantic_scholar",
        "request failed: b.example, c.example (Download timeout), crossref",
        "not answered within 60 s: d.example, zenodo",
    ]
    assert why_no_text(FulltextServiceResult()) == []


def test_a_source_that_failed_is_not_also_without_a_copy() -> None:
    result = FulltextServiceResult(
        sources_tried=["core"],
        sources_without_copy=["core"],
        source_errors=[FulltextSourceError("core", "rate_limited")],
    )
    assert why_no_text(result) == ["rate limited, retry later: core"]


@pytest.mark.parametrize(
    ("text_title", "changes", "says"),
    [
        ("Dexamethasone in Hospitalized Patients with Covid-19 — Preliminary Report", {}, "earlier version"),
        ("Remdesivir for the Treatment of Covid-19 — Preliminary Report", {}, "earlier version"),
        ("Low-dose colchicine after myocardial infarction", {}, "another title"),
        ("DEXAMETHASONE in hospitalised patients with COVID-19", {}, ""),
        ("Dexamethasone in Hospitalized Patients", {}, ""),
        ("Dexamethasone in Hospitalized Patients with Covid-19", {"title": f"RETRACTED: {RECORD['title']}"}, ""),
        ("Interim Results of a Trial", {"title": "Interim results of a trial."}, ""),
        ("Dexamethason bei Covid-19", {"title": "[Steroids in hospital patients]."}, ""),
        (None, {}, ""),
        ("Anything", {"title": ""}, ""),
    ],
)
def test_the_version_is_judged_from_the_titles(text_title: str | None, changes: dict[str, Any], says: str) -> None:
    note = version_note(text_title, RECORD | changes)
    assert (says in note and "(2021;384)" in note) if says else note == ""


@pytest.mark.parametrize(("kind", "says"), [("pmid", "earlier version"), ("pmcid", "calls itself")])
async def test_the_service_and_the_tool_text_name_an_earlier_version(kind: str, says: str) -> None:
    from pubmed_search.presentation.mcp_server.tools.europe_pmc import _format_body_header_markdown

    client = AsyncMock()
    client.get_article.return_value = RECORD | {"pmid": "32678530", "pmc_id": "PMC7383595"}
    client.get_fulltext_xml.return_value = (
        "<article><front><article-meta><title-group><article-title>Dexamethasone in Hospitalized Patients with "
        "Covid-19 \u2014 Preliminary Report</article-title></title-group></article-meta></front>"
        "<body><sec><title>Results</title><p>It worked.</p></sec></body></article>"
    )
    client.parse_fulltext_xml = MagicMock(side_effect=EuropePMCClient().parse_fulltext_xml)
    service = FulltextService(
        europe_pmc_client_factory=lambda: client,
        unpaywall_client_factory=AsyncMock,
        core_client_factory=AsyncMock,
        downloader_factory=AsyncMock,
    )
    identifier = {"pmid": "32678530", "pmcid": "PMC7383595"}[kind]
    result = await service.retrieve(FulltextRequest(**{kind: identifier}, include_pdf_links=False))
    (notice,) = [item for item in result.source_notices if item.code == "other_version"]
    assert says in notice.message
    assert "Preliminary Report" in _format_body_header_markdown(result, [], [])


def test_the_mark_for_a_covered_column_is_explained_only_where_it_stands() -> None:
    from pubmed_search.presentation.mcp_server.tools.europe_pmc import _format_body_header_markdown

    heading = TableCell("Drug, no. (%)", "2", heading=True)
    marked, plain = ("\n".join(table_row_lines([[TableCell("Death"), *cells]])) for cells in ([heading], []))
    result = FulltextServiceResult(fulltext_content=f"Table 1\n{marked}")
    assert "\u2190 = covered by the heading to its left" in _format_body_header_markdown(result, [], [])
    result = FulltextServiceResult(fulltext_content=f"A \u2190 B is a reaction.\n{plain}")
    assert "covered by" not in _format_body_header_markdown(result, [], [])
