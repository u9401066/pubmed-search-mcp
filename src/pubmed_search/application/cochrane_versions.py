"""The newest version of a Cochrane review, found by the number that all its versions have in their DOI.

PubMed links a version to the next one, but not every one, and some to another review. So the end of these links may
be outdated, and a record without a link may be too. One search finds the versions of many reviews.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import cochrane_review, newer_versions

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from pubmed_search.application.search.source_models import SourceSearchPage

    _Search = Callable[[str, int], Awaitable[SourceSearchPage[dict[str, Any]]]]

#: Reviews per search, and the records read for them: a review has two versions on average and nine at most.
_REVIEWS = 50
_VERSIONS = 500

logger = logging.getLogger(__name__)


@dataclass
class ReviewVersions:
    """The versions of Cochrane reviews by review number; a review whose search failed is not in ``found``."""

    found: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    async def read(self, records: Iterable[Mapping[str, Any]], search: _Search) -> None:
        """Look up the reviews among *records*; what was found stays when another search fails or takes too long."""
        wanted = sorted({review[0] for record in records if (review := cochrane_review(record))} - self.found.keys())
        batches = [wanted[start : start + _REVIEWS] for start in range(0, len(wanted), _REVIEWS)]
        for failure in await asyncio.gather(*(self._read(batch, search) for batch in batches), return_exceptions=True):
            if failure is not None:
                raise failure

    async def _read(self, numbers: list[str], search: _Search) -> None:
        pages = " OR ".join(f"{number}[pg]" for number in numbers)
        page = await search(f'({pages}) AND "Cochrane Database Syst Rev"[ta]', _VERSIONS)
        if page.total != len(page.items):
            raise RuntimeError("PubMed did not return every version of the reviews")
        versions: dict[str, list[dict[str, Any]]] = {number: [] for number in numbers}
        for item in page.items:
            if (review := cochrane_review(item)) and review[0] in versions:
                versions[review[0]].append(item)
        self.found |= versions

    def unread(self, record: Mapping[str, Any]) -> bool:
        """Whether *record* is a Cochrane review whose versions were not looked up."""
        review = cochrane_review(record)
        return review is not None and review[0] not in self.found

    def linked(self, record: dict[str, Any]) -> dict[str, Any]:
        """*record* with a link to the newest version of its review when it is an older one.

        The newest version keeps the links that it has: a review may have been merged into another.
        """
        review = cochrane_review(record)
        newest = max(self.found.get(review[0], ()), key=_order, default=None) if review else None
        if review is None or newest is None or _order(newest) <= _order(record):
            return record
        if str(newest["pmid"]) in newer_versions(record):
            return record
        place = f"Cochrane Database Syst Rev. {newest.get('year')};{newest.get('volume')}:{review[0]}."
        link = {"ref_type": "UpdateIn", "pmid": str(newest["pmid"]), "ref_source": place}
        return record | {"comments_corrections": [*(record.get("comments_corrections") or ()), link]}

    def records(self) -> dict[str, dict[str, Any]]:
        """Every version that was read, by PMID and linked to the newest one."""
        return {str(item["pmid"]): self.linked(item) for versions in self.found.values() for item in versions}


def _order(record: Mapping[str, Any]) -> tuple[int, str]:
    """Where a version stands among those of its review; the early ones share one DOI."""
    review = cochrane_review(record)
    return (review[1] if review else 0, str(record.get("year") or ""))


async def read_review_versions(
    records: Iterable[Mapping[str, Any]], search: _Search, *, seconds: float
) -> ReviewVersions:
    """:class:`ReviewVersions` of *records* as far as PubMed answers in time."""
    versions = ReviewVersions()
    try:
        await asyncio.wait_for(versions.read(records, search), seconds)
    except Exception as exc:
        logger.warning("Versions of Cochrane reviews could not be looked up (%s)", type(exc).__name__)
    return versions


__all__ = ["ReviewVersions", "read_review_versions"]
