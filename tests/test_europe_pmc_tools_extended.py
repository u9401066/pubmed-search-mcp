"""
Extended tests for Europe PMC tools — additional coverage for get_fulltext paths.

Covers: identifier detection, Unpaywall source, CORE source, _format_sections,
_format_core_fulltext, output formatting, pdf_links dedup, extended_sources.

NOTE: search_europe_pmc, get_fulltext_xml, get_europe_pmc_citations are
      UNREGISTERED (commented-out @mcp.tool()). Only get_fulltext and
      get_text_mined_terms are registered.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from pubmed_search.infrastructure.sources.fulltext_download import FulltextResult, PDFLinkDiscoveryResult
from pubmed_search.presentation.mcp_server.tools.article_source import (
    DOISource,
    PMCIDSource,
    PMIDSource,
)
from pubmed_search.presentation.mcp_server.tools.europe_pmc import (
    register_europe_pmc_tools,
)


def _capture_tools(mcp):
    tools = {}
    mcp.tool = lambda: (
        lambda func: (
            tools.__setitem__(func.__name__, func),
            func,
        )[1]
    )
    register_europe_pmc_tools(mcp)
    return tools


def _empty_link_discovery() -> PDFLinkDiscoveryResult:
    return PDFLinkDiscoveryResult(
        attempted_sources=("test_source",),
        completed_sources=("test_source",),
    )


@pytest.fixture
def tools():
    return _capture_tools(MagicMock())


@pytest.fixture(autouse=True)
def hermetic_fulltext_fallbacks(monkeypatch):
    """Keep this unit-test module fail-closed against accidental live HTTP."""
    network_attempts: list[str] = []
    original_getaddrinfo = socket.getaddrinfo
    original_connect = socket.socket.connect

    def _is_loopback(host) -> bool:
        value = host.decode() if isinstance(host, bytes) else str(host)
        if value.lower() in {"localhost", "localhost.localdomain"}:
            return True
        try:
            address = ipaddress.ip_address(value.strip("[]"))
        except ValueError:
            return False
        return address.is_loopback or address.is_unspecified

    def _blocked_getaddrinfo(host, port, *args, **kwargs):
        if _is_loopback(host):
            return original_getaddrinfo(host, port, *args, **kwargs)
        network_attempts.append(f"dns:{host}:{port}")
        raise OSError(f"Unexpected DNS lookup in unit test: {host}:{port}")

    def _blocked_connect(sock, address):
        if not isinstance(address, tuple) or not address or _is_loopback(address[0]):
            return original_connect(sock, address)
        network_attempts.append(f"connect:{address}")
        raise OSError(f"Unexpected socket connection in unit test: {address}")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked_getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)
    # The NCBI PMC fallback and the PMC article page have dedicated boundary tests
    # (test_fulltext_pmc_fallback.py, test_fulltext_pmc_html.py).
    monkeypatch.setenv("PUBMED_FULLTEXT_NCBI_PMC_FALLBACK", "false")
    monkeypatch.setenv("PUBMED_FULLTEXT_PMC_HTML", "false")

    default_downloader = AsyncMock()
    default_downloader.get_fulltext.return_value = FulltextResult(
        link_discovery=_empty_link_discovery(),
        error="No PDF links found for this article",
    )
    default_downloader.close = AsyncMock()

    institutional_client = AsyncMock()
    institutional_client.get_fulltext_by_doi.return_value = MagicMock(success=False)

    with (
        patch(
            "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
            return_value=default_downloader,
        ),
        patch(
            "pubmed_search.infrastructure.sources.institutional_fulltext.InstitutionalFulltextClient",
            return_value=institutional_client,
        ),
    ):
        yield

    assert not network_attempts, "Unexpected live network attempts: " + ", ".join(network_attempts)


# ============================================================
# get_fulltext — identifier detection
# ============================================================


class TestGetFulltextIdentifiers:
    """Test explicit discriminated identifier routing in get_fulltext."""

    async def test_no_identifier(self, tools):
        with pytest.raises(TypeError, match="source"):
            await tools["get_fulltext"]()

    async def test_source_models_reject_integer_and_doi_url_inputs(self):
        with pytest.raises(ValidationError):
            PMIDSource(kind="pmid", value=123)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            DOISource(kind="doi", value="https://doi.org/10.1000/test?token=secret")

    async def test_pmc_id_detection(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        assert isinstance(result, str)

    async def test_doi_detection(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/jama.2024.1234"))
        assert isinstance(result, str)

    async def test_pmid_detection(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMIDSource(kind="pmid", value="12345678"))
        assert isinstance(result, str)

    async def test_doi_url_uses_shared_identifier_normalization(self):
        assert (
            DOISource(kind="doi", value="https://doi.org/10.1038/s41586-021-03819-2").value
            == "10.1038/s41586-021-03819-2"
        )
        with pytest.raises(ValidationError):
            DOISource(kind="doi", value="https://evil.example/10.1038/s41586-021-03819-2")

    async def test_short_pmid(self, tools):
        """Short digit-only identifier → treated as PMID."""
        mock_client = AsyncMock()
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMIDSource(kind="pmid", value="12345"))
        assert isinstance(result, str)


# ============================================================
# get_fulltext — Source 1: Europe PMC
# ============================================================


class TestGetFulltextEuropePMC:
    async def test_pmcid_with_xml(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml />"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "PMC Article",
                "sections": [
                    {"title": "Introduction", "content": "Intro text here"},
                    {"title": "Methods", "content": "Method description"},
                ],
                "abstract": "Article abstract",
                "references": [{"title": "Ref1"}, {"title": "Ref2"}],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        assert "PMC Article" in result
        assert "Introduction" in result
        assert "Methods" in result
        assert "References: 2" in result

    async def test_pmcid_no_xml(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC9999999"))
        assert isinstance(result, str)

    async def test_pmcid_exception(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.side_effect = RuntimeError("API down")
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC1234567"))
        assert isinstance(result, str)

    async def test_source_outage_is_partial_coverage_not_no_results(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.side_effect = RuntimeError("api_key=super-secret")
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            markdown = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC1234567"))
            structured = json.loads(
                await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC1234567"), output_format="json")
            )

        assert "This does not show that none exists; no answer from: europe" in markdown
        assert "No results found" not in markdown
        assert "super-secret" not in markdown
        assert structured["coverage_status"] == "partial"
        assert structured["sources_tried"] == ["europe_pmc", "pdf_retrieval_fallback", "test_source"]
        assert structured["sources_completed"] == ["test_source", "pdf_retrieval_fallback"]
        assert structured["source_errors"][0]["source"] == "europe_pmc"
        assert "super-secret" not in json.dumps(structured)


# ============================================================
# get_fulltext — Source 2: Unpaywall
# ============================================================


class TestGetFulltextUnpaywall:
    async def test_unpaywall_oa_with_pdf(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/test",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "title": "OA Article",
            "oa_status": "gold",
            "best_oa_location": {
                "url_for_pdf": "https://example.com/paper.pdf",
                "host_type": "publisher",
                "version": "publishedVersion",
                "license": "CC BY 4.0",
            },
            "oa_locations": [],
        }

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/test"))
        assert "example.com/paper.pdf" in result
        assert "(gold)" in result

    async def test_unpaywall_oa_landing_page_only(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/test2",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "oa_status": "green",
            "best_oa_location": {
                "url": "https://repo.example.com/landing",
                "host_type": "repository",
            },
            "oa_locations": [],
        }

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/test2"))
        assert "repo.example.com" in result

    async def test_unpaywall_with_alt_locations(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/test3",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        best_loc = {
            "url_for_pdf": "https://publisher.com/pdf",
            "host_type": "publisher",
        }
        alt_loc = {
            "url_for_pdf": "https://repo.com/alternate.pdf",
            "host_type": "repository",
            "version": "acceptedVersion",
        }
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "oa_status": "hybrid",
            "best_oa_location": best_loc,
            "oa_locations": [best_loc, alt_loc],
        }

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/test3"))
        assert "publisher.com" in result
        assert "repo.com" in result

    async def test_unpaywall_not_oa(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/closed",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {"is_oa": False}

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/closed"))
        assert isinstance(result, str)

    async def test_unpaywall_exception(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/error",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                side_effect=RuntimeError("API down"),
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=AsyncMock(search=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1001/error"))
        assert isinstance(result, str)


# ============================================================
# get_fulltext — Source 3: CORE
# ============================================================


class TestGetFulltextCORE:
    async def test_core_fulltext_available(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None

        mock_core = AsyncMock()
        mock_core.search.return_value = {
            "results": [
                {
                    "full_text": "Full text from CORE source",
                    "download_url": "https://core.ac.uk/pdf/123.pdf",
                    "title": "CORE Article",
                    "source_fulltext_urls": [
                        "https://repo1.org/ft",
                        "https://repo2.org/ft",
                    ],
                }
            ]
        }

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=mock_core,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/core-test"))
        assert "CORE" in result or "core.ac.uk" in result

    async def test_core_no_fulltext(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None

        mock_core = AsyncMock()
        mock_core.search.return_value = {
            "results": [
                {
                    "title": "No FT Paper",
                    "download_url": "https://core.ac.uk/pdf/456.pdf",
                }
            ]
        }

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=mock_core,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/core-notext"))
        assert "core.ac.uk" in result

    async def test_core_exception(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/core-err",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                side_effect=RuntimeError("CORE down"),
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/core-err"))
        assert isinstance(result, str)


# ============================================================
# get_fulltext — section filtering
# ============================================================


class TestGetFulltextSections:
    async def test_filter_specific_sections(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test",
                "sections": [
                    {"title": "Introduction", "content": "Intro text"},
                    {"title": "Methods", "content": "Methods text"},
                    {"title": "Results", "content": "Results text"},
                    {"title": "Discussion", "content": "Discussion text"},
                ],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC123"), sections="introduction,methods"
            )
        assert "Introduction" in result or "Intro text" in result
        assert "Methods" in result or "Methods text" in result
        # Discussion should be filtered out
        assert "Discussion text" not in result

    async def test_a_long_section_is_returned_whole(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test",
                "sections": [
                    {"title": "Results", "content": "X" * 7000},
                ],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC123"))
        assert "X" * 7000 in result
        assert "Not in this reply" not in result

    async def test_no_matching_sections_reports_available_body_without_abstract(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test",
                "sections": [
                    {"title": "Introduction", "content": "Intro"},
                ],
                "abstract": "Abstract text fallback",
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC123"), sections="conclusion"
            )
        assert "Abstract text fallback" not in result
        assert "Requested sections not found" in result
        assert "**Available:** Abstract; Introduction" in result


# ============================================================
# get_fulltext — no results
# ============================================================


class TestGetFulltextNoResults:
    async def test_all_sources_fail(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None

        mock_core = AsyncMock()
        mock_core.search.return_value = None

        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/nothing",
            link_discovery=_empty_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=mock_core,
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/nothing"))
        assert "no results" in result.lower() or "not" in result.lower()


# ============================================================
# get_text_mined_terms
# ============================================================


class TestGetTextMinedTerms:
    async def test_success(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1", "count": 15},
            {"semantic_type": "CHEMICAL", "term": "Propofol", "count": 5},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="12345678"))
        assert isinstance(result, str)
        assert "GENE_PROTEIN" in result or "CHEMICAL" in result

    async def test_no_identifier(self, tools):
        with pytest.raises(TypeError, match="source"):
            await tools["get_text_mined_terms"]()

    async def test_requires_strict_identifier_and_known_semantic_type(self, tools):
        with pytest.raises(ValidationError):
            PMIDSource(kind="pmid", value=123)  # type: ignore[arg-type]
        invalid_type = await tools["get_text_mined_terms"](
            source=PMIDSource(kind="pmid", value="123"), semantic_type="UNKNOWN"
        )

        assert "not a supported" in invalid_type

    async def test_source_exception_is_sanitized_and_not_no_data(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.side_effect = RuntimeError("api_key=super-secret")
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="123"))

        assert "source unavailable" in result
        assert "No results" not in result
        assert "super-secret" not in result
