"""
PubTator3 API Client

Async HTTP client for PubTator3 API with:
- Built-in rate limiting (3 requests/second)
- Automatic retry with exponential backoff
- Sanitized typed failures with explicit autocomplete-404 degradation
- Connection pooling via httpx

API Documentation:
https://www.ncbi.nlm.nih.gov/research/pubtator3/api
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Literal

import httpx

from pubmed_search.application.search.semantic_enhancer import ResolvedEntity
from pubmed_search.domain.value_objects.article_identifiers import try_normalize_pmid
from pubmed_search.infrastructure.pubtator.models import (
    EntityMatch,
    RelationMatch,
)
from pubmed_search.infrastructure.sources.base_client import BaseAPIClient, raise_provider_schema_error

logger = logging.getLogger(__name__)

SECONDS_BETWEEN_REQUESTS = 1.0 / 3.0

# Autocomplete reports which name or synonym it matched, e.g.
# "Matched on name <m>Propofol</m>" or "Matched on synonyms <m>ICU9</m>".
# The match is a prefix match: "ICU" hits gene AGO1 through synonym "ICU9"
# and "ED" hits "Edetic Acid", so only a match equal to the whole query
# counts; anything else, including "Multiple matches", is fuzzy.
_NAME_MATCH_SCORE = 1.0
_SYNONYM_MATCH_SCORE = 0.9
_FUZZY_MATCH_SCORE = 0.5
_MIN_RESOLVE_SCORE = _SYNONYM_MATCH_SCORE
_MATCHED_TEXT = re.compile(r"<m>(.*?)</m>", re.DOTALL)


def _normalized_text(text: str) -> str:
    return " ".join(text.casefold().split())


def _autocomplete_match_score(match: object, query: str) -> float:
    text = match if isinstance(match, str) else ""
    marked = _MATCHED_TEXT.search(text)
    if marked is None or _normalized_text(marked.group(1)) != _normalized_text(query):
        return _FUZZY_MATCH_SCORE
    if text.startswith("Matched on name"):
        return _NAME_MATCH_SCORE
    if text.startswith("Matched on synonym"):
        return _SYNONYM_MATCH_SCORE
    return _FUZZY_MATCH_SCORE


def _entity_display_name(entity_id: str) -> str:
    """``@DISEASE_Postoperative_Nausea_and_Vomiting`` -> ``Postoperative Nausea and Vomiting``."""
    _prefix, separator, name = entity_id.partition("_")
    return name.replace("_", " ") if separator else entity_id


class PubTator3Error(Exception):
    """Base exception for PubTator3 API errors."""


class RateLimitExceededError(PubTator3Error):
    """Rate limit exceeded - retry later."""


class PubTatorClient(BaseAPIClient):
    """
    Async client for PubTator3 API.

    Features:
    - Entity autocomplete: Find standardized entity IDs
    - Entity search: Search articles by entity
    - Relation queries: Find entity-entity relationships
    - Rate limiting: 3 requests/second (configurable)
    - Retry: Automatic retry with exponential backoff

    Example:
        client = PubTatorClient()

        # Find entity
        matches = await client.find_entity("propofol", concept="chemical")

        # Get relations
        relations = await client.find_relations(
            "@CHEMICAL_Propofol",
            relation_type="treat"
        )
    """

    BASE_URL = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api"
    DEFAULT_TIMEOUT = 15.0
    DEFAULT_RATE_LIMIT = 1.0 / SECONDS_BETWEEN_REQUESTS
    _service_name = "PubTator3"

    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        rate_limit: float = DEFAULT_RATE_LIMIT,
    ):
        """
        Initialize PubTator3 client.

        Args:
            timeout: Request timeout in seconds
            rate_limit: Max requests per second
        """
        if isinstance(rate_limit, bool) or not math.isfinite(rate_limit) or rate_limit <= 0:
            raise ValueError("rate_limit must be finite and positive")
        self._timeout = timeout
        self._requests_per_second = rate_limit
        self._default_headers = {"User-Agent": "PubMed-Search-MCP/1.0"}
        self._entity_autocomplete_disabled = False
        super().__init__(
            base_url=self.BASE_URL,
            timeout=timeout,
            min_interval=1.0 / rate_limit,
            headers=self._default_headers,
        )

    def _handle_expected_status(self, response: httpx.Response, url: str) -> dict[str, Any] | str | None:
        """Treat missing autocomplete endpoints as a fail-open degradation path."""
        if response.status_code == 404 and "entity/autocomplete/" in url:
            if not self._entity_autocomplete_disabled:
                logger.warning("PubTator3 entity autocomplete returned 404; disabling autocomplete for this process")
            self._entity_autocomplete_disabled = True
            return None
        return super()._handle_expected_status(response, url)

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or recreate the underlying HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=5.0),
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
                headers=self._default_headers,
            )
        return self._client

    async def close(self):
        """Close HTTP client and release resources."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None  # type: ignore[assignment]

    async def _execute_request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute a request using the lazily recreated shared client."""
        await self._get_client()
        return await super()._execute_request(
            url, method=method, params=params if params is not None else data, headers=headers
        )

    async def _request(
        self,
        endpoint: str,
        params: dict | None = None,
    ) -> dict | None:
        """
        Make rate-limited HTTP request with retry.

        Args:
            endpoint: API endpoint path
            params: Query parameters

        Returns:
            JSON response, or ``None`` only for an explicitly handled optional
            endpoint response. Other failures raise sanitized typed errors.
        """
        data = await self._make_request("/" + endpoint.lstrip("/"), params=params, expect_json=True)
        if data is not None and not isinstance(data, dict):
            raise_provider_schema_error(self._service_name)
        return data

    async def _request_items(self, endpoint: str, params: dict | None = None) -> list[dict[str, Any]] | None:
        """Request an endpoint whose JSON body is a top-level array of objects.

        ``entity/autocomplete/`` and ``relations`` return arrays, unlike the
        ``{"results": [...]}`` envelope of ``search/``.
        """
        data = await self._make_request("/" + endpoint.lstrip("/"), params=params, expect_json=True)
        if data is None:
            return None
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise_provider_schema_error(self._service_name)
        return data

    # ==================== Entity APIs ====================

    async def find_entity(
        self,
        query: str,
        concept: Literal["gene", "disease", "chemical", "variant"] | None = None,
        limit: int = 5,
    ) -> list[EntityMatch]:
        """
        Find entity via autocomplete.

        Args:
            query: Search text (e.g., "propofol", "BRCA1")
            concept: Filter by entity type; autocomplete does not cover species
            limit: Maximum results

        Returns:
            List of matching entities

        Example:
            matches = await client.find_entity("propofol", concept="chemical")
            # [EntityMatch(entity_id="@CHEMICAL_Propofol", name="Propofol", ...)]
        """
        if self._entity_autocomplete_disabled:
            return []

        params = {"query": query, "limit": limit}
        if concept:
            params["concept"] = concept

        items = await self._request_items("entity/autocomplete/", params)
        if items is None:
            return []

        results = []
        for item in items[:limit]:
            results.append(
                EntityMatch(
                    entity_id=str(item.get("_id") or ""),
                    name=str(item.get("name") or ""),
                    type=str(item.get("biotype") or "unknown"),
                    identifier=str(item["db_id"]) if item.get("db_id") not in (None, "") else None,
                    score=_autocomplete_match_score(item.get("match"), query),
                )
            )

        return results

    async def search_by_entity(
        self,
        entity_id: str,
        limit: int = 100,
    ) -> dict:
        """
        Search articles by entity ID.

        Args:
            entity_id: PubTator3 entity ID (e.g., "@CHEMICAL_Propofol")
            limit: Maximum articles to return

        Returns:
            dict with 'count' and 'pmids'
        """
        params = {"text": entity_id, "size": limit}

        data = await self._request("search/", params)
        if not data:
            return {"count": 0, "pmids": []}

        rows = data.get("results")
        count = data.get("count")
        if not isinstance(rows, list) or isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise_provider_schema_error(self._service_name)
        pmids = []
        for row in rows[:limit]:
            pmid = (
                try_normalize_pmid(row.get("pmid", row.get("id"))) if isinstance(row, dict) else try_normalize_pmid(row)
            )
            if pmid is None:
                raise_provider_schema_error(self._service_name)
            if pmid not in pmids:
                pmids.append(pmid)
        if count < len(pmids):
            raise_provider_schema_error(self._service_name)
        return {"count": count, "pmids": pmids}

    async def resolve_entity(
        self,
        text: str,
        preferred_type: Literal["gene", "disease", "chemical", "variant"] | None = None,
    ) -> ResolvedEntity | None:
        """
        Resolve text to standardized entity.

        This is a convenience method that combines autocomplete
        and entity lookup.

        Args:
            text: User input text
            preferred_type: Preferred entity type filter

        Returns:
            Resolved entity or None
        """
        matches = await self.find_entity(text, concept=preferred_type, limit=1)
        # A prefix or fuzzy hit ("ICU" -> gene AGO1, "intensive care" ->
        # "postintensive care syndrome") would inject a wrong concept into
        # query expansion and ranking; resolve exact name/synonym hits only.
        if not matches or matches[0].score < _MIN_RESOLVE_SCORE:
            return None

        match = matches[0]
        return ResolvedEntity(
            original_text=text,
            resolved_name=match.name,
            entity_type=match.type,
            entity_id=match.entity_id,
            mesh_id=match.mesh_id,
            ncbi_id=match.identifier if match.type == "gene" else None,
            search_field=match.mesh_search_field,
            exact_heading=match.is_exact_heading,
        )

    # ==================== Relation APIs ====================

    async def find_relations(
        self,
        entity_id: str,
        relation_type: Literal["treat", "associate", "cause", "interact", "inhibit", "stimulate"] | None = None,
        target_type: Literal["gene", "disease", "chemical", "species", "variant"] | None = None,
        limit: int = 20,
    ) -> list[RelationMatch]:
        """
        Find entity relations.

        Args:
            entity_id: Source entity ID
            relation_type: Filter by relation type
            target_type: Filter target entity type
            limit: Maximum results

        Returns:
            List of relations

        Example:
            # What diseases does propofol treat?
            relations = await client.find_relations(
                "@CHEMICAL_Propofol",
                relation_type="treat",
                target_type="disease"
            )
        """
        params = {"e1": entity_id}
        if relation_type:
            params["type"] = relation_type
        if target_type:
            params["e2"] = target_type

        items = await self._request_items("relations", params)
        if items is None:
            return []

        results = []
        for item in items[:limit]:
            source = str(item.get("source") or entity_id)
            target = str(item.get("target") or "")
            publications = item.get("publications", 0)
            results.append(
                RelationMatch(
                    source_entity=source,
                    source_name=_entity_display_name(source),
                    relation_type=str(item.get("type") or ""),
                    target_entity=target,
                    target_name=_entity_display_name(target),
                    evidence_count=publications if isinstance(publications, int) else 0,
                    # The relations endpoint reports counts, not PMIDs.
                    pmids=[],
                )
            )

        return results

    # ==================== BioNER Annotation ====================

    async def get_annotations(
        self,
        pmid: str,
    ) -> dict:
        """
        Get BioNER annotations for a PubMed article.

        Args:
            pmid: PubMed ID

        Returns:
            dict with annotated entities by type
        """
        data = await self._request("publications/export/biocjson", {"pmids": pmid})
        if data is None:
            return {}
        documents = data.get("PubTator3")
        if not isinstance(documents, list):
            raise_provider_schema_error(self._service_name)
        annotations: dict[str, list[Any]] = {
            key: [] for key in ("genes", "diseases", "chemicals", "species", "variants")
        }
        categories = {
            "gene": "genes",
            "disease": "diseases",
            "chemical": "chemicals",
            "species": "species",
            "variant": "variants",
            "mutation": "variants",
        }
        for document in documents:
            if not isinstance(document, dict) or not isinstance(document.get("passages"), list):
                raise_provider_schema_error(self._service_name)
            if str(document.get("id")) != pmid:
                raise_provider_schema_error(self._service_name)
            for passage in document["passages"]:
                if not isinstance(passage, dict) or not isinstance(passage.get("annotations", []), list):
                    raise_provider_schema_error(self._service_name)
                for annotation in passage.get("annotations", []):
                    if not isinstance(annotation, dict) or not isinstance(annotation.get("infons"), dict):
                        raise_provider_schema_error(self._service_name)
                    infons = annotation["infons"]
                    category = categories.get(str(infons.get("type", "")).lower())
                    if category:
                        identifier = infons.get("identifier", "")
                        if category == "variants":
                            # The identifier of a variant is a composite tmVar string.
                            identifier = infons.get("rsid") or identifier
                        annotations[category].append({"text": annotation.get("text", ""), "id": identifier})
        return annotations


def get_pubtator_client() -> PubTatorClient:
    """Get the PubTator client owned by the current source runtime."""
    from pubmed_search.infrastructure.sources.runtime import get_source_runtime

    return get_source_runtime().get_or_create_client(("pubtator",), PubTatorClient)


async def close_pubtator_client():
    """Close the PubTator client owned by the current runtime."""
    from pubmed_search.infrastructure.sources.runtime import get_source_runtime

    client = get_source_runtime().discard_owned_value(("pubtator",))
    if isinstance(client, PubTatorClient):
        await client.close()
