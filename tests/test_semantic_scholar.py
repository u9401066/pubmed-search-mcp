"""Tests for SemanticScholarClient."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pubmed_search.application.unified.policies import is_preprint
from pubmed_search.domain.entities.article import ArticleType, OpenAccessStatus, UnifiedArticle
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.fulltext_discovery import FulltextDiscoveryPhase
from pubmed_search.infrastructure.sources.semantic_scholar import (
    SemanticScholarClient,
)
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import RateLimitError


@pytest.fixture
def client():
    c = SemanticScholarClient(timeout=5.0)
    c._min_interval = 0
    return c


@pytest.fixture
def client_with_key():
    c = SemanticScholarClient(api_key="test_key", timeout=5.0)
    c._min_interval = 0
    return c


# ============================================================
# Init
# ============================================================


class TestInit:
    async def test_defaults(self):
        c = SemanticScholarClient()
        assert c._api_key is None
        assert c._timeout == 30.0

    async def test_api_key_does_not_assume_a_higher_than_default_quota(self):
        c = SemanticScholarClient(api_key="test-key")
        try:
            assert c._min_interval == 1.0
        finally:
            await c.close()

    async def test_keyless_pool_retries_once_and_a_keyed_quota_keeps_the_default(self):
        anonymous = SemanticScholarClient()
        keyed = SemanticScholarClient(api_key="test-key")
        try:
            assert anonymous._build_execution_policy().retry.max_attempts == 2
            assert keyed._build_execution_policy().retry.max_attempts == 4
        finally:
            await anonymous.close()
            await keyed.close()

    async def test_api_key_is_not_forwarded_across_origin_redirect(self):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.host == "api.semanticscholar.org":
                return httpx.Response(
                    302,
                    headers={"Location": "https://untrusted.example/collect"},
                    request=request,
                )
            return httpx.Response(200, json={}, request=request)

        def build_client(**kwargs: object) -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                timeout=kwargs["timeout"],
                headers=kwargs["headers"],
                follow_redirects=kwargs["follow_redirects"],
            )

        with patch(
            "pubmed_search.infrastructure.sources.base_client.create_async_http_client",
            side_effect=build_client,
        ):
            client = SemanticScholarClient(api_key="sentinel-api-key")
            try:
                response = await client._execute_request(
                    "https://api.semanticscholar.org/graph/v1/paper/search?query=test"
                )
            finally:
                await client.close()

        assert response.status_code == 302
        assert len(requests) == 1
        assert requests[0].headers["x-api-key"] == "sentinel-api-key"

    async def test_with_key(self, client_with_key):
        assert client_with_key._api_key == "test_key"

    async def test_context_manager(self):
        async with SemanticScholarClient() as c:
            assert c is not None


# ============================================================
# _make_request
# ============================================================


class TestMakeRequest:
    async def test_success(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.json.return_value = {"total": 1}
        mock_response.raise_for_status = MagicMock()
        client._execute_request = AsyncMock(return_value=mock_response)
        result = await client._make_request("https://api.semanticscholar.org/test")
        assert result == {"total": 1}

    async def test_with_api_key_header(self, client_with_key):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.json.return_value = {"ok": True}
        mock_response.raise_for_status = MagicMock()
        with patch(
            "pubmed_search.infrastructure.sources.base_client.BaseAPIClient._execute_request",
            new_callable=AsyncMock,
            return_value=mock_response,
        ) as execute_request:
            await client_with_key._make_request("https://api.semanticscholar.org/test")
        call_kwargs = execute_request.await_args.kwargs
        assert call_kwargs["headers"]["x-api-key"] == "test_key"

    async def test_http_error(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.reason_phrase = "Server Error"
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Server Error", request=MagicMock(), response=mock_response
        )
        client._MAX_RETRIES = 0
        client._execute_request = AsyncMock(return_value=mock_response)
        with pytest.raises(RetryableOperationError):
            await client._make_request("https://test.com")

    async def test_url_error(self, client):
        client._execute_request = AsyncMock(side_effect=httpx.ConnectError("DNS failed", request=MagicMock()))
        client._MAX_RETRIES = 0
        with pytest.raises(APIRequestError):
            await client._make_request("https://test.com")

    async def test_rate_limit_exhaustion_logs_warning_without_traceback(self, client, caplog):
        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_response.headers = {}

        client._MAX_RETRIES = 0
        client._execute_request = AsyncMock(return_value=mock_response)

        caplog.set_level(logging.WARNING, logger="pubmed_search.infrastructure.sources.base_client")

        with pytest.raises(RetryableOperationError):
            await client._make_request("https://api.semanticscholar.org/test")

        assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
        assert any("rate limited" in record.getMessage().lower() for record in caplog.records)
        assert not any(record.exc_info for record in caplog.records)


# ============================================================
# search_page
# ============================================================


class TestSearchPage:
    @patch.object(SemanticScholarClient, "_make_request")
    async def test_basic_search(self, mock_req, client):
        mock_req.return_value = {
            "data": [
                {
                    "paperId": "abc123",
                    "title": "Deep Learning",
                    "abstract": "A review",
                    "year": 2023,
                    "authors": [{"name": "Jane Doe"}],
                    "venue": "Nature",
                    "publicationVenue": None,
                    "citationCount": 100,
                    "influentialCitationCount": 10,
                    "isOpenAccess": True,
                    "openAccessPdf": {"url": "https://pdf.example.com/paper.pdf"},
                    "externalIds": {"DOI": "10.1234/test", "PubMed": "12345"},
                }
            ]
        }

        page = await client.search_page("deep learning")
        assert page.source == "semantic_scholar"
        assert len(page.items) == 1
        assert page.items[0]["title"] == "Deep Learning"
        assert page.items[0]["externalIds"] == {"DOI": "10.1234/test", "PubMed": "12345"}

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_with_year_range(self, mock_req, client):
        mock_req.return_value = {"data": []}
        await client.search_page("test", min_year=2020, max_year=2024)
        url = mock_req.call_args[0][0]
        assert "2020-2024" in url

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_min_year_only(self, mock_req, client):
        mock_req.return_value = {"data": []}
        await client.search_page("test", min_year=2020)
        url = mock_req.call_args[0][0]
        assert "2020-" in url

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_max_year_only(self, mock_req, client):
        mock_req.return_value = {"data": []}
        await client.search_page("test", max_year=2024)
        url = mock_req.call_args[0][0]
        assert "-2024" in url

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_open_access(self, mock_req, client):
        mock_req.return_value = {"data": []}
        await client.search_page("test", open_access_only=True)
        url = mock_req.call_args[0][0]
        assert "openAccessPdf" in url

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_limit_capped(self, mock_req, client):
        mock_req.return_value = {"data": []}
        await client.search_page("test", limit=500)
        url = mock_req.call_args[0][0]
        assert "limit=100" in url

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_page_none_raises_typed_failure(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.search_page("test")

    async def test_search_raises_retryable_when_transport_rate_limited(self, client):
        with patch.object(
            client._transport_kernel,
            "execute",
            new=AsyncMock(side_effect=RateLimitError("circuit open", retry_after=7.0)),
        ):
            with pytest.raises(RetryableOperationError) as exc_info:
                await client.search_page("test")

        assert "Semantic Scholar request failed" in str(exc_info.value)
        assert exc_info.value.retry_after == 7.0

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_page_exception_raises_typed_failure(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.search_page("test")


# ============================================================
# get_paper
# ============================================================


class TestGetPaper:
    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_by_doi(self, mock_req, client):
        mock_req.return_value = {
            "paperId": "abc",
            "title": "Test Paper",
            "year": 2023,
            "authors": [],
            "externalIds": {},
        }
        result = await client.get_paper("DOI:10.1234/test")
        assert result is not None
        assert result["title"] == "Test Paper"

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_not_found(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_paper("DOI:10.1234/fake") is None

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_paper("abc")


# ============================================================
# get_citations & get_references
# ============================================================


class TestCitationsRefs:
    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_citations(self, mock_req, client):
        mock_req.return_value = {
            "data": [
                {
                    "citingPaper": {
                        "paperId": "p1",
                        "title": "Citing 1",
                        "year": 2023,
                        "authors": [],
                        "externalIds": {},
                    }
                },
                {
                    "citingPaper": {
                        "paperId": "p2",
                        "title": "Citing 2",
                        "year": 2022,
                        "authors": [],
                        "externalIds": {},
                    }
                },
            ]
        }
        results = await client.get_citations("abc123")
        assert len(results) == 2
        assert results[0]["title"] == "Citing 1"

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_citations_empty(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_citations("abc") == []

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_citations_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_citations("abc")

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_references(self, mock_req, client):
        mock_req.return_value = {
            "data": [
                {
                    "citedPaper": {
                        "paperId": "r1",
                        "title": "Ref 1",
                        "year": 2020,
                        "authors": [],
                        "externalIds": {},
                    }
                },
            ]
        }
        results = await client.get_references("abc123")
        assert len(results) == 1

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_references_empty(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_references("abc") == []

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_references_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_references("abc")


# ============================================================
# get_recommendations
# ============================================================


class TestRecommendations:
    @patch.object(SemanticScholarClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.return_value = {
            "recommendedPapers": [
                {
                    "paperId": "r1",
                    "title": "Rec 1",
                    "year": 2023,
                    "authors": [],
                    "externalIds": {},
                },
                {
                    "paperId": "r2",
                    "title": "Rec 2",
                    "year": 2022,
                    "authors": [],
                    "externalIds": {},
                },
            ]
        }
        results = await client.get_recommendations("abc123", limit=10)
        assert len(results) == 2
        assert results[0]["rank_percentile"] == 1.0
        assert results[1]["rank_percentile"] == 0.5
        assert results[0]["rank_percentile_source"] == "semantic_scholar_recommendation_order"
        assert "similarity_score" not in results[0]

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_empty(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_recommendations("abc") == []

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_recommendations("abc")

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_limit_capped(self, mock_req, client):
        mock_req.return_value = {"recommendedPapers": []}
        await client.get_recommendations("abc", limit=1000)
        url = mock_req.call_args[0][0]
        assert "limit=500" in url


# ============================================================
# author features
# ============================================================


class TestAuthors:
    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_authors_success(self, mock_req, client):
        mock_req.return_value = {
            "data": [
                {
                    "authorId": "123",
                    "name": "Jane Doe",
                    "affiliations": ["MIT"],
                    "paperCount": 42,
                    "citationCount": 900,
                    "hIndex": 15,
                    "externalIds": {"ORCID": "0000-0001-2345-6789"},
                    "homepage": "https://example.com/~jdoe",
                    "url": "https://www.semanticscholar.org/author/123",
                }
            ]
        }

        results = await client.search_authors("Jane Doe")

        assert len(results) == 1
        assert results[0]["author_id"] == "123"
        assert results[0]["orcid"] == "0000-0001-2345-6789"
        assert results[0]["affiliations"] == ["MIT"]
        # The API answers HTTP 400 to a request that names this former field.
        assert "aliases" not in mock_req.call_args[0][0]

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_search_authors_empty(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.search_authors("Nobody")

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_author_success(self, mock_req, client):
        mock_req.return_value = {
            "authorId": "123",
            "name": "Jane Doe",
            "affiliations": ["Stanford University"],
            "paperCount": 100,
            "citationCount": 5000,
            "hIndex": 30,
            "externalIds": {"ORCID": "0000-0001-2345-6789"},
            "url": "https://www.semanticscholar.org/author/123",
        }

        result = await client.get_author("123")

        assert result is not None
        assert result["name"] == "Jane Doe"
        assert result["paper_count"] == 100
        assert result["profile_url"] == "https://www.semanticscholar.org/author/123"
        assert "aliases" not in mock_req.call_args[0][0]

    @patch.object(SemanticScholarClient, "_make_request")
    async def test_get_author_not_found(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_author("missing") is None


# ============================================================
# get_recommendation_rank_percentile
# ============================================================


class TestRecommendationRankPercentile:
    @patch.object(SemanticScholarClient, "get_recommendations")
    async def test_found_by_pmid(self, mock_recs, client):
        mock_recs.return_value = [
            {"_s2_id": "", "pmid": "12345", "doi": "", "rank_percentile": 0.8},
        ]
        score = await client.get_recommendation_rank_percentile("abc", "PMID:12345")
        assert score == 0.8

    @patch.object(SemanticScholarClient, "get_recommendations")
    async def test_found_by_doi(self, mock_recs, client):
        mock_recs.return_value = [
            {"_s2_id": "", "pmid": "", "doi": "10.1234/test", "rank_percentile": 0.9},
        ]
        score = await client.get_recommendation_rank_percentile("abc", "DOI:10.1234/test")
        assert score == 0.9

    @patch.object(SemanticScholarClient, "get_recommendations")
    async def test_found_by_s2_id(self, mock_recs, client):
        mock_recs.return_value = [
            {"_s2_id": "target123", "pmid": "", "doi": "", "rank_percentile": 0.7},
        ]
        score = await client.get_recommendation_rank_percentile("abc", "target123")
        assert score == 0.7

    @patch.object(SemanticScholarClient, "get_recommendations")
    async def test_not_found(self, mock_recs, client):
        mock_recs.return_value = [
            {
                "_s2_id": "other",
                "pmid": "999",
                "doi": "10.xxx",
                "rank_percentile": 0.5,
            },
        ]
        score = await client.get_recommendation_rank_percentile("abc", "xyz")
        assert score is None

    @patch.object(SemanticScholarClient, "get_recommendations")
    async def test_exception(self, mock_recs, client):
        mock_recs.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_recommendation_rank_percentile("abc", "xyz")


# ============================================================
# _normalize_paper
# ============================================================


class TestNormalizePaper:
    async def test_full_paper(self, client):
        paper = {
            "paperId": "abc123",
            "title": "Test Paper",
            "abstract": "Abstract text",
            "year": 2023,
            "authors": [
                {"name": "John Smith"},
                {"name": "Jane"},
            ],
            "venue": "Nature",
            "publicationVenue": {
                "name": "Nature Medicine",
                "alternate_names": ["Nat Med"],
            },
            "citationCount": 50,
            "influentialCitationCount": 5,
            "isOpenAccess": True,
            "openAccessPdf": {"url": "https://pdf.example.com"},
            "externalIds": {
                "DOI": "10.1234/test",
                "PubMed": "12345",
                "PubMedCentral": "PMC999",
                "ArXiv": "2301.00001",
            },
        }
        result = client._normalize_paper(paper)
        assert result["title"] == "Test Paper"
        assert result["doi"] == "10.1234/test"
        assert result["pmid"] == "12345"
        assert result["pmc_id"] == "PMC999"
        assert result["arxiv_id"] == "2301.00001"
        assert result["citation_count"] == 50
        assert result["is_open_access"] is True
        assert result["pdf_url"] == "https://pdf.example.com"
        assert result["journal"] == "Nature Medicine"
        assert len(result["authors"]) == 2
        assert result["authors_full"][0]["last_name"] == "Smith"

    async def test_minimal_paper(self, client):
        paper = {"paperId": "x", "title": "Min"}
        result = client._normalize_paper(paper)
        assert result["title"] == "Min"
        assert result["pmid"] == ""
        assert result["doi"] == ""
        assert result["_source"] == "semantic_scholar"

    async def test_single_name_author(self, client):
        paper = {"paperId": "x", "authors": [{"name": "Madonna"}]}
        result = client._normalize_paper(paper)
        assert result["authors_full"][0]["last_name"] == "Madonna"
        assert result["authors_full"][0]["fore_name"] == ""

    async def test_venue_as_string(self, client):
        paper = {"paperId": "x", "venue": "JAMA", "publicationVenue": None}
        result = client._normalize_paper(paper)
        assert result["journal"] == "JAMA"

    async def test_none_external_ids(self, client):
        paper = {"paperId": "x", "externalIds": None}
        result = client._normalize_paper(paper)
        assert result["doi"] == ""

    async def test_none_authors(self, client):
        paper = {"paperId": "x", "authors": None}
        result = client._normalize_paper(paper)
        assert result["authors"] == []

    async def test_no_open_access_pdf(self, client):
        paper = {"paperId": "x", "openAccessPdf": None}
        result = client._normalize_paper(paper)
        assert result["pdf_url"] is None


class TestNormalizeAuthor:
    async def test_normalize_author(self, client):
        author = {
            "authorId": "123",
            "name": "Jane Doe",
            "affiliations": ["MIT"],
            "paperCount": 42,
            "citationCount": 900,
            "hIndex": 15,
            "homepage": "https://example.com/~jdoe",
            "url": "https://www.semanticscholar.org/author/123",
            "externalIds": {"ORCID": "0000-0001-2345-6789"},
        }

        result = client._normalize_author(author)

        assert result["author_id"] == "123"
        assert result["name"] == "Jane Doe"
        assert result["homepage"] == "https://example.com/~jdoe"
        assert result["orcid"] == "0000-0001-2345-6789"
        assert result["_source"] == "semantic_scholar"


# ============================================================
# Provider format of December 2026
# ============================================================

_MEDRXIV = {
    "id": "d5e5b5e7-54b1-4f53-82fc-4853f3e71c58",
    "name": "medRxiv",
    "type": "journal",
    "url": "https://www.medrxiv.org/",
}
_BIORXIV = {"id": "027ffd21-ebb0-4af8-baf5-911124292fd0", "name": "bioRxiv", "type": "journal"}
_RESEARCH_SQUARE = {"id": "d92b00cb-4036-4669-82e9-a8f04895dcf5", "name": "Research Square", "issn": "2693-5015"}
_NEURIPS = {
    "id": "d9720b90-d60b-48bc-9df8-87a30b9a60dd",
    "name": "Neural Information Processing Systems",
    "type": "conference",
    "alternate_names": ["Neural Inf Process Syst", "NeurIPS", "NIPS"],
}


def _live_paper(**changes: Any) -> dict[str, Any]:
    """DOI 10.1371/journal.pone.0282930 as /paper/batch returned it, trimmed."""
    paper: dict[str, Any] = {
        "paperId": "056679a9d65d25e933e81982783a4a017b296402",
        "externalIds": {
            "PubMedCentral": "10399878",
            "DOI": "10.1371/journal.pone.0282930",
            "CorpusId": 257254291,
            "PubMed": "37535618",
        },
        "publicationVenue": _MEDRXIV,
        "title": "The safety and efficacy of remimazolam tosylate combined with propofol in upper gastrointestinal endoscopy",
        "venue": "medRxiv",
        "year": 2023,
        "citationCount": 33,
        "influentialCitationCount": 0,
        "isOpenAccess": True,
        "openAccessPdf": {
            "url": "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0282930&type=printable",
            "status": "GOLD",
            "license": "CCBY",
            "disclaimer": "Notice: ...",
        },
        "publicationTypes": None,
        "journal": {"name": "PLOS ONE", "volume": "18"},
        "authors": [{"authorId": "1", "name": "Ada Author"}],
        "abstract": None,
    }
    return {**paper, **changes}


# The references endpoint sends this for a reference it could not resolve.
_UNRESOLVED = {
    "paperId": None,
    "externalIds": None,
    "publicationVenue": None,
    "title": "Coronavirus Resource Center. COVID-19 dashboard",
    "venue": "(https://coronavirus . jhu . edu/ map . html)",
    "year": 2020,
    "citationCount": None,
    "influentialCitationCount": None,
    "isOpenAccess": None,
    "openAccessPdf": None,
    "authors": [],
    "abstract": None,
}


async def test_search_without_a_match_is_an_empty_page(client):
    client._make_request = AsyncMock(return_value={"total": 0, "offset": 0})
    page = await client.search_page("zzqxqwvvkjh qqwwzzxx")
    assert (page.items, page.total, page.next_token) == ([], 0, None)


@pytest.mark.parametrize("payload", [{"total": 5, "offset": 0}, {"offset": 0}, {"total": False, "offset": 0}])
async def test_missing_search_data_is_a_schema_error_unless_the_total_is_zero(client, payload):
    client._make_request = AsyncMock(return_value=payload)
    with pytest.raises(APIRequestError):
        await client.search_page("remimazolam")


async def test_search_requests_the_journal_and_publication_types(client):
    client._make_request = AsyncMock(return_value={"total": 1, "offset": 0, "data": [_live_paper()]})
    page = await client.search_page("remimazolam")
    url = client._make_request.await_args.args[0]
    assert "%2Cjournal%2C" in url
    assert "%2CpublicationTypes%2C" in url
    article = UnifiedArticle.from_semantic_scholar(page.items[0])
    assert (article.journal, article.pmc, article.oa_status) == ("PLOS ONE", "PMC10399878", OpenAccessStatus.GOLD)


async def test_published_paper_with_the_venue_of_its_preprint_is_not_a_preprint(client):
    article = UnifiedArticle.from_semantic_scholar(_live_paper())
    assert article.journal == "PLOS ONE"
    # ``journal`` is not the venue's own record, so its volume and pages are not mapped.
    assert (article.volume, article.pages) == (None, None)
    assert article.article_type is ArticleType.JOURNAL_ARTICLE
    assert not is_preprint(article, ArticleType)

    record = client._normalize_paper(_live_paper())
    assert (record["journal"], record["journal_abbrev"], record["pmc_id"]) == ("PLOS ONE", "", "PMC10399878")

    pubmed = UnifiedArticle.from_pubmed({"pmid": "37535618", "title": article.title, "journal": "PloS one"})
    article.merge_from(pubmed)
    # PubMed is the citation authority, down to its spelling of the journal.
    assert article.journal == "PloS one"
    assert not is_preprint(article, ArticleType)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"externalIds": {"DOI": "10.64898/2026.08.17.745149"}, "publicationVenue": _BIORXIV}, ArticleType.PREPRINT),
        ({"externalIds": {"DOI": "10.1101/2020.02.06.20020974"}}, ArticleType.PREPRINT),
        ({"externalIds": {"CorpusId": 1}}, ArticleType.PREPRINT),
        (
            {"externalIds": {"DOI": "10.21203/rs.3.rs-2810435/v1"}, "publicationVenue": _RESEARCH_SQUARE},
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"DOI": "10.21203/rs.3.rs-1035688/v1"},
                "publicationVenue": None,
                "venue": "",
                "publicationTypes": ["Review"],
            },
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"DOI": "10.48550/arXiv.2301.00001", "ArXiv": "2301.00001"},
                "publicationVenue": {"id": "1901e811", "name": "arXiv.org"},
            },
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"DOI": "10.48550/arXiv.1706.03762", "ArXiv": "1706.03762"},
                "publicationVenue": _NEURIPS,
            },
            ArticleType.CONFERENCE_PAPER,
        ),
        (
            {
                "externalIds": {"DOI": "10.1101/gr.107524.110"},
                "publicationVenue": {"name": "Genome Research", "type": "journal"},
            },
            ArticleType.JOURNAL_ARTICLE,
        ),
        (
            {
                "externalIds": {"DOI": "10.1101/2020.05.02.20084673", "PubMed": "32511656"},
                "journal": {"name": "medRxiv : the preprint server for health sciences"},
            },
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"ArXiv": "2007.14542"},
                "publicationVenue": None,
                "venue": "",
                "journal": {"name": "arXiv: Quantitative Methods"},
            },
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"DOI": "10.64898/2026.12.18.775097"},
                "publicationVenue": _BIORXIV,
                "venue": "bioRxiv",
                "publicationTypes": ["Study"],
                "journal": {"name": "bioRxiv (Cold Spring Harbor Laboratory)"},
            },
            ArticleType.PREPRINT,
        ),
        (
            {
                "externalIds": {"ArXiv": "2607.05525"},
                "publicationVenue": None,
                "venue": "arXiv.org",
                "journal": {"name": "arXiv (Cornell University)"},
            },
            ArticleType.PREPRINT,
        ),
        # The server's own venue type says nothing about a paper that has another DOI.
        ({"externalIds": {"DOI": "10.1234/other"}}, ArticleType.UNKNOWN),
    ],
)
async def test_preprint_server_records_are_preprints(changes, expected):
    paper = _live_paper(**{"journal": None, **changes})
    article = UnifiedArticle.from_semantic_scholar(paper)
    assert article.article_type is expected
    # A server name with its host does not replace the venue.
    assert "(" not in (article.journal or "")


@pytest.mark.parametrize(
    ("changes", "journal", "expected"),
    [
        (  # PMID 37573202
            {"externalIds": {"DOI": "10.1101/2023.06.06.23291015"}, "journal": {"name": "Vaccine"}},
            "Vaccine",
            ArticleType.JOURNAL_ARTICLE,
        ),
        (  # PMID 38245375
            {
                "externalIds": {"DOI": "10.21203/rs.3.rs-2573595/v1", "PubMed": "38245375"},
                "publicationVenue": {"name": "Journal of critical care", "type": "journal"},
                "venue": "Journal of critical care",
                "journal": {"name": "Journal of critical care", "volume": "80"},
            },
            "Journal of critical care",
            ArticleType.JOURNAL_ARTICLE,
        ),
        (  # PMID 35994968
            {
                "externalIds": {
                    "DOI": "10.48550/arXiv.2208.03808",
                    "ArXiv": "2208.03808",
                    "PubMed": "35994968",
                },
                "publicationVenue": None,
                "venue": "Medical Image Anal.",
                "publicationTypes": ["JournalArticle"],
                "journal": {"name": "Medical image analysis", "volume": "81"},
            },
            "Medical Image Anal.",
            ArticleType.UNKNOWN,
        ),
        (  # A workshop paper without a PMID or a typed venue
            {
                "externalIds": {"DOI": "10.48550/arXiv.2203.03622", "ArXiv": "2203.03622"},
                "publicationVenue": None,
                "venue": "ECCV Workshops",
                "journal": None,
            },
            "ECCV Workshops",
            ArticleType.UNKNOWN,
        ),
        (
            {
                "externalIds": {"DOI": "10.1097/ALN.0B013E31821F1BC3"},
                "publicationVenue": None,
                "venue": "",
                "journal": {"name": "Anesthesiology"},
            },
            "Anesthesiology",
            ArticleType.UNKNOWN,
        ),
    ],
)
async def test_paper_that_names_a_real_journal_is_not_a_preprint(client, changes, journal, expected):
    # Semantic Scholar merges a preprint with its published version and can keep the preprint's DOI.
    paper = _live_paper(**changes)
    article = UnifiedArticle.from_semantic_scholar(paper)
    assert (article.journal, article.article_type) == (journal, expected)
    assert client._normalize_paper(paper)["journal"] == journal


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["JournalArticle", "Review"], ArticleType.REVIEW),
        (["Review", "JournalArticle", "MetaAnalysis"], ArticleType.META_ANALYSIS),
        # PubMed types these as randomized or other clinical trials
        (["CaseReport", "ClinicalTrial", "Study"], ArticleType.CLINICAL_TRIAL),
        (["CaseReport", "Review"], ArticleType.CASE_REPORT),
        # PubMed types these as letters and editorials
        (["LettersAndComments", "Review"], ArticleType.LETTER),
        (["Editorial", "Review"], ArticleType.EDITORIAL),
        (["JournalArticle", "Study"], ArticleType.JOURNAL_ARTICLE),
        (None, ArticleType.JOURNAL_ARTICLE),
    ],
)
async def test_publication_types_come_before_the_venue_type(labels, expected):
    article = UnifiedArticle.from_semantic_scholar(_live_paper(publicationTypes=labels))
    assert article.article_type is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("GOLD", OpenAccessStatus.GOLD),
        ("hybrid", OpenAccessStatus.HYBRID),
        ("BRONZE", OpenAccessStatus.BRONZE),
        ("GREEN", OpenAccessStatus.GREEN),
        ("CLOSED", OpenAccessStatus.UNKNOWN),
        (None, OpenAccessStatus.UNKNOWN),
    ],
)
async def test_open_access_status_is_mapped_when_open(status, expected):
    paper = _live_paper(openAccessPdf={"url": "", "status": status, "license": None})
    assert UnifiedArticle.from_semantic_scholar(paper).oa_status is expected


async def test_closed_status_does_not_hide_an_open_copy_from_another_source():
    article = UnifiedArticle.from_semantic_scholar(_live_paper(openAccessPdf={"url": "", "status": "CLOSED"}))
    article.merge_from(UnifiedArticle.from_pubmed({"pmid": "37535618", "title": "T", "pmc_id": "PMC10399878"}))
    assert article.oa_status is OpenAccessStatus.GREEN


async def test_unresolved_references_do_not_fail_the_others(client):
    client._make_request = AsyncMock(
        return_value={"offset": 0, "data": [{"citedPaper": _UNRESOLVED}, {"citedPaper": _live_paper()}]}
    )
    unresolved, resolved = await client.get_references("PMID:33301246", limit=100)
    assert (unresolved["title"], unresolved["year"]) == ("Coronavirus Resource Center. COVID-19 dashboard", "2020")
    assert (unresolved["_s2_id"], unresolved["pmid"], unresolved["is_open_access"]) == ("", "", False)
    assert (unresolved["citation_count"], unresolved["influential_citations"]) == (None, None)
    assert (resolved["pmid"], resolved["citation_count"], resolved["influential_citations"]) == ("37535618", 33, 0)


async def test_recommendations_name_the_journal_not_its_identifier(client):
    paper = _live_paper(
        publicationVenue="9bc3ef96-04ca-429b-b623-5b99674ad6c0",
        venue="Journal of the Pediatric Infectious Diseases Society",
        journal={"name": "Journal of the Pediatric Infectious Diseases Society"},
    )
    client._make_request = AsyncMock(return_value={"recommendedPapers": [paper]})
    (record,) = await client.get_recommendations("PMID:33301246")
    assert record["journal"] == "Journal of the Pediatric Infectious Diseases Society"
    assert record["journal_abbrev"] == ""


@pytest.mark.parametrize(
    ("url", "direct"),
    [
        ("https://doi.org/10.1186/s40560-026-00849-8", False),
        ("http://hdl.handle.net/11380/716241", False),
        ("https://www.dovepress.com/article/download/107679", True),
    ],
)
async def test_resolver_links_are_landing_pages_not_pdfs(client, url, direct):
    client._make_request = AsyncMock(
        return_value=_live_paper(openAccessPdf={"url": url, "status": "GOLD", "license": "CCBY"})
    )
    with patch("pubmed_search.infrastructure.sources.get_semantic_scholar_client", return_value=client):
        (link,) = await FulltextDiscoveryPhase.get_semantic_scholar_links(MagicMock(), "10.1186/s40560-026-00849-8")
    assert (link.url, link.is_direct_pdf, link.license) == (url, direct, "CCBY")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        # PMID 36881981, a trial that PubMed does not index as a review
        ("A pilot trial of Thymalfasin (Ta1) to prevent covid-19 infection", ArticleType.JOURNAL_ARTICLE),
        # PMID 35061702 and an untitled record
        ("Vaccines to prevent COVID-19: A living systematic review with Trial Sequential Analysis", ArticleType.REVIEW),
        (None, ArticleType.REVIEW),
    ],
)
async def test_review_label_does_not_turn_a_trial_into_a_review(title, expected):
    paper = _live_paper(title=title, publicationTypes=["JournalArticle", "Review"])
    assert UnifiedArticle.from_semantic_scholar(paper).article_type is expected
