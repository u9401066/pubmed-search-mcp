"""
iCite Module - NIH Citation Metrics Integration

Provides citation metrics from NIH's iCite API:
- citation_count: Total citations
- relative_citation_ratio (RCR): Field-normalized citation metric
- nih_percentile: Percentile among NIH-funded papers
- apt: Approximate Potential to Translate (clinical relevance)

API Documentation: https://icite.od.nih.gov/api
"""

from __future__ import annotations

import asyncio
import logging
import math
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from cachetools import TTLCache

from pubmed_search.shared.exceptions import ErrorContext, ServiceUnavailableError
from pubmed_search.shared.transient_errors import classify_transient_error

if TYPE_CHECKING:
    import httpx
else:

    class _HttpxProxy:
        def __getattr__(self, name: str) -> Any:
            import httpx as httpx_module

            return getattr(httpx_module, name)

    httpx = _HttpxProxy()

logger = logging.getLogger(__name__)

ICITE_API_BASE = "https://icite.od.nih.gov/api/pubs"
MAX_PMIDS_PER_REQUEST = 200  # iCite API limit
ICITE_CACHE_TTL = 1800  # 30 minutes cache for citation metrics
#: Pauses before a request that failed with a transient error is repeated.
RETRY_DELAYS = (0.5, 2.0)


def _parse_icite_payload(data: object) -> dict[str, dict[str, Any]]:
    """Validate and map one iCite response envelope by PMID."""
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise TypeError("invalid iCite response envelope")

    results: dict[str, dict[str, Any]] = {}
    for item in data["data"]:
        if not isinstance(item, dict):
            raise TypeError("invalid iCite metric row")
        pmid_value = item.get("pmid")
        if pmid_value in (None, ""):
            raise ValueError("iCite metric row is missing PMID")
        results[str(pmid_value)] = item
    return results


def get_shared_async_client() -> Any:
    """Lazy patch seam for the shared async HTTP client."""
    from pubmed_search.shared.async_utils import get_shared_async_client as _get_shared_async_client

    return _get_shared_async_client()


