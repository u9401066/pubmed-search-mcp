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

from pubmed_search.domain.services.publication_integrity import assess_integrity, refers_to
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import beside_type
from pubmed_search.domain.value_objects.article_identifiers import ArticleIdentifier, parse_article_identifier
from pubmed_search.domain.value_objects.publication_types import book_label
from pubmed_search.domain.value_objects.trial_numbers import record_numbers
from pubmed_search.shared.article_identity import normalize_article_doi
from pubmed_search.shared.progress import StoppedError, report_progress, unless_stopped

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence

#: Records per request: 500 take PubMed about 2.5 s.
_RECORD_BATCH = 500
#: Citation counts or reference lists per request; a request that fails leaves so many unknown.
_BATCH = 200
#: Requests in flight at once; the clients keep their own rate limits.
_CONCURRENCY = 3
#: PMIDs per search of an explicit list (1,800 in one query take longer than four queries of 500).
_AMONG_BATCH = 500
#: DOIs and PMCIDs looked up per search.
_RESOLVE_BATCH = 40

#: Values that come from NIH iCite; every other one comes from the PubMed record.
METRIC_FIELDS = frozenset({"citations", "rcr"})
#: What a row shows that is read from a key which records cached by an earlier version lack.
_NEWER_KEYS = {
    "epub_year": "epub_date",
    "crdt": "crdt",
    "edat": "edat",
    "notice_dates": "crdt",
    "notice_titles": "crdt",
    "language": "languages",
    "registry": "accession_numbers",
    "received": "received",
    "accepted": "accepted",
    "orcids": "orcids",
    "author_details": "orcids",
    "grants": "grants",
    "mesh_full": "mesh_full",
    "substances": "substances",
}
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

    rows: dict[str, Any] = field(default_factory=dict)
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
    if getattr(error, "upstream_type", None) == RuntimeError.__name__:
        # What the NCBI client raises for a reply that is an ERROR document.
        return "NCBI answered with an error"
    cause = error.__cause__
    if cause is not None and (reason := failure_reason(cause)) != type(cause).__name__:
        return reason
    kind = getattr(error, "failure_kind", None)
    return str(kind) if kind else type(cause or error).__name__


async def read_batches(
    pmids: Iterable[str],
    read: Callable[[list[str]], Awaitable[dict[str, Any]]],
    *,
    what: str,
    size: int = _BATCH,
    budget_seconds: float | None = None,
) -> Reading:
    """Rows by PMID, read *size* at a time; *what* names them for whoever shows the progress."""
    loop = asyncio.get_running_loop()
    deadline = None if budget_seconds is None else loop.time() + budget_seconds

    unique = list(dict.fromkeys(pmids))
    batches = [unique[start : start + size] for start in range(0, len(unique), size)]
    rows: dict[str, Any] = {}
    answered: set[str] = set()

    async def in_time(batch: list[str]) -> None:
        found = await asyncio.wait_for(read(batch), None if deadline is None else deadline - loop.time())
        rows.update(found)
        answered.update(batch)
        report_progress(what, len(answered), len(unique))

    report_progress(what, 0, len(unique))
    reason = ""
    stopped = False
    for _attempt in range(2):
        missed: list[list[str]] = []
        for start in range(0, len(batches), _CONCURRENCY):
            group = batches[start : start + _CONCURRENCY]
            try:
                results = await unless_stopped(asyncio.gather(*map(in_time, group), return_exceptions=True))
            except StoppedError:
                stopped, reason = True, "interrupted"
                missed += [batch for batch in batches[start:] if batch[0] not in answered]
                break
            for batch, result in zip(group, results, strict=True):
                if isinstance(result, Exception):
                    reason = failure_reason(result)
                    logger.warning("Reading %s records failed (%s)", len(batch), reason)
                    missed.append(batch)
                elif isinstance(result, BaseException):
                    raise result
            if all(isinstance(result, Exception) for result in results):
                # Every request of the group failed: the source is down, so the rest is not asked for.
                missed += batches[start + _CONCURRENCY :]
                break
        retry = not stopped and len(missed) < len(batches)
        batches = missed
        if not missed or not retry:
            break
    report_progress(what, len(unique), len(unique))
    failed = [pmid for batch in batches for pmid in batch]
    absent = [pmid for pmid in unique if pmid in answered and pmid not in rows]
    return Reading({pmid: rows[pmid] for pmid in unique if pmid in rows}, failed, reason, absent)


