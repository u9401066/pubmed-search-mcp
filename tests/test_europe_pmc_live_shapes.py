"""Europe PMC payloads as served in December 2026, trimmed, through the client and the mapper."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from pubmed_search.application.unified.policies import is_preprint
from pubmed_search.domain.entities.article import ArticleType
from pubmed_search.domain.services.article_mapper import article_from_europe_pmc
from pubmed_search.infrastructure.sources import search_alternate_source_adapter
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.europe_pmc import EPMC_API_BASE, EuropePMCClient
from pubmed_search.infrastructure.sources.figure_client import FigureClient
from pubmed_search.infrastructure.sources.preprints import MedBioRxivClient
from pubmed_search.shared.async_utils import RetryableOperationError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

# search?resultType=lite, PMID 43028242 and 42294842
LITE_RESEARCH = {
    "id": "43028242",
    "source": "MED",
    "pmid": "43028242",
    "doi": "10.3390/ijms27219997",
    "title": "Recombinant Hyaluronic Acid Produced in &lt;i&gt;Escherichia coli&lt;/i&gt;: Purification.",
    "authorString": "Iaconisi GN, Dolce V, Capobianco L.",
    "journalTitle": "Int J Mol Sci",
    "issue": "21",
    "journalVolume": "27",
    "pubYear": "2026",
    "pageInfo": "9997",
    "pubType": "research-article; journal article",
    "citedByCount": 0,
    "firstPublicationDate": "2026-11-09",
}
LITE_TRIAL = {
    "id": "42294842",
    "source": "MED",
    "pmid": "42294842",
    "title": "A phase III trial.",
    "authorString": "Smith J.",
    "journalTitle": "N Engl J Med",
    "pubYear": "2026",
    "pubType": "clinical trial, phase iii; multicenter study; randomized controlled trial; journal article",
    "citedByCount": 7,
    "firstPublicationDate": "2026-06-13",
}
# search?resultType=core
CORE_ARTICLE = {
    "id": "43219946",
    "source": "MED",
    "pmid": "43219946",
    "title": "&lt;b&gt;Early piperacillin/tazobactam administration&lt;/b&gt;. ",
    "authorString": "Liu L, Stanford COVID-19 Biobank.",
    "authorList": {
        "author": [
            {"fullName": "Liu L", "lastName": "Liu", "firstName": "Lu", "initials": "L"},
            {"collectiveName": "Stanford COVID-19 Biobank"},
        ]
    },
    "journalInfo": {
        "issue": "3",
        "volume": "40",
        "yearOfPublication": 2027,
        "journal": {
            "medlineAbbreviation": "Pak J Pharm Sci",
            "title": "Pakistan journal of pharmaceutical sciences",
            "isoabbreviation": "Pak J Pharm Sci",
        },
    },
    "pubYear": "2027",
    "pageInfo": "889-897",
    "abstractText": "<h4>Background</h4>Mortality was lower (p &lt; 0.05), <i>E. coli</i> 10<sup>9</sup>/L."
    "<h4>Results: </h4><p>Risk was < 5% and > 1%.</p>",
    "pubTypeList": {"pubType": ["Journal Article", "Observational Study"]},
    "citedByCount": 0,
    "firstPublicationDate": "2026-12-20",
}
CORE_PREPRINT = {
    "id": "PPR1302924",
    "source": "PPR",
    "doi": "10.64898/2026.08.18.26360666",
    "title": "Local retraining mitigates domain shift in sepsis prediction",
    "authorString": "Champeaux S, Booth J.",
    "pubYear": "2026",
    "abstractText": "<h4>Background</h4>  Machine learning models.",
    "pubTypeList": {"pubType": ["Preprint"]},
    "bookOrReportDetails": {"publisher": "medRxiv", "yearOfPublication": 2026},
    "citedByCount": 0,
    "firstPublicationDate": "2026-08-21",
}
ANNOTATIONS = [
    {
        "source": "MED",
        "extId": "33301246",
        "pmcid": "PMC7745181",
        "annotations": [
            {
                "prefix": "nchored SARS-CoV-2 full-length",
                "exact": "spike protein",
                "postfix": "protein.",
                "tags": [{"name": "GpV", "uri": "https://www.uniprot.org/uniprotkb/P31340/entry"}],
                "id": "http://europepmc.org/article/MED/33301246#europepmc-7587",
                "type": "Gene_Proteins",
                "section": "Abstract (http://purl.org/dc/terms/abstract)",
                "provider": "Europe PMC",
            },
            {
                "exact": "Emergency",
                "tags": [{"name": "Emergencies", "uri": "http://purl.obolibrary.org/obo/NCIT_C62648"}],
                "type": "COVoc",
                "section": "Article (http://semanticscience.org/resource/SIO_001029)",
            },
        ],
        "fullTextIdList": ["PMC7745181"],
    }
]


@pytest.fixture
async def client() -> AsyncIterator[EuropePMCClient]:
    client = EuropePMCClient()
    yield client
    await client.close()


def _search_payload(*rows: dict[str, Any], hits: int | None = None) -> dict[str, Any]:
    return {"version": "6.9", "hitCount": len(rows) if hits is None else hits, "resultList": {"result": list(rows)}}


def _transport(client: Any, response: httpx.Response) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return response

    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client._MAX_RETRIES = 0
    return requests


async def test_lite_record_cites_the_journal_not_the_database(client: EuropePMCClient) -> None:
    article = article_from_europe_pmc(client._normalize_article(LITE_RESEARCH))

    assert article.title == "Recombinant Hyaluronic Acid Produced in Escherichia coli: Purification."
    assert [author.full_name for author in article.authors] == ["Iaconisi GN", "Dolce V", "Capobianco L"]
    assert (article.journal, article.journal_abbrev) == ("Int J Mol Sci", "Int J Mol Sci")
    assert article.article_type is ArticleType.JOURNAL_ARTICLE
    assert "Int J Mol Sci. 2026;27(21):9997" in article.cite_vancouver()


async def test_publication_type_and_citation_count_reach_the_article(client: EuropePMCClient) -> None:
    article = article_from_europe_pmc(client._normalize_article(LITE_TRIAL))

    assert article.article_type is ArticleType.RANDOMIZED_CONTROLLED_TRIAL
    assert article.citation_metrics is not None
    assert article.citation_metrics.citation_count == 7

    without_count = {key: value for key, value in LITE_TRIAL.items() if key != "citedByCount"}
    assert article_from_europe_pmc(client._normalize_article(without_count)).citation_metrics is None


async def test_core_record_is_complete_and_plain(client: EuropePMCClient) -> None:
    row = client._normalize_article(CORE_ARTICLE)

    assert row["title"] == "Early piperacillin/tazobactam administration."
    assert row["abstract"] == (
        "Background: Mortality was lower (p < 0.05), E. coli 10(9)/L. Results: Risk was < 5% and > 1%."
    )
    assert (row["volume"], row["issue"]) == ("40", "3")
    assert (row["journal"], row["journal_abbrev"]) == (
        "Pakistan journal of pharmaceutical sciences",
        "Pak J Pharm Sci",
    )
    assert row["pub_type"] == "Journal Article; Observational Study"
    assert row["authors"] == ["Liu L", "Stanford COVID-19 Biobank"]
    assert row["authors_full"][1] == {"collective_name": "Stanford COVID-19 Biobank"}
    # The online date is in another year than the issue: its month is not March 2027's.
    assert (row["year"], row["month"], row["day"]) == ("2027", "", "")


async def test_a_single_publication_type_may_be_a_string(client: EuropePMCClient) -> None:
    row = client._normalize_article({**CORE_ARTICLE, "pubTypeList": {"pubType": "Letter"}})

    assert article_from_europe_pmc(row).article_type is ArticleType.LETTER


@pytest.mark.parametrize(
    "record",
    [
        CORE_PREPRINT,
        # Authorea: a prefix no rule knows.
        {**CORE_PREPRINT, "doi": "10.22541/au.176", "bookOrReportDetails": {"publisher": "Authorea"}},
        # lite, without a publication type
        {key: value for key, value in CORE_PREPRINT.items() if key not in {"pubTypeList", "bookOrReportDetails"}},
    ],
    ids=["medrxiv", "other-server", "no-type"],
)
async def test_every_ppr_record_is_a_preprint(client: EuropePMCClient, record: dict[str, Any]) -> None:
    article = article_from_europe_pmc(client._normalize_article(record))

    assert article.article_type is ArticleType.PREPRINT
    assert is_preprint(article, ArticleType)
    publisher = record.get("bookOrReportDetails", {}).get("publisher")
    assert article.journal == (f"{publisher} (preprint)" if publisher else None)
    assert article.journal_abbrev is None


async def test_unified_search_requests_records_with_abstracts() -> None:
    client = EuropePMCClient()
    try:
        with (
            patch("pubmed_search.infrastructure.sources.get_europe_pmc_client", return_value=client),
            patch.object(client, "_make_request", AsyncMock(return_value=_search_payload(CORE_ARTICLE))) as request,
        ):
            result = await search_alternate_source_adapter("sepsis", "europe_pmc")
    finally:
        await client.close()

    assert parse_qs(urlsplit(request.await_args.args[0]).query)["resultType"] == ["core"]
    assert result.items[0]["abstract"].startswith("Background: ")


async def test_citation_rows_keep_journal_volume_and_type(client: EuropePMCClient) -> None:
    payload = {
        "hitCount": 1,
        "citationList": {
            "citation": [
                {
                    "source": "MED",
                    "id": "43216370",
                    "citationType": "journal article",
                    "title": "Reactogenicity of three COVID-19 vaccines.",
                    "authorString": "Kawai N, Doniwa KI.",
                    "journalAbbreviation": "Vaccine",
                    "pubYear": 2026,
                    "volume": "98",
                    "pageInfo": "129484",
                    "citedByCount": 0,
                }
            ]
        },
    }
    with patch.object(client, "_make_request", AsyncMock(return_value=payload)):
        row = (await client.get_citations("MED", "33301246"))[0]

    assert {key: row[key] for key in ("pmid", "journal", "volume", "pub_type", "year")} == {
        "pmid": "43216370",
        "journal": "Vaccine",
        "volume": "98",
        "pub_type": "journal article",
        "year": "2026",
    }


async def test_an_unknown_record_is_absent_not_blank(client: EuropePMCClient) -> None:
    payload = {"version": "6.9", "hitCount": 0, "request": {"id": "99999999", "source": "MED"}, "result": {}}
    with patch.object(client, "_make_request", AsyncMock(return_value=payload)):
        assert await client.get_article("MED", "99999999") is None


# ----------------------------------------------------------------------------
# Annotations API (replaces the retired textMinedTerms endpoint)
# ----------------------------------------------------------------------------


async def test_annotations_use_the_words_of_the_article(client: EuropePMCClient) -> None:
    requests = _transport(client, httpx.Response(200, json=ANNOTATIONS))

    terms = await client.get_text_mined_terms("MED", "33301246", "GENE_PROTEIN")

    assert requests[0].url.path == "/europepmc/annotations_api/annotationsByArticleIds"
    assert dict(requests[0].url.params) == {
        "articleIds": "MED:33301246",
        "format": "JSON",
        "type": "Gene_Proteins",
    }
    # Europe PMC links "spike protein" to an unrelated protein, so the tag stays apart.
    assert terms[0] == {
        "term": "spike protein",
        "semantic_type": "GENE_PROTEIN",
        "section": "Abstract",
        "tags": [{"name": "GpV", "uri": "https://www.uniprot.org/uniprotkb/P31340/entry"}],
    }
    assert terms[1]["semantic_type"] == "COVoc"


@pytest.mark.parametrize("payload", [[], [{"source": "MED", "extId": "1", "annotations": []}]])
async def test_an_article_without_annotations_is_empty(client: EuropePMCClient, payload: list[Any]) -> None:
    _transport(client, httpx.Response(200, json=payload))

    assert await client.get_text_mined_terms("MED", "1") == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"status": 404, "error": "Not Found"}),
        httpx.Response(200, json={"semanticTypeList": {"semanticType": []}}),
    ],
    ids=["endpoint-gone", "changed-shape"],
)
async def test_a_retired_annotation_endpoint_is_an_error(client: EuropePMCClient, response: httpx.Response) -> None:
    _transport(client, response)

    with pytest.raises(APIRequestError):
        await client.get_text_mined_terms("MED", "33301246")


async def test_an_unknown_annotation_type_is_never_sent(client: EuropePMCClient) -> None:
    # The API answers an unknown type with an empty list, which would read as "no annotations".
    requests = _transport(client, httpx.Response(200, json=[]))

    with pytest.raises(ValueError, match="EFO"):
        await client.get_text_mined_terms("MED", "33301246", "EFO")
    assert requests == []


# ----------------------------------------------------------------------------
# fullTextXML answers 500 for articles outside the open-access subset
# ----------------------------------------------------------------------------

NOT_SERVED = {
    "timestamp": "2026-12-23T23:03:04.237+00:00",
    "status": 500,
    "error": "Internal Server Error",
    "path": "/europepmc/webservices/rest/PMC4486984/fullTextXML",
}


async def test_full_text_that_is_not_served_is_absent_without_retries(client: EuropePMCClient) -> None:
    requests = _transport(client, httpx.Response(500, json=NOT_SERVED))
    client._MAX_RETRIES = 3

    assert await client.get_fulltext_xml("PMC4486984") is None
    assert len(requests) == 1
    # With XML as the only accepted type the error body is empty.
    assert "application/json" in requests[0].headers["accept"]


@pytest.mark.parametrize(
    ("response", "path"),
    [
        (httpx.Response(503, json={**NOT_SERVED, "status": 503}), "PMC4486984/fullTextXML"),
        (httpx.Response(500, text="<html>proxy error</html>"), "PMC4486984/fullTextXML"),
        (httpx.Response(500, json={**NOT_SERVED, "path": "/search"}), "search"),
    ],
    ids=["unavailable", "gateway-page", "other-endpoint"],
)
async def test_other_server_errors_stay_retryable(client: EuropePMCClient, response: httpx.Response, path: str) -> None:
    _transport(client, response)

    with pytest.raises(RetryableOperationError):
        await client._make_request(f"{EPMC_API_BASE}/{path}", expect_json=False)


async def test_figure_client_shares_the_not_served_rule() -> None:
    client = FigureClient()
    await client.close()
    requests = _transport(client, httpx.Response(500, json=NOT_SERVED))
    client._MAX_RETRIES = 3

    assert await client._fetch_epmc_xml("PMC4486984") is None
    assert len(requests) == 1
    assert "application/json" in requests[0].headers["accept"]


# ----------------------------------------------------------------------------
# medRxiv and bioRxiv search through Europe PMC
# ----------------------------------------------------------------------------


async def test_medrxiv_search_is_a_keyword_search_of_the_whole_server() -> None:
    client = MedBioRxivClient()
    other_server = {**CORE_PREPRINT, "bookOrReportDetails": {"publisher": "bioRxiv"}}
    payload = _search_payload(CORE_PREPRINT, other_server, CORE_ARTICLE, hits=370)
    try:
        with patch.object(client, "_make_request", AsyncMock(return_value=payload)) as request:
            page = await client.search_medrxiv("sepsis OR prediction", limit=5, min_year=2024)
    finally:
        await client.close()

    sent = parse_qs(urlsplit(request.await_args.args[0]).query)
    assert sent["query"] == [page.query]
    assert page.query == (
        '((sepsis OR prediction) AND SRC:PPR AND PUBLISHER:"medRxiv") AND FIRST_PDATE:[2024-01-01 TO *]'
    )
    assert sent["pageSize"] == ["5"]
    assert page.total == 370
    # Only this server's preprints: the server name becomes the journal label.
    assert [item.to_dict() for item in page.items] == [
        {
            "id": "10.64898/2026.08.18.26360666",
            "title": "Local retraining mitigates domain shift in sepsis prediction",
            "abstract": "Background: Machine learning models.",
            "authors": ["Champeaux S", "Booth J"],
            "published": "2026-08-21",
            "updated": None,
            "source": "medrxiv",
            "categories": [],
            "pdf_url": None,
            "doi": "10.64898/2026.08.18.26360666",
            "source_url": "https://www.medrxiv.org/content/10.64898/2026.08.18.26360666",
        }
    ]
