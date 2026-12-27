"""Population and citation data for the knowledge-flow structure.

The port the chronicle service reads through: one ESearch for the topic's whole
PMID set (no relevance sampling), iCite rows with reference lists for that set,
and three ESearch requests for PubMed publication types (retracted articles,
notices, and secondary literature). Provider rows are
validated here so the pure algorithms in :mod:`.knowledge_flow` only ever see
well-formed :class:`CitationRecord` values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from pubmed_search.application.records import found_among
from pubmed_search.domain.value_objects.publication_types import (
    SECONDARY_PUBLICATION_TYPES,
    filter_not_run,
    publication_type_filter,
)
from pubmed_search.shared.exceptions import DataError

from .knowledge_flow import CitationRecord, PublicationFlags

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

#: ESearch returns at most this many PMIDs for one query.
MAX_POPULATION = 10_000

#: iCite fields the knowledge-flow structure reads.
ICITE_FIELDS = [
    "pmid",
    "year",
    "title",
    "references",
    "is_research_article",
    "human",
    "animal",
    "molecular_cellular",
    "last_modified",
]

#: PubMed publication types per set (see :class:`PublicationFlags`), one ESearch
#: per set. NLM renamed "Retraction of Publication" to "Retraction Notice"; a
#: term PubMed no longer recognizes is rejected by :func:`_check_type_diagnostics`.
_TYPE_TERMS: dict[str, tuple[str, ...]] = {
    "retracted": ("retracted publication",),
    "notices": ("published erratum", "retraction notice", "expression of concern"),
    "secondary": SECONDARY_PUBLICATION_TYPES,
}

_TYPE_FILTERS = {name: publication_type_filter(terms) for name, terms in _TYPE_TERMS.items()}


class PublicationTypeLookupError(DataError):
    """PubMed did not run a publication-type filter as written."""


def _check_type_diagnostics(name: str, snapshot: dict[str, Any], terms: Collection[str]) -> None:
    """Reject a type-filter response when PubMed dropped or ignored part of the filter.

    Diagnostics about the topic's own words are not checked here: the
    population query carries the same ones, so they cannot skew the sets.
    """
    affected = filter_not_run(snapshot, terms)
    if affected:
        msg = f"PubMed did not run the {name} publication-type filter as written: {', '.join(affected)}"
        raise PublicationTypeLookupError(msg)


#: iCite fields of a citation neighbourhood (seed expansion, co-citation checks).
ICITE_LINK_FIELDS = ["pmid", "year", "title", "doi", "references", "citation_count"]


@dataclass(frozen=True)
class CitationLinks:
    """A paper's citation neighbourhood as iCite records it.

    Attributes:
        pmid: The paper.
        year: Publication year, if iCite has one.
        references: PMIDs it cites.
        cited_by: PMIDs citing it; empty unless requested.
        citation_count: iCite's count of citing PMIDs (known without the list).
        title: Article title as iCite has it.
        doi: Its DOI, likewise.
        cites_itself: iCite lists the paper among its own references, which ``references`` leaves out.
    """

    pmid: str
    year: int | None
    references: tuple[str, ...]
    cited_by: tuple[str, ...]
    citation_count: int
    title: str = ""
    doi: str = ""
    cites_itself: bool = False


@dataclass(frozen=True)
class MatchCount:
    """A PubMed count with the first PMIDs and the query exactly as run."""

    count: int
    pmids: list[str]
    query: str
    ignored: list[str] = field(default_factory=list)


@runtime_checkable
class CitationSearcher(Protocol):
    """The searcher capabilities the citation source needs."""

    async def esearch_snapshot(
        self,
        query: str,
        *,
        retmax: int,
        min_year: int | None = None,
        max_year: int | None = None,
        use_history: bool = True,
    ) -> dict[str, Any]: ...

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]: ...


@dataclass(frozen=True)
class Population:
    """The PMID set a structure is computed on, with its provenance."""

    pmids: list[str]
    provenance: dict[str, Any] = field(default_factory=dict)


def _pmid(value: Any) -> str | None:
    """Return a canonical PMID string, or ``None`` for anything else."""
    text = str(value).strip() if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    if not text.isascii() or not text.isdigit():
        return None
    text = text.lstrip("0")
    return text or None


def _score(value: Any) -> float | None:
    """Return a 0-1 iCite score, or ``None`` when absent or malformed."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if 0.0 <= number <= 1.0 else None


