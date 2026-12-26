"""Tests for Europe PMC MCP tools — get_fulltext, get_text_mined_terms, helpers."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
import toons

from pubmed_search.application.fulltext.coverage import PDF_WITHOUT_TEXT
from pubmed_search.application.session.manager import SessionManager
from pubmed_search.infrastructure.sources.crossref import CrossRefClient
from pubmed_search.infrastructure.sources.fulltext_download import (
    FulltextResult,
    PDFLink,
    PDFLinkDiscoveryResult,
    PDFSource,
)
from pubmed_search.presentation.mcp_server.tools._common import set_session_manager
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
    mcp.tool = lambda: lambda func: (tools.__setitem__(func.__name__, func), func)[1]
    register_europe_pmc_tools(mcp)
    return tools


def _link_discovery(*links: PDFLink) -> PDFLinkDiscoveryResult:
    return PDFLinkDiscoveryResult(
        links=links,
        attempted_sources=("test_source",),
        completed_sources=("test_source",),
    )


@pytest.fixture
def tools():
    return _capture_tools(MagicMock())


@pytest.fixture
def empty_fulltext_downloader():
    """Keep tool fallback tests hermetic while proving the downloader branch runs."""
    downloader = AsyncMock()
    downloader.get_fulltext.return_value = FulltextResult(
        link_discovery=_link_discovery(),
        error="No PDF links found for this article",
    )
    downloader.close = AsyncMock()
    with patch(
        "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
        return_value=downloader,
    ):
        yield downloader


@pytest.fixture(autouse=True)
def _disable_live_institutional_fetch(monkeypatch):
    """Keep unit tests hermetic; direct DOI and NCBI PMC retrieval have dedicated adapter tests."""
    monkeypatch.setenv("INSTITUTIONAL_DIRECT_FETCH", "false")
    monkeypatch.setenv("PUBMED_FULLTEXT_NCBI_PMC_FALLBACK", "false")
    monkeypatch.setenv("PUBMED_FULLTEXT_PMC_HTML", "false")


# ============================================================
# get_fulltext
# ============================================================


class TestGetFulltext:
    @pytest.mark.parametrize("output_format", ["json", "toon", "markdown"])
    async def test_missing_sections_report_available_titles_and_support_one_repaired_read(self, tools, output_format):
        provider = MagicMock()
        provider.get_fulltext_xml = AsyncMock(return_value="<article/>")
        provider.parse_fulltext_xml.return_value = {
            "title": "Evidence",
            "abstract": "Abstract must not replace missing evidence",
            "sections": [{"title": "Methods", "content": "Actual body evidence"}],
        }
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client", return_value=provider
        ):
            missing = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC7096777"),
                sections="discussion",
                include_pdf_links=False,
                output_format=output_format,
            )
            assert "Abstract must not" not in missing
            assert "Methods" in missing
            if output_format != "markdown":
                payload = json.loads(missing) if output_format == "json" else toons.loads(missing)
                assert payload["fulltext_available"] is False
                assert payload["section_selection"]["status"] == "not_found"
                assert payload["section_selection"]["unmatched"] == ["discussion"]
                assert payload["next_tools"][0]["tool"] == "get_fulltext"
            else:
                assert "Requested sections not found" in missing
                assert "Structured fulltext not available" not in missing
            corrected = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC7096777"),
                sections="methods",
                include_pdf_links=False,
                output_format=output_format,
            )
            assert "Actual body evidence" in corrected
            provider.get_fulltext_xml.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_identifier(self, tools):
        with pytest.raises(TypeError, match="source"):
            await tools["get_fulltext"]()

    @pytest.mark.asyncio
    async def test_pmcid_success(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
                "abstract": "An abstract",
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        assert "Test Article" in result
        assert "Introduction" in result

    @pytest.mark.asyncio
    async def test_pmcid_no_xml(self, tools, empty_fulltext_downloader):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC9999999"))
        empty_fulltext_downloader.get_fulltext.assert_awaited_once()
        # Should still succeed if unpaywall / core have nothing either
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_doi_unpaywall_success(self, tools):
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "title": "OA Paper",
            "oa_status": "gold",
            "best_oa_location": {
                "url_for_pdf": "https://example.com/paper.pdf",
                "host_type": "publisher",
                "version": "publishedVersion",
                "license": "cc-by",
            },
            "oa_locations": [],
        }
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/test",
            link_discovery=_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        with (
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
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))
        assert "example.com/paper.pdf" in result

    @pytest.mark.asyncio
    async def test_doi_core_fallback(self, tools):
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {"is_oa": False}

        mock_core = AsyncMock()
        mock_core.search.return_value = {
            "results": [
                {
                    "title": "CORE Paper",
                    "full_text": "Full text content here",
                    "download_url": "https://core.ac.uk/download/pdf/123.pdf",
                }
            ]
        }
        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=mock_core,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))
        assert "Full text content" in result or "core.ac.uk" in result

    @pytest.mark.asyncio
    async def test_explicit_pmid_source(self, tools):
        """The discriminated source sends a PMID down the PMID path."""
        mock_client = AsyncMock()
        mock_client.get_article.return_value = None
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            pmid="12345678",
            link_discovery=_link_discovery(),
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ),
            patch(
                "pubmed_search.infrastructure.sources.fulltext_download.FulltextDownloader",
                return_value=mock_downloader,
            ),
        ):
            result = await tools["get_fulltext"](source=PMIDSource(kind="pmid", value="12345678"))

        mock_client.get_article.assert_awaited_once_with("MED", "12345678", result_type="core")
        mock_downloader.get_fulltext.assert_awaited_once()
        assert mock_downloader.get_fulltext.await_args.kwargs["pmid"] == "12345678"
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_explicit_doi_source(self, tools, empty_fulltext_downloader):
        """The discriminated source sends a DOI down the DOI path."""
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {"is_oa": False}
        with (
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=MagicMock(search=AsyncMock(return_value={"results": []})),
            ),
            patch(
                "pubmed_search.infrastructure.sources.ncbi_pmc.get_ncbi_pmc_client",
                return_value=MagicMock(find_article_ids=AsyncMock(return_value=None)),
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_unpaywall_client",
                return_value=mock_unpaywall,
            ),
            patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_core_client",
                return_value=MagicMock(search=AsyncMock(return_value={"results": []})),
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1038/s41586-021-03819-2"))
        empty_fulltext_downloader.get_fulltext.assert_awaited_once()
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_explicit_pmcid_source(self, tools, empty_fulltext_downloader):
        """The discriminated source sends a PMCID down the PMC path."""
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        empty_fulltext_downloader.get_fulltext.assert_awaited_once()
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_sections_filter(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Filtered",
                "sections": [
                    {"title": "Introduction", "content": "Intro text"},
                    {"title": "Methods", "content": "Methods text"},
                    {"title": "Results", "content": "Results text"},
                ],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC7096777"), sections="introduction,results"
            )
        assert "Intro text" in result or "Results text" in result

    @pytest.mark.asyncio
    async def test_europe_pmc_exception(self, tools, empty_fulltext_downloader):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.side_effect = RuntimeError("API down")
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            # Should not crash, just log and continue to other sources
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        empty_fulltext_downloader.get_fulltext.assert_awaited_once()
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_no_results_at_all(self, tools, empty_fulltext_downloader):
        """When all sources fail, should return no results message."""
        mock_client = AsyncMock()
        mock_client.get_article.return_value = None
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMIDSource(kind="pmid", value="99999999"))
        mock_client.get_article.assert_awaited_once()
        empty_fulltext_downloader.get_fulltext.assert_awaited_once()
        assert "no" in result.lower() or "not" in result.lower()

    @pytest.mark.asyncio
    async def test_unpaywall_landing_page(self, tools):
        """Test unpaywall returning a landing page URL instead of PDF."""
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "oa_status": "green",
            "best_oa_location": {
                "url": "https://example.com/article",
                "host_type": "repository",
            },
            "oa_locations": [],
        }
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/test",
            link_discovery=_link_discovery(),
            text_content=None,
            error="No PDF links found for this article",
        )
        mock_downloader.close = AsyncMock()

        with (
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
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))
        assert "example.com/article" in result

    @pytest.mark.asyncio
    async def test_reports_progress_and_logs(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
            }
        )
        ctx = AsyncMock()
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"), ctx=ctx)
        assert "Test Article" in result
        assert ctx.report_progress.await_count >= 3
        assert ctx.log.await_count >= 1

    @pytest.mark.asyncio
    async def test_hanging_progress_callbacks_do_not_block(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
            }
        )

        async def _hang(*args, **kwargs):
            await asyncio.Event().wait()

        ctx = MagicMock()
        ctx.report_progress = AsyncMock(side_effect=_hang)
        ctx.log = AsyncMock(side_effect=_hang)

        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await asyncio.wait_for(
                tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"), ctx=ctx), timeout=1.0
            )

        assert "Test Article" in result

    @pytest.mark.asyncio
    async def test_progress_callbacks_that_ignore_cancellation_do_not_block(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Test Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
            }
        )

        cancellation_release = asyncio.Event()
        callback_deadline_reached = asyncio.Event()

        async def _ignore_cancel(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await cancellation_release.wait()

        async def _release_after_deadline() -> None:
            # Far beyond a busy machine's delays; a call that waits for the callbacks reaches it.
            await asyncio.sleep(20.0)
            callback_deadline_reached.set()
            cancellation_release.set()

        ctx = MagicMock()
        ctx.report_progress = AsyncMock(side_effect=_ignore_cancel)
        ctx.log = AsyncMock(side_effect=_ignore_cancel)

        deadline_task = asyncio.create_task(_release_after_deadline())
        try:
            with patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ):
                result = await asyncio.wait_for(
                    tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"), ctx=ctx),
                    timeout=30.0,
                )

            assert not callback_deadline_reached.is_set()
            assert "Test Article" in result
        finally:
            cancellation_release.set()
            deadline_task.cancel()
            try:
                await deadline_task
            except asyncio.CancelledError:
                pass

    @pytest.mark.asyncio
    async def test_json_contract(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Structured Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC7096777"), output_format="json"
            )

        parsed = json.loads(result)
        assert parsed["tool"] == "get_fulltext"
        assert parsed["fulltext_available"] is True
        assert parsed["content_sections"][0]["title"] == "Introduction"
        assert parsed["sources_tried"] == ["europe_pmc"]
        assert parsed["sources_completed"] == ["europe_pmc"]
        assert parsed["source_counts"]
        assert parsed["next_tools"]
        assert parsed["next_commands"]
        assert parsed["section_provenance"]["content"]["surfacing_source"] == "Europe PMC"

    @pytest.mark.asyncio
    async def test_json_contract_persists_artifact(self, tools, tmp_path):
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Persistent Fulltext",
                "sections": [{"title": "Introduction", "content": "Stored body"}],
            }
        )

        try:
            with patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ):
                result = await tools["get_fulltext"](
                    source=PMCIDSource(kind="pmcid", value="PMC7096777"), output_format="json"
                )
        finally:
            set_session_manager(None)

        parsed = json.loads(result)
        artifact = parsed["artifact"]
        assert artifact["read_via"].startswith("read_session(")
        assert "local_path" not in artifact
        stored_artifact = manager.list_artifacts(tool="get_fulltext")[0]
        stored = json.loads(Path(stored_artifact["local_path"]).read_text(encoding="utf-8"))
        assert stored["title"] == "Persistent Fulltext"

    @pytest.mark.asyncio
    async def test_json_contract_can_include_local_artifact_paths_for_local_workflows(
        self, tools, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS", "true")
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Local Artifact Paths",
                "sections": [{"title": "Introduction", "content": "Stored body"}],
            }
        )

        try:
            with patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ):
                result = await tools["get_fulltext"](
                    source=PMCIDSource(kind="pmcid", value="PMC7096777"), output_format="json"
                )
        finally:
            set_session_manager(None)

        parsed = json.loads(result)
        artifact = parsed["artifact"]
        assert Path(artifact["local_path"]).is_file()
        assert Path(artifact["manifest_path"]).is_file()

    @pytest.mark.asyncio
    async def test_pmid_json_resolves_doi_for_unpaywall_pdf(self, tools):
        mock_client = AsyncMock()
        mock_client.get_article.return_value = {
            "pmid": "41817525",
            "doi": "10.1001/jamanetworkopen.2026.1515",
            "title": "JAMA OA Paper.",
            "volume": "9",
        }

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {
            "is_oa": True,
            "title": "JAMA OA Paper",
            "oa_status": "gold",
            "best_oa_location": {
                "url_for_pdf": "https://jamanetwork.com/articlepdf/example.pdf",
                "host_type": "publisher",
                "version": "publishedVersion",
            },
            "oa_locations": [],
        }
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        crossref = CrossRefClient(email="fixture@example.org")
        crossref.get_work = AsyncMock(return_value={"title": ["JAMA OA Paper"], "volume": "9"})
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1001/jamanetworkopen.2026.1515",
            link_discovery=_link_discovery(),
            text_content=None,
            error="No extra PDF links found",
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
            patch("pubmed_search.infrastructure.sources.get_crossref_client", return_value=crossref),
        ):
            result = await tools["get_fulltext"](source=PMIDSource(kind="pmid", value="41817525"), output_format="json")

        parsed = json.loads(result)
        assert parsed["identifiers"]["pmid"] == "41817525"
        assert parsed["identifiers"]["doi"] == "10.1001/jamanetworkopen.2026.1515"
        assert parsed["pdf_links"][0]["url"] == "https://jamanetwork.com/articlepdf/example.pdf"

    @pytest.mark.asyncio
    async def test_extended_sources_extracts_institutional_pdf_text(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {"is_oa": False}

        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}

        mock_downloader = MagicMock()
        mock_downloader.get_fulltext = AsyncMock(
            return_value=FulltextResult(
                text_content="Institutional PDF text",
                link_discovery=_link_discovery(
                    PDFLink(
                        url="https://resolver.example.edu/openurl?id=1",
                        source=PDFSource.INSTITUTIONAL_RESOLVER,
                        access_type="subscription",
                        is_direct_pdf=False,
                    ),
                    PDFLink(
                        url="https://publisher.example.edu/paper.pdf",
                        source=PDFSource.INSTITUTIONAL_RESOLVER,
                        access_type="subscription",
                        is_direct_pdf=True,
                    ),
                ),
                source_used=PDFSource.INSTITUTIONAL_RESOLVER,
                content_type="pdf",
            )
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
            result = await tools["get_fulltext"](
                source=DOISource(kind="doi", value="10.1234/test"), extended_sources=True
            )

        mock_downloader.get_fulltext.assert_awaited_once_with(
            pmid=None,
            pmcid=None,
            doi="10.1234/test",
            strategy="extract_text",
            allow_browser_session=None,
            total_timeout=ANY,
            transfer_timeout=ANY,
        )
        assert "Institutional PDF text" in result
        assert "publisher.example.edu/paper.pdf" in result
        assert "Institutional" in result

    @pytest.mark.asyncio
    async def test_extended_sources_do_not_run_downloader_twice(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = None

        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = {"is_oa": False}

        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}

        mock_downloader = MagicMock()
        mock_downloader.get_fulltext = AsyncMock(
            return_value=FulltextResult(
                text_content=None,
                link_discovery=_link_discovery(
                    PDFLink(
                        url="https://publisher.example.edu/paper.pdf",
                        source=PDFSource.INSTITUTIONAL_RESOLVER,
                        access_type="subscription",
                        is_direct_pdf=True,
                    )
                ),
                source_used=PDFSource.INSTITUTIONAL_RESOLVER,
            )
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
            result = await tools["get_fulltext"](
                source=DOISource(kind="doi", value="10.1234/test"),
                extended_sources=True,
                allow_browser_session=True,
            )

        assert "publisher.example.edu/paper.pdf" in result
        mock_downloader.get_fulltext.assert_awaited_once_with(
            pmid=None,
            pmcid=None,
            doi="10.1234/test",
            strategy="extract_text",
            allow_browser_session=True,
            total_timeout=ANY,
            transfer_timeout=ANY,
        )

    @pytest.mark.asyncio
    async def test_browser_session_assisted_fetch(self, tools):
        mock_fulltext = FulltextResult(
            doi="10.1234/test",
            text_content="Institutional PDF extracted text",
            source_used=PDFSource.BROWSER_SESSION,
            retrieved_url="https://publisher.example/download.pdf",
            link_discovery=_link_discovery(
                PDFLink(
                    url="https://resolver.library.edu/openurl?doi=10.1234/test",
                    source=PDFSource.OPENURL,
                    access_type="institutional",
                    is_direct_pdf=False,
                )
            ),
        )
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = mock_fulltext
        mock_downloader.close = AsyncMock()
        mock_fetcher = MagicMock()
        mock_fetcher.is_enabled.return_value = True
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}

        with (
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
            patch(
                "pubmed_search.infrastructure.sources.browser_session.get_browser_session_fetcher",
                return_value=mock_fetcher,
            ),
        ):
            result = await tools["get_fulltext"](
                source=DOISource(kind="doi", value="10.1234/test"), allow_browser_session=True
            )

        assert "Browser-session broker fetched PDF" in result
        assert "Institutional PDF extracted text" in result

    @pytest.mark.asyncio
    async def test_browser_session_assisted_fetch_auto_mode(self, tools):
        mock_fulltext = FulltextResult(
            doi="10.1234/test",
            text_content="Institutional PDF extracted text",
            source_used=PDFSource.BROWSER_SESSION,
            retrieved_url="https://publisher.example/download.pdf",
            link_discovery=_link_discovery(
                PDFLink(
                    url="https://resolver.library.edu/openurl?doi=10.1234/test",
                    source=PDFSource.OPENURL,
                    access_type="institutional",
                    is_direct_pdf=False,
                )
            ),
        )
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = mock_fulltext
        mock_downloader.close = AsyncMock()
        mock_fetcher = MagicMock()
        mock_fetcher.is_auto_enabled.return_value = True
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}

        with (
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
            patch(
                "pubmed_search.infrastructure.sources.browser_session.get_browser_session_fetcher",
                return_value=mock_fetcher,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))

        assert "Browser-session broker fetched PDF" in result
        assert "Institutional PDF extracted text" in result
        mock_downloader.get_fulltext.assert_awaited_once()
        assert mock_downloader.get_fulltext.await_args.kwargs["allow_browser_session"] is None

    @pytest.mark.asyncio
    async def test_pdf_retrieval_fallback_runs_without_browser_session(self, tools):
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/test",
            text_content="Recovered from publisher PDF",
            source_used=PDFSource.CROSSREF,
            retrieved_url="https://publisher.example/paper.pdf",
            link_discovery=_link_discovery(
                PDFLink(
                    url="https://publisher.example/paper.pdf",
                    source=PDFSource.CROSSREF,
                )
            ),
        )
        mock_downloader.close = AsyncMock()
        mock_fetcher = MagicMock()
        mock_fetcher.is_auto_enabled.return_value = False

        with (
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
            patch(
                "pubmed_search.infrastructure.sources.browser_session.get_browser_session_fetcher",
                return_value=mock_fetcher,
            ),
        ):
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))

        assert "Recovered from publisher PDF" in result
        assert "PDF retrieval fallback extracted text via CrossRef" in result
        mock_downloader.get_fulltext.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pdf_retrieval_fallback_returns_and_persists_the_whole_text(self, tools, tmp_path):
        raw_text = "Recovered from publisher PDF " * 700
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/test",
            text_content=raw_text,
            source_used=PDFSource.CROSSREF,
            retrieved_url="https://publisher.example/paper.pdf",
            link_discovery=_link_discovery(
                PDFLink(url="https://publisher.example/paper.pdf", source=PDFSource.CROSSREF)
            ),
        )
        mock_downloader.close = AsyncMock()

        try:
            with (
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
                result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))
        finally:
            set_session_manager(None)

        assert raw_text.strip() in result
        artifact = manager.list_artifacts(tool="get_fulltext")[0]
        stored = manager.read_artifact(artifact["artifact_id"], max_chars=0)
        assert raw_text.strip() in stored["content"]

    @staticmethod
    async def _read_long_article(tools, **arguments):
        """Four sections of 4,000 characters, a short back-matter section, and a table in the last one."""
        table = "Table 1\nOutcomes\nArm | Events\nA | 11\nB | 9"
        sections = [
            {"title": title, "content": f"{title} text. " * (4_000 // len(f"{title} text. "))}
            for title in ("Introduction", "Methods", "Results", "Discussion")
        ]
        sections.append({"title": "Funding", "content": "Funding text."})
        sections[2] = {
            **sections[2],
            "content": f"{sections[2]['content']}\n\n{table}",
            "tables": [{"text": table, "header": ""}],
        }
        client = AsyncMock()
        client.get_fulltext_xml.return_value = "<xml/>"
        client.parse_fulltext_xml = MagicMock(
            return_value={"title": "Long", "abstract": "Short abstract.", "sections": sections}
        )
        with patch("pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client", return_value=client):
            return await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"), **arguments)

    @pytest.mark.asyncio
    async def test_a_reply_over_the_budget_names_what_is_missing_and_the_call_that_returns_it(self, tools, monkeypatch):
        monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "12000")
        result = await self._read_long_article(tools)

        assert len(result) <= 12_000
        title, _, heading, notice, *_ = result.split("\n")
        assert title == "# Long" and "Not in this reply" in heading
        assert notice.count("get_fulltext(") == 1 and result.count("Not in this reply") == 1
        assert 'sections="Introduction, Discussion")' in notice
        assert "read_session" not in result
        # The abstract, methods, results and their table stay, each complete.
        assert "\nArm | Events\nA | 11\nB | 9" in result
        assert result.count("Methods text.") == 4_000 // len("Methods text. ")
        assert "Discussion text." not in result

        rest = await self._read_long_article(tools, sections="Introduction, Discussion")
        assert "Not in this reply" not in rest
        assert all(f"{name} text." in rest for name in ("Introduction", "Discussion"))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("published", [True, False])
    async def test_partial_json_is_machine_readable_and_never_complete(self, tools, monkeypatch, tmp_path, published):
        from pubmed_search.presentation.mcp_server.tools import agent_output

        monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "14000")
        if not published:
            monkeypatch.setattr(agent_output, "_PUBLISHED_TOOLS", frozenset({"get_fulltext"}))
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        try:
            result = await self._read_long_article(tools, output_format="json")
        finally:
            set_session_manager(None)

        payload = json.loads(result)
        assert len(result) <= 14_000
        assert payload["status"] == "partial" and payload["content_truncated"] is True
        assert payload["coverage_status"] == "complete"
        shown = {row["title"] for row in payload["content_sections"]}
        assert "Results" in shown
        assert shown.isdisjoint(payload["omitted_sections"])
        assert shown | set(payload["omitted_sections"]) == {
            "Abstract", "Introduction", "Methods", "Results", "Results > Table 1", "Discussion", "Funding"
        }  # fmt: skip
        assert payload["read_omitted"][0].startswith('get_fulltext(source={"kind":"pmcid","value":"PMC7096777"}')
        assert ("read_session" in result) is published
        # The artifact always holds the whole article.
        artifact = manager.list_artifacts(tool="get_fulltext")[0]
        stored = json.loads(manager.read_artifact(artifact["artifact_id"], max_chars=0)["content"])
        assert stored["status"] == "complete" and len(stored["content_sections"]) == 7

    @pytest.mark.asyncio
    async def test_a_section_longer_than_one_reply_is_read_part_by_part(self, tools, monkeypatch):
        monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "6000")
        monkeypatch.setattr(
            "pubmed_search.presentation.mcp_server.tools.artifact_memory.tools_published", lambda *_: False
        )
        words = " ".join(f"w{index}" for index in range(2_000))
        client = AsyncMock()
        client.get_fulltext_xml.return_value = "<xml/>"
        client.parse_fulltext_xml = MagicMock(
            return_value={"title": "T", "sections": [{"title": "A", "content": words}]}
        )
        source = PMCIDSource(kind="pmcid", value="PMC7096777")
        read, request = [], None
        with patch("pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client", return_value=client):
            for _ in range(5):
                payload = json.loads(await tools["get_fulltext"](source=source, sections=request, output_format="json"))
                assert len(payload["content_sections"]) == 1
                read.append(payload["content_sections"][0]["content"])
                if not payload["omitted_sections"]:
                    break
                request = ", ".join(payload["omitted_sections"])
        assert " ".join(read) == words

    @pytest.mark.asyncio
    async def test_markdown_artifact_default_read_contains_untruncated_section_payload(self, tools, tmp_path):
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        tail_sentinel = "TAIL_SENTINEL_UNTRUNCATED"
        long_content = ("A" * 5200) + tail_sentinel
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Untruncated Artifact",
                "sections": [{"title": "Results", "content": long_content}],
            }
        )

        try:
            with patch(
                "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                return_value=mock_client,
            ):
                result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        finally:
            set_session_manager(None)

        assert tail_sentinel in result.replace("\\", "")
        artifact = manager.list_artifacts(tool="get_fulltext")[0]
        stored = manager.read_artifact(artifact["artifact_id"], max_chars=0)
        assert stored["file"]["name"] == "payload.json"
        assert tail_sentinel in stored["content"]

    @pytest.mark.asyncio
    async def test_markdown_artifact_format_failure_does_not_hide_fulltext(self, tools, tmp_path):
        manager = SessionManager(data_dir=str(tmp_path))
        set_session_manager(manager)
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Artifact Failure Article",
                "sections": [{"title": "Introduction", "content": "Still visible"}],
            }
        )

        try:
            with (
                patch(
                    "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
                    return_value=mock_client,
                ),
                patch(
                    "pubmed_search.presentation.mcp_server.tools.europe_pmc._format_get_fulltext_json",
                    side_effect=TypeError("artifact formatter failed"),
                ),
            ):
                result = await tools["get_fulltext"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        finally:
            set_session_manager(None)

        assert "Artifact Failure Article" in result
        assert "Still visible" in result

    @pytest.mark.asyncio
    async def test_pdf_retrieval_fallback_reports_pdf_without_text(self, tools):
        mock_unpaywall = AsyncMock()
        mock_unpaywall.get_oa_status.return_value = None
        mock_core = AsyncMock()
        mock_core.search.return_value = {"results": []}
        mock_downloader = AsyncMock()
        mock_downloader.get_fulltext.return_value = FulltextResult(
            doi="10.1234/test",
            text_content=None,
            source_used=PDFSource.CROSSREF,
            retrieved_url="https://publisher.example/paper.pdf",
            error="PDF downloaded successfully, but text extraction failed across all candidate sources",
            failed_links=[("https://publisher.example/paper.pdf", PDF_WITHOUT_TEXT)],
            link_discovery=_link_discovery(
                PDFLink(
                    url="https://publisher.example/paper.pdf",
                    source=PDFSource.CROSSREF,
                )
            ),
        )
        mock_downloader.close = AsyncMock()

        with (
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
            result = await tools["get_fulltext"](source=DOISource(kind="doi", value="10.1234/test"))

        assert "No full text was read:** the PDF has no text" in result
        assert "[CrossRef](https://publisher.example/paper.pdf)" in result
        assert "extracted text via CrossRef" not in result

    @pytest.mark.asyncio
    async def test_toon_contract(self, tools):
        mock_client = AsyncMock()
        mock_client.get_fulltext_xml.return_value = "<xml/>"
        mock_client.parse_fulltext_xml = MagicMock(
            return_value={
                "title": "Structured Article",
                "sections": [{"title": "Introduction", "content": "Hello world"}],
            }
        )
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_fulltext"](
                source=PMCIDSource(kind="pmcid", value="PMC7096777"), output_format="toon"
            )

        parsed = toons.loads(result)
        assert parsed["tool"] == "get_fulltext"
        assert parsed["fulltext_available"] is True
        assert parsed["content_sections"][0]["title"] == "Introduction"
        assert parsed["section_provenance"]["content"]["canonical_host"] == "PubMed Central"


# ============================================================
# get_text_mined_terms
# ============================================================


class TestGetTextMinedTerms:
    @pytest.mark.asyncio
    async def test_no_ids(self, tools):
        with pytest.raises(TypeError, match="source"):
            await tools["get_text_mined_terms"]()

    @pytest.mark.asyncio
    async def test_pmid_success(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1"},
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1"},
            {"semantic_type": "DISEASE", "term": "Breast Cancer"},
            {"semantic_type": "CHEMICAL", "term": "Tamoxifen"},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="12345678"))
        assert "BRCA1" in result
        assert "Breast Cancer" in result
        assert "×2" in result  # BRCA1 appears twice

    @pytest.mark.asyncio
    async def test_pmcid_success(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "ORGANISM", "term": "Homo sapiens"},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMCIDSource(kind="pmcid", value="PMC7096777"))
        assert "Homo sapiens" in result

    @pytest.mark.asyncio
    async def test_semantic_type_filter(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "CHEMICAL", "term": "Propofol"},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](
                source=PMIDSource(kind="pmid", value="12345678"), semantic_type="CHEMICAL"
            )
        assert "Propofol" in result

    @pytest.mark.asyncio
    async def test_no_terms_found(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = []
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="12345678"))
        assert "no" in result.lower()

    @pytest.mark.asyncio
    async def test_exception(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.side_effect = RuntimeError("API error")
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="12345678"))
        assert "error" in result.lower()

    @pytest.mark.asyncio
    async def test_reports_progress(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1"},
        ]
        ctx = AsyncMock()
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](source=PMIDSource(kind="pmid", value="12345678"), ctx=ctx)
        assert "BRCA1" in result
        assert ctx.report_progress.await_count >= 2

    @pytest.mark.asyncio
    async def test_json_contract(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1"},
            {"semantic_type": "GENE_PROTEIN", "term": "BRCA1"},
            {"semantic_type": "DISEASE", "term": "Breast Cancer"},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](
                source=PMIDSource(kind="pmid", value="12345678"), output_format="json"
            )

        parsed = json.loads(result)
        assert parsed["tool"] == "get_text_mined_terms"
        assert parsed["annotation_count"] == 3
        assert any(group["semantic_type"] == "GENE_PROTEIN" for group in parsed["term_groups"])
        assert parsed["next_tools"]
        assert parsed["section_provenance"]["annotations"]["surfacing_source"] == "Europe PMC"

    @pytest.mark.asyncio
    async def test_toon_contract(self, tools):
        mock_client = AsyncMock()
        mock_client.get_text_mined_terms.return_value = [
            {"semantic_type": "CHEMICAL", "term": "Propofol"},
        ]
        with patch(
            "pubmed_search.presentation.mcp_server.tools.europe_pmc.get_europe_pmc_client",
            return_value=mock_client,
        ):
            result = await tools["get_text_mined_terms"](
                source=PMIDSource(kind="pmid", value="12345678"), output_format="toon"
            )

        parsed = toons.loads(result)
        assert parsed["tool"] == "get_text_mined_terms"
        assert parsed["annotation_count"] == 1
        assert parsed["term_groups"][0]["terms"][0]["term"] == "Propofol"
