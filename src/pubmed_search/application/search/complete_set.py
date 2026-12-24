"""Every PMID a PubMed query matches, also when it matches more than ESearch hands out.

ESearch returns at most 9,999 records of one query, whatever ``retmax`` or the
History Server says. PMIDs are integers, so a larger set is read as the disjoint
queries ``(query) AND low:high[uid]``, halved until each fits. The parts add up
to PubMed's own total or the retrieval fails: a caller never gets a partial set.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pubmed_search.application.pipeline.exhaustive import (
    ExhaustiveCapExceededError,
    ExhaustiveRetrievalIncompleteError,
    retrieve_pubmed_exhaustive,
)
from pubmed_search.shared.exceptions import PublicRequestError

SetOrder = Literal["relevance", "pub_date"]

#: Records ESearch hands out for one query.
WINDOW = 9_999
#: Largest set read; more is a query to narrow, or a job for PubMed's baseline files.
MAX_SET = 100_000
#: PMIDs are far below this for decades to come.
_LAST_UID = 99_999_999


@dataclass(frozen=True)
class CompleteSet:
    """Every PMID of a query.

    Attributes:
        pmids: All of them, in the order asked for unless ``split``.
        snapshot: The ESearch reply (count, translation, diagnostics) without its identifiers.
        split: The set was read in PMID ranges, so it is listed newest PMID first.
    """

    pmids: list[str]
    snapshot: dict[str, Any]
    split: bool = False


async def _no_budget() -> None:
    """The caller runs no request budget."""


async def _all_pmids(searcher: Any, query: str, sort: str | None, filters: dict[str, Any]) -> CompleteSet:
    found = await retrieve_pubmed_exhaustive(
        searcher,
        query,
        filters=filters,
        max_records=WINDOW,
        reserve_call=_no_budget,
        fetch_metadata=False,
        page_size=WINDOW,
        sort=sort,
    )
    return CompleteSet(found.pmids, found.snapshot)


async def _uid_range(searcher: Any, query: str, low: int, high: int, filters: dict[str, Any]) -> list[str]:
    try:
        return (await _all_pmids(searcher, f"({query}) AND {low}:{high}[uid]", None, filters)).pmids
    except ExhaustiveCapExceededError:
        middle = (low + high) // 2
        newer = await _uid_range(searcher, query, middle + 1, high, filters)
        return newer + await _uid_range(searcher, query, low, middle, filters)


async def complete_set(
    searcher: Any,
    query: str,
    *,
    sort: SetOrder = "relevance",
    min_year: int | None = None,
    max_year: int | None = None,
    maximum: int = MAX_SET,
) -> CompleteSet:
    """Read every PMID *query* matches.

    Raises:
        PublicRequestError: PubMed counts more than *maximum* records.
        ExhaustiveRetrievalIncompleteError: The parts read do not add up to PubMed's count.
    """
    filters = {key: year for key, year in (("min_year", min_year), ("max_year", max_year)) if year is not None}
    try:
        return await _all_pmids(searcher, query, sort, filters)
    except ExhaustiveCapExceededError as exc:
        total, snapshot = exc.total_count, exc.snapshot
    if total > maximum:
        raise PublicRequestError(
            f"PubMed matches {total:,} records; the complete set is read up to {maximum:,}. "
            "Narrow the query or split it by years"
        )
    pmids = sorted(set(await _uid_range(searcher, query, 1, _LAST_UID, filters)), key=int, reverse=True)
    if len(pmids) != total:
        raise ExhaustiveRetrievalIncompleteError(
            "provider_count_mismatch", total_count=total, pmids=pmids, snapshot=snapshot
        )
    return CompleteSet(pmids, snapshot, split=True)


__all__ = ["MAX_SET", "WINDOW", "CompleteSet", "SetOrder", "complete_set"]
