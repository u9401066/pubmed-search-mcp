"""Find out whether a DOI and a PubMed record that only Europe PMC brings together are of one article.

Europe PMC adds DOIs to PubMed records that have none, some by the title alone: "Treating acute asthma" of 1994
(PMID 8068402) has the DOI of a news item of 1986. Others are of a different text on the same page of the journal, or
of the first of several letters under one heading. PubMed's record is read first, because Europe PMC's does not say
whether PubMed has the DOI too. Else the registry's record of the DOI tells: title, volume and year must all fit, and
an author too when the titles are not equal.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects.article_identifiers import try_normalize_doi
from pubmed_search.shared.article_identity import (
    equal_article_title,
    normalize_article_title,
    same_article_title,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from .racing import FulltextDeadline

    RegistryLookup = Callable[[str], Awaitable[Mapping[str, Any] | None]]
    PubMedLookup = Callable[[], Awaitable[Mapping[str, Any] | None]]

#: Who is asked, as source keys.
PUBMED = "pubmed"
REGISTRY = "crossref"
#: How long its answer is waited for.
_SECONDS = 8.0
_NUMBER_RE = re.compile(r"\d+")


class DoiCheck:
    """The DOI of one article, given once it is known to be the article's own."""

    def __init__(
        self,
        doi: str,
        record: Mapping[str, Any],
        look_up: RegistryLookup,
        deadline: FulltextDeadline,
        *,
        ask_pubmed: PubMedLookup | None = None,
    ) -> None:
        """*ask_pubmed* reads PubMed's record of the article."""
        self.doi = doi
        self._record = record
        self._look_up = look_up
        self._ask_pubmed = ask_pubmed
        self._deadline = deadline
        self._lock = asyncio.Lock()
        self._known = False
        self._own: str | None = None
        self.errors: dict[str, Exception] = {}
        """Why PubMed and the registry did not answer; without the registry's answer the DOI is not used."""
        self.is_foreign = False
        """The registry knows the DOI as that of something else."""
        self.is_declared = False
        """The article's own text or PubMed named the DOI, so that the registry does not matter."""

    def declared(self, doi: object) -> None:
        """The article's own text in PMC, or PubMed, names its DOI, whatever the registry said or will say."""
        if not self.is_declared and (own := try_normalize_doi(doi)):
            self._own, self._known, self.is_declared, self.is_foreign = own, True, True, False

    async def own_doi(self, seconds: float = _SECONDS) -> str | None:
        """The DOI, or None when it is of something else or could not be checked within *seconds*."""
        async with self._lock:
            limit = self._deadline.capped(seconds)
            if not self._known and self._ask_pubmed is not None:
                article = await self._answer(PUBMED, self._ask_pubmed(), limit.capped(seconds / 2))
                self.declared((article or {}).get("doi"))
            if not self._known:
                registered = await self._answer(REGISTRY, self._look_up(self.doi), limit)
                if not self._known:
                    is_own = None if registered is None else is_same_article(self._record, registered)
                    self.is_foreign = is_own is False
                    self._own, self._known = self.doi if is_own else None, True
            return self._own

    async def _answer(
        self, source: str, asked: Awaitable[Mapping[str, Any] | None], limit: FulltextDeadline
    ) -> Mapping[str, Any] | None:
        try:
            return await asyncio.wait_for(asked, limit.remaining())
        except Exception as exc:
            if not self.is_declared:
                self.errors[source] = exc
            return None


def _surnames(authors: object) -> list[str]:
    """The names as compared, each between spaces."""
    names = (unicodedata.normalize("NFKD", str(name)) for name in authors) if isinstance(authors, list) else ()
    plain = ("".join(char for char in name if not unicodedata.combining(char)) for name in names)
    return [f" {name} " for name in map(normalize_article_title, plain) if name]


def _shares_author(record: Mapping[str, Any], registered: Mapping[str, Any]) -> bool | None:
    """Whether an author stands in both records; None when one of them names nobody."""
    details = [row for row in record.get("authors_full") or () if isinstance(row, dict)]
    # A short record has only "Dolce V".
    ones = _surnames(
        [row.get("last_name") or row.get("collective_name") or "" for row in details]
        or [str(name).rpartition(" ")[0] or name for name in record.get("authors") or ()]
    )
    others = _surnames(registered.get("authors"))
    if not (ones and others):
        return None
    return any(one in other or other in one for one in ones for other in others)


def is_same_article(record: Mapping[str, Any], registered: Mapping[str, Any]) -> bool | None:
    """Whether the registry's record of a DOI describes the article of a PubMed *record*; None when they do not tell.

    A journal prints several letters under one heading, which can be all that the registry has as a title. A title
    that is not equal therefore needs an author in both records. Volume and first page, or an author when a page is
    missing, stand in for a title that PubMed gives in translation.
    """
    title, registered_title = (str(row.get("title") or "") for row in (record, registered))
    volumes, pages, years = (
        [[int(number) for number in _NUMBER_RE.findall(str(row.get(name) or ""))] for row in (record, registered)]
        for name in ("volume", "pages", "year")
    )
    has_volumes = all(volumes)
    same_volume = has_volumes and not set(volumes[0]).isdisjoint(volumes[1])
    # An article can be online years before its volume.
    years_apart = all(years) and abs(years[0][0] - years[1][0]) > (3 if has_volumes else 1)
    translated = title.startswith("[")
    equal = equal_article_title(title, registered_title)
    shares_author = _shares_author(record, registered)
    fits: bool | None = False
    if (has_volumes and not same_volume) or years_apart:
        pass
    elif translated:
        fits = pages[0][0] == pages[1][0] if same_volume and all(pages) else (same_volume and shares_author) or None
    # Without a volume it can be a chapter or a report under the same title.
    elif same_article_title(title, registered_title) and (same_volume or registered.get("type") == "journal-article"):
        fits = equal or shares_author
    # The registry can have a wrong volume, or "Reply" as the title.
    unsure = shares_author and (same_volume or (years[0] == years[1] and (translated or equal)))
    return fits or (None if unsure else fits)


__all__ = ["PUBMED", "REGISTRY", "DoiCheck", "is_same_article"]
