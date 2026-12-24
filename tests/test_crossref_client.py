"""
Tests for CrossRef API client.

Target: crossref.py coverage from 0% to 90%+
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.crossref import (
    CrossRefClient,
)
from pubmed_search.shared.async_utils import RetryableOperationError

# =============================================================================
# CrossRefClient - Basic Tests
# =============================================================================


class TestCrossRefClientBasic:
    """Basic tests for CrossRefClient."""

    async def test_init_default(self):
        """Test initialization with defaults."""
        client = CrossRefClient()
        assert client._email is not None
        assert client._timeout == 30.0

    async def test_init_custom(self):
        """Test initialization with custom settings."""
        client = CrossRefClient(email="test@example.com", timeout=60.0)
        assert client._email == "test@example.com"
        assert client._timeout == 60.0

    async def test_normalize_doi_plain(self):
        """Test DOI normalization with plain DOI."""
        assert CrossRefClient._normalize_doi("10.1000/test") == "10.1000/test"

    async def test_normalize_doi_https(self):
        """Test DOI normalization with https prefix."""
        result = CrossRefClient._normalize_doi("https://doi.org/10.1000/test")
        assert result == "10.1000/test"

    async def test_normalize_doi_http(self):
        """Test DOI normalization with http prefix."""
        result = CrossRefClient._normalize_doi("http://doi.org/10.1000/test")
        assert result == "10.1000/test"

    async def test_normalize_doi_prefix(self):
        """Test DOI normalization with doi: prefix."""
        result = CrossRefClient._normalize_doi("doi:10.1000/test")
        assert result == "10.1000/test"

    async def test_normalize_doi_whitespace(self):
        """Test DOI normalization with whitespace."""
        result = CrossRefClient._normalize_doi("  10.1000/test  ")
        assert result == "10.1000/test"


# =============================================================================
# CrossRefClient - get_work Tests
# =============================================================================


class TestCrossRefClientGetWork:
    """Tests for get_work method."""

    async def test_get_work_success(self):
        """Test successful work retrieval."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(
            return_value={
                "DOI": "10.1000/test",
                "title": ["Test Article"],
                "author": [{"family": "Smith", "given": "John"}],
            }
        )

        result = await client.get_work("10.1000/test")
        assert result is not None
        assert result["DOI"] == "10.1000/test"
        assert result["title"] == ["Test Article"]

    async def test_get_work_not_found(self):
        """Test work not found (404)."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(return_value=None)

        result = await client.get_work("10.1000/nonexistent")
        assert result is None

    async def test_get_work_rate_limited(self):
        """Test rate limit error (429)."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(
            side_effect=RetryableOperationError("CrossRef request failed", status_code=429)
        )

        with pytest.raises(RetryableOperationError):
            await client.get_work("10.1000/test")

    async def test_get_work_url_error(self):
        """Test URL error."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(side_effect=APIRequestError("CrossRef"))

        with pytest.raises(APIRequestError):
            await client.get_work("10.1000/test")


# =============================================================================
# CrossRefClient - search Tests
# =============================================================================


class TestCrossRefClientSearch:
    """Tests for search method."""

    async def test_search_success(self):
        """Test successful search."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(
            return_value={
                "total-results": 100,
                "items": [
                    {"DOI": "10.1000/a", "title": ["Article 1"]},
                    {"DOI": "10.1000/b", "title": ["Article 2"]},
                ],
            }
        )

        result = await client.search("machine learning", limit=10)
        assert result["total_results"] == 100
        assert len(result["items"]) == 2

    async def test_search_with_filters(self):
        """Test search with filter parameters."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(return_value={"total-results": 50, "items": []})

        result = await client.search("test", filter_params={"from-pub-date": "2020", "type": "journal-article"})
        assert result["total_results"] == 50

    async def test_search_empty_result(self):
        """Test search with no results."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(return_value={"total-results": 0, "items": []})

        result = await client.search("nonexistent query xyz")
        assert result["total_results"] == 0
        assert result["items"] == []


# =============================================================================
# CrossRefClient - search_by_title Tests
# =============================================================================


