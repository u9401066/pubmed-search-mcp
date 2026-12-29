"""
Unpaywall API Integration

Provides access to Unpaywall's API for finding open access versions of articles.
Unpaywall indexes OA copies from repositories, preprint servers, and publisher sites.

API Documentation: https://unpaywall.org/products/api

Features:
- Find OA versions by DOI
- Get best available OA link
- Determine OA status (gold, green, hybrid, bronze)
- License information

Rate Limits:
- 100,000 requests/day with email
- No API key required, just your own email: placeholder addresses are refused
  with HTTP 422

Best Practices:
- Always include email parameter
- Cache responses (OA status changes slowly)
- Use for enriching existing article data
"""

from __future__ import annotations

import logging
import os
import re
import urllib.parse
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects.article_identifiers import normalize_doi
from pubmed_search.infrastructure.sources.base_client import (
    _CONTINUE,
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
)
from pubmed_search.infrastructure.sources.contact import get_source_contact_email, is_configured_contact

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

# Unpaywall API endpoint
UNPAYWALL_API_BASE = "https://api.unpaywall.org/v2"
#: Unpaywall publishes a daily cap (100,000 calls), not a per-second
#: rate or concurrency limit. unified_search sends at most 10 DOI
#: lookups per search: at 10/s with two in flight they took ~1 s
#: live and ~2.5 s at 0.5 s round trips.
SECONDS_BETWEEN_REQUESTS = 0.05

# Stands for "no contact configured". Unpaywall refuses it, so it is never sent.
DEFAULT_EMAIL = "pubmed-search-mcp@example.com"

# ``url_for_pdf`` values that are not the article: citation and markup files,
# and the figure data and supplementary files of eLife articles.
_NON_PDF_SUFFIXES = (".bib", ".ris", ".xml", ".html", ".htm")
_SUPPLEMENTARY_FILE_RE = re.compile(r"-fig\d+-(?:data|figsupp|supp)\d*|-supp\d+(?:-v\d+)?\.[a-z]+$")


class UnpaywallContactRequiredError(APIRequestError):
    """Unpaywall cannot be queried until the operator configures a contact email."""

    def __init__(self, *, status_code: int | None = None) -> None:
        super().__init__("Unpaywall", status_code=status_code, reason="contact_required")

    def __str__(self) -> str:
        return (
            f"{super().__str__()}: Unpaywall needs your own contact email; "
            "set UNPAYWALL_EMAIL or NCBI_EMAIL to a real address"
        )


def _is_article_pdf_url(url: str) -> bool:
    path = urllib.parse.urlsplit(url).path.lower()
    return not path.endswith(_NON_PDF_SUFFIXES) and not _SUPPLEMENTARY_FILE_RE.search(path.rsplit("/", 1)[-1])


def _usable_location(location: dict[str, Any]) -> dict[str, Any]:
    """Return the location without a PDF link that points at another file."""
    pdf_url = location.get("url_for_pdf")
    if not isinstance(pdf_url, str) or _is_article_pdf_url(pdf_url):
        return location
    usable = {**location, "url_for_pdf": None}
    # Unpaywall repeats the same link in ``url``.
    if location.get("url") == pdf_url:
        usable["url"] = location.get("url_for_landing_page")
    return usable


