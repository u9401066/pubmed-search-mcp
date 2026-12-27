"""
Entrez Citation Module - Citation Network Functionality

Provides functionality to explore citation networks (related, citing, references).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any

from Bio import Entrez

from pubmed_search.domain.value_objects.article_identifiers import normalize_pmid, try_normalize_pmid
from pubmed_search.domain.value_objects.linked_pmids import LINK_SOURCES, LinkedPmids, LinkRelation
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import PubMedSearchError

from .base import (
    NCBIInfrastructureError,
    NCBIProviderSchemaError,
    asked_again_when_refused,
    raise_ncbi_infrastructure_error,
)
from .reference_lists import Reference, Work, parse_reference_lists, parse_works

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Coroutine, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

#: Articles per ELink request that answers for each article; one takes about 0.1 s.
_LINK_BATCH = 20
#: Articles per request for their PubMed records, which hold the reference lists.
_RECORD_BATCH = 200
#: Requests in flight at once: NCBI works about 2.5 s on an ELink one, and does not slow down for several.
_LINK_CONCURRENCY = 4
#: DOIs per search, and PMIDs per request for summaries.
_DOI_BATCH = 200
#: The records of one DOI are few: a duplicate or an erratum.
_RECORDS_PER_DOI = 5

#: ELink link name and error operation per relation.
_LINKS: dict[LinkRelation, tuple[str, str]] = {
    "related": ("pubmed_pubmed", "related_articles"),
    "citing": ("pubmed_pubmed_citedin", "citing_articles"),
    "references": ("pubmed_pubmed_refs", "article_references"),
}
#: The iCite field that lists the same relation.
_ICITE_LINK_FIELDS: dict[LinkRelation, str] = {"citing": "cited_by", "references": "references"}


def _read_entrez_handle(handle: Any) -> Any:
    """Read an Entrez handle and always close it, even on parse failure.

    Raises:
        RetryableOperationError: NCBI sent an ERROR document, which the same request often does not get again.
    """
    with contextlib.closing(handle):
        try:
            return Entrez.read(handle)
        except RuntimeError as exc:
            raise RetryableOperationError("NCBI sent an ERROR document", upstream_type=type(exc).__name__) from exc


def _read_bytes(handle: Any) -> bytes:
    with contextlib.closing(handle):
        return handle.read()


def _answer(func: Callable[..., Any], read: Callable[[Any], Any] = _read_entrez_handle) -> Callable[..., Any]:
    """*func* with its reply read by *read*, so that one attempt of the transport is the whole request."""

    def ask(*args: Any, **kwargs: Any) -> Any:
        return read(func(*args, **kwargs))

    return ask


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
        _parallel_entrez_call: The same for slow requests that may overlap
        fetch_details: Method to fetch article details by PMID list

    Methods:
        get_related_articles: Find related articles using PubMed's algorithm
        get_citing_articles: Find articles that cite a given paper
        get_article_references: Get the bibliography of an article
        get_linked_pmids: All linked PMIDs, with what each source listed
        get_linked_lists: The same for many articles
        get_pubmed_links: What PubMed alone links many articles to
        get_reference_links: The same for references, with those left out
        get_recorded_citations: Which citations are in the PubMed records of the citing articles
    """

    _rate_limited_call: Callable[..., Coroutine[Any, Any, Any]]
    _parallel_entrez_call: Callable[..., Coroutine[Any, Any, Any]]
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
                record = await self._rate_limited_call(
                    _answer(Entrez.elink),
                    dbfrom="pubmed",
                    db="pubmed",
                    id=ordered[start : start + _LINK_BATCH],
                    linkname="pubmed_pubmed",
                    cmd="neighbor_score",
                )
                for pmid, similar in _parse_similarity(record, operation).items():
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

        Citing and referenced PMIDs are the union of what PubMed and NIH
        iCite list (when the host has the iCite mixin). An outage of iCite, or
        of ELink where another source has the relation too, is reported in the
        result instead of failing the call.

        Args:
            pmid: PubMed ID.
            relation: ``related``, ``citing`` or ``references``.

        Returns:
            Citing PMIDs newest first, similar articles best first, references as listed. Whether the record of a
            citing article that iCite does not list has the citation: :meth:`get_recorded_citations`.
        """
        pmid = normalize_pmid(pmid)
        return (await self.get_linked_lists([pmid], relation))[pmid]

    async def get_linked_lists(self, pmids: Sequence[str], relation: LinkRelation) -> dict[str, LinkedPmids]:
        """:meth:`get_linked_pmids` for many articles, read together; every PMID given has an entry."""
        ordered = list(dict.fromkeys(normalize_pmid(pmid) for pmid in pmids))
        field = _ICITE_LINK_FIELDS.get(relation)
        get_metrics = getattr(self, "get_citation_metrics", None)
        # iCite first: it never raises here, so a PubMed failure leaves nothing running.
        asked = field is not None and get_metrics is not None
        listed = await self._icite_links(get_metrics, ordered, field) if field and get_metrics else None
        misnamed: dict[str, dict[str, str]] = {}
        unanswered: set[str] = set()
        if relation == "references":
            linked, misnamed = await self.get_reference_links(ordered, unanswered)
        else:
            linked = await self.get_pubmed_links(ordered, relation, None if listed is None else unanswered)
        lists = {}
        for pmid in ordered:
            in_icite = (listed or {}).get(pmid, ())
            by_pubmed, by_icite = linked[pmid], [item for item in in_icite if item != pmid]
            merged = list(dict.fromkeys([*by_pubmed, *by_icite]))
            if relation == "citing":
                merged.sort(key=int, reverse=True)
            known = {item: {name} for item, name in by_pubmed.items()}
            for item in by_icite:
                known.setdefault(item, set()).add("icite")
            lists[pmid] = LinkedPmids(
                pmids=tuple(merged),
                pubmed=len(by_pubmed),
                icite=None if listed is None else len(by_icite),
                icite_unavailable=asked and listed is None,
                sources={item: tuple(name for name in LINK_SOURCES if name in known[item]) for item in merged},
                misnamed={item: doi for item, doi in misnamed.get(pmid, {}).items() if item not in known},
                elink_unavailable=pmid in unanswered,
                cites_itself=pmid in in_icite,
            )
        return lists

    async def get_pubmed_links(
        self, pmids: Sequence[str], relation: LinkRelation, unanswered: set[str] | None = None
    ) -> dict[str, dict[str, str]]:
        """
        What PubMed links many articles to, answered per article, without NIH iCite.

        PubMed links a new article before iCite has a row for it. The references of an article are those in its
        PubMed record, by PMID or DOI, which alone name most books and chapters, and those that ELink has beside
        them. ELink has some matches the record lacks and more that are wrong or corrected since, so they are told
        apart as ``elink``, unless a reference without an identifier has their author and title; numbers that no
        PubMed record has are left out. Who cites an article only ELink knows, with the same errors:
        :meth:`get_recorded_citations` tells which of these are recorded.

        Args:
            pmids: PubMed IDs.
            relation: ``related``, ``citing`` or ``references``.
            unanswered: Gets the articles that ELink did not answer for; without it such a failure is raised.

        Returns:
            ``{pmid: {linked PMID: "pubmed" or "elink"}}``; empty for an article PubMed links to none.
        """
        ordered = list(dict.fromkeys(normalize_pmid(pmid) for pmid in pmids))
        if relation == "references":
            return (await self.get_reference_links(ordered, unanswered))[0]
        linkname, operation = _LINKS[relation]
        links: dict[str, tuple[str, ...]] = {}

        async def read_links(batch: list[str]) -> None:
            links.update(await self._elinks(batch, linkname, operation, unanswered))

        try:
            await self._overlapping((read_links, ordered, _LINK_BATCH))
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)
        return {pmid: dict.fromkeys(links[pmid], "pubmed") for pmid in ordered}

    async def get_reference_links(
        self, pmids: Sequence[str], unanswered: set[str] | None = None
    ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """The references of each article as :meth:`get_pubmed_links` has them, and those left out of its list.

        The latter are ``{pmid: {PMID: DOI}}``, as :attr:`LinkedPmids.misnamed`, whatever ELink or iCite list.
        *unanswered* gets the articles that ELink did not answer for, which then have the list of their record alone.
        """
        ordered = list(dict.fromkeys(normalize_pmid(pmid) for pmid in pmids))
        linkname, operation = _LINKS["references"]
        links: dict[str, tuple[str, ...]] = {}
        cited: dict[str, tuple[Reference, ...]] = {}

        async def read_links(batch: list[str]) -> None:
            links.update(await self._elinks(batch, linkname, operation, unanswered))

        async def read_records(batch: list[str]) -> None:
            cited.update(await self._reference_lists(batch, operation))

        try:
            await self._overlapping((read_records, ordered, _RECORD_BATCH), (read_links, ordered, _LINK_BATCH))
            works = await self._works_by_doi({item.doi for items in cited.values() for item in items if item.doi})
            recorded = {
                pmid: dict.fromkeys(
                    found
                    for item in cited[pmid]
                    for found in (
                        (item.pmid,)
                        if item.pmid
                        else (work.pmid for work in works.get(item.doi, ()) if work.is_cited_as(item))
                    )
                    if found != pmid
                )
                for pmid in ordered
            }
            beside = {pmid: [item for item in links[pmid] if item not in recorded[pmid]] for pmid in ordered}
            known = {
                work.pmid: work for work in await self._works({pmid for found in beside.values() for pmid in found})
            }
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)
        misnamed = {
            pmid: {
                work.pmid: item.doi
                for item in cited[pmid]
                if not item.pmid and not any(work.is_cited_as(item) for work in works.get(item.doi, ()))
                for work in works.get(item.doi, ())
                if work.pmid != pmid
            }
            for pmid in ordered
        }
        return {
            pmid: dict.fromkeys(recorded[pmid], "pubmed")
            | {
                item: "pubmed" if any(map(known[item].is_cited_as, cited[pmid])) else "elink"
                for item in beside[pmid]
                if item in known
            }
            for pmid in ordered
        }, misnamed

    async def get_recorded_citations(self, citations: Mapping[str, Collection[str]]) -> dict[str, tuple[str, ...]]:
        """
        Which citations are in the PubMed record of the citing article: by the PMID or the DOI of the cited one,
        or in a reference without either by its author and title.

        Args:
            citations: Citing PMID to the PMIDs it is said to cite.

        Returns:
            For every citing PMID given those of them that its reference list has.
        """
        operation = "recorded_citations"
        lists: dict[str, tuple[Reference, ...]] = {}

        async def read_records(batch: list[str]) -> None:
            lists.update(await self._reference_lists(batch, operation))

        try:
            await self._overlapping((read_records, citations, _RECORD_BATCH))
            recorded = {pmid: {item.pmid for item in items if item.pmid} for pmid, items in lists.items()}
            asked = {item for pmid, cited in citations.items() for item in cited if item not in recorded[pmid]}
            works = {work.pmid: work for work in await self._works(asked)}
        except Exception as exc:
            raise_ncbi_infrastructure_error(operation, exc)
        return {
            citing: tuple(
                item
                for item in cited
                if item in recorded[citing] or (item in works and any(map(works[item].is_cited_as, lists[citing])))
            )
            for citing, cited in citations.items()
        }

    async def _overlapping(
        self, *reads: tuple[Callable[[list[str]], Coroutine[Any, Any, None]], Iterable[str], int]
    ) -> None:
        """Run each reader over its items, so many per request, with several requests under way.

        Every request ends before a failure is raised, so none is left running.
        """
        # The transport's own limit would count the waiting as time of the request.
        slots = asyncio.Semaphore(_LINK_CONCURRENCY)

        async def one(read: Callable[[list[str]], Coroutine[Any, Any, None]], batch: list[str]) -> None:
            async with slots:
                await read(batch)

        requests = [
            one(read, ordered[start : start + size])
            for read, items, size in reads
            for ordered in (list(items),)
            for start in range(0, len(ordered), size)
        ]
        for failure in await asyncio.gather(*requests, return_exceptions=True):
            if failure is not None:
                raise failure

    async def _works_by_doi(self, dois: Collection[str]) -> dict[str, list[Work]]:
        """The PubMed records that have each DOI, usually one; a DOI PubMed does not have is absent."""
        found: set[str] = set()

        async def search(batch: list[str]) -> None:
            term = " OR ".join(f'"{doi}"[AID]' for doi in batch)
            found.update(await self._search(term, _RECORDS_PER_DOI * len(batch)))

        await self._overlapping((search, sorted(dois), _DOI_BATCH))
        works: dict[str, list[Work]] = {}
        for work in await self._works(found):
            works.setdefault(work.doi, []).append(work)
        return works

    async def _works(self, pmids: Collection[str]) -> list[Work]:
        """The summaries of those of *pmids* that have a PubMed record: ELink also lists numbers of other databases."""
        works: list[Work] = []

        async def read(batch: list[str]) -> None:
            reply = await self._linked_call(Entrez.esummary, _read_bytes, id=",".join(batch), retmode="json")
            works.extend(parse_works(json.loads(reply), "work_summaries"))

        await self._overlapping((read, sorted(pmids, key=int), _DOI_BATCH))
        return sorted(works, key=lambda work: int(work.pmid))

    async def _search(self, term: str, maximum: int) -> list[str]:
        reply = await self._linked_call(Entrez.esearch, term=term, retmax=maximum)
        return [str(pmid) for pmid in reply["IdList"]]

    async def _linked_call(
        self, func: Callable[..., Any], read: Callable[[Any], Any] = _read_entrez_handle, **kwargs: Any
    ) -> Any:
        """The reply to one request, as *read* gives it."""
        return await self._parallel_entrez_call(
            asked_again_when_refused(_answer(func, read)),
            name="ncbi-links",
            limit=_LINK_CONCURRENCY,
            db="pubmed",
            **kwargs,
        )

    async def _elinks(
        self, batch: list[str], linkname: str, operation: str, unanswered: set[str] | None
    ) -> dict[str, tuple[str, ...]]:
        """What ELink links each of *batch* to; when it fails they go to *unanswered*, and without that it is raised.

        When it failed for others already, *batch* is not asked for.
        """
        if unanswered:
            unanswered.update(batch)
            return dict.fromkeys(batch, ())
        try:
            return await self._ask_elink(batch, linkname, operation)
        except Exception as exc:
            if unanswered is None:
                raise
            logger.warning("ELink %s failed for %s articles (%s)", operation, len(batch), type(exc).__name__)
            unanswered.update(batch)
            return dict.fromkeys(batch, ())

    async def _ask_elink(self, batch: list[str], linkname: str, operation: str) -> dict[str, tuple[str, ...]]:
        """One ELink request; a list of ids makes it answer per article instead of for the union."""
        # ELink can be down alone, and the other requests must not wait for it.
        record = await self._linked_call(Entrez.elink, breaker=False, dbfrom="pubmed", id=batch, linkname=linkname)
        linked: dict[str, tuple[str, ...]] = {}
        for group in record if isinstance(record, list) else ():
            ids = group.get("IdList") if isinstance(group, dict) else None
            source = try_normalize_pmid(str(ids[0])) if isinstance(ids, list) and len(ids) == 1 else None
            if source is not None:
                linked[source] = tuple(self._parse_linked_ids([group], source, linkname, operation))
        if linked.keys() != set(batch):
            raise NCBIProviderSchemaError(operation)
        return linked

    async def _reference_lists(self, batch: list[str], operation: str) -> dict[str, tuple[Reference, ...]]:
        """One EFetch request; a PMID without a record has no references."""

        payload = await self._linked_call(Entrez.efetch, _read_bytes, id=batch, retmode="xml")
        found = parse_reference_lists(payload, operation)
        if (keep_records := getattr(self, "_keep_records", None)) is not None:
            await keep_records(payload, batch)
        return {pmid: found.get(pmid, ()) for pmid in batch}

    @staticmethod
    async def _icite_links(
        get_metrics: Callable[..., Any], pmids: list[str], field: str
    ) -> dict[str, tuple[str, ...]] | None:
        """PMIDs NIH iCite lists for each of *pmids* under *field*, rarely also the article itself.

        ``None`` when iCite could not be read.
        """
        try:
            rows = await get_metrics(pmids, fields=["pmid", field])
        except PubMedSearchError as exc:
            logger.warning("iCite %s lookup failed (%s)", field, type(exc).__name__)
            return None
        lists = {}
        for pmid in pmids:
            row = rows.get(pmid) if isinstance(rows, dict) else None
            raw = row.get(field) if isinstance(row, dict) else None
            found = (
                try_normalize_pmid(str(item))
                for item in (raw if isinstance(raw, list) else [])
                if isinstance(item, (int, str))
            )
            lists[pmid] = tuple(dict.fromkeys(item for item in found if item is not None))
        return lists

    async def _get_linked_articles(self, pmid: str, limit: int, relation: LinkRelation) -> list[dict[str, Any]]:
        """The first *limit* linked records, in the order of :meth:`get_linked_pmids`.

        Raises:
            NCBIInfrastructureError: Also when only ELink did not answer: a bare list cannot say that it is short.
        """
        pmid = normalize_pmid(pmid)
        _validate_link_limit(limit)
        if limit == 0:
            return []
        linked = await self.get_linked_pmids(pmid, relation)
        if linked.elink_unavailable:
            raise NCBIInfrastructureError(_LINKS[relation][1], upstream_type="ELink", retryable=True)
        try:
            return await self.fetch_details(list(linked.pmids[:limit])) if linked.pmids else []
        except Exception as exc:
            raise_ncbi_infrastructure_error(_LINKS[relation][1], exc)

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
