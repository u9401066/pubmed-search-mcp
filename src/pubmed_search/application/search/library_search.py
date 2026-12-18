"""The tenant library as a unified_search source.

Why. Text the user or the host agent registered with ``register_fulltext``
(their own PDFs, pages read through an institutional login) is literature the
tenant already holds. Searching it beside PubMed through the same broker means
the same routing, deduplication by PMID/DOI/PMCID and rank fusion apply, and a
merged result shows ``library`` among its sources: "you already have the full
text of this one".

Contract:

- Local only: no network call, no quota. Opt-in through ``sources`` (it is in
  no automatic dispatch profile) so a normal search's provider set does not
  depend on what a tenant happened to register.
- Keyword match: every query term must occur in the title, abstract or body;
  boolean operators and PubMed field tags are ignored. Title matches rank
  above abstract matches above body matches.
- Registered records carry no publication year or PubMed indexing, so year
  and PubMed-only filters cannot be applied; a filtered search says so
  instead of silently dropping records.
- Supplied text is never presented as provider-verified: each result names
  its origin (``user_supplied`` / ``agent_supplied``) and record id.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.entities.article import RegisteredFulltext, SourceMetadata, UnifiedArticle
from pubmed_search.domain.value_objects.pubmed_filters import unapplied_filters_warning
from pubmed_search.shared.source_contracts import SourceAdapterResult

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterable

    from pubmed_search.application.fulltext.supplied import SuppliedFulltextRecord, SuppliedFulltextStore

LIBRARY_SOURCE = "library"
_FIELD_TAG = re.compile(r"\[[^\]]*\]")
_TERM = re.compile(r"[a-z0-9][a-z0-9-]*", re.IGNORECASE)
_OPERATORS = frozenset({"and", "or", "not", "near"})
_MIN_TERM_CHARS = 2
_FIELD_WEIGHTS = (("title", 3), ("abstract", 2), ("body", 1))


def library_terms(query: str) -> list[str]:
    """Content terms of a query: lower-cased words without operators or field tags."""
    words = _TERM.findall(_FIELD_TAG.sub(" ", query).lower())
    return list(dict.fromkeys(word for word in words if word not in _OPERATORS and len(word) >= _MIN_TERM_CHARS))


def _fields(record: SuppliedFulltextRecord) -> dict[str, str]:
    body = " ".join(section.get("content", "") for section in record.sections)
    return {"title": record.title.lower(), "abstract": record.abstract.lower(), "body": body.lower()}


def library_score(record: SuppliedFulltextRecord, terms: list[str]) -> int:
    """Weighted count of matched terms; 0 when any term is missing everywhere."""
    if not terms:
        return 0
    fields = _fields(record)
    score = 0
    for term in terms:
        hits = [weight for name, weight in _FIELD_WEIGHTS if term in fields[name]]
        if not hits:
            return 0
        score += max(hits)
    return score


def library_article(record: SuppliedFulltextRecord) -> UnifiedArticle:
    """A search result for one registered record; identifiers let the broker merge it."""
    identifiers = record.identifiers
    return UnifiedArticle(
        title=record.title or f"Registered full text {record.record_id}",
        primary_source=LIBRARY_SOURCE,
        pmid=identifiers.get("pmid"),
        doi=identifiers.get("doi"),
        pmc=identifiers.get("pmcid"),
        abstract=record.abstract or None,
        registered_fulltext=RegisteredFulltext(
            record_id=record.record_id, origin=record.origin, has_body=record.has_body
        ),
        sources=[
            SourceMetadata(
                source=LIBRARY_SOURCE,
                fetched_at=record.registered_at,
                raw_data={"record_id": record.record_id, "origin": record.origin, "has_body": record.has_body},
            )
        ],
    )


def search_library(
    records: Iterable[SuppliedFulltextRecord],
    query: str,
    *,
    limit: int,
    min_year: int | None = None,
    max_year: int | None = None,
) -> SourceAdapterResult[UnifiedArticle]:
    """Rank registered records against *query*; most recently registered first on ties."""
    terms = library_terms(query)
    scored = [(score, record) for record in records if (score := library_score(record, terms)) > 0]
    scored.sort(key=lambda item: (item[0], item[1].registered_at), reverse=True)
    matched = [record for _, record in scored]
    warnings = []
    if min_year is not None or max_year is not None:
        warnings.append("Registered full texts carry no publication year; the year filter was not applied")
    articles = [library_article(record) for record in matched[:limit]]
    return SourceAdapterResult(
        source=LIBRARY_SOURCE,
        operation="search",
        items=articles,
        total_count=len(matched),
        status="ok" if articles else "empty",
        metadata={
            "total_available": len(matched),
            "provider_mode": "keyword",
            "logical_query": query,
            "physical_query": " ".join(terms),
            "query_executed": True,
            "local": True,
            "warnings": warnings,
        },
        provenance={"logical_query": query, "physical_query": " ".join(terms), "provider_mode": "keyword"},
    )


def library_runner(
    store: Callable[[], SuppliedFulltextStore | None],
) -> Callable[
    [str, int, int | None, int | None, dict[str, Any]], Coroutine[Any, Any, SourceAdapterResult[UnifiedArticle]]
]:
    """A broker runner over the store *store* returns for the current tenant (``None`` = no library)."""

    async def run(
        query: str, limit: int, min_year: int | None, max_year: int | None, options: dict[str, Any]
    ) -> SourceAdapterResult[UnifiedArticle]:
        resolved = store()
        result: SourceAdapterResult[UnifiedArticle]
        if resolved is None:
            result = SourceAdapterResult.empty(
                source=LIBRARY_SOURCE,
                operation="search",
                metadata={"warnings": ["No tenant library is available on this server"], "local": True},
            )
        else:
            records = await asyncio.to_thread(lambda: list(resolved.records()))
            result = search_library(records, query, limit=limit, min_year=min_year, max_year=max_year)
        # Registered records carry no PubMed indexing to filter on.
        filter_warning = unapplied_filters_warning(LIBRARY_SOURCE, options)
        if filter_warning:
            result.metadata.setdefault("warnings", []).append(filter_warning)
        return result

    return run


__all__ = [
    "LIBRARY_SOURCE",
    "library_article",
    "library_runner",
    "library_score",
    "library_terms",
    "search_library",
]
