"""References to a preprint whose journal article is what PubMed has.

A search by the title finds the article, and its journal, year, volume and DOI say nothing about the preprint. The
reference is therefore compared with Crossref's record of the preprint itself, and the article is only named. Crossref
is asked for the cited DOI, or without one for the preprints that it lists for the article. arXiv and some other
servers do not register with Crossref: then only title and authors can be compared, and the match stays open. An entry
that names no known server cites a preprint when Crossref says so of its DOI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects.article_identifiers import preprint_server_for_doi
from pubmed_search.shared.article_identity import normalize_article_doi

from .matching import PREPRINT_RE, build_comparison, fits_title, is_on_server, omitted_subtitle
from .readings import CLOSING_NOTE_RE, read_against
from .unresolved import crossref_record, is_preprint_work, related_dois

if TYPE_CHECKING:
    from .parsing import ParsedReference
    from .unresolved import CrossrefTitleSearch

# ``bioRxiv : the preprint server for biology``, as PubMed has the name.
_FULL_NAME_RE = re.compile(r"\bthe preprint server for (?:biology|health sciences)\b")
_MARK_RE = re.compile(r"\W")
_VERSION_RE = re.compile(r"\bv\d+$")
# ``10.7554/elife.92136.4`` for ``10.7554/elife.92136``; but ``10.1038/bjc.2018.3`` is the third article of a year.
_DOI_VERSION_RE = re.compile(r"(?<=\d)(?:\.[1-9]|[./]?v[1-9]\d?)$")
_WORD_RE = re.compile(r"[\w.]*\w")
# An article may list a preprint for each version, or on several servers.
_MAX_PREPRINTS = 3
#: What the article and its preprint have in common.
_SHARED_FIELDS = ("pmid", "title", "original_title", "authors", "authors_full", "authors_complete")

NO_ANSWER = "it cites a preprint, and Crossref, which may have it, did not answer"
NOT_ASKED = "it cites a preprint, and Crossref, which may have it, is not configured"
NOT_IN_CROSSREF = "it cites a preprint, and Crossref does not have it"
NOT_LISTED = "it cites a preprint, and Crossref lists none for this article"
NO_DOI = "it cites a preprint, and there is no DOI to look it up by in Crossref"


@dataclass(frozen=True, slots=True)
class CitedPreprint:
    """The preprint that a reference cites, read and compared in place of the journal article."""

    #: What the reference is compared with: Crossref's record, or what the article shares with its preprint.
    record: dict[str, Any]
    reading: ParsedReference
    #: Why the preprint itself could not be compared; empty when it was.
    unconfirmed: str = ""
    #: The DOIs that Crossref links as the publication; for some journals that of one version of the article.
    published_as: tuple[str, ...] = ()
    #: Crossref's own data, which has the notices about the preprint.
    work: dict[str, Any] | None = None

    def to_dict(self, article: dict[str, Any]) -> dict[str, Any]:
        """What was compared, and whether Crossref says that the *article* reported with it is its publication.

        Nothing is said when that is not certain: the article has no DOI, or one that differs in the last number.
        """
        if self.unconfirmed:
            return {"not_confirmed": self.unconfirmed}
        found = {"doi": self.record["doi"], "server": self.record["journal"], "year": self.record["year"]}
        # The title search also finds an article that was renamed when it was published.
        is_cited_title = build_comparison(self.reading, article)["title"] and not omitted_subtitle(
            self.reading, article
        )
        found["match_has_cited_title"] = bool(is_cited_title)
        if not self.published_as:
            return found
        doi, own = normalize_article_doi(article.get("doi") or ""), self._link_to(article)
        found["published_as"] = own or self.published_as[0]
        if not doi or (not own and _unversioned(doi) in map(_unversioned, self.published_as)):
            return found
        return found | {"match_is_its_article": bool(own)}

    def _link_to(self, article: dict[str, Any]) -> str:
        """The linked DOI that is the *article*'s, with or without a version; empty when there is none."""
        doi = normalize_article_doi(article.get("doi") or "")
        return next(
            (item for item in self.published_as if doi in {item, _unversioned(item)} or item == _unversioned(doi)), ""
        )

    def other_publications(self, article: dict[str, Any]) -> tuple[str, ...]:
        """The DOIs to look the publication up by, when Crossref does not say that it is the *article*."""
        return () if self._link_to(article) else self.published_as[:_MAX_PREPRINTS]


def _unversioned(doi: str) -> str:
    return _DOI_VERSION_RE.sub("", doi)


