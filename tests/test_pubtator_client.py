"""
Tests for infrastructure/pubtator/client.py.

Covers: PubTatorClient, rate limiting, find_entity, search_by_entity,
        resolve_entity, find_relations, annotations, and runtime ownership.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pubmed_search.infrastructure.pubtator.client import (
    PubTatorClient,
    close_pubtator_client,
    get_pubtator_client,
)
from pubmed_search.infrastructure.pubtator.models import (
    EntityMatch,
)
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.shared.async_utils import RetryableOperationError

# Recorded from https://www.ncbi.nlm.nih.gov/research/pubtator3-api on 2026-12-01.
# Autocomplete and relations answer with a top-level JSON array.
LIVE_AUTOCOMPLETE_PROPOFOL = [
    {
        "_id": "@CHEMICAL_Propofol",
        "biotype": "chemical",
        "db_id": "D015742",
        "db": "ncbi_mesh",
        "name": "Propofol",
        "match": "Matched on name <m>Propofol</m>",
    }
]
LIVE_AUTOCOMPLETE_BRCA1 = [
    {
        "_id": "@GENE_BRCA1",
        "biotype": "gene",
        "db_id": "672",
        "db": "ncbi_gene",
        "name": "BRCA1",
        "description": "All Species",
        "match": "Matched on name <m>BRCA1</m>",
    },
    {
        "_id": "@GENE_BRCA1.L",
        "biotype": "gene",
        "db_id": "399391",
        "db": "ncbi_gene",
        "name": "brca1.L",
        "description": "All Species",
        "match": "Matched on name <m>brca1.L</m>",
    },
]
LIVE_AUTOCOMPLETE_DELIRIUM = [
    {
        "_id": "@DISEASE_Delirium",
        "biotype": "disease",
        "db_id": "D003693",
        "db": "ncbi_mesh",
        "name": "Delirium",
        "match": "Matched on name <m>Delirium</m>",
    },
    {
        "_id": "@DISEASE_Neurocognitive_Disorders",
        "biotype": "disease",
        "db_id": "D019965",
        "db": "ncbi_mesh",
        "name": "Neurocognitive Disorders",
        "match": "Matched on synonyms <m>Delirium, Dementia, Amnestic, Cognitive Disorders</m>",
    },
]
LIVE_AUTOCOMPLETE_ICU = [
    {
        "_id": "@DISEASE_postintensive_care_syndrome",
        "biotype": "disease",
        "db_id": "C000657744",
        "db": "ncbi_mesh",
        "name": "postintensive care syndrome",
        "match": "Multiple matches",
    },
    {
        "_id": "@DISEASE_COVID_19_post_intensive_care_syndrome",
        "biotype": "disease",
        "db_id": "C000711429",
        "db": "ncbi_mesh",
        "name": "COVID-19 post-intensive care syndrome",
        "match": "Multiple matches",
    },
]
# Autocomplete matches prefixes: these three hits must never resolve.
LIVE_AUTOCOMPLETE_PREFIX_HITS = {
    "ICU": {
        "_id": "@GENE_AGO1",
        "biotype": "gene",
        "db_id": "841262",
        "db": "ncbi_gene",
        "name": "AGO1",
        "description": "All Species",
        "match": "Matched on synonyms <m>ICU9</m>",
    },
    "ED": {
        "_id": "@CHEMICAL_Edetic_Acid",
        "biotype": "chemical",
        "db_id": "D004492",
        "db": "ncbi_mesh",
        "name": "Edetic Acid",
        "match": "Matched on name <m>Edetic Acid</m>",
    },
    "OR": {
        "_id": "@DISEASE_Organizing_Pneumonia",
        "biotype": "disease",
        "db_id": "D000092124",
        "db": "ncbi_mesh",
        "name": "Organizing Pneumonia",
        "match": "Matched on name <m>Organizing Pneumonia</m>",
    },
}
LIVE_RELATIONS_PROPOFOL_TREAT = [
    {"type": "treat", "source": "@CHEMICAL_Propofol", "target": "@DISEASE_Neoplasms", "publications": 360},
    {
        "type": "treat",
        "source": "@CHEMICAL_Propofol",
        "target": "@DISEASE_Postoperative_Nausea_and_Vomiting",
        "publications": 234,
    },
]


@pytest.fixture
def client():
    return PubTatorClient(timeout=5.0, rate_limit=100.0)


# ============================================================
# PubTatorClient init
# ============================================================


class TestPubTatorClientInit:
    async def test_default_values(self):
        c = PubTatorClient()
        assert c._timeout == PubTatorClient.DEFAULT_TIMEOUT
        assert c._requests_per_second == PubTatorClient.DEFAULT_RATE_LIMIT
        assert c._client is not None
        await c.close()

    async def test_custom_values(self):
        c = PubTatorClient(timeout=30.0, rate_limit=5.0)
        assert c._timeout == 30.0
        assert c._requests_per_second == 5.0
        await c.close()


# ============================================================
# _get_client
# ============================================================


class TestGetClient:
    @pytest.mark.asyncio
    async def test_creates_client(self, client):
        http_client = await client._get_client()
        assert http_client is not None
        assert not http_client.is_closed
        await client.close()

    @pytest.mark.asyncio
    async def test_reuses_client(self, client):
        c1 = await client._get_client()
        c2 = await client._get_client()
        assert c1 is c2
        await client.close()


# ============================================================
# close
# ============================================================


class TestClose:
    @pytest.mark.asyncio
    async def test_close_idempotent(self, client):
        await client.close()  # no client yet
        await client._get_client()
        await client.close()
        assert client._client is None

    @pytest.mark.asyncio
    async def test_close_when_already_closed(self, client):
        await client.close()
        assert client._client is None


# ============================================================
# shared transport
# ============================================================


class TestSharedTransport:
    @pytest.mark.asyncio
    async def test_min_interval_derived_from_rate_limit(self, client):
        assert client._min_interval == pytest.approx(0.01)


# ============================================================
# _request
# ============================================================


class TestRequest:
    @pytest.mark.asyncio
    async def test_success(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"result": "ok"}

        mock_http = AsyncMock()
        mock_http.get.return_value = mock_resp
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        result = await client._request("test/endpoint", {"key": "val"})
        assert result == {"result": "ok"}

    @pytest.mark.asyncio
    async def test_rate_limit_429(self, client):
        """429 triggers retry."""
        mock_resp_429 = MagicMock()
        mock_resp_429.status_code = 429
        mock_resp_429.headers = {"Retry-After": "0"}

        mock_resp_ok = MagicMock()
        mock_resp_ok.status_code = 200
        mock_resp_ok.raise_for_status = MagicMock()
        mock_resp_ok.json.return_value = {"ok": True}

        mock_http = AsyncMock()
        mock_http.get.side_effect = [mock_resp_429, mock_resp_ok]
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        with patch("asyncio.sleep", new_callable=AsyncMock):
            result = await client._request("test")
        assert result == {"ok": True}

    @pytest.mark.asyncio
    async def test_timeout_retries(self, client):
        """Timeout retries, then raises a sanitized typed failure."""
        import httpx

        mock_http = AsyncMock()
        mock_http.get.side_effect = httpx.TimeoutException("timeout")
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        with pytest.raises(APIRequestError, match="PubTator3 request failed"):
            await client._request("test")
        assert mock_http.get.call_count == client._MAX_RETRIES + 1

    @pytest.mark.asyncio
    async def test_server_error_retries(self, client):
        """5xx triggers retry."""
        import httpx

        mock_resp = MagicMock()
        mock_resp.status_code = 500
        error = httpx.HTTPStatusError("500", request=MagicMock(), response=mock_resp)
        mock_resp.raise_for_status.side_effect = error

        mock_http = AsyncMock()
        mock_http.get.return_value = mock_resp
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        with patch("asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(RetryableOperationError, match="PubTator3 request failed") as caught:
                await client._request("test")
        assert caught.value.status_code == 500

    @pytest.mark.asyncio
    async def test_client_error_raises_sanitized_failure(self, client):
        """4xx (not 429) raises the shared sanitized typed failure."""
        import httpx

        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.reason_phrase = "Bad Request"
        error = httpx.HTTPStatusError("400", request=MagicMock(), response=mock_resp)
        mock_resp.raise_for_status.side_effect = error

        mock_http = AsyncMock()
        mock_http.get.return_value = mock_resp
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        with pytest.raises(APIRequestError, match="PubTator3 request failed with HTTP 400") as caught:
            await client._request("test")
        assert caught.value.status_code == 400

    @pytest.mark.asyncio
    async def test_autocomplete_404_disables_future_entity_requests(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.reason_phrase = "Not Found"
        mock_resp.raise_for_status = MagicMock()

        mock_http = AsyncMock()
        mock_http.get.return_value = mock_resp
        mock_http.is_closed = False

        client._execute_request = mock_http.get

        first = await client.find_entity("propofol", concept="chemical")
        second = await client.find_entity("midazolam", concept="chemical")

        assert first == []
        assert second == []
        assert client._entity_autocomplete_disabled is True
        assert mock_http.get.await_count == 1

    @pytest.mark.asyncio
    async def test_unexpected_error(self, client):
        mock_http = AsyncMock()
        mock_http.get.side_effect = ValueError("unexpected")
        mock_http.is_closed = False

        client._execute_request = mock_http.get
        with pytest.raises(APIRequestError, match="PubTator3 request failed"):
            await client._request("test")


# ============================================================
# find_entity
# ============================================================


class TestFindEntity:
    """Payloads below were recorded from the live PubTator3 API (2026-12-01)."""

    @pytest.mark.asyncio
    async def test_parses_the_live_top_level_array(self, client):
        with patch.object(client, "_make_request", return_value=LIVE_AUTOCOMPLETE_PROPOFOL) as request:
            matches = await client.find_entity("propofol", concept="chemical")

        request.assert_awaited_once()
        assert request.await_args.args[0] == "/entity/autocomplete/"
        assert matches == [
            EntityMatch(
                entity_id="@CHEMICAL_Propofol",
                name="Propofol",
                type="chemical",
                identifier="D015742",
                score=1.0,
            )
        ]
        assert matches[0].mesh_id == "D015742"

    @pytest.mark.asyncio
    async def test_only_a_whole_query_match_scores_as_a_name_or_synonym_hit(self, client):
        with patch.object(client, "_make_request", return_value=LIVE_AUTOCOMPLETE_DELIRIUM + LIVE_AUTOCOMPLETE_ICU):
            matches = await client.find_entity("delirium")

        # "Neurocognitive Disorders" matched the longer synonym
        # "Delirium, Dementia, Amnestic, Cognitive Disorders": a broader concept.
        assert [(match.name, match.score) for match in matches] == [
            ("Delirium", 1.0),
            ("Neurocognitive Disorders", 0.5),
            ("postintensive care syndrome", 0.5),
            ("COVID-19 post-intensive care syndrome", 0.5),
        ]

    @pytest.mark.asyncio
    async def test_exact_synonym_hit_scores_as_a_synonym(self, client):
        hit = {**LIVE_AUTOCOMPLETE_PREFIX_HITS["ICU"], "match": "Matched on synonyms <m>icu9</m>"}
        with patch.object(client, "_make_request", return_value=[hit]):
            matches = await client.find_entity("ICU9")

        assert matches[0].score == 0.9

    @pytest.mark.asyncio
    async def test_gene_identifier_is_not_a_mesh_id(self, client):
        with patch.object(client, "_make_request", return_value=LIVE_AUTOCOMPLETE_BRCA1):
            matches = await client.find_entity("BRCA1", limit=1)

        assert matches[0].type == "gene"
        assert matches[0].identifier == "672"
        assert matches[0].mesh_id is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [{"results": []}, [["not", "an", "object"]], "text"])
    async def test_rejects_a_payload_that_is_not_an_array_of_objects(self, client, payload):
        with (
            patch.object(client, "_make_request", return_value=payload),
            pytest.raises(APIRequestError, match="PubTator3 request failed"),
        ):
            await client.find_entity("propofol")

    @pytest.mark.asyncio
    async def test_no_results(self, client):
        with patch.object(client, "_make_request", return_value=None):
            matches = await client.find_entity("xyznonexistent")
        assert matches == []

    @pytest.mark.asyncio
    async def test_empty_results(self, client):
        with patch.object(client, "_make_request", return_value=[]):
            matches = await client.find_entity("nothing")
        assert matches == []

    @pytest.mark.asyncio
    async def test_skips_lookup_when_autocomplete_already_disabled(self, client):
        client._entity_autocomplete_disabled = True
        with patch.object(client, "_make_request", new=AsyncMock()) as mock_request:
            matches = await client.find_entity("propofol", concept="chemical")

        assert matches == []
        mock_request.assert_not_awaited()


# ============================================================


class TestSearchByEntity:
    @pytest.mark.asyncio
    async def test_success(self, client):
        with patch.object(
            client,
            "_request",
            return_value={"count": 42, "results": ["123", "456"]},
        ):
            result = await client.search_by_entity("@CHEMICAL_Propofol")
        assert result["count"] == 42
        assert len(result["pmids"]) == 2

    @pytest.mark.asyncio
    async def test_empty(self, client):
        with patch.object(client, "_request", return_value=None):
            result = await client.search_by_entity("@UNKNOWN")
        assert result == {"count": 0, "pmids": []}

    @pytest.mark.asyncio
    async def test_requests_the_limit_as_page_size(self, client):
        """The endpoint ignores ``limit`` and then serves its default page of 10."""
        payload = {"results": [{"_id": "36120285", "pmid": 36120285}], "count": 63873, "page_size": 30}
        with patch.object(client, "_make_request", return_value=payload) as request:
            result = await client.search_by_entity("@CHEMICAL_Propofol", limit=30)
        assert request.await_args.kwargs["params"] == {"text": "@CHEMICAL_Propofol", "size": 30}
        assert result == {"count": 63873, "pmids": ["36120285"]}


# ============================================================
# resolve_entity
# ============================================================


class TestResolveEntity:
    @pytest.mark.asyncio
    async def test_success(self, client):
        with patch.object(client, "_make_request", return_value=LIVE_AUTOCOMPLETE_BRCA1[:1]):
            entity = await client.resolve_entity("BRCA1", preferred_type="gene")
        assert entity is not None
        assert entity.resolved_name == "BRCA1"
        assert entity.entity_type == "gene"
        assert entity.ncbi_id == "672"

    @pytest.mark.asyncio
    async def test_synonym_hit_resolves(self, client):
        mock_match = EntityMatch("@DISEASE_Delirium", "Delirium", "disease", "D003693", score=0.9)
        with patch.object(client, "find_entity", return_value=[mock_match]):
            entity = await client.resolve_entity("acute confusion")
        assert entity is not None
        assert entity.mesh_id == "D003693"

    @pytest.mark.asyncio
    async def test_fuzzy_hit_does_not_resolve(self, client):
        """'intensive care' must not become the MeSH concept 'postintensive care syndrome'."""
        with patch.object(client, "_make_request", return_value=LIVE_AUTOCOMPLETE_ICU[:1]):
            entity = await client.resolve_entity("intensive care")
        assert entity is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("abbreviation", sorted(LIVE_AUTOCOMPLETE_PREFIX_HITS))
    async def test_prefix_hit_on_an_abbreviation_does_not_resolve(self, client, abbreviation):
        """'ICU' must not become gene AGO1, nor 'ED' Edetic Acid, nor 'OR' Organizing Pneumonia."""
        payload = [LIVE_AUTOCOMPLETE_PREFIX_HITS[abbreviation]]
        with patch.object(client, "_make_request", return_value=payload):
            entity = await client.resolve_entity(abbreviation)
        assert entity is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "db_id", "search_term"),
        [
            ("Propofol", "D015742", '"Propofol"[MeSH Terms]'),
            ("remimazolam", "C522201", '"remimazolam"[Supplementary Concept]'),
            # The heading is "Pulmonary Disease, Chronic Obstructive".
            (
                "Pulmonary Disease Chronic Obstructive",
                "D029424",
                '("Pulmonary Disease Chronic Obstructive"[MeSH Terms]'
                ' OR "Pulmonary Disease Chronic Obstructive"[All Fields])',
            ),
        ],
    )
    async def test_search_term_matches_the_vocabulary_record(self, client, name, db_id, search_term):
        hit = {
            "_id": "@ENTITY",
            "biotype": "chemical",
            "db_id": db_id,
            "db": "ncbi_mesh",
            "name": name,
            "match": f"Matched on name <m>{name}</m>",
        }
        with patch.object(client, "_make_request", return_value=[hit]):
            entity = await client.resolve_entity(name)
            [match] = await client.find_entity(name)
        assert entity is not None
        assert entity.mesh_id == db_id
        assert entity.to_search_term() == search_term
        assert match.to_pubmed_query() == search_term

    @pytest.mark.asyncio
    async def test_not_found(self, client):
        with patch.object(client, "find_entity", return_value=[]):
            entity = await client.resolve_entity("unknown_entity")
        assert entity is None


# ============================================================


class TestFindRelations:
    @pytest.mark.asyncio
    async def test_parses_the_live_top_level_array(self, client):
        with patch.object(client, "_make_request", return_value=LIVE_RELATIONS_PROPOFOL_TREAT) as request:
            rels = await client.find_relations("@CHEMICAL_Propofol", relation_type="treat", target_type="disease")

        assert request.await_args.args[0] == "/relations"
        assert request.await_args.kwargs["params"] == {"e1": "@CHEMICAL_Propofol", "type": "treat", "e2": "disease"}
        assert len(rels) == 2
        assert rels[0].relation_type == "treat"
        assert rels[0].source_name == "Propofol"
        assert rels[1].target_entity == "@DISEASE_Postoperative_Nausea_and_Vomiting"
        assert rels[1].target_name == "Postoperative Nausea and Vomiting"
        assert rels[1].evidence_count == 234
        assert rels[1].pmids == []

    @pytest.mark.asyncio
    async def test_empty(self, client):
        with patch.object(client, "_make_request", return_value=None):
            rels = await client.find_relations("@UNKNOWN")
        assert rels == []


# ============================================================


class TestGetAnnotations:
    @pytest.mark.asyncio
    async def test_variant_id_is_the_rsid_when_known(self, client):
        composite = "tmVar:p|SUB|V|600|E;HGVS:p.V600E;VariantGroup:0;CorrespondingGene:673;RS#:113488022"
        unmapped = "tmVar:p|SUB|A|1|C;HGVS:p.A1C;VariantGroup:1"
        annotations = [
            {
                "text": "V600E",
                "infons": {"identifier": composite, "type": "Variant", "rsid": "rs113488022", "gene_id": 673},
            },
            {"text": "A1C", "infons": {"identifier": unmapped, "type": "Variant"}},
        ]
        payload = {"PubTator3": [{"id": "22735384", "passages": [{"annotations": annotations}]}]}
        with patch.object(client, "_request", return_value=payload):
            result = await client.get_annotations("22735384")
        assert result["variants"] == [{"text": "V600E", "id": "rs113488022"}, {"text": "A1C", "id": unmapped}]

    @pytest.mark.asyncio
    async def test_success(self, client):
        with patch.object(
            client,
            "_request",
            return_value={
                "PubTator3": [
                    {
                        "id": "12345678",
                        "passages": [
                            {
                                "annotations": [
                                    {"text": "Propofol", "infons": {"type": "Chemical", "identifier": "C12345"}},
                                    {"text": "BRCA1", "infons": {"type": "Gene", "identifier": "672"}},
                                ]
                            }
                        ],
                    }
                ]
            },
        ):
            ann = await client.get_annotations("12345678")
        assert len(ann["chemicals"]) == 1
        assert ann["chemicals"][0]["text"] == "Propofol"
        assert len(ann["genes"]) == 1

    @pytest.mark.asyncio
    async def test_empty(self, client):
        with patch.object(client, "_request", return_value=None):
            ann = await client.get_annotations("99999")
        assert ann == {}


# ============================================================
# Runtime ownership
# ============================================================


class TestRuntimeOwnership:
    async def test_get_pubtator_client(self):
        from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime

        runtime_a = SourceRuntime()
        runtime_b = SourceRuntime()
        with bind_source_runtime(runtime_a):
            c1 = get_pubtator_client()
            c2 = get_pubtator_client()
        with bind_source_runtime(runtime_b):
            c3 = get_pubtator_client()

        assert c1 is c2
        assert c1 is not c3
        await runtime_a.close()
        await runtime_b.close()

    @pytest.mark.asyncio
    async def test_close_pubtator_client_closes_only_active_runtime(self):
        from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime

        runtime_a = SourceRuntime()
        runtime_b = SourceRuntime()
        with bind_source_runtime(runtime_a):
            client_a = get_pubtator_client()
        with bind_source_runtime(runtime_b):
            client_b = get_pubtator_client()
        client_a.close = AsyncMock()
        client_b.close = AsyncMock()

        with bind_source_runtime(runtime_a):
            await close_pubtator_client()

        client_a.close.assert_awaited_once()
        client_b.close.assert_not_awaited()
        with bind_source_runtime(runtime_a):
            assert get_pubtator_client() is not client_a
        await runtime_a.close()
        await runtime_b.close()

    @pytest.mark.asyncio
    async def test_close_when_none(self):
        from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime

        runtime = SourceRuntime()
        with bind_source_runtime(runtime):
            await close_pubtator_client()
        assert runtime.cached_clients() == ()


async def test_pubtator_real_http_path_and_bioc_annotations(client):
    import httpx

    def respond(request):
        assert request.url.path == "/research/pubtator3-api/publications/export/biocjson"
        return httpx.Response(
            200,
            json={
                "PubTator3": [
                    {
                        "id": "123",
                        "passages": [
                            {
                                "annotations": [
                                    {"text": "BRCA1", "infons": {"type": "Gene", "identifier": "672"}},
                                    {"text": "cancer", "infons": {"type": "Disease", "identifier": "D009369"}},
                                ]
                            }
                        ],
                    }
                ]
            },
        )

    await client.close()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        result = await client.get_annotations("123")
        assert result["genes"] == [{"text": "BRCA1", "id": "672"}]
        assert result["diseases"] == [{"text": "cancer", "id": "D009369"}]
    finally:
        await client.close()
        await client.close()
