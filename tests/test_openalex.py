"""Tests for OpenAlexClient."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from pubmed_search.domain.entities.article import ArticleType, OpenAccessStatus, UnifiedArticle
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.openalex import (
    DEFAULT_EMAIL,
    OpenAlexClient,
)
from pubmed_search.shared.async_utils import RetryableOperationError


@pytest.fixture
def client():
    c = OpenAlexClient(email="test@example.com")
    c._min_interval = 0
    return c


# ============================================================
# Init
# ============================================================


class TestInit:
    async def test_defaults(self):
        from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime

        with bind_source_runtime(SourceRuntime()):
            c = OpenAlexClient()
            assert c._email == DEFAULT_EMAIL
            assert c._api_key is None
            assert c._auth_params == {"mailto": DEFAULT_EMAIL}

    async def test_default_uses_configured_source_contact_email(self):
        from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime

        with bind_source_runtime(SourceRuntime(contact_email="runtime@example.com")):
            c = OpenAlexClient()

            assert c._email == "runtime@example.com"
            assert c._auth_params == {"mailto": "runtime@example.com"}

    async def test_api_key_uses_bearer_and_keeps_contact_hint(self):
        c = OpenAlexClient(email="test@example.com", api_key="oa-key")
        assert c._api_key == "oa-key"
        assert c._auth_params == {"mailto": "test@example.com"}
        assert c._client.headers["Authorization"] == "Bearer oa-key"

    async def test_context_manager(self):
        async with OpenAlexClient() as c:
            assert c is not None


# ============================================================
# _make_request
# ============================================================


class TestMakeRequest:
    async def test_success(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.json.return_value = {"results": []}
        mock_response.raise_for_status = MagicMock()
        client._execute_request = AsyncMock(return_value=mock_response)
        result = await client._make_request("https://api.openalex.org/test")
        assert result == {"results": []}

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


# ============================================================
# search_page
# ============================================================


class TestSearchPage:
    @patch.object(OpenAlexClient, "_make_request")
    async def test_basic(self, mock_req, client):
        mock_req.return_value = {
            "results": [
                {
                    "id": "W123",
                    "display_name": "Test Paper",
                    "publication_date": "2023-06-15",
                    "publication_year": 2023,
                    "authorships": [{"author": {"display_name": "John Doe"}}],
                    "ids": {
                        "doi": "https://doi.org/10.1234/test",
                        "pmid": "https://pubmed.ncbi.nlm.nih.gov/12345/",
                    },
                    "cited_by_count": 50,
                    "open_access": {"is_oa": True, "oa_status": "gold"},
                    "best_oa_location": {"pdf_url": "https://pdf.example.com"},
                    "primary_location": {"source": {"display_name": "Nature", "is_in_doaj": False}},
                }
            ],
            "meta": {"count": 1, "next_cursor": None},
        }
        page = await client.search_page("deep learning")
        assert page.source == "openalex"
        assert len(page.items) == 1
        assert page.items[0]["display_name"] == "Test Paper"
        assert page.items[0]["ids"]["doi"] == "https://doi.org/10.1234/test"

    @patch.object(OpenAlexClient, "_make_request")
    async def test_with_filters(self, mock_req, client):
        mock_req.return_value = {"results": [], "meta": {"count": 0, "next_cursor": None}}
        await client.search_page("test", min_year=2020, max_year=2024, open_access_only=True, is_doaj=True)
        url = mock_req.call_args[0][0]
        assert "is_oa%3Atrue" in url or "is_oa:true" in url
        assert "2020" in url

    @patch.object(OpenAlexClient, "_make_request")
    async def test_with_sort(self, mock_req, client):
        mock_req.return_value = {"results": [], "meta": {"count": 0, "next_cursor": None}}
        await client.search_page("test", sort="cited_by_count:desc")
        url = mock_req.call_args[0][0]
        assert "sort=" in url

    @patch.object(OpenAlexClient, "_make_request")
    async def test_uses_api_key_when_configured(self, mock_req):
        mock_req.return_value = {"results": [], "meta": {"count": 0, "next_cursor": None}}
        client = OpenAlexClient(email="test@example.com", api_key="oa-key")
        await client.search_page("test")
        url = mock_req.call_args[0][0]
        assert "oa-key" not in url
        assert "mailto=" in url
        assert client._client.headers["Authorization"] == "Bearer oa-key"

    @patch.object(OpenAlexClient, "_make_request")
    async def test_limit_capped(self, mock_req, client):
        mock_req.return_value = {"results": [], "meta": {"count": 0, "next_cursor": None}}
        await client.search_page("test", limit=500)
        url = mock_req.call_args[0][0]
        assert "per_page=100" in url

    @patch.object(OpenAlexClient, "_make_request")
    async def test_none_response_raises_typed_failure(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.search_page("test")

    @patch.object(OpenAlexClient, "_make_request")
    async def test_exception_raises_typed_failure(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.search_page("test")


# ============================================================
# get_work
# ============================================================


class TestGetWork:
    @patch.object(OpenAlexClient, "_make_request")
    async def test_by_doi(self, mock_req, client):
        mock_req.return_value = {
            "id": "W123",
            "display_name": "Test",
            "ids": {"doi": "https://doi.org/10.1234/test"},
        }
        result = await client.get_work("10.1234/test")
        assert result is not None
        assert result["title"] == "Test"

    @patch.object(OpenAlexClient, "_make_request")
    async def test_by_pmid(self, mock_req, client):
        mock_req.return_value = {
            "id": "W456",
            "display_name": "PMID Test",
            "ids": {},
        }
        result = await client.get_work("12345")
        assert result is not None

    @patch.object(OpenAlexClient, "_make_request")
    async def test_not_found(self, mock_req, client):
        mock_req.return_value = None
        assert await client.get_work("W999") is None

    @patch.object(OpenAlexClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_work("W1")

    @patch.object(OpenAlexClient, "_make_request")
    async def test_by_doi_uses_api_key_when_configured(self, mock_req):
        mock_req.return_value = {"id": "W123", "display_name": "Test", "ids": {}}
        client = OpenAlexClient(email="test@example.com", api_key="oa-key")
        await client.get_work("10.1234/test")
        url = mock_req.call_args[0][0]
        assert "oa-key" not in url
        assert "mailto=" in url
        assert client._client.headers["Authorization"] == "Bearer oa-key"


# ============================================================
# get_citations
# ============================================================


class TestGetCitations:
    @patch.object(OpenAlexClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.return_value = {
            "results": [
                {"id": "W1", "display_name": "Citing Paper", "ids": {}},
            ]
        }
        results = await client.get_citations("W123")
        assert len(results) == 1

    @patch.object(OpenAlexClient, "_make_request")
    async def test_empty(self, mock_req, client):
        mock_req.return_value = {"results": []}
        assert await client.get_citations("W123") == []

    @patch.object(OpenAlexClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_citations("W123")


# ============================================================
# get_source / get_sources_batch
# ============================================================


class TestSourceMetadata:
    @patch.object(OpenAlexClient, "_make_request")
    async def test_get_source_success(self, mock_req, client):
        mock_req.return_value = {
            "id": "https://openalex.org/S123",
            "display_name": "Nature Medicine",
            "issn": ["1078-8956"],
            "issn_l": "1078-8956",
            "summary_stats": {
                "h_index": 200,
                "2yr_mean_citedness": 12.5,
                "i10_index": 100,
            },
            "works_count": 1000,
            "cited_by_count": 50000,
            "is_in_doaj": False,
            "type": "journal",
            "topics": [
                {"display_name": "Immune Cell Function", "count": 90, "subfield": {"display_name": "Immunology"}},
                {"display_name": "Lung Cancer", "count": 60, "subfield": {"display_name": "Oncology"}},
                {"display_name": "Breast Cancer", "count": 50, "subfield": {"display_name": "Oncology"}},
            ],
        }

        result = await client.get_source("https://openalex.org/S123")

        assert result is not None
        assert result["openalex_source_id"] == "S123"
        assert result["display_name"] == "Nature Medicine"
        assert result["subject_areas"] == ["Oncology", "Immunology"]

    @patch.object(OpenAlexClient, "_make_request")
    async def test_get_sources_batch_success(self, mock_req, client):
        mock_req.return_value = {
            "results": [
                {
                    "id": "https://openalex.org/S1",
                    "display_name": "Journal One",
                    "summary_stats": {},
                    "x_concepts": [],
                },
                {
                    "id": "https://openalex.org/S2",
                    "display_name": "Journal Two",
                    "summary_stats": {},
                    "x_concepts": [],
                },
            ]
        }

        results = await client.get_sources_batch(["https://openalex.org/S1", "S2"])

        assert set(results) == {"S1", "S2"}
        assert results["S1"]["display_name"] == "Journal One"

    async def test_get_sources_batch_empty_input(self, client):
        assert await client.get_sources_batch([]) == {}


# ============================================================
# get_author / search_authors
# ============================================================


class TestAuthorMetadata:
    @patch.object(OpenAlexClient, "_make_request")
    async def test_get_author_success(self, mock_req, client):
        mock_req.return_value = {
            "id": "https://openalex.org/A123",
            "display_name": "Jane Doe",
            "ids": {"orcid": "https://orcid.org/0000-0001-2345-6789"},
            "summary_stats": {
                "h_index": 40,
                "2yr_mean_citedness": 3.2,
                "i10_index": 80,
            },
            "works_count": 120,
            "cited_by_count": 4500,
            "last_known_institutions": [{"display_name": "MIT"}],
            "x_concepts": [{"display_name": "Machine learning"}],
        }

        result = await client.get_author("A123")

        assert result is not None
        assert result["openalex_author_id"] == "A123"
        assert result["orcid"] == "0000-0001-2345-6789"
        assert result["last_known_institutions"] == ["MIT"]
        assert result["concepts"] == ["Machine learning"]

    @patch.object(OpenAlexClient, "_make_request")
    async def test_get_author_normalizes_orcid_identifier(self, mock_req, client):
        mock_req.return_value = {"id": "https://openalex.org/A123", "display_name": "Jane Doe"}

        await client.get_author("0000-0001-2345-6789")

        url = mock_req.call_args[0][0]
        assert "https%3A%2F%2Forcid.org%2F0000-0001-2345-6789" in url

        await client.get_author("0000-0001-9161-999X")
        assert "https%3A%2F%2Forcid.org%2F0000-0001-9161-999X" in mock_req.call_args[0][0]

    @patch.object(OpenAlexClient, "_make_request")
    async def test_search_authors_success(self, mock_req, client):
        mock_req.return_value = {
            "results": [
                {
                    "id": "https://openalex.org/A1",
                    "display_name": "John Smith",
                    "summary_stats": {},
                }
            ]
        }

        results = await client.search_authors("John Smith")

        assert len(results) == 1
        assert results[0]["display_name"] == "John Smith"

    @patch.object(OpenAlexClient, "_make_request")
    async def test_search_authors_returns_empty_on_none(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.search_authors("Nobody")


# ============================================================
# _normalize_work
# ============================================================


class TestNormalizeWork:
    async def test_full_work(self, client):
        work = {
            "id": "https://openalex.org/W123",
            "display_name": "Test Paper",
            "abstract_inverted_index": {"Hello": [0], "world": [1]},
            "publication_date": "2023-06-15",
            "publication_year": 2023,
            "authorships": [
                {"author": {"display_name": "John Smith"}},
                {"author": {"display_name": "Jane"}},
            ],
            "ids": {
                "doi": "https://doi.org/10.1234/test",
                "pmid": "https://pubmed.ncbi.nlm.nih.gov/12345/",
                "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC999/",
            },
            "cited_by_count": 50,
            "open_access": {"is_oa": True, "oa_status": "gold"},
            "best_oa_location": {"pdf_url": "https://pdf.example.com"},
            "primary_location": {"source": {"display_name": "Nature", "is_in_doaj": True}},
        }
        result = client._normalize_work(work)
        assert result["doi"] == "10.1234/test"
        assert result["pmid"] == "12345"
        assert result["pmc_id"] == "PMC999"
        assert result["title"] == "Test Paper"
        assert result["citation_count"] == 50
        assert result["is_open_access"] is True
        assert result["is_doaj"] is True
        assert len(result["authors"]) == 2
        assert result["authors_full"][0]["last_name"] == "Smith"

    async def test_minimal_work(self, client):
        work = {"id": "W1"}
        result = client._normalize_work(work)
        assert result["title"] == ""
        assert result["doi"] == ""
        assert result["_source"] == "openalex"

    async def test_single_name_author(self, client):
        work = {"authorships": [{"author": {"display_name": "Madonna"}}]}
        result = client._normalize_work(work)
        assert result["authors_full"][0]["last_name"] == "Madonna"

    async def test_none_ids(self, client):
        work = {"ids": None}
        result = client._normalize_work(work)
        assert result["doi"] == ""

    async def test_none_authorships(self, client):
        work = {"authorships": None}
        result = client._normalize_work(work)
        assert result["authors"] == []

    async def test_none_primary_location(self, client):
        work = {"primary_location": None}
        result = client._normalize_work(work)
        assert result["journal"] == ""

    async def test_title_fallback(self, client):
        work = {"title": "Fallback Title"}
        result = client._normalize_work(work)
        assert result["title"] == "Fallback Title"


# ============================================================
# _get_abstract
# ============================================================


class TestGetAbstract:
    async def test_inverted_index(self, client):
        work = {
            "abstract_inverted_index": {
                "This": [0],
                "is": [1],
                "a": [2],
                "test": [3],
            }
        }
        abstract = client._get_abstract(work)
        assert abstract == "This is a test"

    async def test_no_abstract(self, client):
        assert client._get_abstract({}) == ""

    async def test_none_abstract(self, client):
        assert client._get_abstract({"abstract_inverted_index": None}) == ""

    async def test_multi_position_words(self, client):
        work = {
            "abstract_inverted_index": {
                "the": [0, 3],
                "cat": [1],
                "sat": [2],
                "mat": [4],
            }
        }
        abstract = client._get_abstract(work)
        assert abstract == "the cat sat the mat"


async def test_source_batches_cover_every_requested_journal_and_ignore_unrequested_rows(client):
    ids = [f"S{number}" for number in range(1, 52)]
    with patch.object(client, "_make_request", new_callable=AsyncMock) as request:
        request.side_effect = [
            {"results": [{"id": f"https://openalex.org/{sid}"} for sid in ids[:50]]},
            {"results": [{"id": "https://openalex.org/S51"}, {"id": "https://openalex.org/S999"}]},
        ]
        result = await client.get_sources_batch([*ids, "https://openalex.org/S1"])
    assert set(result) == set(ids)
    assert request.await_count == 2


async def test_metadata_does_not_invent_year_or_drop_authors_and_rejects_nonfinite_cost(client):
    work = {"publication_year": None, "authorships": [{"author": {"display_name": f"Author {i}"}} for i in range(12)]}
    normalized = client._normalize_work(work)
    assert normalized["year"] == ""
    assert len(normalized["authors"]) == 12
    for invalid in [float("nan"), float("inf"), -1]:
        warnings = []
        assert client._coerce_cost(invalid, warnings) is None
        assert warnings


# ============================================================
# Provider format of December 2026
# ============================================================

_PUBMED = {"id": "https://openalex.org/S4306525036", "display_name": "PubMed", "type": "repository"}
_PMC = {"id": "https://openalex.org/S2764455111", "display_name": "PubMed Central", "type": "repository"}
_DOAJ = {
    "id": "https://openalex.org/S4306401280",
    "display_name": "DOAJ (DOAJ: Directory of Open Access Journals)",
    "type": "repository",
}
_EUROPE_PMC = {"id": "https://openalex.org/S4306400806", "display_name": "Europe PMC", "type": "repository"}


def _live_work(**changes: Any) -> dict[str, Any]:
    """W1499953770 as /works returned it, trimmed."""
    work: dict[str, Any] = {
        "id": "https://openalex.org/W1499953770",
        "doi": None,
        "ids": {
            "openalex": "https://openalex.org/W1499953770",
            "mag": "1499953770",
            "pmid": "https://pubmed.ncbi.nlm.nih.gov/20640135",
            "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/2900118",
        },
        "title": "The microcirculation in sepsis.",
        "display_name": "The microcirculation in sepsis.",
        "authorships": [{"author": {"display_name": "Ada Author"}}],
        "is_authors_truncated": False,
        "publication_year": 2009,
        "publication_date": "2009-06-01",
        "publication_date_precision": "month",
        "type": "article",
        "open_access": {
            "is_oa": True,
            "oa_status": "green",
            "oa_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC2900118/pdf/",
            "any_repository_has_fulltext": True,
        },
        "best_oa_location": {"pdf_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC2900118/pdf/", "source": _PMC},
        "primary_location": {"source": _PMC, "raw_source_name": "Indian J Anaesth", "raw_type": "Text"},
        "biblio": {"volume": "53", "issue": "3", "first_page": "281", "last_page": "293"},
        "is_retracted": False,
        "cited_by_count": 40,
    }
    return {**work, **changes}


def _query(mock_req: AsyncMock, call: int = -1) -> dict[str, str]:
    url = mock_req.await_args_list[call].args[0]
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _page(count: int, works: list[dict[str, Any]], **meta: Any) -> dict[str, Any]:
    return {"meta": {"count": count, "page": 1, "per_page": 100, "cost_usd": 0.001, **meta}, "results": works}


async def test_live_work_maps_identifier_journal_date_and_biblio(client):
    article = UnifiedArticle.from_openalex(_live_work())
    assert (article.pmid, article.pmc) == ("20640135", "PMC2900118")
    assert (article.journal, article.volume, article.issue, article.pages) == ("Indian J Anaesth", "53", "3", "281-293")
    # The source knows the month only, so the first of the month is not a date.
    assert article.year == 2009
    assert article.publication_date is None

    record = client._normalize_work(_live_work())
    assert (record["pmid"], record["pmc_id"]) == ("20640135", "PMC2900118")
    assert (record["journal"], record["volume"], record["issue"], record["pages"]) == (
        "Indian J Anaesth",
        "53",
        "3",
        "281-293",
    )
    assert (record["year"], record["month"], record["day"]) == ("2009", "06", "")
    assert record["_openalex_source_id"] == ""


@pytest.mark.parametrize(
    ("pmcid", "expected"),
    [
        ("https://www.ncbi.nlm.nih.gov/pmc/articles/11842237", "PMC11842237"),
        ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11842237/", "PMC11842237"),
        ("PMC11842237", "PMC11842237"),
        ("https://example.org/11842237", None),
        (None, None),
    ],
)
async def test_pmcid_is_canonical_or_absent(client, pmcid, expected):
    work = _live_work(ids={"pmcid": pmcid})
    assert UnifiedArticle.from_openalex(work).pmc == expected
    assert client._normalize_work(work)["pmc_id"] == (expected or "")


@pytest.mark.parametrize(
    ("precision", "expected_date", "month", "day"),
    [
        ("day", "2009-06-01", "06", "01"),
        (None, None, "", ""),  # OpenAlex does not know the precision
        ("month", None, "06", ""),
        ("year", None, "", ""),
    ],
)
async def test_date_is_only_as_precise_as_the_source(client, precision, expected_date, month, day):
    work = _live_work(publication_date_precision=precision)
    assert UnifiedArticle.from_openalex(work).to_dict().get("publication_date") == expected_date
    record = client._normalize_work(work)
    assert (record["year"], record["month"], record["day"]) == ("2009", month, day)


async def test_date_of_a_payload_without_a_precision_field_is_kept(client):
    work = _live_work()
    del work["publication_date_precision"]
    assert UnifiedArticle.from_openalex(work).to_dict()["publication_date"] == "2009-06-01"
    record = client._normalize_work(work)
    assert (record["year"], record["month"], record["day"]) == ("2009", "06", "01")


@pytest.mark.parametrize(
    ("location", "journal"),
    [
        (
            {"source": _PUBMED, "raw_source_name": "J Bone &amp; Joint Surg", "raw_type": "Journal Article"},
            "J Bone & Joint Surg",
        ),
        ({"source": _EUROPE_PMC, "raw_source_name": "", "raw_type": "Text"}, None),
        (
            {"source": _DOAJ, "raw_source_name": "Acta Montanistica Slovaca, Vol 8, Iss 4, Pp 204-207 (2003)"},
            "Acta Montanistica Slovaca",
        ),
        (
            {"source": _DOAJ, "raw_source_name": "Journal of Education, Health and Sport, Vol 7, Iss 11 (2017)"},
            "Journal of Education, Health and Sport",
        ),
        ({"source": _DOAJ, "raw_source_name": "Persona, Iss 11, Pp 197-200 (2008)"}, "Persona"),
        ({"source": _DOAJ, "raw_source_name": "Tongxin xuebao, Vol (1995)"}, "Tongxin xuebao"),
        ({"source": _DOAJ, "raw_source_name": "Science &amp; Research (2018)"}, "Science & Research"),
        ({"source": _DOAJ, "raw_source_name": None}, None),
        (
            {"source": {"id": "https://openalex.org/S4306402567", "display_name": "bioRxiv", "type": "repository"}},
            "bioRxiv",
        ),
        ({"source": None, "raw_source_name": "Health Research", "raw_type": "journal-article"}, "Health Research"),
        ({"source": None, "raw_source_name": "DigiNole", "raw_type": "dissertation"}, None),
    ],
)
async def test_journal_is_never_the_index_that_supplied_the_record(client, location, journal):
    work = _live_work(primary_location=location)
    assert UnifiedArticle.from_openalex(work).journal == journal
    assert client._normalize_work(work)["journal"] == (journal or "")


@pytest.mark.parametrize(
    ("first", "last", "pages"),
    [("S13", "S13", "S13"), ("132", None, "132"), ("294", "298", "294-298"), (None, None, None)],
)
async def test_pages_use_one_number_for_a_single_page(client, first, last, pages):
    work = _live_work(biblio={"volume": None, "issue": None, "first_page": first, "last_page": last})
    assert UnifiedArticle.from_openalex(work).pages == pages
    assert client._normalize_work(work)["pages"] == (pages or "")


async def test_null_title_does_not_break_citations(client):
    work = _live_work(title=None, display_name=None)
    article = UnifiedArticle.from_openalex(work)
    assert article.title == "Unknown Title"
    assert "Unknown Title" in article.cite_vancouver()
    assert "Unknown Title" in article.cite_apa()
    assert client._normalize_work(work)["title"] == ""


async def test_diamond_open_access_is_kept():
    article = UnifiedArticle.from_openalex(
        _live_work(open_access={"is_oa": True, "oa_status": "diamond", "oa_url": "https://example.org/a.pdf"})
    )
    assert article.oa_status is OpenAccessStatus.DIAMOND
    assert UnifiedArticle(title="T", primary_source="openalex", oa_status=OpenAccessStatus.DIAMOND).has_open_access


@pytest.mark.parametrize("status", ["diamond", "green"])
async def test_raw_open_access_status_ranks_as_open_access(status):
    from pubmed_search.infrastructure.sources.fulltext_download import FulltextDownloader

    downloader = FulltextDownloader.__new__(FulltextDownloader)
    assert downloader._access_priority(status) == downloader._access_priority("gold")


@pytest.mark.parametrize(
    ("work_type", "expected"),
    [
        ("conference-paper", ArticleType.CONFERENCE_PAPER),
        ("conference-abstract", ArticleType.CONFERENCE_PAPER),
        ("proceedings-article", ArticleType.CONFERENCE_PAPER),
        ("data-paper", ArticleType.JOURNAL_ARTICLE),
        ("software-paper", ArticleType.JOURNAL_ARTICLE),
        ("retraction", ArticleType.OTHER),
        ("study-registration", ArticleType.OTHER),
        ("book", ArticleType.OTHER),
        ("other", ArticleType.UNKNOWN),
    ],
)
async def test_current_work_types_are_mapped(work_type, expected):
    assert UnifiedArticle.from_openalex(_live_work(type=work_type)).article_type is expected


@pytest.mark.parametrize(
    ("years", "expected"),
    [
        ({"min_year": 2021, "max_year": 2023}, "publication_year:2021-2023"),
        ({"min_year": 2021}, "publication_year:2021-"),
        ({"max_year": 2023}, "publication_year:-2023"),
    ],
)
@pytest.mark.parametrize("method", ["search_page", "search_semantic_page"])
async def test_year_limits_use_the_filter_both_modes_accept(client, method, years, expected):
    client._make_request = AsyncMock(return_value=_page(0, []))
    limiter = MagicMock(acquire=AsyncMock())
    with patch("pubmed_search.infrastructure.sources.openalex.get_rate_limiter", return_value=limiter):
        await getattr(client, method)("remimazolam sedation", **years)
    assert _query(client._make_request)["filter"] == expected


async def test_semantic_search_refuses_the_unsupported_doaj_filter(client):
    client._make_request = AsyncMock()
    with pytest.raises(ValueError, match="DOAJ"):
        await client.search_semantic_page("remimazolam sedation", is_doaj=True)
    client._make_request.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "parameter"),
    [
        ("randomi* AND remimazolam", "search.exact"),
        ("wom?n remimazolam", "search.exact"),
        ("what is remimazolam?", "search"),
        ("remimazolam sedation", "search"),
    ],
)
async def test_wildcards_use_the_exact_search_parameter(client, query, parameter):
    client._make_request = AsyncMock(return_value=_page(1, [_live_work()]))
    page = await client.search_page(query)
    sent = _query(client._make_request)
    assert {key: value for key, value in sent.items() if key.startswith("search")} == {parameter: query}
    assert page.metadata["search_parameter"] == parameter
    assert any("no stemming" in warning for warning in page.warnings) is (parameter == "search.exact")


@pytest.mark.parametrize(
    ("query", "parameter", "sent_query", "phrases"),
    [
        ("CYP2C19*2 clopidogrel", "search", '"CYP2C19 2" clopidogrel', '"CYP2C19 2"'),
        ('"CYP2C19*2 carriers" clopidogrel', "search", '"CYP2C19 2 carriers" clopidogrel', '"CYP2C19 2 carriers"'),
        (
            '(HLA-DRB1*04:01 OR HLA-B*15:02) AND "rheumatoid arthritis"',
            "search",
            '("HLA-DRB1 04:01" OR "HLA-B 15:02") AND "rheumatoid arthritis"',
            '"HLA-DRB1 04:01", "HLA-B 15:02"',
        ),
        ("TPMT*3A AND randomi*", "search.exact", '"TPMT 3A" AND randomi*', '"TPMT 3A"'),
        # Diplotypes: OpenAlex answers HTTP 400 to a phrase that still holds "*2"
        ("CYP2D6*1/*2 tamoxifen", "search", '"CYP2D6 1/2" tamoxifen', '"CYP2D6 1/2"'),
        ('"CYP2C19*17/*17 genotype"', "search", '"CYP2C19 17/17 genotype"', '"CYP2C19 17/17 genotype"'),
        ('"CYP2C19 *2" clopidogrel', "search", '"CYP2C19 2" clopidogrel', '"CYP2C19 2"'),
        (
            "CYP2D6*36+*10 OR CYP2D6*1/*1xN",
            "search",
            '"CYP2D6 36+10" OR "CYP2D6 1/1xN"',
            '"CYP2D6 36+10", "CYP2D6 1/1xN"',
        ),
        ("CYP2C19*2/CYP2C19*17", "search", '"CYP2C19 2/CYP2C19 17"', '"CYP2C19 2/CYP2C19 17"'),
    ],
)
async def test_allele_names_are_phrases_not_wildcards(client, query, parameter, sent_query, phrases):
    # OpenAlex indexes CYP2C19*2 as "CYP2C19" and "2"; as a wildcard it matches CYP2C1902 instead.
    client._make_request = AsyncMock(return_value=_page(1, [_live_work()]))
    page = await client.search_page(query)
    sent = _query(client._make_request)
    assert {key: value for key, value in sent.items() if key.startswith("search")} == {parameter: sent_query}
    assert [warning for warning in page.warnings if "allele" in warning] == [
        f"OpenAlex searched allele names as phrases, because it reads * as a wildcard: {phrases}"
    ]


async def test_truncated_author_lists_are_reported(client):
    client._make_request = AsyncMock(
        return_value=_page(
            2, [_live_work(), _live_work(id="https://openalex.org/W4415426941", is_authors_truncated=True)]
        )
    )
    page = await client.search_page("global burden")
    selected = _query(client._make_request)["select"].split(",")
    assert {"is_authors_truncated", "publication_date_precision", "biblio"} <= set(selected)
    assert page.warnings == ["OpenAlex lists only the first 100 authors of: W4415426941"]


async def test_keyless_paging_uses_constant_size_numbered_pages(client):
    works = [_live_work(id=f"https://openalex.org/W{number}") for number in range(1, 301)]
    client._make_request = AsyncMock(
        side_effect=[_page(697, works[start : start + 100], page=start // 100 + 1) for start in (0, 100, 200)]
    )
    page = await client.search_cursor("remimazolam elderly", max_results=230, max_pages=3)

    sent = [_query(client._make_request, call) for call in range(3)]
    assert [(query["page"], query["per_page"]) for query in sent] == [("1", "100"), ("2", "100"), ("3", "100")]
    assert all("cursor" not in query for query in sent)
    assert [item["id"] for item in page.items] == [work["id"] for work in works[:230]]
    assert page.cursor is None
    assert any("OPENALEX_API_KEY" in warning for warning in page.warnings)


async def test_keyless_paging_stops_when_the_results_are_exhausted(client):
    client._make_request = AsyncMock(return_value=_page(1, [_live_work()]))
    page = await client.search_cursor("remimazolam elderly", max_results=500, max_pages=5)
    assert client._make_request.await_count == 1
    assert (len(page.items), page.cursor, page.warnings) == (1, None, [])


async def test_keyed_paging_follows_the_cursor():
    client = OpenAlexClient(email="test@example.com", api_key="oa-key")
    client._make_request = AsyncMock(return_value=_page(697, [_live_work()], next_cursor="next"))
    page = await client.search_cursor("remimazolam elderly", max_results=1, max_pages=1)
    sent = _query(client._make_request)
    assert (sent["cursor"], sent["per_page"], "page" in sent) == ("*", "1", False)
    assert (page.cursor, page.warnings) == ("next", [])