class ICiteMixin:
    """
    Mixin providing iCite citation metrics functionality.

    Methods:
        get_citation_metrics: Get citation data for PMIDs
        enrich_with_citations: Add citation metrics to search results
    """

    async def _get_icite_client(self) -> httpx.AsyncClient:
        """Get the shared reusable AsyncClient for iCite requests."""
        return get_shared_async_client()

    def _get_icite_cache(self) -> TTLCache[str, dict[str, Any]]:
        """Get or create the per-instance TTL cache for iCite results."""
        cache = getattr(self, "_icite_cache", None)
        if cache is None:
            cache = TTLCache(maxsize=4096, ttl=ICITE_CACHE_TTL)
            self._icite_cache = cache
        return cache

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """
        Get citation metrics from iCite API (with in-memory TTL cache).

        Args:
            pmids: List of PubMed IDs
            fields: Specific fields to return (default: all citation-related)

        Returns:
            Dict mapping PMID -> metrics dict
        """
        if not pmids:
            return {}

        # Default fields for citation analysis
        if fields is None:
            fields = [
                "pmid",
                "year",
                "title",
                "journal",
                "citation_count",
                "citations_per_year",
                "relative_citation_ratio",
                "nih_percentile",
                "expected_citations_per_year",
                "field_citation_rate",
                "apt",
                "is_clinical",
                "cited_by_clin",
                "human",
                "animal",
                "molecular_cellular",
            ]
        elif "pmid" not in fields:
            fields = ["pmid", *fields]

        # Check cache first
        cache = self._get_icite_cache()
        cached, missing = self._get_cached_metrics(cache, list(dict.fromkeys(pmids)), fields)
        if not missing:
            logger.debug(f"iCite cache hit: all {len(pmids)} PMIDs cached")
            return cached

        if cached:
            logger.debug(f"iCite cache: {len(cached)} hits, {len(missing)} misses")

        results = dict(cached)  # Start with cached results

        # Fetch only missing PMIDs in batches
        for i in range(0, len(missing), MAX_PMIDS_PER_REQUEST):
            batch = missing[i : i + MAX_PMIDS_PER_REQUEST]
            batch_results = await self._fetch_icite_batch(batch, fields)
            for pmid, record in batch_results.items():
                if pmid not in batch:
                    continue
                merged = {**cache.get(pmid, {}), **record}
                cache[pmid] = deepcopy(merged)
                results[pmid] = deepcopy(merged)

        return results

    def _get_cached_metrics(
        self,
        cache: TTLCache[str, dict[str, Any]],
        pmids: list[str],
        fields: list[str] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Get cached metrics for multiple PMIDs using cachetools TTLCache."""
        cached: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for pmid in pmids:
            try:
                record = cache[pmid]
                if fields is not None and not all(field in record for field in fields):
                    missing.append(pmid)
                else:
                    cached[pmid] = deepcopy(record)
            except KeyError:
                missing.append(pmid)
        return cached, missing

    async def _fetch_icite_batch(self, pmids: list[str], fields: list[str]) -> dict[str, dict[str, Any]]:
        """Fetch a single batch from iCite API.

        A successful empty ``data`` list means that iCite has no rows for the
        requested PMIDs. Transport and response-shape failures raise a
        retryable ``ServiceUnavailableError`` so callers cannot confuse an
        outage with legitimate absence from the index. Dropped connections and
        HTTP 429/5xx are retried after :data:`RETRY_DELAYS` first; a timeout is
        not, because the caller has already waited for the whole client timeout.
        """
        params = {"pmids": ",".join(str(p) for p in pmids), "fl": ",".join(fields)}
        try:
            client = await self._get_icite_client()
            for delay in (*RETRY_DELAYS, None):
                try:
                    response = await client.get(ICITE_API_BASE, params=params)
                    response.raise_for_status()
                    break
                except Exception as exc:
                    failure = classify_transient_error(exc)
                    if delay is None or failure is None or failure.kind == "timeout":
                        raise
                await asyncio.sleep(delay)
        except Exception as exc:
            logger.warning("iCite API request failed (%s)", type(exc).__name__)
            raise ServiceUnavailableError(
                "request failed",
                service="NIH iCite",
                context=ErrorContext(
                    operation="get_citation_metrics",
                    suggestion="Retry later; do not interpret this response as an unindexed article",
                ),
            ) from exc

        try:
            data = response.json()
            return _parse_icite_payload(data)
        except Exception as exc:
            logger.warning("iCite response parsing failed (%s)", type(exc).__name__)
            raise ServiceUnavailableError(
                "returned an invalid response",
                service="NIH iCite",
                context=ErrorContext(
                    operation="get_citation_metrics",
                    suggestion="Retry later; do not interpret this response as an unindexed article",
                ),
            ) from exc

    async def enrich_with_citations(self, articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        Enrich article list with iCite citation metrics.

        Args:
            articles: List of article dicts (must have 'pmid' field)

        Returns:
            Articles with added 'icite' field containing metrics
        """
        if not articles:
            return articles

        # Extract PMIDs
        pmids = [str(a.get("pmid", "")) for a in articles if a.get("pmid")]

        if not pmids:
            return articles

        # Fetch metrics
        metrics = await self.get_citation_metrics(pmids)

        # Enrich articles
        enriched = []
        for article in articles:
            pmid = str(article.get("pmid", ""))
            article_copy = article.copy()

            if pmid in metrics:
                article_copy["icite"] = metrics[pmid]

            enriched.append(article_copy)

        return enriched

    def sort_by_citations(
        self,
        articles: list[dict[str, Any]],
        metric: str = "citation_count",
        descending: bool = True,
    ) -> list[dict[str, Any]]:
        """
        Sort articles by citation metric.

        Args:
            articles: List of enriched articles (with 'icite' field)
            metric: Which metric to sort by:
                - citation_count: Raw citation count
                - relative_citation_ratio: Field-normalized (recommended)
                - nih_percentile: Percentile ranking
                - citations_per_year: Citation velocity
            descending: Sort high to low (default True)

        Returns:
            Sorted article list
        """

        def get_metric(article):
            icite = article.get("icite") or {}
            value = icite.get(metric)
            # Handle None/missing values - put at end
            if value is None:
                return float("-inf") if descending else float("inf")
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError):
                numeric = float("nan")
            if isinstance(value, bool) or not math.isfinite(numeric) or numeric < 0:
                return float("-inf") if descending else float("inf")
            return numeric

        return sorted(articles, key=get_metric, reverse=descending)

    def filter_by_citations(
        self,
        articles: list[dict[str, Any]],
        min_citations: int | None = None,
        min_rcr: float | None = None,
        min_percentile: float | None = None,
    ) -> list[dict[str, Any]]:
        """
        Filter articles by citation thresholds.

        Args:
            articles: List of enriched articles
            min_citations: Minimum citation count
            min_rcr: Minimum Relative Citation Ratio
            min_percentile: Minimum NIH percentile

        Returns:
            Filtered article list
        """
        filtered = []

        for article in articles:
            icite = article.get("icite") or {}
            thresholds = {
                "citation_count": min_citations,
                "relative_citation_ratio": min_rcr,
                "nih_percentile": min_percentile,
            }
            if any(
                threshold is not None
                and (
                    isinstance(icite.get(key), bool)
                    or not isinstance(icite.get(key), (int, float))
                    or not math.isfinite(icite[key])
                )
                for key, threshold in thresholds.items()
            ):
                continue

            # Check citation count
            if min_citations is not None:
                count = icite.get("citation_count", 0) or 0
                if count < min_citations:
                    continue

            # Check RCR
            if min_rcr is not None:
                rcr = icite.get("relative_citation_ratio")
                if rcr is None or rcr < min_rcr:
                    continue

            # Check percentile
            if min_percentile is not None:
                percentile = icite.get("nih_percentile")
                if percentile is None or percentile < min_percentile:
                    continue

            filtered.append(article)

        return filtered
