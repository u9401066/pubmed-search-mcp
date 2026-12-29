"""Tests for NCBIExtendedClient (Gene, PubChem, ClinVar)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from pubmed_search.infrastructure.ncbi.base import build_ncbi_execution_policy
from pubmed_search.infrastructure.sources import get_ncbi_extended_client
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.ncbi_extended import (
    DEFAULT_EMAIL,
    NCBIExtendedClient,
    with_other_rsid,
)
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import InvalidParameterError

# ============================================================
# Fixtures
# ============================================================


@pytest.fixture
def client():
    return NCBIExtendedClient(email="test@example.com", api_key="test_key")


@pytest.fixture
def client_no_key():
    return NCBIExtendedClient(email="test@example.com")


# ============================================================
# Init & Config
# ============================================================


class TestInit:
    async def test_default_email(self):
        c = NCBIExtendedClient()
        assert c._email == DEFAULT_EMAIL

    async def test_custom_email(self, client):
        assert client._email == "test@example.com"

    async def test_api_key(self, client):
        assert client._api_key == "test_key"
        assert client._min_interval == 0.1  # with key

    async def test_no_api_key_interval(self, client_no_key):
        assert client_no_key._min_interval == 0.34

    async def test_requests_count_toward_the_budget_of_pubmed(self, client_no_key):
        """NCBI meters its E-utilities per address, whichever database is asked."""
        pubmed = build_ncbi_execution_policy().rate_limit
        ours = client_no_key._build_execution_policy().rate_limit
        assert pubmed is not None and ours is not None and ours.name == pubmed.name

    async def test_timeout(self, client):
        assert client._timeout == 30.0


# ============================================================
# _make_request
# ============================================================


class TestMakeRequest:
    async def test_json_response(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.json.return_value = {"result": "ok"}
        mock_response.text = '{"result": "ok"}'
        client._execute_request = AsyncMock(return_value=mock_response)

        result = await client._make_request("https://example.com/api", expect_json=True)
        assert result == {"result": "ok"}

    async def test_text_response(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = "<xml>data</xml>"
        client._execute_request = AsyncMock(return_value=mock_response)

        result = await client._make_request("https://example.com/api", expect_json=False)
        assert result == "<xml>data</xml>"

    async def test_http_error(self, client):
        import httpx

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.reason_phrase = "Server Error"
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Server Error", request=MagicMock(), response=mock_response
        )
        client._execute_request = AsyncMock(return_value=mock_response)

        with pytest.raises(RetryableOperationError):
            await client._make_request("https://example.com/api")

    async def test_generic_error(self, client):
        client._execute_request = AsyncMock(side_effect=Exception("Connection failed"))

        with pytest.raises(APIRequestError, match="NCBI request failed"):
            await client._make_request("https://example.com/api")

    async def test_adds_email_and_tool(self, client):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.text = "ok"
        with patch(
            "pubmed_search.infrastructure.sources.base_client.BaseAPIClient._execute_request",
            new_callable=AsyncMock,
            return_value=mock_response,
        ) as execute_request:
            await client._make_request("https://example.com/api?db=gene")
        # Check the URL includes email and tool params
        url = execute_request.await_args.args[0]
        assert "email=" in url
        assert "tool=pubmed-search-mcp" in url


# ============================================================
# Gene Database
# ============================================================


def _query(mock_req) -> dict[str, list[str]]:
    """Return the query parameters of the first request."""
    return parse_qs(urlsplit(mock_req.call_args_list[0][0][0]).query)


@pytest.mark.parametrize("method", ["search_gene", "search_compound", "search_clinvar"])
@patch.object(NCBIExtendedClient, "_make_request")
async def test_searches_ask_for_relevance_order(mock_req, client, method):
    """The default ESearch order puts the highest IDs first, which hides the parent record."""
    mock_req.return_value = {"esearchresult": {"idlist": []}}
    await getattr(client, method)("aspirin", limit=5)
    query = _query(mock_req)
    assert query["sort"] == ["relevance"]
    assert query["retmax"] == ["5"]
    assert query["term"] == ["aspirin"]


class TestSearchGene:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_success(self, mock_req, client):
        # First call: esearch
        mock_req.side_effect = [
            {"esearchresult": {"idlist": ["672"]}},
            {
                "result": {
                    "uids": ["672"],
                    "672": {
                        "uid": "672",
                        "name": "BRCA1",
                        "description": "BRCA1 DNA repair associated",
                        "organism": {"scientificname": "Homo sapiens", "taxid": "9606"},
                        "chromosome": "17",
                        "maplocation": "17q21.31",
                        "otheraliases": "BRCAI, BRCC1",
                        "summary": "Tumor suppressor",
                        "geneticsource": "genomic",
                    },
                }
            },
        ]
        genes = await client.search_gene("BRCA1")
        assert len(genes) == 1
        assert genes[0]["symbol"] == "BRCA1"
        assert genes[0]["gene_id"] == "672"
        assert genes[0]["organism"] == "Homo sapiens"
        assert genes[0]["aliases"] == ["BRCAI", "BRCC1"]
        assert genes[0]["_source"] == "ncbi_gene"

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_with_organism(self, mock_req, client):
        mock_req.side_effect = [
            {"esearchresult": {"idlist": []}},
        ]
        result = await client.search_gene("BRCA1", organism="human")
        assert result == []
        # "(human)[Organism]" is read as free text plus the word "Organism".
        assert _query(mock_req)["term"] == ['(BRCA1) AND "human"[Organism]']

    @pytest.mark.parametrize(
        ("organism", "term"),
        [
            ("Homo sapiens", '(BRCA1) AND "Homo sapiens"[Organism]'),
            ('"mouse"[Organism]', '(BRCA1) AND "mouse"[Organism]'),
            ("9606", '(BRCA1) AND "txid9606"[Organism]'),
            ("human [orgn]", '(BRCA1) AND "human"[Organism]'),
            ("[mouse]", '(BRCA1) AND "mouse"[Organism]'),
        ],
    )
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_organism_filter_is_one_quoted_phrase(self, mock_req, client, organism, term):
        mock_req.return_value = {"esearchresult": {"idlist": []}}
        await client.search_gene("BRCA1", organism=organism)
        assert _query(mock_req)["term"] == [term]

    @pytest.mark.parametrize("organism", ["人類", "小鼠", '"[]'])
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_organism_entrez_cannot_filter_by_is_refused(self, mock_req, client, organism):
        with pytest.raises(InvalidParameterError, match="organism"):
            await client.search_gene("BRCA1", organism=organism)
        mock_req.assert_not_called()

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_no_results(self, mock_req, client):
        mock_req.return_value = {"esearchresult": {"idlist": []}}
        assert await client.search_gene("nonexistent") == []

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_search_fails(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.search_gene("BRCA1")

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_summary_fails(self, mock_req, client):
        mock_req.side_effect = [
            {"esearchresult": {"idlist": ["672"]}},
            None,
        ]
        with pytest.raises(APIRequestError):
            await client.search_gene("BRCA1")

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_search_gene_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError, match="NCBI request failed"):
            await client.search_gene("BRCA1")


class TestGetGene:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_get_gene_success(self, mock_req, client):
        mock_req.return_value = {
            "result": {
                "uids": ["672"],
                "672": {
                    "uid": "672",
                    "name": "BRCA1",
                    "description": "BRCA1 DNA repair",
                    "organism": {"scientificname": "Homo sapiens", "taxid": "9606"},
                    "chromosome": "17",
                    "maplocation": "",
                    "otheraliases": "",
                    "summary": "",
                    "geneticsource": "",
                },
            }
        }
        gene = await client.get_gene("672")
        assert gene is not None
        assert gene["gene_id"] == "672"

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_get_gene_not_found(self, mock_req, client):
        mock_req.return_value = {"result": {"uids": []}}
        assert await client.get_gene("99999") is None

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_get_gene_request_fails(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.get_gene("672")

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_get_gene_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_gene("672")


class TestGetGenePubmedLinks:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.return_value = {
            "linksets": [
                {
                    "dbfrom": "gene",
                    "ids": ["672"],
                    "linksetdbs": [
                        {"dbto": "pubmed", "links": [12345, 67890]},
                    ],
                }
            ]
        }
        pmids = await client.get_gene_pubmed_links("672")
        assert pmids == ["12345", "67890"]

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_overlapping_link_sets_count_each_article_once(self, mock_req, client):
        mock_req.return_value = {
            "linksets": [
                {
                    "dbfrom": "gene",
                    "ids": ["64102"],
                    "linksetdbs": [
                        {"dbto": "pubmed", "linkname": "gene_pubmed", "links": ["111", "222", "333"]},
                        {"dbto": "pubmed", "linkname": "gene_pubmed_citedinomim", "links": ["222"]},
                        {"dbto": "pubmed", "linkname": "gene_pubmed_rif", "links": ["333", "444"]},
                    ],
                }
            ]
        }
        assert await client.get_gene_pubmed_links("64102", limit=100) == ["111", "222", "333", "444"]

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_limit(self, mock_req, client):
        mock_req.return_value = {
            "linksets": [
                {
                    "dbfrom": "gene",
                    "ids": ["672"],
                    "linksetdbs": [
                        {"dbto": "pubmed", "links": list(range(1, 101))},
                    ],
                }
            ]
        }
        pmids = await client.get_gene_pubmed_links("672", limit=5)
        assert len(pmids) == 5

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_no_links(self, mock_req, client):
        mock_req.return_value = {"linksets": [{"dbfrom": "gene", "ids": ["672"], "linksetdbs": []}]}
        assert await client.get_gene_pubmed_links("672") == []

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_request_fails(self, mock_req, client):
        mock_req.return_value = None
        with pytest.raises(APIRequestError):
            await client.get_gene_pubmed_links("672")

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_gene_pubmed_links("672")


# ============================================================
# PubChem Database
# ============================================================


class TestSearchCompound:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.side_effect = [
            {"esearchresult": {"idlist": ["2244"]}},
            {
                "result": {
                    "uids": ["2244"],
                    "2244": {
                        "uid": "2244",
                        "synonymlist": ["Aspirin", "Acetylsalicylic acid"],
                        "iupacname": "2-acetoxybenzoic acid",
                        "molecularformula": "C9H8O4",
                        "molecularweight": "180.16",
                        "canonicalsmiles": "CC(=O)OC1=CC=CC=C1C(=O)O",
                        "isomericsmiles": "",
                        "inchi": "InChI=1S/...",
                        "inchikey": "BSYNRYMUTXBXSQ",
                        "totalformalcharge": "",
                        "heavyatomcount": 13,
                        "rotatablebondcount": 3,
                        "hydrogenbonddonorcount": 1,
                        "hydrogenbondacceptorcount": 4,
                    },
                }
            },
        ]
        compounds = await client.search_compound("aspirin")
        assert len(compounds) == 1
        assert compounds[0]["cid"] == "2244"
        assert compounds[0]["name"] == "Aspirin"
        assert compounds[0]["_source"] == "pubchem"
        assert len(compounds[0]["synonyms"]) == 2
        assert compounds[0]["charge"] == 0

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_no_results(self, mock_req, client):
        mock_req.return_value = {"esearchresult": {"idlist": []}}
        assert await client.search_compound("nonexistent") == []

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.search_compound("aspirin")


class TestGetCompound:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.return_value = {
            "result": {
                "uids": ["2244"],
                "2244": {
                    "uid": "2244",
                    "synonymlist": ["Aspirin"],
                    "iupacname": "",
                    "molecularformula": "C9H8O4",
                    "molecularweight": "",
                    "canonicalsmiles": "",
                    "isomericsmiles": "",
                    "inchi": "",
                    "inchikey": "",
                },
            }
        }
        compound = await client.get_compound("2244")
        assert compound is not None
        assert compound["cid"] == "2244"

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_not_found(self, mock_req, client):
        mock_req.return_value = {"result": {"uids": []}}
        assert await client.get_compound("99999") is None

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_compound("2244")


class TestGetCompoundPubmedLinks:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.return_value = {
            "linksets": [
                {
                    "dbfrom": "pccompound",
                    "ids": ["2244"],
                    "linksetdbs": [
                        {"dbto": "pubmed", "links": [11111, 22222]},
                    ],
                }
            ]
        }
        pmids = await client.get_compound_pubmed_links("2244")
        assert pmids == ["11111", "22222"]

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.get_compound_pubmed_links("2244")


# ============================================================
# ClinVar Database
# ============================================================


# Trimmed from live ClinVar ESummary rows 17661, 13961, 1679109 and 638797 (2026-12-23).
UNUSED_CLASSIFICATION = {
    "description": "",
    "last_evaluated": "1/01/01 00:00",
    "review_status": "",
    "fda_recognized_database": "",
    "trait_set": [],
}
GERMLINE_PATHOGENIC = {
    "description": "Pathogenic",
    "last_evaluated": "2015/08/10 00:00",
    "review_status": "reviewed by expert panel",
    "fda_recognized_database": "",
    "trait_set": [
        {
            "trait_xrefs": [{"db_source": "OMIM", "db_id": "604370"}],
            "trait_name": "Breast-ovarian cancer, familial, susceptibility to, 1",
        }
    ],
}
GRCH38_LOCATION = {
    "status": "current",
    "assembly_name": "GRCh38",
    "chr": "17",
    "band": "17q21.31",
    "start": "43106487",
    "stop": "43106487",
}
GRCH37_LOCATION = {
    "status": "previous",
    "assembly_name": "GRCh37",
    "chr": "17",
    "band": "17q21.31",
    "start": "41258504",
    "stop": "41258504",
}
NCBI36_LOCATION = {
    "status": "previous",
    "assembly_name": "NCBI36",
    "chr": "2",
    "band": "2p25.3",
    "start": "20341",
    "stop": "2288046",
}


class TestSearchClinvar:
    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_success(self, mock_req, client):
        mock_req.side_effect = [
            {"esearchresult": {"idlist": ["12345"]}},
            {
                "result": {
                    "uids": ["12345"],
                    "12345": {
                        "uid": "12345",
                        "accession": "VCV000012345",
                        "title": "NM_007294.4(BRCA1):c.5266dupC",
                        "genes": [{"symbol": "BRCA1", "geneid": "672", "strand": "-", "source": "submitted"}],
                        "obj_type": "single nucleotide variant",
                        "variation_set": [{"variation_loc": [GRCH38_LOCATION]}],
                        "germline_classification": GERMLINE_PATHOGENIC,
                    },
                }
            },
        ]
        variants = await client.search_clinvar("BRCA1")
        assert len(variants) == 1
        assert variants[0]["clinvar_id"] == "12345"
        assert variants[0]["clinical_significance"] == "Pathogenic"
        assert variants[0]["review_status"] == "reviewed by expert panel"
        assert variants[0]["conditions"] == ["Breast-ovarian cancer, familial, susceptibility to, 1"]
        assert variants[0]["gene_symbols"] == ["BRCA1"]
        assert variants[0]["_source"] == "clinvar"

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_clinvar_string_significance(self, mock_req, client):
        mock_req.side_effect = [
            {"esearchresult": {"idlist": ["1"]}},
            {
                "result": {
                    "uids": ["1"],
                    "1": {
                        "uid": "1",
                        "clinical_significance": "Benign",
                        "genes": [],
                        "trait_set": [],
                    },
                }
            },
        ]
        variants = await client.search_clinvar("test")
        assert variants[0]["clinical_significance"] == "Benign"

    @patch.object(NCBIExtendedClient, "_make_request")
    async def test_exception(self, mock_req, client):
        mock_req.side_effect = Exception("fail")
        with pytest.raises(APIRequestError):
            await client.search_clinvar("BRCA1")


# ============================================================
# Normalize helpers
# ============================================================


class TestNormalizeGene:
    async def test_no_aliases(self, client):
        gene = client._normalize_gene({"uid": "1", "otheraliases": ""})
        assert gene["aliases"] == []

    async def test_with_aliases(self, client):
        gene = client._normalize_gene({"uid": "1", "otheraliases": "A, B, C"})
        assert gene["aliases"] == ["A", "B", "C"]

    async def test_live_record_has_no_replacement(self, client):
        gene = client._normalize_gene({"uid": "672", "status": "", "currentid": "", "geneticsource": "genomic"})
        assert gene["record_status"] == "live"
        assert gene["replaced_by"] is None
        # ESummary carries the genetic source, not protein-coding versus pseudogene.
        assert gene["genetic_source"] == "genomic"
        assert "gene_type" not in gene

    @pytest.mark.parametrize(
        ("row", "status", "replaced_by"),
        [
            ({"uid": "102724788", "name": "LOC102724788", "status": 1, "currentid": 5625}, "replaced", "5625"),
            ({"uid": "1", "status": 2, "currentid": ""}, "discontinued", None),
            ({"uid": "1"}, None, None),
        ],
    )
    async def test_superseded_record_names_its_replacement(self, client, row, status, replaced_by):
        gene = client._normalize_gene(row)
        assert (gene["record_status"], gene["replaced_by"]) == (status, replaced_by)


class TestNormalizeCompound:
    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            # Sodium ion, CID 923.
            (
                {
                    "totalformalcharge": 1,
                    "heavyatomcount": 1,
                    "rotatablebondcount": "",
                    "hydrogenbonddonorcount": "",
                    "hydrogenbondacceptorcount": "",
                },
                (1, 1, 0, 0, 0),
            ),
            # Morphine, CID 5288826.
            (
                {
                    "totalformalcharge": "",
                    "heavyatomcount": 21,
                    "rotatablebondcount": "",
                    "hydrogenbonddonorcount": 2,
                    "hydrogenbondacceptorcount": 4,
                },
                (0, 21, 0, 2, 4),
            ),
            # No computed properties: "" is missing data, not zero.
            (
                {"totalformalcharge": "", "heavyatomcount": "", "rotatablebondcount": ""},
                (None, None, None, None, None),
            ),
            ({"charge": 0, "heavyatomcount": 13}, (0, 13, None, None, None)),
        ],
    )
    async def test_empty_counts_are_zero_only_for_a_computed_row(self, client, row, expected):
        compound = client._normalize_compound(row)
        assert (
            compound["charge"],
            compound["heavy_atom_count"],
            compound["rotatable_bond_count"],
            compound["hydrogen_bond_donor_count"],
            compound["hydrogen_bond_acceptor_count"],
        ) == expected

    async def test_string_synonyms(self, client):
        compound = client._normalize_compound({"synonymlist": "Aspirin"})
        assert compound["synonyms"] == ["Aspirin"]

    async def test_list_synonyms_limited(self, client):
        syns = [f"Syn{i}" for i in range(20)]
        compound = client._normalize_compound({"synonymlist": syns})
        assert len(compound["synonyms"]) == 10

    async def test_cid_fallback(self, client):
        compound = client._normalize_compound({"cid": "999", "synonymlist": []})
        assert compound["cid"] == "999"


class TestNormalizeClinvar:
    async def test_live_germline_record(self, client):
        variant = client._normalize_clinvar(
            {
                "uid": "17661",
                # The entry order is not fixed: GRCh37 may come first.
                "variation_set": [{"variation_loc": [GRCH37_LOCATION, GRCH38_LOCATION]}],
                "germline_classification": GERMLINE_PATHOGENIC,
                "clinical_impact_classification": UNUSED_CLASSIFICATION,
                "oncogenicity_classification": UNUSED_CLASSIFICATION,
            }
        )
        assert variant["clinical_significance"] == "Pathogenic"
        assert variant["review_status"] == "reviewed by expert panel"
        assert variant["conditions"] == ["Breast-ovarian cancer, familial, susceptibility to, 1"]
        assert (variant["chromosome"], variant["start"], variant["stop"]) == ("17", 43106487, 43106487)
        assert variant["assembly"] == "GRCh38"
        assert "clinical_impact_classification" not in variant
        assert "oncogenicity_classification" not in variant

    async def test_somatic_classifications_stay_separate_from_germline(self, client):
        variant = client._normalize_clinvar(
            {
                "uid": "13961",
                "germline_classification": UNUSED_CLASSIFICATION,
                "clinical_impact_classification": {
                    "description": "Tier I - Strong",
                    "last_evaluated": "2025/11/05 00:00",
                    "review_status": "criteria provided, multiple submitters",
                    "trait_set": [
                        {"trait_name": "Malignant melanoma"},
                        {"trait_name": "Colorectal cancer"},
                        {"trait_name": "Malignant melanoma"},
                    ],
                },
                "oncogenicity_classification": {
                    "description": "Oncogenic",
                    "last_evaluated": "2025/03/04 00:00",
                    "review_status": "criteria provided, single submitter",
                    "trait_set": [{"trait_name": "Neoplasm"}],
                },
            }
        )
        assert variant["clinical_significance"] == ""
        assert variant["conditions"] == []
        assert variant["clinical_impact_classification"] == {
            "description": "Tier I - Strong",
            "review_status": "criteria provided, multiple submitters",
            "conditions": ["Malignant melanoma", "Colorectal cancer"],
        }
        assert variant["oncogenicity_classification"]["description"] == "Oncogenic"

    async def test_dbsnp_number_and_cdna_change(self, client):
        leiden = {
            "variation_xrefs": [{"db_source": "OMIM", "db_id": "612309.0001"}, {"db_source": "dbSNP", "db_id": "6025"}],
            "cdna_change": "c.1601G>A",
        }
        other = {"variation_xrefs": [{"db_source": "dbSNP", "db_id": "6027"}], "cdna_change": "c.6665A>G"}
        variant = client._normalize_clinvar({"uid": "642", "variation_set": [leiden]})
        assert (variant["rsid"], variant["cdna_change"]) == ("rs6025", "c.1601G>A")
        haplotype = client._normalize_clinvar({"uid": "1", "variation_set": [leiden, other]})
        assert (haplotype["rsid"], haplotype["cdna_change"]) == ("rs6025; rs6027", "c.1601G>A; c.6665A>G")
        unnumbered = {"variation_xrefs": [], "cdna_change": "c.526="}
        haplotype = client._normalize_clinvar({"uid": "3", "variation_set": [leiden, unnumbered, other]})
        assert haplotype["rsid"] == "rs6025; -; rs6027"
        assert haplotype["cdna_change"] == "c.1601G>A; c.526=; c.6665A>G"
        without = client._normalize_clinvar({"uid": "2"})
        assert (without["rsid"], without["cdna_change"]) == ("", "")

    async def test_record_that_names_the_number_in_an_alias_is_not_another_variant(self, client):
        """ClinVar 128852 has rs1047891, into which dbSNP merged rs7422339; 3520 is a wrong hit of that search."""
        cps1 = {
            "variation_xrefs": [{"db_source": "dbSNP", "db_id": "1047891"}],
            "cdna_change": "c.4217C>A",
            "aliases": ["T1405N", "p.T1412N:ACC>AAC", "CPS1, THR1405ASN (rs7422339, rs1047891)"],
        }
        mthfr = {
            "variation_xrefs": [{"db_source": "dbSNP", "db_id": "1801133"}],
            "aliases": ["MTHFR, 677C-T, ALA222VAL (rs1801133)", "C667T"],
        }
        right = client._normalize_clinvar({"uid": "128852", "variation_set": [cps1]})
        wrong = client._normalize_clinvar({"uid": "3520", "variation_set": [mthfr]})
        assert (right["rsid"], right["alias_rsid"]) == ("rs1047891", "rs7422339")
        assert "alias_rsid" not in wrong
        assert with_other_rsid("rs7422339", [right, wrong]) == [wrong]
        assert with_other_rsid("rs742233", [right, wrong]) == [right, wrong]

    async def test_position_on_a_superseded_assembly_names_that_assembly(self, client):
        variant = client._normalize_clinvar({"uid": "1", "variation_set": [{"variation_loc": [NCBI36_LOCATION]}]})
        assert (variant["chromosome"], variant["start"], variant["stop"]) == ("2", 20341, 2288046)
        assert variant["assembly"] == "NCBI36"

    @pytest.mark.parametrize(
        "variation_set",
        [
            pytest.param([{"variation_loc": []}], id="protein-only"),
            pytest.param(
                [
                    {"variation_loc": [{**GRCH38_LOCATION, "chr": "10", "start": "94781859", "stop": "94781859"}]},
                    {"variation_loc": [{**GRCH38_LOCATION, "chr": "10", "start": "94775367", "stop": "94775367"}]},
                ],
                id="diplotype",
            ),
            pytest.param(
                [{"variation_loc": [{**GRCH38_LOCATION, "chr": "X"}, {**GRCH38_LOCATION, "chr": "Y"}]}],
                id="two-current-locations",
            ),
        ],
    )
    async def test_record_without_one_position_has_none(self, client, variation_set):
        variant = client._normalize_clinvar({"uid": "1", "variation_set": variation_set})
        assert (variant["chromosome"], variant["start"], variant["stop"], variant["assembly"]) == ("", None, None, "")

    async def test_non_dict_gene(self, client):
        variant = client._normalize_clinvar(
            {
                "uid": "1",
                "genes": ["not_a_dict"],
                "clinical_significance": {"description": "VUS"},
                "trait_set": [],
            }
        )
        assert variant["gene_symbols"] == []

    async def test_non_dict_trait(self, client):
        variant = client._normalize_clinvar(
            {
                "uid": "1",
                "genes": [],
                "clinical_significance": {"description": "VUS"},
                "trait_set": ["not_a_dict"],
            }
        )
        assert variant["conditions"] == []


# ============================================================
# Singleton
# ============================================================


class TestSingleton:
    async def test_get_ncbi_extended_client(self):
        import pubmed_search.infrastructure.sources as mod

        mod._ncbi_extended_client = None
        c = get_ncbi_extended_client(email="e@e.com", api_key="k")
        assert c is not None
        assert c._email == "e@e.com"
        assert c._api_key == "k"
        mod._ncbi_extended_client = None  # Reset