def _pmid_list(value: Any, *, exclude: str) -> tuple[str, ...]:
    """Return the distinct valid PMIDs of an iCite list field, without *exclude*."""
    if not isinstance(value, list):
        return ()
    seen: dict[str, None] = {}
    for item in value:
        pmid = _pmid(item)
        if pmid is not None and pmid != exclude:
            seen.setdefault(pmid, None)
    return tuple(seen)


def citation_record_from_icite(row: Any) -> CitationRecord | None:
    """Validate one iCite row; return ``None`` when it has no usable PMID."""
    if not isinstance(row, dict):
        return None
    pmid = _pmid(row.get("pmid"))
    if pmid is None:
        return None
    raw_year = row.get("year")
    year = (
        raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) and 1000 <= raw_year <= 9999 else None
    )
    raw_references = row.get("references")
    references: list[str] = []
    if isinstance(raw_references, list):
        seen: set[str] = set()
        for item in raw_references:
            reference = _pmid(item)
            if reference is not None and reference != pmid and reference not in seen:
                seen.add(reference)
                references.append(reference)
    research = row.get("is_research_article")
    modified = row.get("last_modified")
    title = row.get("title")
    return CitationRecord(
        pmid=pmid,
        year=year,
        references=tuple(references),
        title=" ".join(title.split()) if isinstance(title, str) else "",
        is_research_article=research if isinstance(research, bool) else None,
        human=_score(row.get("human")),
        animal=_score(row.get("animal")),
        molecular_cellular=_score(row.get("molecular_cellular")),
        observed_at=modified if isinstance(modified, str) and modified.strip() else None,
    )


