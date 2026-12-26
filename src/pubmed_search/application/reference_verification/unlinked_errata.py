"""Errata that PubMed ties to an article only by its citation, so that the record of the article does not show them.

An erratum names its article by PMID, and PubMed then links both records. For a few the publisher sent only the
place ("Oncotarget. 7:14605.") or the DOI: neither record has a link. One search by journal and title words finds
such a notice for many articles at once, and what the notice itself says it is for decides. Some citations lack the
journal ("9613-9617") or the page ("Endocr Relat Cancer. 17(1)."). Such a notice counts only when its whole title is
that of the article. A second search finds the articles that a notice fits as well, and then it counts for none:
letters of one issue share a title, yearly papers share title and pages, and a Cochrane review has volume 1 every year.
A notice whose title does not repeat that of the article ("Erratum.") is not found.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import is_erratum_for

from .locators import first_page_token, last_page_token
from .matching import same_words
from .queries import MIN_TITLE_QUERY_TERMS, safe_phrase, title_search_terms

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from pubmed_search.application.search.source_models import SourceSearchPage

    _Search = Callable[[str, int], Awaitable[SourceSearchPage[dict[str, Any]]]]

#: Articles per search, the notices read for them, and the articles of like titles that are compared.
_ARTICLES = 50
_NOTICES = 50
_ALIKE = 200
#: Publishers shorten long titles in their notices.
_TITLE_WORDS = 5
_LONGEST_TITLE = 100
_NOTICE_WORD_RE = re.compile(
    r"^\s*(?:(?:author|publisher)\s+)?(?:addendum|corrigendum|correction|erratum)(?:\s+to)?\s*:\s*", re.IGNORECASE
)
_PAGES_RE = re.compile(r"\s*(\d+[-–]\d+)\.?\s*")
_ISSUE_RE = re.compile(r"\s*(?P<journal_abbrev>.+?)\.?\s+(?P<volume>\w+)\((?P<issue>[^()]+)\)\.?\s*")


def _title_words(record: Mapping[str, Any], limit: int) -> list[str]:
    return title_search_terms(str(record.get("title") or ""), limit=limit)


def _clause(article: Mapping[str, Any]) -> str:
    """The first title words in the journal of *article*; empty when it has too little of either."""
    terms = _title_words(article, _TITLE_WORDS)
    journal = safe_phrase(str(article.get("journal_abbrev") or ""))
    words = " AND ".join(f"{term}[ti]" for term in terms)
    return f'("{journal}"[ta] AND {words})' if journal and len(terms) >= MIN_TITLE_QUERY_TERMS else ""


def _repeats_title(notice: Mapping[str, Any], article: Mapping[str, Any]) -> bool:
    """Whether the title of *notice* is a word for a notice and the whole title of *article*."""
    title, words = _NOTICE_WORD_RE.subn("", str(notice.get("title") or ""))
    return bool(words) and same_words(title, article.get("title"))


def _is_part_of_place(citation: str, article: Mapping[str, Any]) -> bool:
    """Whether *citation* is only the page range of *article*, or only its journal, volume and issue."""
    if pages := _PAGES_RE.fullmatch(citation):
        cited, own = ((first_page_token(text), last_page_token(text)) for text in (pages[1], article.get("pages")))
        return cited == own
    place = _ISSUE_RE.fullmatch(citation)
    return place is not None and all(_same(value, article.get(part)) for part, value in place.groupdict().items())


def _same(first: object, second: object) -> bool:
    return " ".join(str(first).split()).casefold() == " ".join(str(second or "").split()).casefold()


def _names_place(notice: Mapping[str, Any], article: Mapping[str, Any]) -> bool:
    """Whether *notice* gives the place or DOI of *article* and its first title words: two letters can stand on one page."""
    return is_erratum_for(notice, article) and set(_title_words(article, _TITLE_WORDS)) <= set(
        _title_words(notice, _LONGEST_TITLE)
    )


def _names_part_of_place(notice: Mapping[str, Any], article: Mapping[str, Any]) -> bool:
    """Whether a notice of the same journal has the title of *article* and gives a part of its place, and no more."""
    subjects = [link for link in notice.get("comments_corrections") or () if link.get("ref_type") == "ErratumFor"]
    return (
        len(subjects) == 1
        and not subjects[0].get("pmid")
        and _same(notice.get("journal_abbrev"), article.get("journal_abbrev"))
        and str(notice.get("year") or "") >= str(article.get("year") or "")
        and _repeats_title(notice, article)
        and _is_part_of_place(str(subjects[0].get("ref_source") or ""), article)
    )


def _fits(notice: Mapping[str, Any], article: Mapping[str, Any]) -> bool:
    return _names_place(notice, article) or _names_part_of_place(notice, article)


async def add_unlinked_errata(
    found: dict[str, list[str]], articles: Sequence[Mapping[str, Any]], search: _Search
) -> None:
    """Put the PMIDs of the errata for each of *articles* that has one PubMed does not link into *found*, by its PMID.

    What was found stays there when another search fails or takes too long.
    """
    known = [(str(article["pmid"]), article) for article in articles if _clause(article)]
    searches = [
        _add_errata_of(dict(known[start : start + _ARTICLES]), search, found)
        for start in range(0, len(known), _ARTICLES)
    ]
    for failure in await asyncio.gather(*searches, return_exceptions=True):
        if failure is not None:
            raise failure


async def _add_errata_of(articles: dict[str, Mapping[str, Any]], search: _Search, found: dict[str, list[str]]) -> None:
    query = f"published erratum[pt] AND ({' OR '.join(map(_clause, articles.values()))})"
    notices = (await search(query, _NOTICES)).items
    fitting = {pmid: [item for item in notices if _fits(item, article)] for pmid, article in articles.items()}
    if not any(fitting.values()):
        return
    alike = await search(" OR ".join(_clause(articles[pmid]) for pmid, fits in fitting.items() if fits), _ALIKE)
    all_known = alike.total == len(alike.items)
    for pmid, fits in fitting.items():
        others = [item for item in alike.items if str(item["pmid"]) != pmid]
        if errata := [
            str(notice["pmid"])
            for notice in fits
            if (all_known or _names_place(notice, articles[pmid])) and not any(_fits(notice, item) for item in others)
        ]:
            found[pmid] = errata


__all__ = ["add_unlinked_errata"]
