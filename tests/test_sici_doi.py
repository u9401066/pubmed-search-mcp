"""SICI DOIs, which older Wiley records in PubMed still carry.

Every DOI in ``SICI_DOIS`` comes from a live PubMed record and is served by
Crossref when it is percent-encoded.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.domain.value_objects.article_identifiers import normalize_doi, try_normalize_doi
from pubmed_search.infrastructure.sources.crossref import CrossRefClient
from pubmed_search.infrastructure.sources.unpaywall import UnpaywallClient
from pubmed_search.shared.article_identity import doi_resolver_url

SICI_DOI = "10.1002/(sici)1097-0258(19980430)17:8<841::aid-sim781>3.0.co;2-d"
SICI_DOIS = (
    SICI_DOI,  # PMID 9595615
    "10.1002/(sici)1097-0258(19981230)17:24<2923::aid-sim104>3.0.co;2-#",  # PMID 9921610
    "10.1002/(sici)1097-0142(19971215)80:12+<2749::aid-cncr55>3.3.co;2-k",  # PMID 9406734
)


@pytest.mark.parametrize("doi", SICI_DOIS)
def test_sici_doi_is_a_valid_identifier(doi: str) -> None:
    assert normalize_doi(doi.upper()) == doi
    assert normalize_doi(doi_resolver_url(doi)) == doi


@pytest.mark.parametrize(
    "value",
    [
        "10.1000/abc</doi>",
        "10.1000/a<script>x",
        "10.1000/a<1>x",
        "10.1000/a#fragment",
        f"{SICI_DOI}</doi>",
    ],
)
def test_markup_and_fragments_are_still_rejected(value: str) -> None:
    assert try_normalize_doi(value) is None


@pytest.mark.parametrize("doi", SICI_DOIS)
def test_reference_parser_reads_the_whole_sici_doi(doi: str) -> None:
    entry = f"Thompson SG. Heterogeneity in meta-analysis. Stat Med. 1998;17(8):841-56. doi: {doi}. PMID: 9595615"
    parsed = parse_reference_text(entry, index=1)
    assert (parsed.doi, parsed.pmid, parsed.year) == (doi, "9595615", "1998")

    linked = parse_reference_text(f"Thompson SG. Title. Stat Med. 1998;17:841. {doi_resolver_url(doi)}", index=1)
    assert linked.doi == doi


def test_reference_parser_does_not_read_markup_after_a_plain_doi() -> None:
    assert parse_reference_text("Smith J. Title. 2020. <doi>10.1000/abc</doi>", index=1).doi == "10.1000/abc"


async def test_clients_request_the_encoded_sici_doi() -> None:
    encoded = "10.1002%2F(sici)1097-0258(19980430)17%3A8%3C841%3A%3Aaid-sim781%3E3.0.co%3B2-d"
    crossref = CrossRefClient(email="library@example.org")
    crossref._make_request = AsyncMock(return_value={"DOI": SICI_DOI})  # type: ignore[method-assign]
    assert await crossref.get_work(SICI_DOI) == {"DOI": SICI_DOI}
    assert crossref._make_request.await_args.args[0].endswith(encoded.replace("(", "%28").replace(")", "%29"))

    unpaywall = UnpaywallClient(email="library@example.org")
    unpaywall._make_request = AsyncMock(  # type: ignore[method-assign]
        return_value={"doi": SICI_DOI, "is_oa": False, "oa_status": "closed"}
    )
    status = await unpaywall.get_oa_status(SICI_DOI)
    assert status is not None
    assert status["oa_status"] == "closed"
    assert "<" not in unpaywall._make_request.await_args.args[0]


def test_resolver_links_survive_a_sici_doi_and_leave_ordinary_dois_alone() -> None:
    article = UnifiedArticle(title="T", primary_source="pubmed", doi=SICI_DOIS[1])
    assert article.doi_url == (
        "https://doi.org/10.1002/(sici)1097-0258(19981230)17:24%3C2923::aid-sim104%3E3.0.co;2-%23"
    )
    assert doi_resolver_url("10.1016/S0140-6736(20)31180-6") == "https://doi.org/10.1016/S0140-6736(20)31180-6"
    # An identifier that is already escaped is not escaped twice.
    assert doi_resolver_url("10.1002/a%3C1%3Eb") == "https://doi.org/10.1002/a%3C1%3Eb"
