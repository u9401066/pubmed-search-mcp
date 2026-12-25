"""Bibliographic rows for a list of PMIDs of any length: read, value by value, with what could not be read.

Design:
    A list of PMIDs becomes rows from two sources: PubMed records (title,
    type, integrity ...) and NIH iCite (citations, RCR). :func:`read_articles`
    and :func:`read_metrics` read them in batches and never raise for one
    failed batch: a transient failure is repeated once at the end, and what is
    still missing is named, so a caller can keep every PMID in its output and
    say which cells are unknown. :func:`record_values` is the one place that
    turns a record into the values the citation tools and the shell command
    show.

Maintenance:
    Unknown stays ``None``; nothing here fills a gap from another field.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import beside_type
from pubmed_search.domain.value_objects.article_identifiers import ArticleIdentifier, parse_article_identifier
from pubmed_search.domain.value_objects.publication_types import book_label
from pubmed_search.shared.article_identity import normalize_article_doi

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence

#: Records per request, for PubMed and for iCite.
BATCH = 200
#: Requests in flight at once; the clients keep their own rate limits.
_CONCURRENCY = 3
#: PMIDs per search of an explicit list (1,800 in one query take longer than four queries of 500).
_AMONG_BATCH = 500
#: DOIs and PMCIDs looked up per search.
_RESOLVE_BATCH = 40

#: Values that come from NIH iCite; every other one comes from the PubMed record.
METRIC_FIELDS = frozenset({"citations", "rcr"})
#: What is read from iCite; its rows also hold an abbreviated bibliography, which is not used.
_ICITE_KEYS = ("citation_count", "relative_citation_ratio", "nih_percentile")

logger = logging.getLogger(__name__)


class MetricSource(Protocol):
    """The searcher operation citation counts are read through."""

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]: ...


class HitSource(Protocol):
    """The searcher operation queries are run through."""

    async def esearch_snapshot(
        self,
        query: str,
        *,
        retmax: int,
        min_year: int | None = None,
        max_year: int | None = None,
        use_history: bool = True,
    ) -> dict[str, Any]: ...


class RecordSource(MetricSource, HitSource, Protocol):
    """The searcher operations rows are read through."""

    async def fetch_details(
        self, id_list: list[str], *, max_age_seconds: float | None = None
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Reading:
    """What one source returned for a list of PMIDs.

    Attributes:
        rows: Rows by PMID.
        failed: PMIDs of requests the source did not answer; their values are unknown.
        reason: Why the last of them failed.
        absent: PMIDs the source answered for without a row.
    """

    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    reason: str = ""
    absent: list[str] = field(default_factory=list)


def failure_reason(error: BaseException) -> str:
    """A short, query-free description of a source failure."""
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return f"HTTP {status}"
    if isinstance(error, asyncio.TimeoutError):
        return "timeout"
    cause = error.__cause__
    if cause is not None and (reason := failure_reason(cause)) != type(cause).__name__:
        return reason
    kind = getattr(error, "failure_kind", None)
    return str(kind) if kind else type(cause or error).__name__


async def _read(
    pmids: Iterable[str],
    read: Callable[[list[str]], Awaitable[dict[str, dict[str, Any]]]],
    *,
    budget_seconds: float | None = None,
) -> Reading:
    loop = asyncio.get_running_loop()
    deadline = None if budget_seconds is None else loop.time() + budget_seconds

    async def in_time(batch: list[str]) -> dict[str, dict[str, Any]]:
        return await asyncio.wait_for(read(batch), None if deadline is None else deadline - loop.time())

    unique = list(dict.fromkeys(pmids))
    batches = [unique[start : start + BATCH] for start in range(0, len(unique), BATCH)]
    rows: dict[str, dict[str, Any]] = {}
    reason = ""
    for _attempt in range(2):
        missed: list[list[str]] = []
        for start in range(0, len(batches), _CONCURRENCY):
            group = batches[start : start + _CONCURRENCY]
            results = await asyncio.gather(*map(in_time, group), return_exceptions=True)
            for batch, result in zip(group, results, strict=True):
                if isinstance(result, Exception):
                    reason = failure_reason(result)
                    logger.warning("Reading %s records failed (%s)", len(batch), reason)
                    missed.append(batch)
                elif isinstance(result, BaseException):
                    raise result
                else:
                    rows.update(result)
            if all(isinstance(result, Exception) for result in results):
                # Every request of the group failed: the source is down, so the rest is not asked for.
                missed += batches[start + _CONCURRENCY :]
                break
        retry = len(missed) < len(batches)
        batches = missed
        if not missed or not retry:
            break
    failed = [pmid for batch in batches for pmid in batch]
    unread = set(failed)
    return Reading(rows, failed, reason, [pmid for pmid in unique if pmid not in rows and pmid not in unread])


async def fetch_with(source: RecordSource, pmids: list[str], needs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Records by PMID; a cached one written before a key in *needs* existed is read again."""
    rows = {str(row["pmid"]): row for row in await source.fetch_details(pmids)}
    outdated = [pmid for pmid, row in rows.items() if any(key not in row for key in needs)]
    if outdated:
        rows.update({str(row["pmid"]): row for row in await source.fetch_details(outdated, max_age_seconds=0)})
    return rows