class RecordedCitations(Protocol):
    """Source that tells which citations the PubMed records of the citing articles have."""

    async def get_recorded_citations(self, citations: Mapping[str, Collection[str]]) -> dict[str, tuple[str, ...]]: ...


async def unrecorded_citations(
    source: RecordedCitations, citations: Mapping[str, Collection[str]]
) -> tuple[dict[str, list[str]], Reading]:
    """Which of *citations*, citing PMID to those it is said to cite, its PubMed record does not have.

    Returns:
        These by citing PMID, and the reading, whose ``failed`` are the citing articles nothing is known of.
    """
    found = await read_batches(
        citations,
        lambda batch: source.get_recorded_citations({pmid: citations[pmid] for pmid in batch}),
        what="reference lists of citing articles",
    )
    missing = {
        citing: [item for item in citations[citing] if item not in recorded] for citing, recorded in found.rows.items()
    }
    return {citing: items for citing, items in missing.items() if items}, found


def unread_citations(reading: Reading) -> str:
    """What to say of the citing articles that :func:`unrecorded_citations` could not read; empty without any."""
    return (
        f"the reference lists of {len(reading.failed)} citing articles could not be read ({reading.reason}): whether "
        "they have the citation, or it is a wrong match of NCBI's ELink, is unknown"
        if reading.failed
        else ""
    )


def newer_keys(names: Iterable[str]) -> list[str]:
    """The record keys that the values called *names* need and a cached record may lack."""
    return [_NEWER_KEYS[name] for name in names if name in _NEWER_KEYS]