def cites_preprint(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether an entry names a preprint server, or only the DOI of one, where the record has a journal."""
    if not (preprint_server_for_doi(parsed.doi) or PREPRINT_RE.search(parsed.cleaned_text)):
        return False
    if (reading := _elsewhere(parsed, article)) is None:
        return False
    if not reading.journal:
        return preprint_server_for_doi(reading.doi) is not None
    return PREPRINT_RE.search(reading.journal) is not None


def has_other_doi(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether neither the cited DOI nor the cited journal is that of the record, so that the DOI may be a preprint's."""
    if not parsed.doi or parsed.doi == normalize_article_doi(article.get("doi") or ""):
        return False
    return _elsewhere(parsed, article) is not None


def _elsewhere(parsed: ParsedReference, article: dict[str, Any]) -> ParsedReference | None:
    """The entry read against the record of a journal article, or ``None`` when it names its journal or identifier."""
    if is_on_server(article):
        return None
    reading = read_against(parsed, article)
    comparison = build_comparison(reading, article)
    return None if comparison["journal"] or comparison["doi"] or comparison["pmid"] else reading


def without_preprint(parsed: ParsedReference, article: dict[str, Any], reason: str) -> CitedPreprint:
    """The comparison of title and authors alone, for a preprint that no source has."""
    shared = {field: article[field] for field in _SHARED_FIELDS if field in article}
    reading = read_against(parsed, article)
    return CitedPreprint(shared, replace(reading, title=CLOSING_NOTE_RE.sub("", reading.title)), reason)


async def cited_preprint(
    parsed: ParsedReference, article: dict[str, Any], crossref: CrossrefTitleSearch | None
) -> CitedPreprint:
    """The preprint as Crossref has it: by the cited DOI, else among those listed for the *article*."""
    if crossref is None:
        return without_preprint(parsed, article, NOT_ASKED)
    article_doi = normalize_article_doi(article.get("doi") or "")
    if parsed.doi:
        listed, reason = [parsed.doi], NOT_IN_CROSSREF
    elif article_doi:
        listed = related_dois(await crossref.get_work(article_doi), "has-preprint")[:_MAX_PREPRINTS]
        reason = NOT_LISTED
    else:
        listed, reason = [], NO_DOI
    for candidate in listed:
        if not (work := await crossref.get_work(candidate)):
            if not parsed.doi:
                reason = f"it cites a preprint, and of the one of this article, {candidate}, Crossref has only the DOI"
            continue
        record = _preprint_record(work, parsed)
        reading = _reading(parsed, record)
        if not fits_title(reading, record):
            reason = f'it cites a preprint, and Crossref has "{record["title"]}" under {candidate}'
            continue
        if not parsed.doi and build_comparison(reading, record)["journal"] is False:
            reason = f"it cites a preprint, and the one of this article that Crossref lists is on {record['journal']}"
            continue
        # Without a cited DOI the article itself lists this preprint.
        published = related_dois(work, "is-preprint-of") or ([] if parsed.doi else [article_doi])
        return CitedPreprint(record, reading, published_as=tuple(published), work=work)
    return without_preprint(parsed, article, reason)


async def preprint_of_doi(parsed: ParsedReference, crossref: CrossrefTitleSearch) -> CitedPreprint | None:
    """The preprint that an entry cites by its DOI alone; ``None`` for a DOI or a cited journal of anything else."""
    work = await crossref.get_work(parsed.doi)
    if not work or not is_preprint_work(work):
        return None
    record = _preprint_record(work, parsed)
    reading = _reading(parsed, record)
    if not fits_title(reading, record) or build_comparison(reading, record)["journal"] is False:
        return None
    return CitedPreprint(record, reading, published_as=tuple(related_dois(work, "is-preprint-of")), work=work)


def _preprint_record(work: dict[str, Any], parsed: ParsedReference) -> dict[str, Any]:
    """Crossref's record, with the number in its DOI as the page: ``bioRxiv 2018:303255`` is PubMed's own form."""
    record = crossref_record(work)
    # ``Preprints 2023, 2023050060`` for ``10.20944/preprints202305.0060.v1``
    number = _MARK_RE.sub("", _VERSION_RE.sub("", record["doi"].casefold()))
    first_page = _MARK_RE.sub("", parsed.first_page.casefold())
    return record | {
        "first_version": True,
        "pages": parsed.first_page if first_page and number.endswith(first_page) else "",
    }


def _reading(parsed: ParsedReference, record: dict[str, Any]) -> ParsedReference:
    """The entry read against the preprint, without the number in its DOI."""
    reading, doi = read_against(parsed, record), record["doi"].casefold()
    words = _WORD_RE.findall(_FULL_NAME_RE.sub("", reading.unread.casefold()))
    unread = "" if all(word == "doi" or word in doi for word in words) else reading.unread
    issue, page = reading.issue, reading.first_page
    if f"{issue}/{reading.year}" in parsed.bibliography:
        # ``JMIR Preprints. 04/03/2024:58058``
        issue = ""
    if doi.partition("/")[2] in parsed.bibliography.casefold() and not record["pages"]:
        # ``Research Square 2021:rs.3.rs-784784/v1``: the DOI again, and no place in a journal.
        issue, page = ("" if number.casefold() in _MARK_RE.split(doi) else number for number in (issue, page))
    return replace(reading, unread=unread, issue=issue, first_page=page)


__all__ = [
    "NO_ANSWER",
    "CitedPreprint",
    "cited_preprint",
    "cites_preprint",
    "has_other_doi",
    "preprint_of_doi",
    "without_preprint",
]
