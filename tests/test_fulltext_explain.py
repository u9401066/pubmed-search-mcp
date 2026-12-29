"""What a reader is told when there is no text, or when the text is another version than the PubMed record."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pubmed_search.application.fulltext import FulltextRequest, FulltextService
from pubmed_search.application.fulltext.coverage import (
    LINK_NOT_OPENED,
    PDF_PREVIEW,
    PDF_READER_MISSING,
    PDF_WITHOUT_TEXT,
    FulltextSkippedSource,
    FulltextSourceError,
    make_notice,
)
from pubmed_search.application.fulltext.explain import (
    best_links,
    main_reason,
    needs_a_browser,
    temporary_failures,
    version_note,
    why_no_text,
)
from pubmed_search.application.fulltext.retry import SecondAttempts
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
        "refused by a.example (HTTP 403), pmc_html (HTTP 403)",
        "request failed: b.example, c.example (Download timeout)",
        "no answer within 60 s, not waited for: crossref, d.example, zenodo",
        "rate limited, retry later: semantic_scholar",
        "no copy at core, doaj, europe_pmc, unpaywall",
    ]
    assert why_no_text(FulltextServiceResult()) == []


def test_a_proxy_that_keeps_the_links_unread_is_named_first_and_only_with_links() -> None:
    result = FulltextServiceResult(
        sources_without_copy=["core"],
        failed_links=[("https://a.example/x.pdf", LINK_NOT_OPENED), ("https://b.example/x.pdf", "HTTP 403")],
    )
    first, second, third = why_no_text(result, behind_proxy=True)
    assert "PUBMED_TRUST_OUTBOUND_PROXY=true: a.example" in first
    assert (second, third) == ("refused by b.example (HTTP 403)", "no copy at core")
    assert "PROXY" not in "".join(why_no_text(result))
    assert why_no_text(FulltextServiceResult(sources_without_copy=["core"]), behind_proxy=True) == ["no copy at core"]


def test_the_links_most_likely_to_open_come_first() -> None:
    def link(name: str, access: str = "unknown", kind: str = "pdf") -> dict[str, str]:
        return {"url": f"https://{name}.example/x", "access": access, "type": kind}

    result = FulltextServiceResult(
        pdf_links=[link("refused", "gold"), link("page", kind="landing_page"), link("pdf"), link("free", "green")],
        # The connection failed here; that says nothing about the reader's browser.
        failed_links=[("https://refused.example/x", "HTTP 403"), ("https://free.example/x", LINK_NOT_OPENED)],
    )
    assert [item["url"][8:].partition(".")[0] for item in best_links(result)] == ["free", "pdf", "page", "refused"]


def test_an_abstract_page_and_an_unread_pdf_are_named_with_what_to_do() -> None:
    result = FulltextServiceResult(
        doi="10.1234/x",
        sources_tried=["institutional", "pdf_retrieval_fallback"],
        sources_without_copy=["institutional"],
        source_notices=[make_notice("institutional", "abstract_page_only")],
        failed_links=[("https://a.example/x.pdf", PDF_READER_MISSING), ("https://b.example/x.pdf", PDF_WITHOUT_TEXT)],
    )
    assert why_no_text(result) == [
        "the publisher's page shows only an abstract or a preview: https://doi.org/10.1234/x",
        "a PDF was found, but pypdfium2, which reads PDFs, is missing or has no build for this system: a.example",
        "the PDF has no text, as a scan has none: b.example",
    ]
    result.source_notices = [make_notice("institutional", "publisher_page_undecided")]
    result.failed_links = [("https://a.example/x.pdf", PDF_PREVIEW)]
    assert why_no_text(result) == [
        "could not tell whether the publisher's page holds the whole article; open it to see: "
        "https://doi.org/10.1234/x",
        "the PDF is only a preview, the first pages of the article: a.example",
    ]


def test_a_source_that_failed_is_not_also_without_a_copy() -> None:
    result = FulltextServiceResult(
        sources_tried=["core"],
        sources_without_copy=["core"],
        source_errors=[FulltextSourceError("core", "rate_limited")],
    )
    assert why_no_text(result) == ["rate limited, retry later: core"]


def test_a_failure_of_the_moment_comes_first_unless_pmc_has_decided() -> None:
    def result(**facts: Any) -> FulltextServiceResult:
        errors = [FulltextSourceError("ncbi_pmc", "rate_limited"), FulltextSourceError("europe_pmc", "timeout")]
        return FulltextServiceResult(
            pmcid="PMC1",
            sources_tried=["europe_pmc", "ncbi_pmc"],
            source_errors=errors,
            failed_links=[("https://a.example/x.pdf", PDF_READER_MISSING)],
            **facts,
        )

    first, second = why_no_text(result())
    assert first == "temporary failure, ask again: ncbi_pmc rate limited, europe_pmc did not answer in time"
    assert "pypdfium2" in second
    # Asking again does not end an embargo.
    embargo = result(pmc_embargo_until="2027-01-01")
    assert temporary_failures(embargo) == {}
    assert main_reason(embargo) == why_no_text(embargo)[0] == "in PMC from 2027-01-01 (embargo)"
    # A server error of Europe PMC is how it answers for articles that it does not offer.
    refused = FulltextServiceResult(
        pmcid="PMC1",
        sources_tried=["europe_pmc"],
        source_errors=[FulltextSourceError("europe_pmc", "upstream_retries_exhausted", status_code=503)],
    )
    assert temporary_failures(refused) == {}


@pytest.mark.parametrize(
    ("code", "how"), [("rate_limited", "wait a few minutes"), ("timeout", "did not answer in time")]
)
def test_a_page_of_pmc_that_was_not_shown_is_no_refusal_of_the_publisher(code: Any, how: str) -> None:
    """PMC6530900: the XML is withheld, the page gave a browser check, and half a minute later the whole article."""

    def result(*codes: str) -> FulltextServiceResult:
        return FulltextServiceResult(
            pmcid="PMC1",
            sources_tried=["europe_pmc", "ncbi_pmc", "pmc_html"],
            source_notices=[make_notice("ncbi_pmc", notice) for notice in codes],  # type: ignore[arg-type]
            source_errors=[FulltextSourceError("pmc_html", code), FulltextSourceError("europe_pmc", "timeout")],
            failed_links=[("https://a.example/x.pdf", LINK_NOT_OPENED)],
        )

    withheld = result("front_matter_only")
    assert list(temporary_failures(withheld)) == ["pmc_html"]
    first, *others = why_no_text(withheld, behind_proxy=True)
    assert first.startswith("temporary failure, ask again: pmc_html") and how in first
    assert not any("the publisher does not allow" in reason or "PROXY" in reason for reason in others)
    # What PMC has only as a PDF is not on its page either.
    assert temporary_failures(result("front_matter_only", "pdf_only")) == {}


def test_a_browser_check_sends_the_reader_to_a_browser_and_not_to_the_same_command() -> None:
    """In some networks PMC asks every script for a check, for days: running the command again never helps there."""
    check = FulltextSourceError("pmc_html", "browser_check", retry_after=300)
    tried = ["ncbi_pmc", "pmc_html"]

    refused = FulltextServiceResult(
        pmcid="PMC1",
        sources_tried=tried,
        source_notices=[make_notice("ncbi_pmc", "front_matter_only")],
        source_errors=[check],
    )

    assert needs_a_browser(refused)
    first = why_no_text(refused)[0]
    assert "browser check" in first and "temporary failure" not in first
    # While PMC's own XML failed for the moment as well, asking again is the better step.
    xml_failed = FulltextServiceResult(
        pmcid="PMC1", sources_tried=tried, source_errors=[check, FulltextSourceError("ncbi_pmc", "timeout")]
    )
    assert not needs_a_browser(xml_failed)
    assert "ask again" in why_no_text(xml_failed)[0]


async def test_a_second_attempt_waits_as_long_as_asked_and_not_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    async def read() -> str:
        return "text"

    def limited(retry_after: float | None) -> FulltextServiceResult:
        error = FulltextSourceError("ncbi_pmc", "rate_limited", retry_after=retry_after)
        return FulltextServiceResult(pmcid="PMC1", sources_tried=["ncbi_pmc"], source_errors=[error])

    monkeypatch.setattr("pubmed_search.application.fulltext.retry.asyncio.sleep", sleep)
    attempts = SecondAttempts()
    assert [await attempts.after(limited(wait), read) for wait in (8.0, None, 600.0)] == ["text", "text", None]
    assert pauses == [9.0, 31.0]
    assert await attempts.after(FulltextServiceResult(pmcid="PMC1"), read) is None

    times = iter([0.0, 61.0])
    assert await SecondAttempts(clock=lambda: next(times)).after(limited(8.0), read) is None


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


def test_the_legal_note_of_a_plan_is_said_once() -> None:
    from pubmed_search.presentation.mcp_server.tools import europe_pmc

    plan = [{"order": order, "step": "read", "why": "why", "legal": "Own copies only."} for order in (1, 2)]
    text = europe_pmc._format_fulltext_plan_markdown(plan)
    assert text.count("Own copies only.") == 1 and "- Step 1, 2: Own copies only." in text