async def fetch_with(source: RecordSource, pmids: list[str], needs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Records by PMID; a cached one written before a key in *needs* existed is read again."""
    rows = {str(row["pmid"]): row for row in await source.fetch_details(pmids)}
    outdated = [pmid for pmid, row in rows.items() if any(key not in row for key in needs)]
    if outdated:
        rows.update({str(row["pmid"]): row for row in await source.fetch_details(outdated, max_age_seconds=0)})
    return rows


async def read_articles(source: RecordSource, pmids: Sequence[str], *, needs: Sequence[str] = ()) -> Reading:
    """PubMed records by PMID, each with the keys in *needs*."""
    return await read_batches(
        pmids, lambda batch: fetch_with(source, batch, needs), what="PubMed records", size=_RECORD_BATCH
    )


async def read_metrics(source: MetricSource, pmids: Iterable[str], *, budget_seconds: float | None = None) -> Reading:
    """NIH iCite's metrics by PMID; the newest papers have none yet (``absent``).

    What is not answered within *budget_seconds* is ``failed``: unknown, not zero.
    """

    async def read(batch: list[str]) -> dict[str, dict[str, Any]]:
        rows = await source.get_citation_metrics(batch, fields=list(_ICITE_KEYS))
        return {pmid: {key: row.get(key) for key in _ICITE_KEYS} for pmid, row in rows.items()}

    return await read_batches(pmids, read, what="citation counts", budget_seconds=budget_seconds)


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


def labelled_abstract(article: Mapping[str, Any]) -> str | None:
    """The abstract with each labelled section on a line of its own."""
    text = str(article.get("abstract") or "")
    lines: list[str] = []
    start = 0
    for section in (article.get("abstract_sections") or ())[:-1]:
        lines.append(text[start : section["end"]].strip())
        start = section["end"]
    lines.append(text[start:].strip())
    return "\n".join(line for line in lines if line) or None


def missing_abstract(article: Mapping[str, Any]) -> str:
    """What to print in place of the abstract of a record without one."""
    others = article.get("other_abstracts")
    return (
        f"no abstract, but PubMed has an OtherAbstract, not shown here: {', '.join(others)}"
        if others
        else "no abstract in PubMed"
    )


async def read_record(source: RecordSource, pmid: str) -> dict[str, Any] | None:
    """PubMed's record of one article, or ``None``; unlike :func:`read_articles` it raises when PubMed fails."""
    return (await fetch_with(source, [pmid], ())).get(pmid)


def _registrations(article: Mapping[str, Any]) -> list[str]:
    """The entries of the databank list, then the trial numbers only title or abstract have, each with ``?``.

    A number that PubMed has as digits alone says nothing without its databank: ``ChiCTR 1800016396``.
    """
    listed, written = record_numbers(article)
    entries = article.get("databank_entries") or ()
    return [
        *(
            next((entry for entry in entries if entry.endswith(f" {number}")), number) if number.isdigit() else number
            for number in article.get("accession_numbers") or ()
        ),
        *sorted(f"{number.value}?" for number in written - listed),
    ]


def author_details(article: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each author in order: the name, whether it is a group, the ORCID iD and the affiliations PubMed has."""
    names, orcids = article.get("authors") or (), article.get("orcids") or ()
    return [
        {
            "name": name,
            "group": "collective_name" in details,
            "orcid": orcid or None,
            "affiliations": list(details.get("affiliations") or ()),
        }
        for name, details, orcid in zip(names, article.get("authors_full") or (), orcids, strict=False)
    ]


def author_orcids(article: Mapping[str, Any]) -> list[str]:
    """The authors with an ORCID iD, each as ``Tsai Chi Sheng:0000-0002-1825-0097``."""
    return [f"{author['name']}:{author['orcid']}" for author in author_details(article) if author["orcid"]]


def record_values(article: Mapping[str, Any] | None, metrics: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Every value a row can show; without a PubMed record only what iCite knows.

    ``type`` is the study design from PubMed's publication types and MeSH
    headings; a trailing ``?`` marks one read from the title or abstract
    because PubMed has not tagged the record. ``rct|protocol?`` is a trial by
    PubMed's tag that reads as a protocol, ``secondary_analysis?`` a paper
    without a tag that reads as one of a trial.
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
    authors = list(row.get("authors") or ())
    return {
        **values,
        "year": _year(row.get("year")),
        "journal": book_label(row) or row.get("journal_abbrev") or row.get("journal") or None,
        "type": beside_type(
            name if design.classified else None,
            design,
            title=title,
            abstract=abstract,
            registered=any(record_numbers(row)),
        ),
        "integrity": integrity.label,
        "title": row.get("title") or None,
        "abstract": labelled_abstract(row),
        "other_abstracts": row.get("other_abstracts"),
        "doi": row.get("doi") or None,
        "pmcid": row.get("pmc_id") or None,
        "authors": authors or None,
        "first_author": authors[0] if authors else None,
        # Of a list that PubMed cut, the last name is not the last author.
        "last_author": authors[-1] if authors and row.get("authors_complete") is not False else None,
        "author_details": author_details(row) or None,
        "orcids": author_orcids(row) or None,
        "pubtypes": list(row.get("publication_types") or ()) or None,
        "mesh": list(row.get("mesh_terms") or ()) or None,
        "mesh_full": list(row.get("mesh_full") or ()) or None,
        "substances": list(row.get("substances") or ()) or None,
        "keywords": list(row.get("keywords") or ()) or None,
        "volume": row.get("volume") or None,
        "issue": row.get("issue") or None,
        "pages": row.get("pages") or None,
        "epub_year": _year(row.get("epub_date")),
        "epub_date": row.get("epub_date") or None,
        "issue_date": row.get("issue_date") or None,
        "crdt": row.get("crdt") or None,
        "edat": row.get("edat") or None,
        "received": row.get("received") or None,
        "accepted": row.get("accepted") or None,
        "notice_pmid": list(integrity.notice_pmids) or None,
        "marks": list(integrity.marks) or None,
        "notices": list(integrity.notice_texts) or None,
        "refers_to": list(refers_to(row)) or None,
        "registry": _registrations(row) or None,
        "grants": list(row.get("grants") or ()) or None,
        "language": list(row["languages"] if "languages" in row else filter(None, [row.get("language")])) or None,
    }


async def notice_values(source: RecordSource, articles: Reading) -> tuple[dict[str, dict[str, list[str]]], Reading]:
    """What the records of the notices about *articles* tell of them, by article, and what could be read of them.

    ``notice_dates`` is the day each entered PubMed, as ``PMID:DATE``, ``notice_titles`` its title, as ``PMID:TITLE``.
    """
    linked = {pmid: assess_integrity([("pubmed", dict(row))]).linked_notices for pmid, row in articles.rows.items()}
    notices = await read_articles(source, [notice for found in linked.values() for notice in found], needs=["crdt"])
    values = {
        pmid: {
            name: [f"{notice}:{notices.rows.get(notice, {}).get(key) or 'unknown'}" for notice in found]
            for name, key in (("notice_dates", "crdt"), ("notice_titles", "title"))
        }
        for pmid, found in linked.items()
        if found
    }
    return values, notices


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
    "author_details",
    "author_orcids",
    "citation_count",
    "failure_reason",
    "fetch_with",
    "found_among",
    "labelled_abstract",
    "metric_value",
    "most_cited_first",
    "newer_keys",
    "notice_values",
    "read_record",
    "read_articles",
    "read_batches",
    "read_metrics",
    "record_values",
    "resolve_pmids",
    "unread_citations",
    "unrecorded_citations",
]
