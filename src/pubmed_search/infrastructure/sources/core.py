"""
CORE API Integration

Provides access to CORE's API for open access research outputs.
CORE aggregates open access research from repositories worldwide.

API Documentation: https://api.core.ac.uk/docs/v3

Features:
- 200M+ metadata records, 42M+ full text
- Access to 14,000+ data providers
- Free API key required for better rate limits
"""

from __future__ import annotations

import logging
import re
import unicodedata
import urllib.parse
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects import normalize_doi, try_normalize_doi
from pubmed_search.infrastructure.sources.base_client import (
    _CONTINUE,
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.shared.async_utils import RetryableOperationError

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

# CORE API endpoints
CORE_API_BASE = "https://api.core.ac.uk/v3"
SECONDS_BETWEEN_REQUESTS = 6.0
SECONDS_BETWEEN_REQUESTS_WITH_KEY = 2.5

# Default values
DEFAULT_EMAIL = "pubmed-search-mcp@example.com"

# CORE sends this sentence instead of the text when the request has no API key.
_WITHHELD_FULLTEXT = "not available for public api users."

_PMC_OAI_ID = re.compile(r"oai:pubmedcentral\.nih\.gov:([1-9][0-9]*)", re.IGNORECASE)
# Repositories append "; id_orcid ..." or a staff number such as "(R17047)".
_AUTHOR_ID_SUFFIX = re.compile(r"\s*(?:;\s*id_orcid\b.*|\([A-Z][0-9]{4,}\))$", re.IGNORECASE)
_NAME_TOKEN = re.compile(r"[^\W_]+")


def _provider_fulltext(record: dict[str, Any]) -> str | None:
    """Return the full text of a CORE record, or ``None`` when CORE withheld it."""
    text = record.get("fullText")
    if not isinstance(text, str) or text.strip().casefold() in {"", _WITHHELD_FULLTEXT}:
        return None
    return text


def _author_names(raw_authors: Any) -> list[str]:
    """Return author names once each, in the order CORE lists them.

    A CORE work merges the author lists of every repository copy, so one person
    appears as ``Hide, Michihiro``, ``Michihiro Hide`` and ``Hide Michihiro``.
    Only names made of the same words are joined. Initials-only variants stay,
    because a shared surname and initial can be two people.
    """
    names: list[str] = []
    seen: set[tuple[str, ...]] = set()
    for author in raw_authors or []:
        name = author.get("name") if isinstance(author, dict) else author
        if not isinstance(name, str):
            continue
        name = _AUTHOR_ID_SUFFIX.sub("", name).strip().rstrip(",").rstrip()
        folded = "".join(char for char in unicodedata.normalize("NFKD", name) if not unicodedata.combining(char))
        key = tuple(sorted(_NAME_TOKEN.findall(folded.casefold())))
        # CORE serializes a missing name as "null null".
        if not name or key in seen or (key and set(key) == {"null"}):
            continue
        seen.add(key)
        names.append(name)
    return names


def _single_doi(work: dict[str, Any], typed_identifiers: list[tuple[str, Any]]) -> str | None:
    """Return the DOI of a work.

    The identifier list also holds DOIs of repository copies, so it is used
    only when CORE names no DOI for the work and the list agrees on one.
    """
    if doi := try_normalize_doi(work.get("doi")):
        return doi
    listed = {doi for kind, value in typed_identifiers if kind == "DOI" and (doi := try_normalize_doi(value))}
    return listed.pop() if len(listed) == 1 else None


def _single_pmcid(work: dict[str, Any], typed_identifiers: list[tuple[str, Any]]) -> str | None:
    """Return the PMCID named by PubMed Central's own repository identifier.

    CORE's ``pubmed_id`` type is ignored: it holds the PMC number, not a PMID.
    """
    candidates = [value for _, value in typed_identifiers]
    candidates.append(work.get("oai"))  # outputs carry one identifier here instead of a list
    matches = {
        f"PMC{match.group(1)}"
        for value in candidates
        if isinstance(value, str) and (match := _PMC_OAI_ID.fullmatch(value.strip()))
    }
    return matches.pop() if len(matches) == 1 else None


class COREClient(BaseAPIClient):
    """
    CORE API client for open access research.

    Usage:
        # Without API key (limited to 100 requests/day)
        client = COREClient()

        # With API key (5000+ requests/day)
        client = COREClient(api_key="your-api-key")

        results = client.search("machine learning", limit=10)
        work = client.get_work(152480964)
    """

    _service_name = "CORE API"

    def __init__(
        self,
        api_key: str | None = None,
        email: str | None = None,
        timeout: float = 30.0,
    ):
        """
        Initialize CORE client.

        Args:
            api_key: CORE API key (get from https://core.ac.uk/services/api)
            email: Contact email
            timeout: Request timeout in seconds
        """
        self._api_key = api_key
        self._email = email or DEFAULT_EMAIL
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS_WITH_KEY if api_key else SECONDS_BETWEEN_REQUESTS,
            headers={
                "User-Agent": f"pubmed-search-mcp/1.0 (mailto:{self._email})",
                "Accept": "application/json",
            },
        )

    async def _execute_request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Add Bearer authorization header for API key."""
        req_headers = dict(headers or {})
        if self._api_key:
            req_headers["Authorization"] = f"Bearer {self._api_key}"
        return await super()._execute_request(url, method=method, data=data, params=params, headers=req_headers)

    def _handle_expected_status(self, response: httpx.Response, url: str) -> Any:
        """Treat only a real provider 404 as an absent CORE record."""
        if response.status_code == 404:
            return None
        if response.status_code == 429 and not response.headers.get("Retry-After"):
            # CORE names the reset time in its own header. It also sends that
            # header on successful responses, where it is only the current time.
            delay = self._seconds_until(response.headers.get("x-ratelimit-retry-after"))
            if delay is not None:
                raise RetryableOperationError("HTTP 429", retry_after=delay, status_code=429)
        return _CONTINUE

    @staticmethod
    def _seconds_until(value: str | None) -> float | None:
        """Return the seconds until an ISO 8601 time, or ``None`` if unusable or past."""
        try:
            reset_at = datetime.strptime(value or "", "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
        delay = (reset_at - datetime.now(tz=timezone.utc)).total_seconds()
        return delay if delay > 0 else None

    @staticmethod
    def compile_query(
        query: str,
        *,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> str:
        """Compile the exact CORE query string sent in the ``q`` parameter."""

        query_parts = [query]
        if year_from:
            query_parts.append(f'yearPublished>="{year_from}"')
        if year_to:
            query_parts.append(f'yearPublished<="{year_to}"')
        return " AND ".join([f"({query})", *query_parts[1:]]) if len(query_parts) > 1 else query

    async def search(
        self,
        query: str,
        limit: int = 10,
        offset: int = 0,
        entity_type: str = "works",
        year_from: int | None = None,
        year_to: int | None = None,
        sort: str | None = None,
    ) -> dict[str, Any]:
        """
        Search CORE for research outputs.

        Args:
            query: Search query (supports CORE query language)
            limit: Maximum results (max 100 per request)
            offset: Results offset for pagination
            entity_type: "works" (deduplicated) or "outputs" (raw)
            year_from: Minimum publication year
            year_to: Maximum publication year
            sort: Sort order (e.g., "relevance", "recency")

        Returns:
            Dict with results and metadata
        """
        try:
            full_query = self.compile_query(
                query,
                year_from=year_from,
                year_to=year_to,
            )

            params = {
                "q": full_query,
                "limit": str(min(limit, 100)),
                "offset": str(offset),
            }

            if sort:
                params["sort"] = sort

            # Without the slash CORE answers with a redirect that costs quota too.
            url = f"{CORE_API_BASE}/search/{entity_type}/?{urllib.parse.urlencode(params)}"
            data = await self._make_request(url)

            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            raw_results = data.get("results")
            if not isinstance(raw_results, list) or any(not isinstance(item, dict) for item in raw_results):
                raise_provider_schema_error(self._service_name)
            total_hits = data.get("totalHits")
            if isinstance(total_hits, bool) or not isinstance(total_hits, int) or total_hits < len(raw_results):
                raise_provider_schema_error(self._service_name)

            # Normalize results
            results = []
            for item in raw_results:
                results.append(self._normalize_work(item))

            result = {
                "total_hits": total_hits,
                "results": results,
                "offset": offset,
                "limit": limit,
            }

            if result["total_hits"] == 0:
                logger.debug("CORE search returned 0 results")

            return result

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("CORE search failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_work(self, work_id: int | str) -> dict[str, Any] | None:
        """
        Get a specific work by ID.

        Args:
            work_id: CORE work ID

        Returns:
            Work details or None
        """
        try:
            url = f"{CORE_API_BASE}/works/{urllib.parse.quote(str(work_id), safe='')}"
            data = await self._make_request(url)

            if data is None:
                return None
            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            return self._normalize_work(data)

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("CORE work lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_output(self, output_id: int | str) -> dict[str, Any] | None:
        """
        Get a specific output by ID.

        Outputs are raw records from data providers, may include full text.

        Args:
            output_id: CORE output ID

        Returns:
            Output details or None
        """
        try:
            url = f"{CORE_API_BASE}/outputs/{urllib.parse.quote(str(output_id), safe='')}"
            data = await self._make_request(url)

            if data is None:
                return None
            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            return self._normalize_output(data)

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("CORE output lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_fulltext(self, output_id: int | str) -> str | None:
        """
        Get full text content for an output.

        Args:
            output_id: CORE output ID

        Returns:
            Full text string or None
        """
        output = await self.get_output(output_id)
        if output:
            return output.get("full_text")
        return None

    async def search_by_doi(self, doi: str) -> dict[str, Any] | None:
        """
        Find a work by DOI.

        Args:
            doi: DOI string

        Returns:
            Work details or None
        """
        doi = normalize_doi(doi)
        result = await self.search(f'doi:"{doi}"', limit=1)
        if result.get("results"):
            return result["results"][0]
        return None

    def _normalize_work(self, work: dict) -> dict:
        """Normalize CORE work to common format."""
        authors = _author_names(work.get("authors"))
        full_text = _provider_fulltext(work)

        # Works list typed identifiers; outputs carry a plain mapping instead.
        raw_identifiers = work.get("identifiers")
        typed_identifiers = [
            (str(ident.get("type") or "").upper(), ident.get("identifier"))
            for ident in (raw_identifiers if isinstance(raw_identifiers, list) else [])
            if isinstance(ident, dict)
        ]
        pmid = None
        arxiv_id = None
        for ident_type, ident_value in typed_identifiers:
            if ident_type == "PMID":
                pmid = ident_value
            elif ident_type == "ARXIV":
                arxiv_id = ident_value

        # Also check direct fields
        if not pmid:
            pmid = work.get("pubmedId")
        if not arxiv_id:
            arxiv_id = work.get("arxivId")

        # Get journal info
        journals = work.get("journals", [])
        journal = ""
        if journals and isinstance(journals[0], dict):
            journal = journals[0].get("title", "")

        # Get download URL
        download_url = work.get("downloadUrl")

        # Get links
        links = work.get("links") or []
        pdf_url = None
        reader_url = None
        for link in links:
            if isinstance(link, dict):
                link_type = link.get("type", "")
                if link_type == "download":
                    pdf_url = link.get("url")
                elif link_type == "reader":
                    reader_url = link.get("url")

        return {
            "core_id": work.get("id"),
            "title": work.get("title", ""),
            "authors": authors,
            "author_string": ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
            "abstract": work.get("abstract", ""),
            "year": work.get("yearPublished"),
            "journal": journal,
            "publisher": work.get("publisher", ""),
            "doi": _single_doi(work, typed_identifiers),
            "pmid": pmid,
            "pmc_id": _single_pmcid(work, typed_identifiers),
            "arxiv_id": arxiv_id,
            "language": work.get("language", {}).get("name") if isinstance(work.get("language"), dict) else None,
            "document_type": work.get("documentType", []),
            "has_fulltext": full_text is not None,
            "fulltext_available": bool(full_text or download_url or pdf_url or work.get("sourceFulltextUrls")),
            "full_text": full_text,
            "download_url": download_url,
            "source_fulltext_urls": work.get("sourceFulltextUrls", []),
            "pdf_url": pdf_url,
            "reader_url": reader_url,
            "citation_count": work.get("citationCount"),
            "data_providers": [dp.get("name") for dp in work.get("dataProviders") or [] if isinstance(dp, dict)],
            "_source": "core",
        }

    def _normalize_output(self, output: dict) -> dict:
        """Normalize CORE output to common format."""
        # Start with work normalization
        normalized = self._normalize_work(output)

        # Add output-specific fields
        normalized["output_id"] = output.get("id")
        normalized["fulltext_status"] = output.get("fulltextStatus")

        # Repository info
        repos = output.get("repositories", [])
        if repos and isinstance(repos, dict):
            normalized["repository"] = repos.get("name")
            normalized["repository_url"] = repos.get("urlHomepage")
        elif repos and isinstance(repos, list) and repos:
            first_repo = repos[0] if isinstance(repos[0], dict) else {}
            normalized["repository"] = first_repo.get("name")
            normalized["repository_url"] = first_repo.get("urlHomepage")

        return normalized