class SearcherCitationSource:
    """Citation source backed by the NCBI searcher (ESearch and iCite)."""

    def __init__(self, searcher: CitationSearcher) -> None:
        self._searcher = searcher

    @classmethod
    def from_searcher(cls, searcher: Any) -> SearcherCitationSource | None:
        """Return a source when *searcher* offers ESearch and iCite, else ``None``."""
        return cls(searcher) if isinstance(searcher, CitationSearcher) else None

    async def population(
        self,
        query: str,
        *,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> Population:
        """Return the topic's PMID set (up to :data:`MAX_POPULATION`)."""
        snapshot = await self._searcher.esearch_snapshot(
            query,
            retmax=MAX_POPULATION,
            min_year=min_year,
            max_year=max_year,
            use_history=False,
        )
        pmids = sorted({pmid for item in snapshot.get("pmids") or [] if (pmid := _pmid(item))}, key=int)
        count = snapshot.get("count")
        available = count if isinstance(count, int) and not isinstance(count, bool) else len(pmids)
        return Population(
            pmids=pmids,
            provenance={
                "mode": "topic",
                "query": query,
                "query_translation": snapshot.get("query_translation"),
                "min_year": min_year,
                "max_year": max_year,
                "available": available,
                "retrieved": len(pmids),
                "truncated": available > len(pmids),
            },
        )

    async def citation_links(self, pmids: Sequence[str], *, with_cited_by: bool) -> dict[str, CitationLinks]:
        """Return each paper's references (and citing PMIDs when *with_cited_by*) keyed by PMID."""
        if not pmids:
            return {}
        fields = [*ICITE_LINK_FIELDS, *(["cited_by"] if with_cited_by else [])]
        rows = await self._searcher.get_citation_metrics(list(pmids), fields=fields)
        wanted = set(pmids)
        links: dict[str, CitationLinks] = {}
        for row in rows.values() if isinstance(rows, dict) else ():
            record = citation_record_from_icite(row)
            if record is None or record.pmid not in wanted:
                continue
            count = row.get("citation_count")
            links[record.pmid] = CitationLinks(
                pmid=record.pmid,
                year=record.year,
                references=record.references,
                cited_by=_pmid_list(row.get("cited_by"), exclude=record.pmid) if with_cited_by else (),
                citation_count=count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0,
                title=record.title,
                doi=str(row.get("doi") or ""),
                cites_itself=record.pmid in map(_pmid, row.get("references") or ()),
            )
        return links

    async def count_matching(self, query: str, *, max_year: int | None, retmax: int = 5) -> MatchCount:
        """Return PubMed's count for *query* up to *max_year*, its first PMIDs, and ignored phrases."""
        snapshot = await self._searcher.esearch_snapshot(query, retmax=retmax, max_year=max_year, use_history=False)
        errors = snapshot.get("provider_errors") or {}
        warnings = snapshot.get("provider_warnings") or {}
        ignored = [
            str(item)
            for item in [
                *(errors.get("phrases_not_found") or []),
                *(errors.get("fields_not_found") or []),
                *(warnings.get("phrases_ignored") or []),
                *(warnings.get("quoted_phrases_not_found") or []),
            ]
        ]
        count = snapshot.get("count")
        return MatchCount(
            count=count if isinstance(count, int) and not isinstance(count, bool) else 0,
            pmids=[pmid for item in snapshot.get("pmids") or [] if (pmid := _pmid(item))][:retmax],
            query=query,
            ignored=ignored,
        )

    async def citation_records(self, pmids: Sequence[str]) -> dict[str, CitationRecord]:
        """Return validated iCite records keyed by PMID; PMIDs iCite lacks are absent."""
        if not pmids:
            return {}
        rows = await self._searcher.get_citation_metrics(list(pmids), fields=list(ICITE_FIELDS))
        records: dict[str, CitationRecord] = {}
        wanted = set(pmids)
        for row in rows.values() if isinstance(rows, dict) else ():
            record = citation_record_from_icite(row)
            if record is not None and record.pmid in wanted:
                records[record.pmid] = record
        return records

    async def publication_flags(
        self,
        query: str,
        *,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> PublicationFlags:
        """Return the topic's retracted, notice and secondary PMIDs (one ESearch per set)."""
        found: dict[str, set[str]] = {}
        for name, type_filter in _TYPE_FILTERS.items():
            snapshot = await self._searcher.esearch_snapshot(
                f"({query}) AND ({type_filter})",
                retmax=MAX_POPULATION,
                min_year=min_year,
                max_year=max_year,
                use_history=False,
            )
            _check_type_diagnostics(name, snapshot, _TYPE_TERMS[name])
            found[name] = {pmid for item in snapshot.get("pmids") or [] if (pmid := _pmid(item))}
        return PublicationFlags(
            retracted=frozenset(found["retracted"]),
            secondary=frozenset(found["secondary"]),
            notices=frozenset(found["notices"]),
        )

    async def matching_among(
        self,
        pmids: Sequence[str],
        *,
        types: Collection[str] = (),
        min_year: int | None = None,
        max_year: int | None = None,
        name: str = "requested",
    ) -> set[str]:
        """Return the *pmids* PubMed indexes with any of the publication *types* and dates to the years."""
        return await found_among(
            self._searcher,
            [pmid for item in pmids if (pmid := _pmid(item))],
            publication_type_filter(types),
            min_year=min_year,
            max_year=max_year,
            check=lambda snapshot: _check_type_diagnostics(name, snapshot, types),
        )

    async def publication_flags_among(self, pmids: Sequence[str]) -> PublicationFlags:
        """Return the same sets for an explicit PMID list, in chunks of UID queries."""
        found = {name: await self.matching_among(pmids, name=name, types=terms) for name, terms in _TYPE_TERMS.items()}
        return PublicationFlags(
            retracted=frozenset(found["retracted"]),
            secondary=frozenset(found["secondary"]),
            notices=frozenset(found["notices"]),
        )


__all__ = [
    "ICITE_FIELDS",
    "ICITE_LINK_FIELDS",
    "CitationLinks",
    "MatchCount",
    "MAX_POPULATION",
    "CitationSearcher",
    "Population",
    "PublicationTypeLookupError",
    "SearcherCitationSource",
    "citation_record_from_icite",
]
