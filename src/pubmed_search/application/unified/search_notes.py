"""One-line facts about what PubMed ran and what a citation ranking compared.

An agent cannot judge a result list without them: a query PubMed read
differently, an unknown field tag, or a ranking over part of the matches all
look like an ordinary answer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.application.search.pubmed_query import operator_note

from .mesh_correction import diagnostics_from_metadata

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

#: Below this, words that name no topic have probably removed relevant records.
FEW_MATCHES = 100


def _attempts(pubmed: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Metadata of every PubMed request that ran, for one-pass and tiered searches alike."""
    rows = [row.get("metadata") or {} for row in pubmed.get("attempts") or [] if row.get("query_executed")]
    return rows or [pubmed]


def _unknown_tags(diagnostics: PubMedQueryDiagnostics) -> list[str]:
    return [f"[{field}] is not a PubMed field tag, so PubMed ignored it" for field in diagnostics.fields_not_found]


def query_problems(diagnostics: PubMedQueryDiagnostics) -> list[str]:
    """Name the parts of a query PubMed did not understand."""
    problems = _unknown_tags(diagnostics)
    missing = [*diagnostics.phrases_not_found, *diagnostics.quoted_phrases_not_found]
    if missing:
        problems.append(f"PubMed has no match for: {', '.join(missing)}")
    return problems


def misreading_note(diagnostics: PubMedQueryDiagnostics | None, *, zero_hits: bool, query: str = "") -> str | None:
    """Field tags PubMed ignored or gave to fewer words than *query* looks like, and a "not" it ran or skipped.

    For a query without matches also its translation and missing terms.
    """
    if diagnostics is None:
        return None
    parts = (
        [f"PubMed read it as: {diagnostics.query_translation}"] if zero_hits and diagnostics.query_translation else []
    )
    parts += query_problems(diagnostics) if zero_hits else _unknown_tags(diagnostics)
    parts += diagnostics.tag_notes(query)
    if query and (note := operator_note(query, diagnostics)):
        parts.append(note)
    return ". ".join(parts) or None


def first_executed_query(pubmed: Mapping[str, Any] | None) -> str | None:
    """The query PubMed ran for the search as it was asked."""
    return str(_attempts(pubmed)[0].get("physical_query") or "") or None if pubmed else None


def executed_query_note(query: str, pubmed: Mapping[str, Any] | None) -> str | None:
    """The PubMed queries that ran, when they differ from the input. Nothing but queries: it is meant for copying."""
    if not pubmed:
        return None
    executed = list(dict.fromkeys(str(row["physical_query"]) for row in _attempts(pubmed) if row.get("physical_query")))
    return " ; then ".join(executed) if executed and executed != [query] else None


def query_reading_note(query: str, pubmed: Mapping[str, Any] | None, *, zero_hits: bool) -> str | None:
    """How PubMed read the query, where that is not what was typed or matched nothing."""
    if not pubmed:
        return None
    first = _attempts(pubmed)[0]
    logical = str(first.get("logical_query") or query)
    return misreading_note(diagnostics_from_metadata(dict(first)), zero_hits=zero_hits, query=logical)


def unsaid_warnings(warnings: Iterable[Any], reading: str | None) -> list[str]:
    """The provider's *warnings* without those the note on PubMed's *reading* already states."""
    said = reading or ""
    return [text for text in warnings if isinstance(text, str) and text and text.rstrip(".") not in said]


def narrow_question_note(
    total: int | None, shorter: str, shorter_total: int | None, *, filtered: bool = False
) -> str | None:
    """One line when requiring every word of a question left few PubMed records."""
    if total is None or total >= FEW_MATCHES or (shorter_total is not None and shorter_total <= total):
        return None
    count = f"matches {shorter_total:,}" if shorter_total is not None else "could not be counted now"
    if filtered:
        count += " with the same filters"
    return (
        f"PubMed requires every word of a question, which left {total:,} records. "
        f"The same topic without the question wording {count}: {shorter}"
    )


def _citation_pools(pubmed: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The pools PubMed answers were ranked in: one per citation-ranked query."""
    pools: dict[str, Mapping[str, Any]] = {}
    for row in _attempts(pubmed):
        pool = (row.get("provider_metadata") or {}).get("citation_pool")
        if isinstance(pool, dict):
            pools[str(row.get("physical_query"))] = pool
    return list(pools.values())


def _executed_count(pubmed: Mapping[str, Any]) -> int:
    return len({str(row.get("physical_query")) for row in _attempts(pubmed)})


def _pool_text(pool: Mapping[str, Any]) -> str:
    compared, matches = int(pool["compared"]), int(pool["matches"])
    most_relevant = "the most relevant " if compared < matches else ""
    return f"{most_relevant}{compared:,} of {matches:,}"


def citation_ranking_note(source_metadata: Mapping[str, Mapping[str, Any]], sources: Iterable[str]) -> str | None:
    """One line naming the pool, the missing counts and the sources ranked by their own counts."""
    pools = _citation_pools(source_metadata.get("pubmed") or {})
    parts: list[str] = []
    if pools and not any(pool["with_counts"] for pool in pools):
        reason = (
            "iCite did not answer"
            if any(pool["lookup_failed"] for pool in pools)
            else "iCite has no counts for these records"
        )
        parts.append(f"{reason}: this order is by relevance, not by citations")
    elif pools:
        parts.append(f"Ranked by iCite citations among {' and '.join(map(_pool_text, pools))} PubMed matches")
        failed = sum(int(pool["lookup_failed"]) for pool in pools)
        unknown = sum(int(pool["compared"]) - int(pool["with_counts"]) for pool in pools) - failed
        if unknown:
            parts.append(f"{unknown:,} without a count are listed last")
        if failed:
            parts.append(f"the iCite lookup failed for {failed:,}, so their counts are unknown, not zero")
    partly = ["broadened queries"] if 0 < len(pools) < _executed_count(source_metadata.get("pubmed") or {}) else []
    partly += sorted(set(sources) - {"pubmed"})
    if partly:
        parts.append(f"{', '.join(partly)}: only the returned page is ranked, not every match")
    return "; ".join(parts) + "." if parts else None


__all__ = [
    "citation_ranking_note",
    "executed_query_note",
    "first_executed_query",
    "misreading_note",
    "narrow_question_note",
    "query_reading_note",
    "unsaid_warnings",
]
