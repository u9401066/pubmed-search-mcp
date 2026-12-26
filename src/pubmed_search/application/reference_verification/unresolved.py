"""Follow-up evidence for a reference no PubMed record was accepted for.

"Not found" alone leaves the reader to look up what stands at the cited place,
whether the work exists outside PubMed and what comes nearest to it. Three
independent lookups answer that: the PubMed articles around the cited page of
the cited volume, a Crossref title search, and broader PubMed searches, whose
records are ranked with those already read. None of them is a verdict: an unavailable lookup is reported as such, and an occupied page
or a missing Crossref title is evidence, not proof of fabrication.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection, Iterable
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.services.article_mapper import article_from_crossref
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.shared.article_identity import normalize_article_doi, plain_title
from pubmed_search.shared.async_utils import RetryableOperationError

from .locators import first_page_token, last_page_token
from .matching import (
    NEAR_YEAR_TOLERANCE,
    SERVER_RE,
    article_first_author,
    build_comparison,
    build_corrections,
    fits_title,
    is_journal_name,
    normalize_field,
    omitted_subtitle,
    score_candidate,
    search_candidate_rejection,
    title_similarity,
    year_gap,
)
from .parsing import as_chapter
from .queries import (
    author_journal_query,
    author_year_query,
    broader_title_queries,
    cited_volume_queries,
    first_page_clause,
    journal_queries,
    topic_words,
)
from .readings import read_against

if TYPE_CHECKING:
    from pubmed_search.application.search.source_models import SourceSearchPage

    from .parsing import ParsedReference

PLACE_LIMIT = 60
_CLOSING_YEAR_RE = re.compile(r"\W+(?:1[89]|20)\d\d\W*$")
# ``"spine phila pa 1976"[Journal] OR "j spine"[Journal]``
_JOURNAL_READ_RE = re.compile(r'"([^"]*)"\[Journal\]')
CROSSREF_CANDIDATES = 5
BROAD_SEARCH_LIMIT = 10
MAX_CLOSEST_RECORDS = 3
_MIN_SHARED_WORDS = 2
_MIN_SHARED_PART = 0.4
_NOT_REPORTED = frozenset({"authors_full", "container", "epub_date", "is_preprint"})
# Crossref names these servers in the DOI only.
_SERVER_OF_DOI = {
    "10.2139/ssrn.": "SSRN",
    "10.2196/preprints.": "JMIR Preprints",
    "10.20944/preprints": "Preprints.org",
    "10.21203/rs.": "Research Square",
    "10.22541/au.": "Authorea",
    "10.22541/authorea.": "Authorea",
    "10.26434/chemrxiv": "ChemRxiv",
    "10.36227/techrxiv": "TechRxiv",
}
# JMIR puts the note behind the title itself.
_PREPRINT_TITLE_RE = re.compile(r"\s*\(preprint\)$", re.IGNORECASE)
#: What tells one work from another of the same title.
_IDENTIFYING_FIELDS = frozenset({"first_author", "first_page"})

PubMedSearch = Callable[[str, int], Awaitable["SourceSearchPage[dict[str, Any]]"]]


class CrossrefTitleSearch(Protocol):
    """Crossref works ranked by title and author relevance, and the one of a DOI."""

    async def get_work(self, doi: str) -> dict[str, Any] | None: ...

    async def search_by_title(
        self, title: str, limit: int = 5, *, author: str = "", book: str = "", year: str = ""
    ) -> list[dict[str, Any]]: ...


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
    if parsed.book:
        return {"status": "not_checked", "reason": "a chapter of a book"}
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
            # PubMed leaves a query untranslated when it knows no article with that page.
            volume = page if page.items else await search(volume_query, 1)
            journals = _journals_read(volume)
            if journals is not None and volume.total:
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
    translation = _translation(page)
    journals = len(_JOURNAL_READ_RE.findall(translation))
    return None if "[All Fields]" in translation or (translation and not journals) else journals


def _translation(page: SourceSearchPage[dict[str, Any]]) -> str:
    return str((page.metadata.get("query_diagnostics") or {}).get("query_translation") or "")


async def journals_named(name: str, search: PubMedSearch) -> list[str]:
    """The journals that PubMed knows by a cited name, as it is listed or else by PubMed's own mapping; mostly none."""
    # ``In: Acta Neuropathologica 1999, pp. 45-50``
    for query in journal_queries(_CLOSING_YEAR_RE.sub("", name)):
        page = await search(query, 1)
        if page.total and _journals_read(page):
            return _JOURNAL_READ_RE.findall(_translation(page))
    return []


