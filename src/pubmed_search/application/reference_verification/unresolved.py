"""Follow-up evidence for a reference no PubMed record was accepted for.

"Not found" alone leaves the reader to look up what stands at the cited place
and whether the work exists outside PubMed. Three independent lookups answer
that: the PubMed articles around the cited page of the cited volume, a Crossref
title search, and broader PubMed searches that do return records. None of them
is a verdict: an unavailable lookup is reported as such, and an occupied page
or a missing Crossref title is evidence, not proof of fabrication.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.services.article_mapper import article_from_crossref
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.shared.async_utils import RetryableOperationError

from .locators import first_page_token, last_page_token
from .matching import (
    build_comparison,
    build_corrections,
    normalize_field,
    score_candidate,
    search_candidate_rejection,
)
from .queries import author_journal_query, broader_title_queries, cited_volume_queries, first_page_clause
from .readings import read_against

if TYPE_CHECKING:
    from pubmed_search.application.search.source_models import SourceSearchPage

    from .parsing import ParsedReference

PLACE_LIMIT = 60
CROSSREF_CANDIDATES = 5

PubMedSearch = Callable[[str, int], Awaitable["SourceSearchPage[dict[str, Any]]"]]


class CrossrefTitleSearch(Protocol):
    """Crossref works ranked by title and author relevance."""

    async def search_by_title(self, title: str, limit: int = 5, *, author: str = "") -> list[dict[str, Any]]: ...


def pending_follow_up(reason: str) -> dict[str, Any]:
    """The follow-up fields of a row whose lookups did not finish."""
    return {
        "cited_place": {"status": "not_checked", "reason": reason},
        "crossref": {"status": "not_checked", "reason": reason},
        "retry_queries": [],
    }


async def cited_place(parsed: ParsedReference, search: PubMedSearch) -> dict[str, Any]:
    """Look up what stands at the cited page.

    An empty answer means something only when PubMed has the cited journal and volume under that name.
    """
    volume_queries = cited_volume_queries(parsed)
    if not volume_queries or not parsed.first_page:
        return {"status": "not_checked", "reason": "needs a journal, a first page, and a volume or year"}
    cited = {
        "journal": parsed.journal,
        "volume": parsed.volume,
        "year": parsed.year,
        "issue": parsed.issue,
        "page": parsed.first_page,
    }
    try:
        for volume_query in volume_queries:
            page = await search(f"{volume_query} AND {first_page_clause(parsed.first_page)}", PLACE_LIMIT)
            journals = _journals_read(page)
            if journals is not None and (page.items or (await search(volume_query, 1)).total):
                break
        else:
            return {"status": "no_such_volume", **cited}
    except Exception:
        return {"status": "unavailable"}
    items = page.items
    if items and journals and journals > 1:
        items = [item for item in items if build_comparison(parsed, item)["journal"]]
        if not items:
            return {"status": "not_checked", "reason": "the journal name fits several PubMed journals"}
    if items:
        cited["journal"] = str(items[0].get("journal_abbrev") or parsed.journal)
    complete = (page.total or 0) <= len(page.items)
    return {"status": "checked", **cited, **place_neighbours(parsed.first_page, items, complete=complete)}


def _journals_read(page: SourceSearchPage[dict[str, Any]]) -> int | None:
    """How many journals PubMed read a cited name as; ``None`` when it searched the place without the name.

    It takes part of an unknown name for text words, and drops a name it has no letters for (``中华内科杂志``).
    """
    translation = str((page.metadata.get("query_diagnostics") or {}).get("query_translation") or "")
    journals = translation.count("[Journal]")
    return None if "[All Fields]" in translation or (translation and not journals) else journals


def place_neighbours(cited_page: str, items: list[dict[str, Any]], *, complete: bool) -> dict[str, Any]:
    """Say which articles start at, contain, precede and follow a cited first page.

    ``complete`` is false when PubMed has more articles in the page window than
    were read; the nearest ones are then unknown and are left out.
    """
    page = normalize_field(cited_page)
    found: dict[str, Any] = {
        "complete": complete,
        "starts_here": [_place(item) for item in items if normalize_field(first_page_token(item.get("pages"))) == page],
    }
    if not page.isdecimal():
        return found
    number = int(page)
    spans = []
    for item in items:
        first, last = first_page_token(item.get("pages")), last_page_token(item.get("pages"))
        if first.isdecimal():
            spans.append((int(first), int(last) if last.isdecimal() else int(first), item))
    found["inside"] = [_place(item) for first, last, item in spans if first < number <= last]
    before = max((span for span in spans if span[1] < number), key=lambda span: span[1], default=None)
    after = min((span for span in spans if span[0] > number), key=lambda span: span[0], default=None)
    if complete:
        found["before"] = _place(before[2]) if before else None
        found["after"] = _place(after[2]) if after else None
    return found


def _place(item: dict[str, Any]) -> dict[str, str]:
    return {key: str(item.get(key) or "") for key in ("pmid", "title", "issue", "pages")}


async def crossref_work(parsed: ParsedReference, crossref: CrossrefTitleSearch | None) -> dict[str, Any]:
    if crossref is None or not parsed.title:
        reason = "no title was found in the cited text" if crossref is not None else "Crossref is not configured"
        return {"status": "not_checked", "reason": reason}
    try:
        works = await crossref.search_by_title(parsed.title, limit=CROSSREF_CANDIDATES, author=parsed.first_author)
        candidates = [(work, _crossref_record(work)) for work in works]
    except Exception as exc:
        rate_limited = isinstance(exc, RetryableOperationError) and exc.status_code == HTTPStatus.TOO_MANY_REQUESTS
        return {"status": "unavailable", "reason": "rate limited" if rate_limited else "lookup failed"}
    matches = [
        (score_candidate(reading, record, comparison), work, record, reading, comparison)
        for work, record in candidates
        for reading in [read_against(parsed, record)]
        for comparison in [build_comparison(reading, record)]
        if search_candidate_rejection(reading, record, comparison) is None
    ]
    if not matches:
        return {"status": "no_match"}
    _score, work, record, reading, comparison = max(matches, key=lambda match: match[0])
    return {
        "status": "found",
        "work": {key: value for key, value in record.items() if key != "authors_full"},
        "agreeing": [field for field, matched in comparison.items() if matched],
        "differences": build_corrections(reading, record, comparison, source="crossref"),
        "integrity": assess_integrity([("crossref", work)]).to_dict(),
    }


def _crossref_record(work: dict[str, Any]) -> dict[str, Any]:
    """Shape one Crossref work like the PubMed rows the comparison rules read."""
    article = article_from_crossref(work)
    return {
        "doi": article.doi or "",
        "title": article.title or "",
        "journal": article.journal or "",
        "journal_abbrev": article.journal_abbrev or "",
        "year": str(article.year or ""),
        "volume": article.volume or "",
        "issue": article.issue or "",
        "pages": article.pages or "",
        "authors_full": [{"last_name": author.family_name} for author in article.authors if author.family_name],
        # Publishers often deposit the first author only.
        "authors_complete": False,
    }


async def retry_queries(parsed: ParsedReference, search: PubMedSearch) -> list[dict[str, Any]]:
    """Broader searches that return records, each with its hit count; ones without hits are not offered."""

    async def first_with_hits(queries: list[str]) -> list[dict[str, Any]]:
        for query in queries:
            try:
                total = (await search(query, 1)).total
            except Exception:
                return []
            if total:
                return [{"query": query, "hits": total}]
        return []

    by_author = author_journal_query(parsed)
    return [
        *await first_with_hits(broader_title_queries(parsed.title)),
        *await first_with_hits([by_author] if by_author else []),
    ]


__all__ = [
    "CrossrefTitleSearch",
    "cited_place",
    "crossref_work",
    "pending_follow_up",
    "place_neighbours",
    "retry_queries",
]