class TestCrossRefClientSearchByTitle:
    """Tests for search_by_title method."""

    async def test_search_by_title_success(self):
        """Test successful title search."""
        client = CrossRefClient()
        client._min_interval = 0
        client._make_request = AsyncMock(return_value={"items": [{"DOI": "10.1000/exact", "title": ["Exact Match"]}]})

        results = await client.search_by_title("Exact Match", limit=5)
        assert len(results) == 1
        assert results[0]["DOI"] == "10.1000/exact"

    async def test_search_by_title_can_rank_by_author(self):
        client = CrossRefClient()
        client._make_request = AsyncMock(return_value={"items": []})

        await client.search_by_title("Random Forests", author="Breiman")
        assert "query.author=Breiman" in client._make_request.await_args.args[0]

    async def test_search_by_title_empty(self):
        """Test title search with no results."""
        client = CrossRefClient()
        client._make_request = AsyncMock(return_value={"items": []})

        results = await client.search_by_title("Nonexistent Title")
        assert results == []


# =============================================================================
# CrossRefClient - get_references Tests
# =============================================================================


class TestCrossRefClientGetReferences:
    """Tests for get_references method."""

    async def test_get_references_success(self):
        """Test successful reference retrieval."""
        client = CrossRefClient()
        client.get_work = AsyncMock(
            return_value={
                "DOI": "10.1000/test",
                "reference": [
                    {"DOI": "10.1000/ref1", "unstructured": "Reference 1"},
                    {"DOI": "10.1000/ref2", "unstructured": "Reference 2"},
                    {"unstructured": "Reference 3 without DOI"},
                ],
            }
        )

        refs = await client.get_references("10.1000/test", limit=10)
        assert len(refs) == 3

    async def test_get_references_not_found(self):
        """Test reference retrieval when work not found."""
        client = CrossRefClient()
        client.get_work = AsyncMock(return_value=None)

        refs = await client.get_references("10.1000/notfound")
        assert refs == []

    async def test_get_references_no_refs(self):
        """Test reference retrieval when work has no references."""
        client = CrossRefClient()
        client.get_work = AsyncMock(return_value={"DOI": "10.1000/test"})

        refs = await client.get_references("10.1000/test")
        assert refs == []


# =============================================================================
# CrossRefClient - get_citations Tests
# =============================================================================


class TestCrossRefClientGetCitations:
    """Tests for get_citations method."""

    async def test_get_citations_work_not_found(self):
        """Test citation retrieval when work not found."""
        client = CrossRefClient()
        client._min_interval = 0
        client.get_work = AsyncMock(return_value=None)
        client._make_request = AsyncMock(return_value={"items": []})

        result = await client.get_citations("10.1000/notfound")
        assert result["citation_count"] is None
        assert result["items"] == []


# =============================================================================
# CrossRefClient - get_journal Tests
# =============================================================================


class TestCrossRefClientGetJournal:
    """Tests for get_journal method."""

    async def test_get_journal_success(self):
        """Test successful journal retrieval."""
        client = CrossRefClient()
        client._make_request = AsyncMock(
            return_value={
                "title": "Nature Medicine",
                "ISSN": ["1078-8956"],
            }
        )

        result = await client.get_journal("1078-8956")
        assert result is not None
        assert result["title"] == "Nature Medicine"


# =============================================================================
# CrossRefClient - funder features
# =============================================================================


class TestCrossRefClientFunders:
    """Tests for funder lookup and search methods."""

    async def test_get_funder_success(self):
        """Test successful funder retrieval."""
        client = CrossRefClient()
        client._make_request = AsyncMock(
            return_value={
                "id": "10.13039/100000001",
                "name": "National Science Foundation",
            }
        )

        result = await client.get_funder("https://doi.org/10.13039/100000001")
        assert result is not None
        assert result["name"] == "National Science Foundation"

    async def test_search_funders_success(self):
        """Test successful funder search."""
        client = CrossRefClient()
        client._make_request = AsyncMock(
            return_value={
                "items": [
                    {"id": "10.13039/100000001", "name": "National Science Foundation"},
                    {"id": "10.13039/100000002", "name": "National Institutes of Health"},
                ]
            }
        )

        results = await client.search_funders("National", limit=5)
        assert len(results) == 2
        assert results[0]["id"] == "10.13039/100000001"

    async def test_search_funders_empty(self):
        """Test funder search with no matches."""
        client = CrossRefClient()
        client._make_request = AsyncMock(return_value={"items": []})

        assert await client.search_funders("nonexistent") == []