async def names_of_other_journals(cited: Iterable[tuple[str, str]], search: PubMedSearch) -> set[tuple[str, str]]:
    """Which cited journal names, each with the PMID of its record, PubMed lists for other journals only.

    One search asks for all. PubMed names those that it does not know (``Neuro Lett``) and returns the records that
    stand in a journal of the cited name; without its reading of the query nothing is said.
    """
    clauses = {(name, pmid): f'"{_listed_name(name)}"[ta]' for name, pmid in cited}
    if not clauses:
        return set()
    page = await search(" OR ".join(f"({name} AND {pmid}[pmid])" for (_, pmid), name in clauses.items()), len(clauses))
    warnings = (page.metadata.get("query_diagnostics") or {}).get("warning_list") or {}
    unknown = {phrase.casefold() for phrase in warnings.get("quoted_phrases_not_found") or ()}
    read = _translation(page).casefold()
    there = {str(item.get("pmid")) for item in page.items}
    return {
        key
        for key, name in clauses.items()
        if key[1] not in there and name.casefold() not in unknown and name.casefold().removesuffix("ta]") in read
    }


def _listed_name(name: str) -> str:
    """A cited name as PubMed lists an abbreviation: ``Pharm Res`` for ``Pharm. Res.``"""
    return " ".join(re.sub(r"[^\w\s&'-]", " ", name).split())


def place_neighbours(cited_page: str, items: list[dict[str, Any]], *, complete: bool) -> dict[str, Any]:
    """Say which articles start at, contain, precede and follow a cited first page.

    ``complete`` is false when PubMed has more articles in the page window than
    were read; the nearest ones are then unknown and are left out.
    """
    page = normalize_field(cited_page)
    found: dict[str, Any] = {
        "complete": complete,
        "starts_here": [_place(item) for item in items if normalize_field(first_page_token(_pages(item))) == page],
    }
    if not page.isdecimal():
        # MDPI journals print ``E1010`` for what PubMed has as ``1010``; elsewhere that may be another article.
        bare = [item for item in items if f"e{first_page_token(_pages(item))}" == page]
        return found if found["starts_here"] else found | {"without_letter": list(map(_place, bare))}
    number = int(page)
    spans = []
    for item in items:
        first, last = first_page_token(_pages(item)), last_page_token(_pages(item))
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
    return {key: str(item.get(key) or "") for key in ("pmid", "title", "issue")} | {"pages": _pages(item)}


def _pages(item: dict[str, Any]) -> str:
    return str(item.get("pages") or item.get("article_number") or "")


async def crossref_work(parsed: ParsedReference, crossref: CrossrefTitleSearch | None) -> dict[str, Any]:
    """Look the cited title up in Crossref; an entry that may cite a chapter also as one, which ``as_chapter`` says."""
    evidence = await _crossref_answer(parsed, crossref)
    found = evidence["status"] == "found"
    if not parsed.chapter or parsed.book or (found and {"journal", "book"}.intersection(evidence["agreeing"])):
        return evidence
    chapter = await _crossref_answer(as_chapter(parsed), crossref)
    if chapter["status"] == "found" and (not found or "book" in chapter["agreeing"]):
        return chapter | {"as_chapter": True}
    return evidence if found else min(evidence, chapter, key=_evidence_rank)


def _evidence_rank(evidence: dict[str, Any]) -> int:
    # A work comes first, and a search that failed before one that found nothing.
    return ("similar", "unavailable", "no_match", "not_checked").index(evidence["status"])


async def _crossref_answer(parsed: ParsedReference, crossref: CrossrefTitleSearch | None) -> dict[str, Any]:
    """Look one reading up in Crossref, a chapter together with its book.

    ``found`` is a work whose year, first author and first page do not speak against the cited ones;
    ``similar`` one that has the title and differs there, so that it may be another work.
    """
    if crossref is None or not (parsed.title or parsed.book):
        reason = "no title was found in the cited text" if crossref is not None else "Crossref is not configured"
        return {"status": "not_checked", "reason": reason}
    # The author, and the year of a chapter, tell a work from its namesakes. When they are cited wrongly they hide it.
    book = {"book": parsed.book} if parsed.book else {}
    author = {"author": parsed.first_author} if parsed.first_author else {}
    year = {"year": parsed.year} if parsed.book and parsed.year else {}
    attempts = [author | year, author, {}]
    matches: list[tuple[bool, float, dict[str, Any]]] = []
    try:
        for position, options in enumerate(attempts):
            if options in attempts[:position]:
                continue
            works = await crossref.search_by_title(parsed.title, limit=CROSSREF_CANDIDATES, **book, **options)
            matches += [match for work in works if (match := _crossref_match(parsed, work)) is not None]
            if any(is_same for is_same, _, _ in matches):
                break
    except Exception as exc:
        rate_limited = isinstance(exc, RetryableOperationError) and exc.status_code == HTTPStatus.TOO_MANY_REQUESTS
        return {"status": "unavailable", "reason": "rate limited" if rate_limited else "lookup failed"}
    if not matches:
        return {"status": "no_match"}
    return max(matches, key=lambda match: match[:2])[2]


