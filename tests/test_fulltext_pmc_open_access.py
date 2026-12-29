"""PMC's Open Access files are read first; whatever goes wrong there leads on to the next source."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from pubmed_search.application.fulltext import FulltextRequest, FulltextService
from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
from pubmed_search.infrastructure.sources.figure_client import FigureClient
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.infrastructure.sources.ncbi_pmc import NCBIPMCClient
from pubmed_search.infrastructure.sources.pmc_oa_storage import PMCOpenAccessClient
from pubmed_search.shared.async_utils import RateLimitPolicy
from tests.fixtures.pmc_jats import (
    PMC_EFETCH_FRONT_MATTER_ONLY_COMMENT,
    PMC_EFETCH_FULL_BODY,
)
from tests.fixtures.pmc_live_shapes import pmc_oa_listing

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

PMCID = "PMC7096777"
LISTING = pmc_oa_listing(
    f"{PMCID}.",
    f"{PMCID}.1/{PMCID}.1.xml",
    f"{PMCID}.10/{PMCID}.10.xml",
    f"{PMCID}.10/{PMCID}.10.pdf",
    f"{PMCID}.10/supplement.xml",
    f"{PMCID}.2/{PMCID}.2.xml",
)
_FILES = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1"


@asynccontextmanager
async def _client(client: Any, handler: Callable[[httpx.Request], httpx.Response]) -> AsyncIterator[Any]:
    await client.close()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        yield client
    finally:
        await client.close()


async def _read(
    listing: httpx.Response,
    xml: httpx.Response | None = None,
    *,
    efetch: str = PMC_EFETCH_FULL_BODY,
    europe_pmc: str | None = None,
) -> tuple[Any, list[str]]:
    """Read one article with real NCBI clients; also returns the bucket addresses that were asked."""
    asked: list[str] = []

    def bucket(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return listing if request.url.query else xml or httpx.Response(404)

    provider = MagicMock()
    provider.get_fulltext_xml = AsyncMock(return_value=europe_pmc)
    provider.parse_fulltext_xml = lambda text: parse_jats_article(text, source="Europe PMC")
    async with (
        _client(PMCOpenAccessClient(), bucket) as files,
        _client(NCBIPMCClient(email="fixture@example.org"), lambda _: httpx.Response(200, text=efetch)) as ncbi,
    ):
        files._MAX_RETRIES = 0
        service = FulltextService(
            europe_pmc_client_factory=lambda: provider,
            unpaywall_client_factory=AsyncMock,
            core_client_factory=AsyncMock,
            downloader_factory=MagicMock(side_effect=AssertionError("PMC has the text")),
            pmc_files_client_factory=lambda: files,
            ncbi_pmc_client_factory=lambda: ncbi,
            structured_hedge_seconds=30,
        )
        result = await service.retrieve(FulltextRequest(pmcid=PMCID, include_pdf_links=False))
    return result, asked


async def test_the_newest_version_is_read_and_no_other_source_is_asked() -> None:
    result, asked = await _read(httpx.Response(200, text=LISTING), httpx.Response(200, text=PMC_EFETCH_FULL_BODY))

    assert asked[1:] == [f"https://pmc-oa-opendata.s3.amazonaws.com/{PMCID}.10/{PMCID}.10.xml"]
    assert result.sources_tried == result.sources_completed == ["pmc_open_access"]
    assert (result.fulltext_source_name, result.fulltext_provenance) == ("PMC Open Access files", "direct")
    assert "11/100 patients versus 9/101" in result.fulltext_content
    assert result.reference_count == 1 and result.coverage_status == "complete"
    # Named by the article itself: only the PMCID was asked for.
    assert (result.pmid, result.doi) == ("12345678", "10.1000/smoke")


async def test_an_article_that_is_not_among_the_files_is_read_from_e_utilities() -> None:
    """Many scans and articles outside the Open Access subset are in PMC only."""
    result, asked = await _read(httpx.Response(200, text=pmc_oa_listing(f"{PMCID}.")))

    assert len(asked) == 1
    assert result.fulltext_source_name == "NCBI PMC (E-utilities)"
    assert [(notice.source, notice.code) for notice in result.source_notices] == [("pmc_open_access", "no_body")]
    assert result.source_errors == [] and result.coverage_status == "complete"


async def test_front_matter_only_at_ncbi_leads_to_the_copy_of_europe_pmc() -> None:
    result, _ = await _read(
        httpx.Response(200, text=LISTING),
        httpx.Response(200, text=PMC_EFETCH_FRONT_MATTER_ONLY_COMMENT),
        efetch=PMC_EFETCH_FRONT_MATTER_ONLY_COMMENT,
        europe_pmc=PMC_EFETCH_FULL_BODY,
    )

    assert result.sources_tried == ["pmc_open_access", "ncbi_pmc", "europe_pmc"]
    assert (result.fulltext_source_name, result.fulltext_provenance) == ("Europe PMC", "indirect")
    assert {(notice.source, notice.code) for notice in result.source_notices} >= {
        ("pmc_open_access", "front_matter_only"),
        ("ncbi_pmc", "front_matter_only"),
    }


@pytest.mark.parametrize(
    ("listing", "xml", "code"),
    [
        pytest.param(httpx.Response(503), None, "upstream_retries_exhausted", id="outage"),
        pytest.param(httpx.Response(200, text="<html>Sign in</html>"), None, "invalid_response", id="not-a-listing"),
        pytest.param(
            httpx.Response(200, text=LISTING.replace(">false<", ">true<")), None, "invalid_response", id="part"
        ),
        pytest.param(httpx.Response(200, text=LISTING), httpx.Response(404), None, id="listed-file-is-missing"),
        pytest.param(
            httpx.Response(200, text=LISTING), httpx.Response(200, text="<Error/>"), "invalid_response", id="no-article"
        ),
    ],
)
async def test_a_failure_of_the_files_is_named_and_never_means_no_text(
    listing: httpx.Response, xml: httpx.Response | None, code: str | None
) -> None:
    result, _ = await _read(listing, xml)

    assert result.fulltext_source_name == "NCBI PMC (E-utilities)"
    [error] = result.source_errors
    assert error.source == "pmc_open_access" and (code is None or error.code == code)
    assert "pmc_open_access" not in {notice.source for notice in result.source_notices}
    assert result.coverage_status == "partial"


async def test_every_client_shares_one_pace_for_the_article_files_of_europe_pmc() -> None:
    """At most 3 requests a second and 80 a minute for fullTextXML and supplementaryFiles, whoever asks."""
    clients = (EuropePMCClient(), FigureClient())
    try:
        paces = {
            client._execution_policy_for(f"{_FILES}/{name}").rate_limit
            for client in clients
            for name in ("fullTextXML", "supplementaryFiles")
        }
        slots = {client._execution_policy_for(f"{_FILES}/fullTextXML").concurrency_name for client in clients}
        search = clients[0]._execution_policy_for("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=x")
    finally:
        await asyncio.gather(*(client.close() for client in clients))

    [pace] = paces
    assert isinstance(pace, RateLimitPolicy) and pace.rate == 1  # no burst
    assert 60 / pace.per + 1 <= 80 and 1 / pace.per <= 3
    assert len(slots) == 1
    # A search neither waits for the files nor uses up their budget.
    assert search.rate_limit is not None and search.rate_limit.name != pace.name
    assert search.concurrency_name not in slots


@pytest.mark.paced
async def test_the_pace_holds_across_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.infrastructure.sources import europe_pmc_files

    monkeypatch.setattr(europe_pmc_files, "SECONDS_BETWEEN_REQUESTS", 0.1)
    monkeypatch.setattr(europe_pmc_files, "_BUDGET", "source:test article files")
    asked: list[float] = []

    def handler(_: httpx.Request) -> httpx.Response:
        asked.append(asyncio.get_running_loop().time())
        return httpx.Response(200, text=PMC_EFETCH_FULL_BODY)

    async def read(client: Any) -> None:
        await client._make_request(f"{_FILES}/fullTextXML", expect_json=False)

    async with _client(EuropePMCClient(), handler) as reader, _client(FigureClient(), handler) as figures:
        await asyncio.gather(*map(read, (reader, figures) * 2))
    # The first is sent at once, the other three one after the other.
    assert len(asked) == 4 and asked[-1] - asked[0] >= 0.29
