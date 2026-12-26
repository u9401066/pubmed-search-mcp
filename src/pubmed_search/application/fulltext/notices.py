"""What PubMed knows about the standing of an article that was read: retractions, corrections and what they changed.

Design:
    The text of an article does not say that it was corrected or retracted later; its PubMed record names the
    notices, and the notices' own words say what changed. Only those words are given: nothing is concluded
    from them. A notice whose text cannot be read, or that is about several articles, so that its words can
    be about another one, is named with the place to read it.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from pubmed_search.application.integrity_report import integrity_text, pubmed_integrity
from pubmed_search.application.records import (
    Reading,
    failure_reason,
    labelled_abstract,
    read_articles,
    resolve_pmids,
)
from pubmed_search.domain.services.publication_integrity import STATUS_SEVERITY, STATUS_UPDATED
from pubmed_search.domain.services.sentences import sentence_spans
from pubmed_search.shared.article_identity import doi_resolver_url, plain_title
from pubmed_search.shared.exceptions import PubMedSearchError

from .explain import version_note
from .service import FulltextRequest, FulltextServiceResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from pubmed_search.application.records import RecordSource
    from pubmed_search.domain.value_objects.article_identifiers import ArticleIdentifier

    from .service import FulltextService

logger = logging.getLogger(__name__)

#: Pauses before PubMed is asked again; one failed request must not lose the status of an article.
_RETRY_PAUSES = (0.5, 2.0)
#: How long the status of one article, and the text of its notices, may take.
_STATUS_SECONDS = 15.0
_NOTICE_SECONDS = 10.0
#: So many notices of an article are read, retractions first; the others are named as not read.
_READ_NOTICES = 2

#: PubMed's links from a notice to the article that it is about.
_ABOUT_LINK_RE = re.compile(r"(?:erratum|expressionofconcern)for|(?:partial)?retractionof", re.IGNORECASE)
#: Of a notice this much is quoted; it can be read whole by its own PMID.
_STATEMENT_CHARS = 300
#: A longer one can be the whole article published again, so only a start that names an error counts.
_LONGEST_NOTICE = 3_000
_NAMES_ERROR_RE = re.compile(
    r"\b(?:errors?|mistakes?|incorrect\w*|erroneous\w*|corrections?|requir\w+ correct\w*)\b", re.IGNORECASE
)
#: As many words are a heading ("Text Correction"), not a sentence.
_HEADING_WORDS = 3
#: What names the article a notice belongs to: PubMed's own line, and a citation up to its DOI.
_CITED_ARTICLE_RE = re.compile(
    r"""\[this\s+(?:corrects|retracts|amends|updates)\b[^\]]*\]\.?
    | ^\W*(?:this\s+is\s+an?\s+)?(?:correction|corrigendum|erratum|retraction|expression\s+of\s+concern)\s+
      (?:to|for|of|regarding)\b[^\n]*?\b10\.\d{4,9}/\S+""",
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)
#: Sentences that only name that article, or its publication history.
_NO_STATEMENT_RE = re.compile(
    r"""^\W*(?:
        \W*this\s+(?:corrects|retracts|amends|updates|article\s+(?:corrects|retracts))\b
        | (?:(?:publisher|author)\W*s?\s+)?(?:corrections?|corrigendum|erratum|retraction(?:\s+note)?)\s*(?:to|for)?\s*[:.]
        | (?:correction|corrigendum|erratum|retraction(?:\s+note)?)\s+(?:to|for|of)\b(?!.*\b(?:was|were|is|are|has|have)\b)
        | (?:https?://|doi\b|10\.\d{4})
    )""",
    re.IGNORECASE | re.VERBOSE,
)
#: PubMed's stand-in for a text that it does not have ("There were errors in the original publication [...].").
_CUT_TEXT = "[...]"
#: A quotation after which the notice goes on: cut, or it speaks of a table or figure, of which only words are quoted.
_GOES_ON_RE = re.compile(r"^\.\.\. |(?:\.\.\.|:)$|\b(?:tables?|figures?|figs?\.?\s*\d+)\b", re.IGNORECASE)
_APOLOGY_RE = re.compile(
    r"\W*(?:we|the\s+(?:\w+\s+)?(?:authors?|editors?|publisher|journal))\s+(?:\w+\s+)?apologi[sz]e", re.IGNORECASE
)
_SAYS_WHAT_RE = re.compile(
    r"\b(?:errors?|incorrect\w*|correct(?:ed|ion|ions|ly|s)?|wrong\w*|mistake\w*|mis\w+ed|omi(?:tted|ssion)|missing|inadvertent\w*|"
    r"erroneous\w*|should|instead|replaced?|updated?|revis\w+|retract\w*|withdraw\w*|concerns?|amended|added|removed|changed?)\b",
    re.IGNORECASE,
)


def notice_statement(text: str) -> str:
    """The sentences of a notice's *text* that say what was wrong, shortened; empty when none does.

    ``...`` stands for prose that is left out, before the quoted words or after them.
    """
    if _CUT_TEXT in text:
        return ""
    text = _CITED_ARTICLE_RE.sub("", text)
    says_what = _SAYS_WHAT_RE
    if len(text) > _LONGEST_NOTICE:
        text, says_what = text[:_LONGEST_NOTICE], _NAMES_ERROR_RE
    found: list[str] = []
    left_out = ""
    for paragraph in re.split(r"\n+", text):
        sentences = [" ".join(paragraph[start:end].split()) for start, end in sentence_spans(paragraph)]
        prose = [text for text in sentences if not _NO_STATEMENT_RE.match(text) and len(text.split()) > _HEADING_WORDS]
        if found or any(says_what.search(text) and not _APOLOGY_RE.match(text) for text in prose):
            found += prose
        elif prose:
            left_out = "... "
        if sum(map(len, found)) > _STATEMENT_CHARS:
            break
    if not found:
        return ""
    statement = left_out + " ".join(found)
    if len(statement) <= _STATEMENT_CHARS:
        return statement
    return statement[:_STATEMENT_CHARS].rpartition(" ")[0] + "..."


@dataclass(frozen=True)
class RecordStatus:
    """What PubMed says about an article."""

    record: Mapping[str, Any]
    """The PubMed record; empty when there is none or it could not be read."""
    notice: str = ""
    """Every retraction, concern and correction with what it says, or why that is not known."""
    checked: bool = True
    version: str = ""
    """That the text read is not the version of the record."""


async def retrieve_with_status(
    retrieval: Awaitable[FulltextServiceResult],
    source: RecordSource,
    service: FulltextService,
    identifier: ArticleIdentifier,
) -> tuple[FulltextServiceResult, RecordStatus]:
    """The *retrieval* of the article *identifier*, and what PubMed says about it, also when there is no text.

    Both are read at once where the PMID is known. *service* reads the text of the notices.
    """
    read_text = partial(_text_of, service)
    status = (
        asyncio.create_task(read_status(source, identifier.value, read_text)) if identifier.kind == "pmid" else None
    )
    try:
        result = await retrieval
        if status is None:
            if result.pmid is None:
                # A PMCID or DOI was read without its PMID, under which PubMed lists retractions.
                try:
                    result.pmid = next(iter((await resolve_pmids(source, [identifier.value])).pmids), None)
                except PubMedSearchError as exc:
                    return result, _not_checked(failure_reason(exc))
            if result.pmid is None:
                return result, RecordStatus({}, "retraction status unknown: no PubMed record found")
            status = asyncio.create_task(read_status(source, result.pmid, read_text))
        found = await status
    finally:
        if status is not None:
            status.cancel()
    return result, replace(found, version=version_note(result.title, found.record) if found.record else "")


async def abstract_with_status(
    source: RecordSource, service: FulltextService, identifier: ArticleIdentifier
) -> tuple[FulltextServiceResult, RecordStatus] | None:
    """What PubMed has of the article *identifier*, its abstract if any, without asking any source for the full text.

    ``None`` when no record was read, or when PubMed has the abstract in another language only: the article may
    hold it.
    """
    try:
        pmid = next(iter((await resolve_pmids(source, [identifier.value])).pmids), None)
    except PubMedSearchError:
        return None
    if pmid is None:
        return None
    status = await read_status(source, pmid, partial(_text_of, service))
    record = status.record
    abstract = labelled_abstract(record)
    if not record or (not abstract and record.get("other_abstracts")):
        return None
    return (
        FulltextServiceResult(
            pmid=pmid,
            pmcid=record.get("pmc_id") or None,
            doi=record.get("doi") or None,
            title=plain_title(record.get("title")).removesuffix(".") or None,
            abstract=abstract,
        ),
        status,
    )


async def _text_of(service: FulltextService, pmcid: str) -> str:
    """The prose of an article in PMC."""
    result = await service.retrieve(FulltextRequest(pmcid=pmcid, include_pdf_links=False))
    selection = result.section_selection
    if selection is None or not selection.body_available:
        return result.abstract or ""
    prose = (section for section in selection.outline if not section.is_table and section.path[0] != "Figures")
    return "\n".join(section.content for section in prose)


def _not_checked(reason: str) -> RecordStatus:
    return RecordStatus({}, f"retraction status not checked: PubMed did not answer ({reason})", checked=False)


async def read_status(
    source: RecordSource, pmid: str, read_text: Callable[[str], Awaitable[str]] | None = None
) -> RecordStatus:
    """What PubMed says about the article *pmid*, and in the words of its notices what they changed.

    Args:
        source: Reads PubMed records.
        pmid: The article.
        read_text: Gives the text of a PMCID, empty without one; for notices that PubMed has no abstract of.
    """
    try:
        reading = await asyncio.wait_for(_read_again(source, pmid), _STATUS_SECONDS)
    except asyncio.TimeoutError:
        reading = Reading(failed=[pmid], reason="timeout")
    if reading.failed:
        return _not_checked(reading.reason)
    record = reading.rows.get(pmid)
    if record is None:
        return RecordStatus({}, f"retraction status unknown: PubMed has no record of PMID {pmid}")
    report = pubmed_integrity(record)
    text = integrity_text(report)
    if report.get("is_notice"):
        about = _about(record)
        return RecordStatus(record, text + (f"; it is about PMID {', '.join(about)}" if about else ""))
    notices = [
        notice
        for notice in report["notices"]
        if notice.get("pmid") and "version" not in notice and notice["status"] != STATUS_UPDATED
    ]
    # The most severe first: what a retraction says matters more than any correction before it.
    notices.sort(key=lambda notice: STATUS_SEVERITY.index(notice["status"]))
    linked = list(dict.fromkeys(notice["pmid"] for notice in notices))
    changes = await _statements(source, linked[:_READ_NOTICES], read_text)
    if unread := linked[_READ_NOTICES:]:
        changes.append(f"not read: notice{'s' if len(unread) > 1 else ''} {', '.join(unread)}")
    return RecordStatus(record, " | ".join([text, *changes]))


def _about(notice: Mapping[str, Any]) -> list[str]:
    """The articles that a *notice* is about."""
    links = notice.get("comments_corrections") or ()
    found = [
        str(link["pmid"]) for link in links if link.get("pmid") and _ABOUT_LINK_RE.fullmatch(str(link["ref_type"]))
    ]
    return list(dict.fromkeys(found))


async def _articles_of(source: RecordSource, notice: Mapping[str, Any]) -> int:
    """How many articles a *notice* is about.

    A retraction can also withdraw the expression of concern before it (PMID 42186337); that is no other article.
    """
    linked = _about(notice)
    if len(linked) < 2:
        return len(linked)
    records = (await _read_notices(source, linked)).rows
    return sum(not (pmid in records and pubmed_integrity(records[pmid]).get("is_notice")) for pmid in linked)


async def _read_again(source: RecordSource, pmid: str) -> Reading:
    """The record, asked for again after a failure."""
    for pause in (*_RETRY_PAUSES, None):
        try:
            reading = await read_articles(source, [pmid])
        except PubMedSearchError as exc:
            reading = Reading(failed=[pmid], reason=failure_reason(exc))
        if not reading.failed or pause is None:
            break
        await asyncio.sleep(pause)
    return reading


async def _statements(
    source: RecordSource, pmids: list[str], read_text: Callable[[str], Awaitable[str]] | None
) -> list[str]:
    """Of each notice what it says, or where that can be read."""
    if not pmids:
        return []
    reading = await _read_notices(source, pmids)

    async def statement(pmid: str) -> str:
        record = reading.rows.get(pmid, {})
        articles = await _articles_of(source, record)
        found = notice_statement(str(record.get("abstract") or "")) if articles < 2 else ""
        if not found and articles < 2 and record.get("pmc_id") and read_text is not None:
            try:
                found = notice_statement(await asyncio.wait_for(read_text(str(record["pmc_id"])), _NOTICE_SECONDS))
            except Exception as exc:
                logger.warning("Reading a notice failed (%s)", type(exc).__name__)
        if found:
            rest = _rest_of(pmid, record) if _GOES_ON_RE.search(found) else ""
            return f'notice {pmid} says: "{found}"{rest}'
        doi = str(record.get("doi") or "")
        place = f"PMID {pmid}"
        if record.get("pmc_id"):
            place = f"https://pmc.ncbi.nlm.nih.gov/articles/{record['pmc_id']}/, or try PMID {pmid} alone"
        elif doi:
            place = doi_resolver_url(doi)
        title = notice_statement(plain_title(record.get("title")))
        facts = [f'titled "{title}"'] if title else []
        if articles > 1:
            facts.append(f"about {articles} articles")
        described = f" ({', '.join(facts)})" if facts else ""
        return f"what notice {pmid}{described} changed is not quoted; see {place}"

    return list(await asyncio.gather(*map(statement, pmids)))


def _rest_of(pmid: str, notice: Mapping[str, Any]) -> str:
    """Where a *notice* that is quoted in part, such as one with a corrected table, can be read whole."""
    if notice.get("pmc_id"):
        return f"; the whole notice is the full text of PMID {pmid}"
    return f"; the whole notice: {doi_resolver_url(str(notice['doi']))}" if notice.get("doi") else ""


def notices_to_read(records: Mapping[str, dict[str, Any]]) -> list[str]:
    """The PMIDs of the notices among *records* whose abstract is empty or only names the article, and that PMC has."""
    return [
        pmid
        for pmid, record in records.items()
        if record.get("pmc_id")
        and pubmed_integrity(record).get("is_notice")
        and not re.search(r"\w", _CITED_ARTICLE_RE.sub("", str(record.get("abstract") or "")))
    ]


async def _read_notices(source: RecordSource, pmids: list[str]) -> Reading:
    try:
        return await asyncio.wait_for(read_articles(source, pmids), _NOTICE_SECONDS)
    except (PubMedSearchError, asyncio.TimeoutError) as exc:
        return Reading(failed=pmids, reason=failure_reason(exc))


__all__ = [
    "RecordStatus",
    "abstract_with_status",
    "notice_statement",
    "notices_to_read",
    "read_status",
    "retrieve_with_status",
]
