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

from pubmed_search.shared.exceptions import DataError

from .knowledge_flow import CitationRecord, PublicationFlags

if TYPE_CHECKING:
    from collections.abc import Sequence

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
    "secondary": (
        "review",
        "systematic review",
        "meta-analysis",
        "network meta-analysis",
        "scoping review",
        "letter",
        "comment",
        "editorial",
        "news",
        "guideline",
        "practice guideline",
        "consensus statement",
        "clinical trial protocol",
        "bibliography",
    ),
}

_TYPE_FILTERS = {name: " OR ".join(f'"{term}"[pt]' for term in terms) for name, terms in _TYPE_TERMS.items()}


class PublicationTypeLookupError(DataError):
    """PubMed did not run a publication-type filter as written."""


def _phrase_key(text: str) -> str:
    """Normalize a phrase PubMed reports (``'"letter"[pt]'`` -> ``letter``)."""
    phrase = text.strip().lower()
    if phrase.endswith("]") and "[" in phrase:
        phrase = phrase[: phrase.rindex("[")]
    return phrase.strip().strip('"').strip()


def _check_type_diagnostics(name: str, snapshot: dict[str, Any]) -> None:
    """Reject a type-filter response when PubMed dropped or ignored part of the filter.

    ESearch reports unrecognized phrases as data, not errors, and an ignored
    filter term can silently broaden ``(topic) AND (filter)`` or leave a type
    unflagged. Diagnostics about the topic's own words are not checked here:
    the population query carries the same ones, so they cannot skew the sets.
    """
    errors = snapshot.get("provider_errors") or {}
    warnings = snapshot.get("provider_warnings") or {}
    terms = set(_TYPE_TERMS[name])
    reported = [
        *(errors.get("phrases_not_found") or []),
        *(warnings.get("phrases_ignored") or []),
        *(warnings.get("quoted_phrases_not_found") or []),
    ]
    affected = [str(item) for item in reported if _phrase_key(str(item)) in terms]
    affected += [f"field {item}" for item in errors.get("fields_not_found") or [] if _phrase_key(str(item)) == "pt"]
    if affected:
        msg = f"PubMed did not run the {name} publication-type filter as written: {', '.join(affected)}"
        raise PublicationTypeLookupError(msg)


#: PMIDs per ESearch when checking an explicit PMID set for retractions.
_UID_CHUNK = 200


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
            _check_type_diagnostics(name, snapshot)
            found[name] = {pmid for item in snapshot.get("pmids") or [] if (pmid := _pmid(item))}
        return PublicationFlags(
            retracted=frozenset(found["retracted"]),
            secondary=frozenset(found["secondary"]),
            notices=frozenset(found["notices"]),
        )

    async def publication_flags_among(self, pmids: Sequence[str]) -> PublicationFlags:
        """Return the same sets for an explicit PMID list, in chunks of UID queries."""
        ordered = sorted({pmid for item in pmids if (pmid := _pmid(item))}, key=int)
        found: dict[str, set[str]] = {name: set() for name in _TYPE_FILTERS}
        for start in range(0, len(ordered), _UID_CHUNK):
            chunk = ordered[start : start + _UID_CHUNK]
            members = set(chunk)
            uids = " OR ".join(f"{pmid}[pmid]" for pmid in chunk)
            for name, type_filter in _TYPE_FILTERS.items():
                snapshot = await self._searcher.esearch_snapshot(
                    f"({uids}) AND ({type_filter})",
                    retmax=len(chunk),
                    use_history=False,
                )
                _check_type_diagnostics(name, snapshot)
                found[name].update(
                    pmid for item in snapshot.get("pmids") or [] if (pmid := _pmid(item)) and pmid in members
                )
        return PublicationFlags(
            retracted=frozenset(found["retracted"]),
            secondary=frozenset(found["secondary"]),
            notices=frozenset(found["notices"]),
        )


__all__ = [
    "ICITE_FIELDS",
    "MAX_POPULATION",
    "CitationSearcher",
    "Population",
    "PublicationTypeLookupError",
    "SearcherCitationSource",
    "citation_record_from_icite",
]