def _crossref_match(parsed: ParsedReference, work: dict[str, Any]) -> tuple[bool, float, dict[str, Any]] | None:
    """Compare one Crossref work: whether it is the cited one, its rank and the evidence; ``None`` for another work."""
    record = crossref_record(work, parsed.book)
    # The parts of a chapter are known by the words between them, not by the record.
    reading = parsed if parsed.book else read_against(parsed, record)
    book = reading.book
    comparison = build_comparison(reading, record)
    gap = year_gap(reading.year, record["year"])
    if book and not reading.title:
        # Without a title only the book and the place say which chapter it is.
        if not (comparison["journal"] and comparison["first_page"] and comparison["first_author"]):
            return None
    elif search_candidate_rejection(reading, record, comparison) is not None:
        return None
    differs = {field for field in _IDENTIFYING_FIELDS if comparison[field] is False}
    is_same = not differs and (gap is None or gap <= NEAR_YEAR_TOLERANCE)
    if book and not comparison["journal"]:
        is_same = is_same and comparison["journal"] is None and comparison["first_page"] is True
    integrity = assess_integrity([("crossref", work)]).to_dict() if is_same else None
    subtitle = omitted_subtitle(reading, record) if comparison["title"] else ""
    published = related_dois(work, "is-preprint-of") if is_same else []
    return (
        is_same,
        score_candidate(reading, record, comparison),
        {
            "status": "found" if is_same else "similar",
            "work": {key: value for key, value in record.items() if key not in _NOT_REPORTED},
            "agreeing": [
                "book" if book and field == "journal" else field for field, matched in comparison.items() if matched
            ],
            **({"as_chapter": True} if book and not parsed.book else {}),
            "differences": build_corrections(reading, record, comparison, source="crossref"),
            **({"not_in_record": ["first_author"]} if parsed.first_author and not record["authors_full"] else {}),
            **({"integrity": integrity} if integrity else {}),
            **({"subtitle_not_cited": subtitle} if subtitle else {}),
            **({"published_as": {"doi": published[0]}} if published else {}),
        },
    )


def crossref_date(work: dict[str, Any], kind: str) -> str:
    """One of the dates that Crossref has for a work, ``published-online``, as PubMed writes one; ``""`` without it."""
    parts = ((work.get(kind) or {}).get("date-parts") or [[]])[0] or []
    return "-".join(f"{int(part):02d}" for part in parts if part)


def related_dois(work: dict[str, Any] | None, kind: str) -> list[str]:
    """The DOIs that Crossref ties to a work, as ``has-preprint`` or ``is-preprint-of``."""
    links = ((work or {}).get("relation") or {}).get(kind) or []
    found = (normalize_article_doi(link.get("id")) for link in links if link.get("id-type") == "doi")
    return list(dict.fromkeys(filter(None, found)))


def crossref_record(work: dict[str, Any], book: str = "") -> dict[str, Any]:
    """Shape one Crossref work like the PubMed rows the comparison rules read.

    A chapter names its series beside its book: the one that is nearest to the cited *book* stands for the journal. A
    preprint has its server there. The year is that of the issue, as in PubMed, when Crossref tells it from the online
    one.
    """
    container = crossref_container(work, book)
    if book and container["books"]:
        work = work | {"container-title": container["books"][:1], "short-container-title": []}
    article = article_from_crossref(work)
    is_preprint = is_preprint_work(work)
    title = " ".join(plain_title(article.title).split())
    return {
        "container": container,
        "doi": article.doi or "",
        "title": _PREPRINT_TITLE_RE.sub("", title) if is_preprint else title,
        "journal": article.journal or _server(work),
        "journal_abbrev": article.journal_abbrev or "",
        "year": crossref_date(work, "published-print")[:4] or str(article.year or ""),
        "epub_date": crossref_date(work, "published-online"),
        "volume": article.volume or "",
        "issue": article.issue or "",
        "pages": article.pages or "",
        "authors_full": [{"last_name": author.family_name} for author in article.authors if author.family_name],
        # Publishers often deposit the first author only.
        "authors_complete": False,
        "is_preprint": is_preprint,
    }


def is_preprint_work(work: dict[str, Any]) -> bool:
    return work.get("type") == "posted-content" and work.get("subtype") == "preprint"


