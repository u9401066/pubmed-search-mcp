"""Comprehensive tests for PreprintSearcher, ArXivClient, MedBioRxivClient."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.preprints import (
    ArXivClient,
    MedBioRxivClient,
    PreprintArticle,
    PreprintSearcher,
    compile_arxiv_query,
    compile_rxiv_query,
)

# ============================================================
# PreprintArticle (extended)
# ============================================================


@pytest.mark.parametrize(
    ("query", "compiled"),
    [
        # Sent as "all:a b c", arXiv answered 485 records matching any of the words.
        ("remimazolam delirium elderly", "all:remimazolam AND all:delirium AND all:elderly"),
        ('"heart failure" machine learning', 'all:"heart failure" AND all:machine AND all:learning'),
        ("sepsis OR shock", "all:sepsis OR all:shock"),
        ("(sepsis OR shock) prediction", "(all:sepsis OR all:shock) AND all:prediction"),
        ("sepsis NOT neonatal", "all:sepsis ANDNOT all:neonatal"),
        ("sepsis AND NOT neonatal", "all:sepsis ANDNOT all:neonatal"),
        # arXiv does not index stop words; requiring one matches nothing.
        ("Effect of fluids on the kidney?", "all:Effect AND all:fluids AND all:kidney"),
        ("COVID-19: IL-6/STAT3", "all:COVID-19 AND all:IL-6/STAT3"),
        # Nor does it index punctuation or "and/or".
        ("sepsis - prediction", "all:sepsis AND all:prediction"),
        ("sepsis \u2013 prediction", "all:sepsis AND all:prediction"),
        ("Obesity & diabetes", "all:Obesity AND all:diabetes"),
        ("sepsis > 65 years", "all:sepsis AND all:65 AND all:years"),
        ("sepsis and/or mortality", "all:sepsis AND all:mortality"),
        ('sepsis OR "-" shock', "all:sepsis OR all:shock"),
        ("(-) TNF-\u03b1 >65 5%", "all:TNF-\u03b1 AND all:>65 AND all:5%"),
        # Unbalanced parentheses and quotes are dropped.
        ('sepsis) OR (shock "x', "all:sepsis OR all:shock AND all:x"),
        ("sepsis AND () OR", "all:sepsis"),
    ],
)
def test_compile_arxiv_query_requires_every_term(query: str, compiled: str):
    assert compile_arxiv_query(query) == compiled
    assert compile_arxiv_query(query, ["q-bio", "stat"]) == f"({compiled}) AND (cat:q-bio* OR cat:stat*)"


@pytest.mark.parametrize(
    "query", ["NOT review", "sepsis OR NOT review", "(NOT review) sepsis", "of the", "()", "- & and/or"]
)
def test_compile_arxiv_query_rejects_what_arxiv_cannot_express(query: str):
    with pytest.raises(ValueError, match="arXiv"):
        compile_arxiv_query(query)


def test_compile_rxiv_query_keeps_the_callers_syntax():
    assert compile_rxiv_query("a OR b", "medrxiv") == '(a OR b) AND SRC:PPR AND PUBLISHER:"medRxiv"'
    assert compile_rxiv_query("a", "biorxiv", max_year=2025) == (
        '((a) AND SRC:PPR AND PUBLISHER:"bioRxiv") AND FIRST_PDATE:[* TO 2025-12-31]'
    )
    with pytest.raises(ValueError, match="non-empty"):
        compile_rxiv_query(" ", "medrxiv")


class TestPreprintArticleExtended:
    async def test_to_dict_complete(self):
        article = PreprintArticle(
            id="2301.00001",
            title="Test Paper",
            abstract="Short abstract",
            authors=["John Doe", "Jane Smith"],
            published="2023-01-15",
            updated="2023-02-01",
            source="arxiv",
            categories=["cs.AI", "q-bio"],
            pdf_url="https://arxiv.org/pdf/2301.00001.pdf",
            doi="10.48550/arXiv.2301.00001",
        )
        d = article.to_dict()
        assert d["id"] == "2301.00001"
        assert d["title"] == "Test Paper"
        assert d["source"] == "arxiv"
        assert d["doi"] == "10.48550/arXiv.2301.00001"
        assert "arxiv.org/abs/2301.00001" in d["source_url"]

    async def test_to_dict_preserves_long_abstract(self):
        article = PreprintArticle(
            id="1",
            title="T",
            abstract="A" * 600,
            authors=[],
            published="2023-01-01",
            updated=None,
            source="arxiv",
            categories=[],
            pdf_url=None,
            doi=None,
        )
        d = article.to_dict()
        assert d["abstract"] == article.abstract

    async def test_source_url_medrxiv(self):
        article = PreprintArticle(
            id="1",
            title="T",
            abstract="A",
            authors=[],
            published="2023-01-01",
            updated=None,
            source="medrxiv",
            categories=[],
            pdf_url=None,
            doi="10.1101/2023.01.01.123456",
        )
        assert "medrxiv.org" in article._get_source_url()

    async def test_source_url_biorxiv(self):
        article = PreprintArticle(
            id="1",
            title="T",
            abstract="A",
            authors=[],
            published="2023-01-01",
            updated=None,
            source="biorxiv",
            categories=[],
            pdf_url=None,
            doi="10.1101/2023.01.01.999999",
        )
        assert "biorxiv.org" in article._get_source_url()

    async def test_source_url_no_doi(self):
        article = PreprintArticle(
            id="1",
            title="T",
            abstract="A",
            authors=[],
            published="",
            updated=None,
            source="medrxiv",
            categories=[],
            pdf_url=None,
            doi=None,
        )
        assert article._get_source_url() == ""

    async def test_source_url_unknown_source(self):
        article = PreprintArticle(
            id="1",
            title="T",
            abstract="A",
            authors=[],
            published="",
            updated=None,
            source="unknown",
            categories=[],
            pdf_url=None,
            doi=None,
        )
        assert article._get_source_url() == ""


# ============================================================
# ArXivClient (extended)
# ============================================================


class TestArXivClientExtended:
    @patch("httpx.AsyncClient")
    async def test_search_with_atom_response(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client

        xml_response = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:arxiv="http://arxiv.org/schemas/atom">
            <entry>
                <id>http://arxiv.org/abs/2301.00001v1</id>
                <title>Test Paper Title</title>
                <summary>Test abstract content</summary>
                <author><name>John Doe</name></author>
                <author><name>Jane Smith</name></author>
                <published>2023-01-15T00:00:00Z</published>
                <updated>2023-01-20T00:00:00Z</updated>
                <category term="cs.AI"/>
                <link title="pdf" href="https://arxiv.org/pdf/2301.00001v1"/>
                <arxiv:doi>10.48550/arXiv.2301.00001</arxiv:doi>
            </entry>
        </feed>"""

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = xml_response
        mock_response.raise_for_status = MagicMock()

        client = ArXivClient()
        client._execute_request = AsyncMock(return_value=mock_response)
        results = await client.search("deep learning", limit=10)

        assert len(results) == 1
        assert results[0].title == "Test Paper Title"
        assert results[0].source == "arxiv"
        assert len(results[0].authors) == 2
        assert results[0].doi == "10.48550/arXiv.2301.00001"

    @patch("httpx.AsyncClient")
    async def test_search_empty_result(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        mock_response.raise_for_status = MagicMock()

        client = ArXivClient()
        client._execute_request = AsyncMock(return_value=mock_response)
        results = await client.search("nonexistent topic xyz")
        assert results == []

    @patch("httpx.AsyncClient")
    async def test_search_exception(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client
        client = ArXivClient()
        client._execute_request = AsyncMock(side_effect=Exception("network error"))
        with pytest.raises(APIRequestError):
            await client.search("test")

    @patch("httpx.AsyncClient")
    async def test_get_by_id(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client

        xml_response = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
            <entry>
                <id>http://arxiv.org/abs/2301.00001v1</id>
                <title>Found Paper</title>
                <summary>Abstract</summary>
                <published>2023-01-15T00:00:00Z</published>
            </entry>
        </feed>"""

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = xml_response
        mock_response.raise_for_status = MagicMock()

        client = ArXivClient()
        client._execute_request = AsyncMock(return_value=mock_response)
        result = await client.get_by_id("2301.00001")
        assert result is not None
        assert result.title == "Found Paper"

    @patch("httpx.AsyncClient")
    async def test_get_by_id_not_found(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        mock_response.raise_for_status = MagicMock()

        client = ArXivClient()
        client._execute_request = AsyncMock(return_value=mock_response)
        assert await client.get_by_id("9999.99999") is None

    @patch("httpx.AsyncClient")
    async def test_get_by_id_error(self, MockClient):
        mock_client = AsyncMock()
        mock_client.is_closed = False
        MockClient.return_value = mock_client
        client = ArXivClient()
        client._execute_request = AsyncMock(side_effect=Exception("error"))
        with pytest.raises(APIRequestError):
            await client.get_by_id("2301.00001")


# ============================================================
# MedBioRxivClient (extended)
# ============================================================


def _ppr_response(*records: dict[str, object]) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.headers = {}
    response.json.return_value = {"hitCount": len(records), "resultList": {"result": list(records)}}
    return response


def _ppr_record(publisher: str, **fields: object) -> dict[str, object]:
    return {
        "id": "PPR1",
        "source": "PPR",
        "doi": "10.64898/2026.01.01.123456",
        "title": "Study",
        "authorString": "Smith J, Doe A.",
        "pubYear": "2026",
        "firstPublicationDate": "2026-01-15",
        "bookOrReportDetails": {"publisher": publisher},
        **fields,
    }


class TestMedBioRxivClientExtended:
    @pytest.mark.parametrize(("server", "publisher"), [("medrxiv", "medRxiv"), ("biorxiv", "bioRxiv")])
    async def test_search_maps_the_servers_own_preprints(self, server: str, publisher: str):
        client = MedBioRxivClient()
        client._execute_request = AsyncMock(
            return_value=_ppr_response(_ppr_record(publisher), _ppr_record("Research Square"))
        )
        page = await getattr(client, f"search_{server}")("COVID-19 treatment")

        assert [item.source for item in page.items] == [server]
        assert page.items[0].authors == ["Smith J", "Doe A"]
        assert page.total == 2

    async def test_a_preprint_without_a_doi_keeps_its_europe_pmc_id(self):
        client = MedBioRxivClient()
        client._execute_request = AsyncMock(return_value=_ppr_response(_ppr_record("medRxiv", doi=None)))
        item = (await client.search_medrxiv("COVID")).items[0]
        assert (item.id, item.doi) == ("PPR1", None)

    async def test_search_error(self):
        client = MedBioRxivClient()
        client._execute_request = AsyncMock(side_effect=Exception("network error"))
        with pytest.raises(APIRequestError):
            await client.search_medrxiv("test")

    async def test_limit_is_sent_to_the_provider(self):
        client = MedBioRxivClient()
        client._execute_request = AsyncMock(return_value=_ppr_response())
        assert (await client.search_medrxiv("test", limit=5)).items == []
        assert "pageSize=5" in client._execute_request.await_args.args[0]


# ============================================================
# PreprintSearcher (extended)
# ============================================================


class TestPreprintSearcherExtended:
    @patch.object(ArXivClient, "search", new_callable=AsyncMock)
    @patch.object(MedBioRxivClient, "search_medrxiv", new_callable=AsyncMock)
    @patch.object(MedBioRxivClient, "search_biorxiv", new_callable=AsyncMock)
    async def test_search_all_sources(self, mock_bio, mock_med, mock_arxiv):
        mock_arxiv.return_value = [
            PreprintArticle(
                id="1",
                title="arXiv paper",
                abstract="",
                authors=[],
                published="",
                updated=None,
                source="arxiv",
                categories=[],
                pdf_url=None,
                doi=None,
            ),
        ]
        mock_med.return_value = SourceSearchPage(
            source="medrxiv",
            total=370,
            items=[
                PreprintArticle(
                    id="2",
                    title="medRxiv paper",
                    abstract="",
                    authors=[],
                    published="",
                    updated=None,
                    source="medrxiv",
                    categories=[],
                    pdf_url=None,
                    doi=None,
                ),
            ],
        )
        mock_bio.return_value = SourceSearchPage.empty("biorxiv")

        searcher = PreprintSearcher()
        result = await searcher.search("deep learning")
        assert result["total"] == 2
        assert "arxiv" in result["by_source"]
        assert "medrxiv" in result["by_source"]
        assert "biorxiv" in result["by_source"]
        assert result["total_available"] == {"medrxiv": 370}

    @patch.object(ArXivClient, "search", new_callable=AsyncMock)
    async def test_search_specific_sources(self, mock_arxiv):
        mock_arxiv.return_value = []
        searcher = PreprintSearcher()
        result = await searcher.search("test", sources=["arxiv"])
        assert "arxiv" in result["by_source"]
        assert "medrxiv" not in result["by_source"]

    @patch.object(MedBioRxivClient, "search_medrxiv", new_callable=AsyncMock)
    @patch.object(ArXivClient, "search", new_callable=AsyncMock)
    async def test_search_collects_adapter_errors(self, mock_arxiv, mock_med):
        mock_arxiv.return_value = [
            PreprintArticle(
                id="1",
                title="Working source",
                abstract="",
                authors=[],
                published="",
                updated=None,
                source="arxiv",
                categories=[],
                pdf_url=None,
                doi=None,
            ),
        ]
        mock_med.side_effect = RuntimeError("medrxiv offline")

        searcher = PreprintSearcher()
        result = await searcher.search("test", sources=["arxiv", "medrxiv"])

        assert result["total"] == 1
        assert len(result["articles"]) == 1
        assert result["errors"] == ["medrxiv: Source adapter failed"]

    @patch.object(ArXivClient, "get_by_id", new_callable=AsyncMock)
    async def test_get_arxiv_paper_found(self, mock_get):
        mock_get.return_value = PreprintArticle(
            id="2301.00001",
            title="Found",
            abstract="",
            authors=[],
            published="",
            updated=None,
            source="arxiv",
            categories=[],
            pdf_url=None,
            doi=None,
        )
        searcher = PreprintSearcher()
        result = await searcher.get_arxiv_paper("2301.00001")
        assert result["title"] == "Found"

    @patch.object(ArXivClient, "get_by_id", new_callable=AsyncMock)
    async def test_get_arxiv_paper_not_found(self, mock_get):
        mock_get.return_value = None
        searcher = PreprintSearcher()
        assert await searcher.get_arxiv_paper("9999.99999") is None