async def read_articles(source: RecordSource, pmids: Sequence[str], *, needs: Sequence[str] = ()) -> Reading:
    """PubMed records by PMID, each with the keys in *needs*."""
    return await _read(pmids, lambda batch: fetch_with(source, batch, needs))


async def read_metrics(source: MetricSource, pmids: Iterable[str], *, budget_seconds: float | None = None) -> Reading:
    """NIH iCite's metrics by PMID; the newest papers have none yet (``absent``).

    What is not answered within *budget_seconds* is ``failed``: unknown, not zero.
    """

    async def read(batch: list[str]) -> dict[str, dict[str, Any]]:
        rows = await source.get_citation_metrics(batch, fields=list(_ICITE_KEYS))
        return {pmid: {key: row.get(key) for key in _ICITE_KEYS} for pmid, row in rows.items()}

    return await _read(pmids, read, budget_seconds=budget_seconds)


def metric_value(metrics: Mapping[str, Any] | None, key: str) -> float | None:
    """One iCite number; missing or malformed is unknown."""
    value = (metrics or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def citation_count(metrics: Mapping[str, Any] | None) -> int | None:
    value = metric_value(metrics, "citation_count")
    return None if value is None else int(value)


def most_cited_first(pmids: Iterable[str], metrics: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Order by iCite citations; papers without a count keep their order after the others."""

    def rank(pmid: str) -> int:
        count = citation_count(metrics.get(pmid))
        return -1 if count is None else count

    return sorted(pmids, key=rank, reverse=True)


def _year(value: Any) -> int | None:
    text = str(value or "")[:4]
    return int(text) if len(text) == 4 and text.isascii() and text.isdigit() else None


def _labelled_abstract(article: Mapping[str, Any]) -> str | None:
    """The abstract with each labelled section on a line of its own."""
    text = str(article.get("abstract") or "")
    lines: list[str] = []
    start = 0
    for section in (article.get("abstract_sections") or ())[:-1]:
        lines.append(text[start : section["end"]].strip())
        start = section["end"]
    lines.append(text[start:].strip())
    return "\n".join(line for line in lines if line) or None


async def read_abstract(source: RecordSource, pmid: str) -> str | None:
    """The abstract PubMed has for one article, or ``None``."""
    return _labelled_abstract((await read_articles(source, [pmid])).rows.get(pmid, {}))


def record_values(article: Mapping[str, Any] | None, metrics: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Every value a row can show; without a PubMed record only what iCite knows.

    ``type`` is the study design from PubMed's publication types and MeSH
    headings; a trailing ``?`` marks one read from the title or abstract
    because PubMed has not tagged the record. ``rct|protocol?`` is a trial by
    PubMed's tag that reads as a protocol.
    """
    values: dict[str, Any] = {
        "citations": citation_count(metrics),
        "rcr": metric_value(metrics, "relative_citation_ratio"),
    }
    if article is None:
        return values
    row = dict(article)
    title, abstract = str(row.get("title") or ""), str(row.get("abstract") or "")
    design = classify_study_design(row.get("publication_types"), row.get("mesh_terms"), title=title, abstract=abstract)
    name = f"{design.key}{'?' if design.heuristic else ''}"
    integrity = assess_integrity([("pubmed", row)])
    return {
        **values,
        "year": _year(row.get("year")),
        "journal": book_label(row) or row.get("journal_abbrev") or row.get("journal") or None,
        "type": beside_type(name, design, title=title, abstract=abstract) if design.classified else None,
        "integrity": integrity.label,
        "title": row.get("title") or None,
        "abstract": _labelled_abstract(row),
        "doi": row.get("doi") or None,
        "pmcid": row.get("pmc_id") or None,
        "authors": list(row.get("authors") or ()) or None,
        "pubtypes": list(row.get("publication_types") or ()) or None,
        "mesh": list(row.get("mesh_terms") or ()) or None,
        "keywords": list(row.get("keywords") or ()) or None,
        "volume": row.get("volume") or None,
        "issue": row.get("issue") or None,
        "pages": row.get("pages") or None,
        "epub_year": _year(row.get("epub_date")),
        "crdt": row.get("crdt") or None,
        "edat": row.get("edat") or None,
        "notice_pmid": list(integrity.notice_pmids) or None,
        "marks": list(integrity.marks) or None,
        "notices": list(integrity.notice_texts) or None,
        "registry": list(row.get("accession_numbers") or ()) or None,
        "language": list(row["languages"] if "languages" in row else filter(None, [row.get("language")])) or None,
    }


async def notice_dates(source: RecordSource, articles: Reading) -> tuple[dict[str, list[str]], Reading]:
    """The day each notice about *articles* entered PubMed, as ``PMID:DATE``, and what could be read of them."""
    linked = {pmid: assess_integrity([("pubmed", dict(row))]).linked_notices for pmid, row in articles.rows.items()}
    notices = await read_articles(source, [notice for found in linked.values() for notice in found], needs=["crdt"])
    dates = {
        pmid: [f"{notice}:{notices.rows.get(notice, {}).get('crdt') or 'unknown'}" for notice in found]
        for pmid, found in linked.items()
    }
    return dates, notices


async def found_among(
    source: HitSource,
    pmids: Iterable[str],
    clause: str = "",
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> set[str]:
    """Which of *pmids* PubMed finds with *clause* and dates, in print or online, to the years.

    ``check`` sees every reply first and may refuse it.
    """
    ordered = sorted(set(pmids), key=int)
    found: set[str] = set()
    for start in range(0, len(ordered), _AMONG_BATCH):
        batch = ordered[start : start + _AMONG_BATCH]
        query = "(" + " OR ".join(f"{pmid}[pmid]" for pmid in batch) + ")" + (f" AND ({clause})" if clause else "")
        snapshot = await source.esearch_snapshot(
            query, retmax=len(batch), min_year=min_year, max_year=max_year, use_history=False
        )
        if check is not None:
            check(snapshot)
        found.update(map(str, snapshot.get("pmids") or ()))
    return found & set(ordered)


@dataclass(frozen=True)
class ResolvedIdentifiers:
    """PMIDs in the order given, and the identifiers PubMed has no record for."""

    pmids: list[str]
    unknown: list[str]


async def resolve_pmids(source: RecordSource, identifiers: Sequence[str]) -> ResolvedIdentifiers:
    """Turn PMIDs, PMCIDs and DOIs into distinct PMIDs; only the latter two need a lookup.

    Raises:
        IdentifierValidationError: An entry is none of the three.
    """
    parsed = [parse_article_identifier(item) for item in identifiers]
    lookups = list(dict.fromkeys(item for item in parsed if item.kind != "pmid"))
    found: dict[ArticleIdentifier, str] = {}
    for start in range(0, len(lookups), _RESOLVE_BATCH):
        batch = lookups[start : start + _RESOLVE_BATCH]
        clauses = [f'"{item.value}"[{"AID" if item.kind == "doi" else "pmcid"}]' for item in batch]
        # A DOI may also be listed by its erratum or by a duplicate record, so records are compared below.
        snapshot = await source.esearch_snapshot(" OR ".join(clauses), retmax=5 * len(batch), use_history=False)
        for row in await source.fetch_details(list(snapshot["pmids"])) if snapshot["pmids"] else []:
            for item in batch:
                known = normalize_article_doi(row.get("doi")) if item.kind == "doi" else row.get("pmc_id")
                if known and str(known).casefold() == item.value.casefold():
                    found.setdefault(item, str(row["pmid"]))
    pmids = [item.value if item.kind == "pmid" else found.get(item) for item in parsed]
    return ResolvedIdentifiers(
        list(dict.fromkeys(pmid for pmid in pmids if pmid is not None)),
        [item.value for item in lookups if item not in found],
    )


__all__ = [
    "METRIC_FIELDS",
    "HitSource",
    "MetricSource",
    "Reading",
    "RecordSource",
    "ResolvedIdentifiers",
    "citation_count",
    "failure_reason",
    "fetch_with",
    "found_among",
    "metric_value",
    "most_cited_first",
    "notice_dates",
    "read_abstract",
    "read_articles",
    "read_metrics",
    "record_values",
    "resolve_pmids",
]