class UnpaywallClient(BaseAPIClient):
    """
    Unpaywall API client for finding open access versions of articles.

    Usage:
        client = UnpaywallClient(email="your@email.com")

        # Check if article has OA version
        oa_info = client.get_oa_status("10.1001/jama.2024.12345")

        if oa_info and oa_info["is_oa"]:
            print(f"OA link: {oa_info['best_oa_location']['url']}")

    Note:
        Email is required. Unpaywall uses it to track usage and
        contact you if there are issues. Without a configured address every
        lookup raises UnpaywallContactRequiredError and nothing is sent.
    """

    _service_name = "Unpaywall"

    def __init__(
        self,
        email: str | None = None,
        timeout: float = 30.0,
    ):
        """
        Initialize Unpaywall client.

        Args:
            email: Contact email (required by Unpaywall ToS)
            timeout: Request timeout in seconds
        """
        candidates = (
            email,
            os.environ.get("UNPAYWALL_EMAIL"),
            os.environ.get("NCBI_EMAIL"),
            get_source_contact_email(),
        )
        self._email = next(
            (candidate.strip() for candidate in candidates if candidate and is_configured_contact(candidate)),
            DEFAULT_EMAIL,
        )
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS,
            concurrency_limit=5,
            headers={
                "User-Agent": f"pubmed-search-mcp/1.0 (mailto:{self._email})",
                "Accept": "application/json",
            },
        )

    def _handle_expected_status(self, response: httpx.Response, url: str) -> dict[str, Any] | str | None:
        """Only a provider 404 means absent; 422 refuses the contact address."""
        if response.status_code == 404:
            logger.debug("Unpaywall: DOI not found")
            return None
        if response.status_code == 422 and "email" in response.text.lower():
            raise UnpaywallContactRequiredError(status_code=422)
        return _CONTINUE  # type: ignore[return-value]

    async def get_oa_status(self, doi: str) -> dict[str, Any] | None:
        """
        Get open access status and links for a DOI.

        Args:
            doi: DOI string (with or without https://doi.org/ prefix)

        Returns:
            OA information dict or None if DOI not found

        Example:
            >>> client.get_oa_status("10.1001/jama.2024.12345")
            {
                "doi": "10.1001/jama.2024.12345",
                "is_oa": True,
                "oa_status": "green",
                "best_oa_location": {
                    "url": "https://...",
                    "host_type": "repository",
                    "version": "publishedVersion",
                    "license": "cc-by"
                },
                "oa_locations": [...],
                ...
            }
        """
        doi = self._normalize_doi(doi)
        if not is_configured_contact(self._email):
            raise UnpaywallContactRequiredError
        url = f"{UNPAYWALL_API_BASE}/{urllib.parse.quote(doi, safe='/')}?email={urllib.parse.quote(self._email, safe='@')}"

        data = await self._make_request(url)
        if data is None:
            return None
        if not isinstance(data, dict):
            raise_provider_schema_error(self._service_name)
        if data.get("doi") is not None and self._normalize_doi(data["doi"]) != doi:
            raise_provider_schema_error(self._service_name)
        return self._normalize_response(data)

    async def get_best_oa_link(self, doi: str) -> str | None:
        """
        Get the best available OA link for a DOI.

        Args:
            doi: DOI string

        Returns:
            Best OA URL or None if not available
        """
        oa_info = await self.get_oa_status(doi)
        if oa_info and oa_info.get("is_oa"):
            best = oa_info.get("best_oa_location")
            if best:
                return best.get("url") or best.get("url_for_pdf")
        return None

    async def get_pdf_link(self, doi: str) -> str | None:
        """
        Get direct PDF link if available.

        Args:
            doi: DOI string

        Returns:
            PDF URL or None
        """
        oa_info = await self.get_oa_status(doi)
        if not oa_info or not oa_info.get("is_oa"):
            return None

        # Check best location first
        best = oa_info.get("best_oa_location") or {}
        if best.get("url_for_pdf"):
            return best["url_for_pdf"]

        # Otherwise any other PDF, the published version before a preprint
        others = [loc for loc in oa_info.get("oa_locations") or [] if loc.get("url_for_pdf")]
        others.sort(key=lambda loc: loc.get("version") != "publishedVersion")
        return others[0]["url_for_pdf"] if others else None

    async def batch_get_oa_status(
        self,
        dois: list[str],
    ) -> dict[str, dict[str, Any] | None]:
        """
        Get OA status for multiple DOIs.

        Note: Makes sequential requests with rate limiting.
        For large batches, consider using Unpaywall's data dump instead.

        Args:
            dois: List of DOIs

        Returns:
            Dict mapping DOI -> OA info (None if not found)
        """
        results = {}
        for doi in dois:
            results[doi] = await self.get_oa_status(doi)
        return results

    async def enrich_article(
        self,
        doi: str,
    ) -> dict[str, Any]:
        """
        Get OA enrichment data for an article.

        Returns structured data suitable for merging with UnifiedArticle.

        Args:
            doi: DOI string

        Returns:
            Dict with OA fields for article enrichment
        """
        oa_info = await self.get_oa_status(doi)

        result: dict[str, Any] = {
            "is_oa": False,
            "oa_status": "unknown",
            "oa_links": [],
        }

        if not oa_info:
            return result

        result["is_oa"] = oa_info.get("is_oa", False)
        result["oa_status"] = oa_info.get("oa_status", "unknown")

        # Build OA links list
        for loc in oa_info.get("oa_locations") or []:
            link = {
                "url": loc.get("url") or loc.get("url_for_landing_page"),
                "url_for_pdf": loc.get("url_for_pdf"),
                "version": loc.get("version", "unknown"),
                "host_type": loc.get("host_type"),
                "license": loc.get("license"),
                "is_best": loc == oa_info.get("best_oa_location"),
            }
            if link["url"]:
                result["oa_links"].append(link)

        return result

    def _normalize_response(self, data: dict[str, Any]) -> dict[str, Any]:
        """Normalize Unpaywall API response without fabricating an OA decision."""
        best = data.get("best_oa_location")
        locations = data.get("oa_locations")
        if locations is None:
            locations = []
        if (
            not isinstance(data.get("is_oa"), bool)
            or (best is not None and not isinstance(best, dict))
            or not isinstance(locations, list)
            or any(not isinstance(location, dict) for location in locations)
        ):
            raise_provider_schema_error(self._service_name)
        return {
            "doi": data.get("doi"),
            "is_oa": data.get("is_oa", False),
            "oa_status": data.get("oa_status", "unknown"),
            "best_oa_location": _usable_location(best) if best is not None else None,
            "oa_locations": [_usable_location(location) for location in locations],
            "title": data.get("title"),
            "year": data.get("year"),
            "journal_name": data.get("journal_name"),
            "journal_issn": data.get("journal_issns"),
            "publisher": data.get("publisher"),
            "is_paratext": data.get("is_paratext", False),
            "updated": data.get("updated"),
        }

    @staticmethod
    def _normalize_doi(doi: str) -> str:
        """Normalize DOI string."""
        return normalize_doi(doi)

    @staticmethod
    def get_oa_status_description(status: str) -> str:
        """
        Get human-readable description of OA status.

        Args:
            status: OA status code (gold, green, hybrid, bronze, closed)

        Returns:
            Description string
        """
        descriptions = {
            "gold": "Published in an OA journal (check the license for reuse terms)",
            "green": "Archived in a repository (author's version)",
            "hybrid": "OA in a subscription journal (often author-paid APC)",
            "bronze": "Free to read on publisher site (no clear license)",
            "closed": "Behind paywall (no free version found)",
            "unknown": "OA status not determined",
        }
        return descriptions.get(status, f"Unknown status: {status}")
