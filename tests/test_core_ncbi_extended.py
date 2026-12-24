"""
Tests for CORE API and NCBI Extended Database integration.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.infrastructure.sources.base_client import _CONTINUE
from pubmed_search.infrastructure.sources.core import COREClient
from pubmed_search.shared.async_utils import RetryableOperationError

# =============================================================================
# CORE API Client Tests
# =============================================================================


class TestCOREClient:
    """Tests for CORE API client."""

    async def test_client_initialization(self):
        """Test CORE client initialization."""
        from pubmed_search.infrastructure.sources.core import COREClient

        # Without API key
        client = COREClient()
        assert client._api_key is None
        assert client._min_interval == 6.0  # Slower without key

        # With API key
        client = COREClient(api_key="test-key")
        assert client._api_key == "test-key"
        assert client._min_interval == 2.5  # Faster with key

    async def test_normalize_work(self):
        """Test work normalization."""
        from pubmed_search.infrastructure.sources.core import COREClient

        client = COREClient()

        work = {
            "id": 123456,
            "title": "Test Paper",
            "authors": [{"name": "John Doe"}, {"name": "Jane Smith"}],
            "abstract": "This is a test abstract.",
            "yearPublished": 2024,
            "doi": "10.1234/test",
            "identifiers": [{"type": "PMID", "identifier": "12345678"}],
            "journals": [{"title": "Test Journal"}],
            "publisher": "Test Publisher",
            "downloadUrl": "https://example.com/paper.pdf",
            "citationCount": 42,
            "fullText": "Full text content here...",
            "dataProviders": [{"name": "Test Repository"}],
        }

        normalized = client._normalize_work(work)

        assert normalized["core_id"] == 123456
        assert normalized["title"] == "Test Paper"
        assert normalized["authors"] == ["John Doe", "Jane Smith"]
        assert normalized["doi"] == "10.1234/test"
        assert normalized["pmid"] == "12345678"
        assert normalized["year"] == 2024
        assert normalized["has_fulltext"] is True
        assert normalized["citation_count"] == 42
        assert normalized["_source"] == "core"


WITHHELD = "Not available for public API users."


def _live_core_work() -> dict:
    """Work 234068049 as the keyless API returned it on 2026-12-23, trimmed."""
    return {
        "arxivId": None,
        "authors": [
            {"name": "Michihiro Hide"},
            {"name": "Norio Sakai"},
            {"name": "Yasuo M. Tsutsumi"},
            {"name": "Tsutsumi, Yasuo M."},
            {"name": "Hide, Michihiro"},
            {"name": "Sakai, Norio"},
        ],
        "citationCount": 0,
        "dataProviders": [{"id": 4786, "name": "Crossref"}, {"id": 150, "name": "PubMed Central"}],
        "documentType": "research article",
        "doi": "10.1371/journal.pone.0263395",
        "downloadUrl": "https://core.ac.uk/download/491060793.pdf",
        "fullText": WITHHELD,
        "id": 234068049,
        "identifiers": [
            {"identifier": "1010461469", "type": "core_id"},
            {"identifier": "10.1371/journal.pone.0263395", "type": "doi"},
            {"identifier": "info:doi/10.1371%2fjournal.pone.0263395", "type": "oai_id"},
            {"identifier": "oai:pubmedcentral.nih.gov:8806057", "type": "oai_id"},
            {"identifier": "8806057", "type": "pubmed_id"},
            {"identifier": "oai:pubmedcentral.nih.gov:8806057", "type": "oai"},
            {"identifier": "pmc8806057", "type": "unknown"},
        ],
        "title": "Characterization of intracellular calcium mobilization induced by remimazolam",
        "language": None,
        "publisher": "PLOS",
        "pubmedId": None,
        "sourceFulltextUrls": ["https://core.ac.uk/download/491060793.pdf"],
        "yearPublished": 2022,
        "journals": [{"title": None, "identifiers": []}],
        "links": [
            {"type": "download", "url": "https://core.ac.uk/download/491060793.pdf"},
            {"type": "reader", "url": "https://core.ac.uk/reader/491060793"},
        ],
    }


def _live_core_output() -> dict:
    """Output 491060793 of the same paper: one identifier mapping, not a list."""
    return {
        "authors": [{"name": "Urabe, Tomoaki"}, {"name": "Hide, Michihiro"}],
        "doi": "10.1371/journal.pone.0263395",
        "downloadUrl": "https://core.ac.uk/download/491060793.pdf",
        "fullText": WITHHELD,
        "id": 491060793,
        "identifiers": {"doi": "10.1371/journal.pone.0263395", "oai": "oai:pubmedcentral.nih.gov:8806057"},
        "oai": "oai:pubmedcentral.nih.gov:8806057",
        "title": "Characterization of intracellular calcium mobilization induced by remimazolam",
        "fulltextStatus": "enabled",
        "repositories": [],
    }


class TestCORELivePayload:
    """The CORE v3 payload shape seen in December 2026."""

    def test_work_mapping(self):
        normalized = COREClient()._normalize_work(_live_core_work())

        assert normalized["full_text"] is None
        assert normalized["has_fulltext"] is False
        assert normalized["fulltext_available"] is True  # the PDF link still works
        assert normalized["authors"] == ["Michihiro Hide", "Norio Sakai", "Yasuo M. Tsutsumi"]
        assert normalized["pmc_id"] == "PMC8806057"

        article = UnifiedArticle.from_core(normalized)
        assert article.doi == "10.1371/journal.pone.0263395"
        assert article.pmc == "PMC8806057"
        assert article.pmid is None  # "pubmed_id" holds the PMC number
        assert article.citation_metrics is None
        assert article.is_open_access is True

    def test_withheld_text_is_not_open_access_evidence(self):
        """Work 285682188 is a figshare figure without any file."""
        work = {"id": 285682188, "title": "Fig", "fullText": WITHHELD, "downloadUrl": "", "sourceFulltextUrls": []}
        normalized = COREClient()._normalize_work(work)

        assert normalized["fulltext_available"] is False
        assert UnifiedArticle.from_core(normalized).is_open_access is False

    async def test_output_placeholder_is_not_fulltext(self):
        client = COREClient()
        with patch.object(client, "_make_request", new=AsyncMock(return_value=_live_core_output())):
            output = await client.get_output(491060793)
            assert await client.get_fulltext(491060793) is None

        assert output is not None
        assert output["has_fulltext"] is False
        assert output["pmc_id"] == "PMC8806057"

    @pytest.mark.parametrize("text", ["", "  ", "not available for public API users. ", None, 7])
    def test_absent_fulltext_values(self, text):
        assert COREClient()._normalize_work({"fullText": text})["full_text"] is None

    def test_keyed_text_mentioning_the_placeholder_is_kept(self):
        text = f"Data availability. {WITHHELD}"
        assert COREClient()._normalize_work({"fullText": text})["full_text"] == text

    @pytest.mark.parametrize(
        ("work", "expected"),
        [
            # Work 1913195: the second DOI belongs to a repository copy.
            (
                {
                    "doi": "10.1186/1472-6963-6-30",
                    "identifiers": [
                        {"type": "doi", "identifier": "10.1186/1472-6963-6-30"},
                        {"type": "doi", "identifier": "10.17615/sf2e-xh27"},
                    ],
                },
                "10.1186/1472-6963-6-30",
            ),
            # Work 1294379 repeats its DOI with a prefix.
            (
                {
                    "doi": None,
                    "identifiers": [
                        {"type": "doi", "identifier": "10.1186/cvm-2-1-020"},
                        {"type": "doi", "identifier": "doi:10.1186/cvm-2-1-020"},
                    ],
                },
                "10.1186/cvm-2-1-020",
            ),
            (
                {
                    "doi": None,
                    "identifiers": [
                        {"type": "doi", "identifier": "10.1186/1472-6963-6-30"},
                        {"type": "doi", "identifier": "10.17615/sf2e-xh27"},
                    ],
                },
                None,
            ),
            ({"doi": "not a doi", "identifiers": None}, None),
        ],
    )
    def test_doi_choice(self, work, expected):
        assert COREClient()._normalize_work(work)["doi"] == expected

    def test_two_pmc_copies_name_no_single_pmcid(self):
        work = {
            "identifiers": [
                {"type": "oai_id", "identifier": "oai:pubmedcentral.nih.gov:2291304"},
                {"type": "oai_id", "identifier": "oai:pubmedcentral.nih.gov:2376070"},
            ]
        }
        assert COREClient()._normalize_work(work)["pmc_id"] is None

    def test_repository_staff_number_is_not_part_of_an_author_name(self):
        names = ["Kwok, Cannas (R17047)", "Lee, Chun Fan", "Cannas Kwok"]
        normalized = COREClient()._normalize_work({"authors": [{"name": name} for name in names]})
        assert normalized["authors"] == ["Kwok, Cannas", "Lee, Chun Fan"]

    def test_author_variants_from_live_works(self):
        names = [
            "Postmus, Douwe; id_orcid",
            "Harjola, Veli-Pekka,",
            "Postmus, D.",
            "Postmus, Douwe",
            "Veli\u2010Pekka Harjola",
            "Costa Andr\u00e9a R",
            "Costa, Andrea R.",
            "null null",
        ]
        normalized = COREClient()._normalize_work({"authors": [{"name": name} for name in names]})
        # Initials may be another person, so "Postmus, D." stays.
        assert normalized["authors"] == [
            "Postmus, Douwe",
            "Harjola, Veli-Pekka",
            "Postmus, D.",
            "Costa Andr\u00e9a R",
        ]

    async def test_search_url_avoids_the_quota_costing_redirect(self):
        client = COREClient()
        request = AsyncMock(return_value={"totalHits": 0, "results": []})
        with patch.object(client, "_make_request", new=request):
            await client.search("remimazolam", limit=5)
        assert request.await_args.args[0].startswith("https://api.core.ac.uk/v3/search/works/?q=remimazolam&")

    def test_rate_limit_reset_header(self):
        client = COREClient()
        reset = (datetime.now(tz=timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        with pytest.raises(RetryableOperationError) as caught:
            client._handle_expected_status(httpx.Response(429, headers={"x-ratelimit-retry-after": reset}), "")
        assert caught.value.status_code == 429
        assert caught.value.retry_after == pytest.approx(600, abs=5)

    @pytest.mark.parametrize(
        ("status", "headers"),
        [
            # A successful response carries the header with the current time.
            (200, {"x-ratelimit-retry-after": "2099-12-23T22:42:23+0000"}),
            (429, {"x-ratelimit-retry-after": "2020-12-23T22:42:23+0000"}),
            (429, {"x-ratelimit-retry-after": "soon"}),
            (429, {"x-ratelimit-retry-after": "2099-12-23T22:42:23+0000", "Retry-After": "5"}),
            (429, {}),
        ],
    )
    def test_other_responses_use_the_shared_handling(self, status, headers):
        assert COREClient()._handle_expected_status(httpx.Response(status, headers=headers), "") is _CONTINUE

    async def test_withheld_text_lets_the_pdf_fallback_run(self):
        from pubmed_search.application.fulltext import FulltextRequest, FulltextService
        from pubmed_search.infrastructure.sources.fulltext_models import FulltextResult, PDFLinkDiscoveryResult

        core = COREClient()
        unpaywall = AsyncMock()
        unpaywall.get_oa_status.return_value = None
        downloader = AsyncMock()
        downloader.get_fulltext.return_value = FulltextResult(
            text_content="Actual full body", link_discovery=PDFLinkDiscoveryResult()
        )
        service = FulltextService(
            europe_pmc_client_factory=MagicMock(),
            unpaywall_client_factory=lambda: unpaywall,
            core_client_factory=lambda: core,
            downloader_factory=lambda: downloader,
        )
        page = {"totalHits": 1, "results": [_live_core_work()]}
        with patch.object(core, "_make_request", new=AsyncMock(return_value=page)):
            result = await service.retrieve(FulltextRequest(doi="10.1371/journal.pone.0263395"))

        assert result.content_sections[0]["content"] == "Actual full body"
        assert downloader.get_fulltext.await_args.kwargs["strategy"] == "extract_text"


# =============================================================================
# NCBI Extended Client Tests
# =============================================================================


class TestNCBIExtendedClient:
    """Tests for NCBI Extended client."""

    async def test_client_initialization(self):
        """Test client initialization."""
        from pubmed_search.infrastructure.sources.ncbi_extended import (
            NCBIExtendedClient,
        )

        # Without API key
        client = NCBIExtendedClient()
        assert client._api_key is None
        assert client._min_interval == 0.34  # Standard rate

        # With API key
        client = NCBIExtendedClient(api_key="test-key")
        assert client._api_key == "test-key"
        assert client._min_interval == 0.1  # Faster with key

    async def test_get_ncbi_extended_client_singleton(self):
        """Test singleton pattern."""
        # Reset singleton
        import pubmed_search.infrastructure.sources as ncbi_module
        from pubmed_search.infrastructure.sources import get_ncbi_extended_client

        ncbi_module._ncbi_extended_client = None

        client1 = get_ncbi_extended_client()
        client2 = get_ncbi_extended_client()
        assert client1 is client2

    async def test_normalize_gene(self):
        """Test gene normalization."""
        from pubmed_search.infrastructure.sources.ncbi_extended import (
            NCBIExtendedClient,
        )

        client = NCBIExtendedClient()

        gene = {
            "uid": "672",
            "name": "BRCA1",
            "description": "BRCA1 DNA repair associated",
            "organism": {"scientificname": "Homo sapiens", "taxid": 9606},
            "chromosome": "17",
            "maplocation": "17q21.31",
            "otheraliases": "IRIS, PSCP, BRCAI, BRCC1",
            "summary": "This gene encodes a protein...",
            "geneticsource": "genomic",
        }

        normalized = client._normalize_gene(gene)

        assert normalized["gene_id"] == "672"
        assert normalized["symbol"] == "BRCA1"
        assert normalized["name"] == "BRCA1 DNA repair associated"
        assert normalized["organism"] == "Homo sapiens"
        assert normalized["chromosome"] == "17"
        assert "IRIS" in normalized["aliases"]
        assert normalized["genetic_source"] == "genomic"
        assert normalized["_source"] == "ncbi_gene"

    async def test_normalize_compound(self):
        """Test compound normalization."""
        from pubmed_search.infrastructure.sources.ncbi_extended import (
            NCBIExtendedClient,
        )

        client = NCBIExtendedClient()

        compound = {
            "uid": "2244",
            "cid": "2244",
            "synonymlist": ["Aspirin", "Acetylsalicylic acid"],
            "iupacname": "2-acetoxybenzoic acid",
            "molecularformula": "C9H8O4",
            "molecularweight": 180.16,
            "canonicalsmiles": "CC(=O)OC1=CC=CC=C1C(=O)O",
            "inchikey": "BSYNRYMUTXBXSQ-UHFFFAOYSA-N",
        }

        normalized = client._normalize_compound(compound)

        assert normalized["cid"] == "2244"
        assert normalized["name"] == "Aspirin"
        assert normalized["molecular_formula"] == "C9H8O4"
        assert normalized["molecular_weight"] == 180.16
        assert normalized["_source"] == "pubchem"

    async def test_normalize_clinvar(self):
        """The retired flat ESummary shape still normalizes."""
        from pubmed_search.infrastructure.sources.ncbi_extended import (
            NCBIExtendedClient,
        )

        client = NCBIExtendedClient()

        variant = {
            "uid": "12345",
            "accession": "VCV000012345",
            "title": "NM_007294.4(BRCA1):c.5266dupC (p.Gln1756fs)",
            "genes": [{"symbol": "BRCA1"}],
            "clinical_significance": {"description": "Pathogenic"},
            "review_status": "criteria provided, multiple submitters",
            "obj_type": "single nucleotide variant",
            "chr": "17",
            "start": 43057051,
            "stop": 43057051,
            "trait_set": [{"trait_name": "Breast-ovarian cancer"}],
        }

        normalized = client._normalize_clinvar(variant)

        assert normalized["clinvar_id"] == "12345"
        assert normalized["accession"] == "VCV000012345"
        assert "BRCA1" in normalized["gene_symbols"]
        assert normalized["clinical_significance"] == "Pathogenic"
        assert normalized["review_status"] == "criteria provided, multiple submitters"
        assert (normalized["chromosome"], normalized["start"], normalized["stop"]) == ("17", 43057051, 43057051)
        assert normalized["conditions"] == ["Breast-ovarian cancer"]
        assert normalized["_source"] == "clinvar"


# =============================================================================
# Sources Integration Tests
# =============================================================================


class TestSourcesIntegration:
    """Test sources module integration."""

    async def test_core_is_declared_by_the_source_registry(self):
        """The registry, not a parallel enum, owns source identity."""
        from pubmed_search.infrastructure.sources import get_source_registry

        definition = get_source_registry().get("core")
        assert definition is not None
        assert definition.key == "core"
        assert definition.supports_primary_search is True


# =============================================================================
# MCP Tools Tests
# =============================================================================


# =============================================================================
# Server Integration Tests
# =============================================================================


async def test_core_available_fulltext_survives_nullable_optional_metadata():
    from pubmed_search.infrastructure.sources.core import COREClient

    client = COREClient()
    try:
        result = client._normalize_work(
            {
                "id": 123,
                "title": "Paper",
                "fullText": "Complete body",
                "authors": None,
                "identifiers": None,
                "links": None,
                "dataProviders": None,
            }
        )
        assert result["fulltext_available"] is True
        assert result["authors"] == []
        assert result["full_text"] == "Complete body"
    finally:
        await client.close()
