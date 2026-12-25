"""
Entrez Citation Module - Citation Network Functionality

Provides functionality to explore citation networks (related, citing, references).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from Bio import Entrez

from pubmed_search.domain.value_objects.article_identifiers import normalize_pmid, try_normalize_pmid
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation
from pubmed_search.shared.exceptions import PubMedSearchError

from .base import NCBIProviderSchemaError, raise_ncbi_infrastructure_error

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Sequence

logger = logging.getLogger(__name__)

#: Articles per ELink request that answers for each article; one takes about 0.1 s.
_LINK_BATCH = 20
#: Such requests in flight at once.
_LINK_CONCURRENCY = 4

#: ELink link name and error operation per relation.
_LINKS: dict[LinkRelation, tuple[str, str]] = {
    "related": ("pubmed_pubmed", "related_articles"),
    "citing": ("pubmed_pubmed_citedin", "citing_articles"),
    "references": ("pubmed_pubmed_refs", "article_references"),
}
#: The iCite field that lists the same relation.
_ICITE_LINK_FIELDS: dict[LinkRelation, str] = {"citing": "cited_by", "references": "references"}


async def _read_entrez_handle(handle: Any) -> Any:
    """Read an Entrez handle and always close it, even on parse failure."""
    try:
        return await asyncio.to_thread(Entrez.read, handle)
    finally:
        handle.close()


def _validate_link_limit(limit: object) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 10_000:
        raise ValueError("limit must be an integer between 0 and 10000")


def _parse_similarity(record: Any, operation: str) -> dict[str, dict[str, int]]:
    """Per-article similarity scores of an ELink ``neighbor_score`` response, highest first."""
    if not isinstance(record, list):
        raise NCBIProviderSchemaError(operation)
    result: dict[str, dict[str, int]] = {}
    for group in record:
        ids = group.get("IdList") if isinstance(group, dict) else None
        source = try_normalize_pmid(str(ids[0])) if isinstance(ids, list) and len(ids) == 1 else None
        if source is None:
            raise NCBIProviderSchemaError(operation)
        found: dict[str, int] = {}
        for linkset in group.get("LinkSetDb") or []:
            if linkset.get("LinkName") != "pubmed_pubmed":
                continue
            for link in linkset.get("Link") or []:
                identifier = try_normalize_pmid(str(link.get("Id")))
                score = str(link.get("Score") or "")
                if identifier is None or not score.isdigit():
                    raise NCBIProviderSchemaError(operation)
                if identifier != source:
                    found[identifier] = int(score)
        result[source] = dict(sorted(found.items(), key=lambda item: -item[1]))
    return result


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
        get_linked_pmids: All linked PMIDs, with what each source listed
        get_pubmed_links: PubMed's own links of many articles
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
        return await self._get_linked_articles(pmid, limit, "related")

    async def get_similar_article_scores(
        self, pmids: Sequence[str], *, per_article: int = 100
    ) -> dict[str, dict[str, int]]:
        """
        PubMed similarity scores of each article's most similar articles.

        One ELink request covers up to :data:`_LINK_BATCH` articles, and no
        article record is fetched, so many articles can be compared cheaply.

        Args:
            pmids: PubMed IDs to find similar articles for.
            per_article: Similar articles kept per PMID, best first.

        Returns:
            ``{pmid: {similar PMID: score}}``; a PMID PubMed has no links for maps to ``{}``.
        """
        ordered = list(dict.fromkeys(normalize_pmid(pmid) for pmid in pmids))
        operation = "similar_article_scores"
        scores: dict[str, dict[str, int]] = {pmid: {} for pmid in ordered}
        try:
            for start in range(0, len(ordered), _LINK_BATCH):
                # A list of ids makes ELink answer per article instead of for the union.
                handle = await self._rate_limited_call(
                    Entrez.elink,
                    dbfrom="pubmed",
                    db="pubmed",
                    id=ordered[start : start + _LINK_BATCH],
                    linkname="pubmed_pubmed",
                    cmd="neighbor_score",
                )
                for pmid, similar in _parse_similarity(await _read_entrez_handle(handle), operation).items():
                    if pmid in scores:
                        scores[pmid] = dict(list(similar.items())[:per_article])
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)
        return scores

    async def get_citing_articles(self, pmid: str, limit: int = 10) -> list[dict[str, Any]]:
        """
        Find articles that cite this article (PubMed links and NIH iCite), newest first.

        Args:
            pmid: PubMed ID.
            limit: Maximum number of citing articles to return.

        Returns:
            List of citing article details.
        """
        return await self._get_linked_articles(pmid, limit, "citing")

    async def get_article_references(self, pmid: str, limit: int = 20) -> list[dict[str, Any]]:
        """
        Get references (bibliography) of an article (PubMed links and NIH iCite).

        Args:
            pmid: PubMed ID.
            limit: Maximum number of references to return.

        Returns:
            List of referenced article details.
        """
        return await self._get_linked_articles(pmid, limit, "references")

    async def get_linked_pmids(self, pmid: str, relation: LinkRelation) -> LinkedPmids:
        """
        All PMIDs linked to an article, without fetching a record.

        Citing and referenced PMIDs are the union of PubMed's links and NIH
        iCite's lists (when the host has the iCite mixin); an iCite outage is
        reported in the result instead of failing the call.

        Args:
            pmid: PubMed ID.
            relation: ``related``, ``citing`` or ``references``.

        Returns:
            Citing PMIDs newest first, similar articles best first, references as listed.
        """
        pmid = normalize_pmid(pmid)
        linkname, operation = _LINKS[relation]
        field = _ICITE_LINK_FIELDS.get(relation)
        get_metrics = getattr(self, "get_citation_metrics", None)
        # iCite first: it never raises here, so an ELink failure leaves nothing running.
        listed = await self._icite_links(get_metrics, pmid, field) if field and get_metrics else None
        try:
            linked = await self._linked_ids(pmid, linkname, operation)
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)
        by_pubmed, by_icite = set(linked), set(listed or [])
        merged = list(dict.fromkeys([*linked, *(listed or [])]))
        if relation == "citing":
            merged.sort(key=int, reverse=True)
        return LinkedPmids(
            pmids=tuple(merged),
            pubmed=len(linked),
            icite=None if listed is None else len(listed),
            icite_unavailable=listed is None and field is not None and get_metrics is not None,
            sources={
                item: tuple(name for name, found in (("pubmed", by_pubmed), ("icite", by_icite)) if item in found)
                for item in merged
            },
        )

    async def get_pubmed_links(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, tuple[str, ...]]:
        """
        PubMed's links of many articles, answered per article, without NIH iCite.

        PubMed links a new article before iCite has a row for it.

        Args:
            pmids: PubMed IDs.
            relation: ``related``, ``citing`` or ``references``.

        Returns:
            ``{pmid: linked PMIDs}``; empty for an article PubMed links to none.
        """
        ordered = list(dict.fromkeys(normalize_pmid(pmid) for pmid in pmids))
        linkname, operation = _LINKS[relation]
        slots = asyncio.Semaphore(_LINK_CONCURRENCY)

        async def read(batch: list[str]) -> dict[str, tuple[str, ...]]:
            async with slots:
                handle = await self._rate_limited_call(
                    Entrez.elink, dbfrom="pubmed", db="pubmed", id=batch, linkname=linkname
                )
                record = await _read_entrez_handle(handle)
            linked: dict[str, tuple[str, ...]] = {}
            for group in record if isinstance(record, list) else ():
                ids = group.get("IdList") if isinstance(group, dict) else None
                source = try_normalize_pmid(str(ids[0])) if isinstance(ids, list) and len(ids) == 1 else None
                if source is not None:
                    linked[source] = tuple(self._parse_linked_ids([group], source, linkname, operation))
            if linked.keys() != set(batch):
                raise NCBIProviderSchemaError(operation)
            return linked

        batches = [ordered[start : start + _LINK_BATCH] for start in range(0, len(ordered), _LINK_BATCH)]
        links: dict[str, tuple[str, ...]] = {}
        # Every request ends before a failure is raised, so none is left running.
        for result in await asyncio.gather(*map(read, batches), return_exceptions=True):
            if isinstance(result, Exception):
                raise_ncbi_infrastructure_error(operation, result)
            if isinstance(result, BaseException):
                raise result
            links |= result
        return links

    @staticmethod
    async def _icite_links(get_metrics: Callable[..., Any], pmid: str, field: str) -> list[str] | None:
        """PMIDs NIH iCite lists for *pmid* under *field*; ``None`` when iCite could not be read."""
        try:
            rows = await get_metrics([pmid], fields=["pmid", field])
        except PubMedSearchError as exc:
            logger.warning("iCite %s lookup failed (%s)", field, type(exc).__name__)
            return None
        row = rows.get(pmid) if isinstance(rows, dict) else None
        raw = row.get(field) if isinstance(row, dict) else None
        ids: dict[str, None] = {}
        for item in raw if isinstance(raw, list) else []:
            linked = try_normalize_pmid(str(item)) if isinstance(item, (int, str)) else None
            if linked is not None and linked != pmid:
                ids[linked] = None
        return list(ids)

    async def _get_linked_articles(self, pmid: str, limit: int, relation: LinkRelation) -> list[dict[str, Any]]:
        """The first *limit* linked records, in the order of :meth:`get_linked_pmids`."""
        pmid = normalize_pmid(pmid)
        _validate_link_limit(limit)
        if limit == 0:
            return []
        linked = await self.get_linked_pmids(pmid, relation)
        try:
            return await self.fetch_details(list(linked.pmids[:limit])) if linked.pmids else []
        except Exception as exc:
            raise_ncbi_infrastructure_error(_LINKS[relation][1], exc)

    async def _linked_ids(self, pmid: str, linkname: str, operation: str) -> list[str]:
        """Linked PMIDs in provider order, without *pmid* itself, first occurrence kept."""
        handle = await self._rate_limited_call(Entrez.elink, dbfrom="pubmed", db="pubmed", id=pmid, linkname=linkname)
        record = await _read_entrez_handle(handle)
        return list(self._parse_linked_ids(record, pmid, linkname, operation))

    @staticmethod
    def _parse_linked_ids(record: Any, pmid: str, linkname: str, operation: str) -> dict[str, None]:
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
                    if identifier != pmid:
                        ids[identifier] = None
        return ids
