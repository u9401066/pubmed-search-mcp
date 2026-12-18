"""
Entrez Citation Module - Citation Network Functionality

Provides functionality to explore citation networks (related, citing, references).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from Bio import Entrez

from pubmed_search.domain.value_objects.article_identifiers import normalize_pmid, try_normalize_pmid
from pubmed_search.shared.exceptions import PubMedSearchError

from .base import NCBIProviderSchemaError, raise_ncbi_infrastructure_error

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

logger = logging.getLogger(__name__)

#: Who supplied an article's reference list.
ReferenceSource = Literal["pubmed", "icite"]


@dataclass(frozen=True, slots=True)
class ArticleReferences:
    """An article's references and the source of the reference list.

    PubMed's ``pubmed_pubmed_refs`` links exist only for references deposited
    in PMC, so many articles have none there; NIH iCite lists references for
    far more. ``source`` is ``None`` when neither had any, and
    ``icite_unavailable`` is set when PubMed had none and iCite could not be
    read, so an outage is not mistaken for an article without references.
    """

    articles: list[dict[str, Any]] = field(default_factory=list)
    source: ReferenceSource | None = None
    icite_unavailable: bool = False


async def _read_entrez_handle(handle: Any) -> Any:
    """Read an Entrez handle and always close it, even on parse failure."""
    try:
        return await asyncio.to_thread(Entrez.read, handle)
    finally:
        handle.close()


def _validate_link_limit(limit: object) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 10_000:
        raise ValueError("limit must be an integer between 0 and 10000")


class CitationMixin:
    """
    Mixin providing citation network functionality.

    Requires the host class to provide:
        _rate_limited_call: Callable for rate-limited Entrez calls
        fetch_details: Method to fetch article details by PMID list

    Methods:
        get_related_articles: Find related articles using PubMed's algorithm
        get_citing_articles: Find articles that cite a given paper
        get_article_references: Get the bibliography of an article
    """

    _rate_limited_call: Callable[..., Coroutine[Any, Any, Any]]
    fetch_details: Callable[..., Coroutine[Any, Any, list[dict[str, Any]]]]

    async def get_related_articles(self, pmid: str, limit: int = 5) -> list[dict[str, Any]]:
        """
        Find related articles using PubMed's related articles feature.

        Args:
            pmid: PubMed ID to find related articles for.
            limit: Maximum number of related articles to return.

        Returns:
            List of related article details.
        """
        return await self._get_linked_articles(pmid, limit, "pubmed_pubmed", "related_articles", exclude_self=True)

    async def get_citing_articles(self, pmid: str, limit: int = 10) -> list[dict[str, Any]]:
        """
        Find articles that cite this article (via PMC).

        Args:
            pmid: PubMed ID.
            limit: Maximum number of citing articles to return.

        Returns:
            List of citing article details.
        """
        return await self._get_linked_articles(pmid, limit, "pubmed_pubmed_citedin", "citing_articles")

    async def get_article_references(self, pmid: str, limit: int = 20) -> list[dict[str, Any]]:
        """
        Get references (bibliography) of an article.

        PubMed reference links (PMC deposits) first, then NIH iCite's reference
        list when PubMed has none; see :meth:`get_article_references_with_source`.

        Args:
            pmid: PubMed ID.
            limit: Maximum number of references to return.

        Returns:
            List of referenced article details.
        """
        return (await self.get_article_references_with_source(pmid, limit)).articles

    async def get_article_references_with_source(self, pmid: str, limit: int = 20) -> ArticleReferences:
        """
        Get an article's references and say which source listed them.

        PubMed's ``pubmed_pubmed_refs`` links cover only references deposited
        in PMC. When it has none, the reference PMIDs come from NIH iCite (when
        the host has the iCite mixin) and their records from PubMed as usual.

        Args:
            pmid: PubMed ID.
            limit: Maximum number of references to return.

        Returns:
            The referenced article details and the source of the list.
        """
        pmid = normalize_pmid(pmid)
        _validate_link_limit(limit)
        if limit == 0:
            return ArticleReferences()
        operation = "article_references"
        try:
            ids = await self._linked_ids(pmid, "pubmed_pubmed_refs", operation, exclude_self=False)
            if ids:
                return ArticleReferences(await self.fetch_details(ids[:limit]), "pubmed")
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)

        icite_ids, icite_unavailable = await self._icite_reference_ids(pmid)
        if not icite_ids:
            return ArticleReferences(icite_unavailable=icite_unavailable)
        try:
            return ArticleReferences(await self.fetch_details(icite_ids[:limit]), "icite")
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)

    async def _icite_reference_ids(self, pmid: str) -> tuple[list[str], bool]:
        """Reference PMIDs NIH iCite lists for *pmid*, and whether iCite could not be read."""
        get_metrics = getattr(self, "get_citation_metrics", None)
        if get_metrics is None:  # a host without the iCite mixin keeps PubMed-only references
            return [], False
        try:
            rows = await get_metrics([pmid], fields=["pmid", "references"])
        except PubMedSearchError as exc:
            logger.warning("iCite reference fallback failed (%s)", type(exc).__name__)
            return [], True
        row = rows.get(pmid) if isinstance(rows, dict) else None
        raw = row.get("references") if isinstance(row, dict) else None
        ids: dict[str, None] = {}
        for item in raw if isinstance(raw, list) else []:
            reference = try_normalize_pmid(str(item)) if isinstance(item, (int, str)) else None
            if reference is not None and reference != pmid:
                ids[reference] = None
        return list(ids), False

    async def _get_linked_articles(
        self, pmid: str, limit: int, linkname: str, operation: str, *, exclude_self: bool = False
    ) -> list[dict[str, Any]]:
        """Share ELink parsing while preserving direction, order and error provenance."""
        pmid = normalize_pmid(pmid)
        _validate_link_limit(limit)
        if limit == 0:
            return []
        try:
            ids = await self._linked_ids(pmid, linkname, operation, exclude_self=exclude_self)
            return await self.fetch_details(ids[:limit]) if ids else []
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)

    async def _linked_ids(self, pmid: str, linkname: str, operation: str, *, exclude_self: bool) -> list[str]:
        """Linked PMIDs in provider order, first occurrence kept."""
        handle = await self._rate_limited_call(Entrez.elink, dbfrom="pubmed", db="pubmed", id=pmid, linkname=linkname)
        record = await _read_entrez_handle(handle)
        return list(self._parse_linked_ids(record, pmid, linkname, operation, exclude_self=exclude_self))

    @staticmethod
    def _parse_linked_ids(
        record: Any, pmid: str, linkname: str, operation: str, *, exclude_self: bool
    ) -> dict[str, None]:
        """Validate provider link rows and retain first occurrence order."""
        if not isinstance(record, list):
            raise NCBIProviderSchemaError(operation)
        ids: dict[str, None] = {}
        for group in record:
            if not isinstance(group, dict) or not isinstance(group.get("LinkSetDb", []), list):
                raise NCBIProviderSchemaError(operation)
            for linkset in group.get("LinkSetDb", []):
                if not isinstance(linkset, dict):
                    raise NCBIProviderSchemaError(operation)
                if linkset.get("LinkName") != linkname:
                    continue
                links = linkset.get("Link", [])
                if not isinstance(links, list):
                    raise NCBIProviderSchemaError(operation)
                for link in links:
                    identifier = try_normalize_pmid(link.get("Id")) if isinstance(link, dict) else None
                    if identifier is None:
                        raise NCBIProviderSchemaError(operation)
                    if not exclude_self or identifier != pmid:
                        ids[identifier] = None
        return ids