# =============================================================================
# CrossRefClient - resolve_doi_batch Tests
# =============================================================================


class TestCrossRefClientBatch:
    """Tests for batch operations."""

    async def test_resolve_doi_batch(self):
        """Test batch DOI resolution."""
        client = CrossRefClient()

        def mock_get_work(doi):
            return {"DOI": doi, "title": [f"Article {doi}"]}

        client.get_work = AsyncMock(side_effect=mock_get_work)

        dois = ["10.1000/a", "10.1000/b", "10.1000/c"]
        results = await client.resolve_doi_batch(dois)

        assert len(results) == 3
        assert all(doi in results for doi in dois)


# =============================================================================
# CrossRefClient - enrich_with_crossref Tests
# =============================================================================


class TestCrossRefClientEnrich:
    """Tests for enrich_with_crossref method."""

    async def test_enrich_with_doi(self):
        """Test enrichment with DOI."""
        client = CrossRefClient()
        client.get_work = AsyncMock(return_value={"DOI": "10.1000/test"})

        result = await client.enrich_with_crossref(doi="10.1000/test")
        assert result is not None

    async def test_enrich_with_title_fallback(self):
        """Test enrichment falls back to title search."""
        client = CrossRefClient()
        client.get_work = AsyncMock(return_value=None)
        client.search_by_title = AsyncMock(return_value=[{"DOI": "10.1000/found", "title": ["Test"]}])

        result = await client.enrich_with_crossref(title="Test Article")
        assert result is not None
        assert result["DOI"] == "10.1000/found"

    async def test_enrich_nothing_found(self):
        """Test enrichment when nothing found."""
        client = CrossRefClient()
        client.get_work = AsyncMock(return_value=None)
        client.search_by_title = AsyncMock(return_value=[])

        result = await client.enrich_with_crossref(title="Nonexistent")
        assert result is None


# =============================================================================
# CrossRefClient - extract_publication_date Tests
# =============================================================================


class TestCrossRefClientDate:
    """Tests for date extraction."""

    async def test_extract_date_published_print(self):
        """Test date extraction from published-print."""
        work = {"published-print": {"date-parts": [[2024, 6, 15]]}}
        year, month, day = CrossRefClient.extract_publication_date(work)
        assert year == 2024
        assert month == 6
        assert day == 15

    async def test_extract_date_published_online(self):
        """Test date extraction from published-online."""
        work = {"published-online": {"date-parts": [[2024, 5]]}}
        year, month, day = CrossRefClient.extract_publication_date(work)
        assert year == 2024
        assert month == 5
        assert day is None

    async def test_extract_date_year_only(self):
        """Test date extraction with year only."""
        work = {"published": {"date-parts": [[2024]]}}
        year, month, day = CrossRefClient.extract_publication_date(work)
        assert year == 2024
        assert month is None
        assert day is None

    async def test_extract_date_no_date(self):
        """Test date extraction when no date available."""
        work = {}
        year, month, day = CrossRefClient.extract_publication_date(work)
        assert year is None
        assert month is None
        assert day is None

    async def test_extract_date_empty_parts(self):
        """Test date extraction with empty date-parts."""
        work = {"published": {"date-parts": [[]]}}
        year, month, day = CrossRefClient.extract_publication_date(work)
        assert year is None

    async def test_normalize_funder_id(self):
        """Test funder DOI normalization from URL form."""
        result = CrossRefClient._normalize_funder_id("https://doi.org/10.13039/100000001")
        assert result == "10.13039/100000001"


def test_crossref_created_date_is_not_a_publication_date():
    assert CrossRefClient.extract_publication_date(
        {"published-print": None, "created": {"date-parts": [[2026, 9, 15]]}}
    ) == (None, None, None)


async def test_crossref_citation_count_does_not_pretend_to_retrieve_incoming_edges():
    client = CrossRefClient(email="test@example.org")
    try:
        with (
            patch.object(client, "get_work", AsyncMock(return_value={"is-referenced-by-count": 12})),
            patch.object(
                client, "_make_request", AsyncMock(side_effect=AssertionError("unsupported references filter"))
            ),
        ):
            result = await client.get_citations("10.1234/test")
        assert result["citation_count"] == 12
        assert result["retrieval_supported"] is False
        assert result["items"] == []
    finally:
        await client.close()