def _server(work: dict[str, Any]) -> str:
    """The server of a preprint as Crossref has it: the institution, the group or the form of the DOI; ``""`` without one."""
    if work.get("type") != "posted-content":
        return ""
    names = [str(item.get("name") or "") for item in work.get("institution") or []]
    # The group is the subject on most servers.
    names += [group] if SERVER_RE.search(group := str(work.get("group-title") or "")) else []
    doi = str(work.get("DOI") or "").casefold()
    names += [server for opening, server in _SERVER_OF_DOI.items() if doi.startswith(opening)]
    return next(filter(None, names), "")


def crossref_container(work: dict[str, Any], book: str, article: dict[str, Any] | None = None) -> dict[str, Any]:
    """The books that Crossref names for a work, the one nearest to the cited *book* first, and whether it is an article.

    The name that PubMed has as the journal of the *article* is the series and no book.
    """
    titles = [plain_title(name) for name in work.get("container-title") or [] if isinstance(name, str)]
    books = [title for title in titles if title and not (article and is_journal_name(title, article))]
    is_article = work.get("type") == "journal-article"
    books.sort(key=lambda title: title_similarity(book, title), reverse=True)
    return {"books": [] if article and is_article else books, "is_article": is_article}


async def broader_search(parsed: ParsedReference, search: PubMedSearch) -> dict[str, Any]:
    """Broader searches that return records, each with its hit count, and the records they return.

    By the title of what the work is about, narrowest first, and by the first author around the cited year or in the
    cited journal. Searches without hits are not offered. ``searched`` says whether there was anything to search by,
    and ``few`` names the records of a search by the title that has no more than can be listed.
    """
    queries: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    few: list[str] = []
    searched = failed = False

    async def first_with_hits(candidates: list[str | None]) -> None:
        nonlocal searched, failed
        for query in filter(None, candidates):
            searched = True
            try:
                page = await search(query, BROAD_SEARCH_LIMIT)
            except Exception:
                failed = True
                return
            if page.total:
                queries.append({"query": query, "hits": page.total})
                records.extend(page.items)
                return

    await first_with_hits([*broader_title_queries(parsed.title)])
    if queries and queries[0]["hits"] <= MAX_CLOSEST_RECORDS:
        few = [str(record.get("pmid")) for record in records]
    await first_with_hits([author_year_query(parsed), None if parsed.book else author_journal_query(parsed)])
    return {"queries": queries, "records": records, "few": few, "searched": searched, "failed": failed}


def closest_records(
    parsed: ParsedReference, articles: list[dict[str, Any]], few: Collection[str] = ()
) -> list[dict[str, Any]]:
    """The few records that come nearest to a reference nothing was accepted for, each with what it shares.

    Only one that shares the topic, or the first author with two more things, says anything about the reference: many
    articles have the same surname or the same volume and page. Without such a one the *few* that a search by the main
    title words found are named, so that the reader sees what they are.
    """
    wanted = set(topic_words(parsed.title))
    ranked = []
    for article in {str(article.get("pmid")): article for article in articles}.values():
        reading = read_against(parsed, article)
        comparison = build_comparison(reading, article)
        same = [field for field in ("first_author", "journal", "year", "volume", "first_page") if comparison[field]]
        shared = len(wanted & set(topic_words(f"{article.get('title')} {article.get('original_title', '')}")))
        on_topic = shared >= _MIN_SHARED_WORDS and shared >= _MIN_SHARED_PART * len(wanted)
        place = {"journal", "volume", "first_page"}.intersection(same)
        by_author = "first_author" in same and (("year" in same and (place or shared)) or len(place) > 1)
        is_near = bool(on_topic or by_author)
        if not (is_near or str(article.get("pmid")) in few):
            continue
        ranked.append(
            (
                (is_near, score_candidate(reading, article, comparison)),
                {
                    "pmid": str(article.get("pmid") or ""),
                    "year": str(article.get("year") or ""),
                    "first_author": article_first_author(article),
                    "title": str(article.get("title") or ""),
                    "agrees_on": ["title", *same] if fits_title(parsed, article) else same,
                    "title_words": f"{shared} of {len(wanted)}",
                },
            )
        )
    ranked.sort(key=lambda item: item[0], reverse=True)
    if ranked and ranked[0][0][0]:
        ranked = [item for item in ranked if item[0][0]]
    return [record for _, record in ranked[:MAX_CLOSEST_RECORDS]]


__all__ = [
    "CrossrefTitleSearch",
    "broader_search",
    "cited_place",
    "closest_records",
    "crossref_container",
    "crossref_date",
    "crossref_record",
    "crossref_work",
    "is_preprint_work",
    "journals_named",
    "names_of_other_journals",
    "pending_follow_up",
    "place_neighbours",
    "related_dois",
]
