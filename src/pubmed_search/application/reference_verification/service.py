"""Reference-list verification service.

Design goals:
    - Accept plain-text reference lists passed from an MCP client.
    - Reuse existing PubMed evidence paths first: explicit PMID, DOI search,
      ECitMatch, then year-tolerant title and author/journal/locator searches.
    - Return structured evidence instead of a black-box yes/no verdict,
      including field-level corrections when a real record was mis-cited and
      what stands at the cited place when no record was found.

This is intentionally the first-stage implementation for reference-list
verification only. It does not attempt to extract references from arbitrary
full manuscripts yet.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from pubmed_search.application.cochrane_versions import ReviewVersions
from pubmed_search.application.integrity_report import add_notice_titles, integrity_not_checked, pubmed_integrity
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.domain.services.publication_integrity import (
    STATUS_CORRECTED,
    STATUS_EXPRESSION_OF_CONCERN,
    STATUS_NONE_FOUND,
    STATUS_UPDATED,
    assess_integrity,
    pubmed_notice_subjects,
)
from pubmed_search.domain.value_objects.trial_numbers import trial_numbers
from pubmed_search.shared.article_identity import normalize_article_doi
from pubmed_search.shared.bounded_tasks import BoundedTaskSupervisor
from pubmed_search.shared.exceptions import PublicRequestError

from .authors import check_co_authors
from .locators import read_place
from .matching import (
    AMBIGUITY_SCORE_MARGIN,
    BOOK_LOOKUP_FAILED,
    BOOK_NEARLY_NAMED,
    BOOK_UNKNOWN,
    LAST_REVISION_ONLY,
    MIN_CORROBORATING_FIELDS,
    NEAR_YEAR_TOLERANCE,
    NO_PAGES,
    NOT_IN_CITATION,
    NOT_IN_CROSSREF,
    NOT_IN_RECORD,
    NOT_JUDGED,
    ONLY_THE_ARTICLE,
    SERIES_ONLY,
    IdentityEvidence,
    article_first_author,
    build_comparison,
    build_corrections,
    correction_blocker,
    fields_not_checked,
    fits_title,
    group_only_in_one_title,
    has_cited_title,
    has_exact_title,
    identity_evidence,
    is_common_title,
    is_journal_name,
    is_singled_out,
    lacks_only_the_year,
    leaves_version_open,
    may_be_another_journal,
    may_cite_online_year,
    omitted_subtitle,
    online_year,
    opens_with_cited_title,
    rests_on_weak_evidence,
    score_candidate,
    search_candidate_rejection,
    where_it_is,
    words_behind_cited_title,
    year_gap,
)
from .parsing import ParsedReference, as_article, as_chapter, fold_ascii, parse_reference_text
from .preprints import (
    NO_ANSWER,
    CitedPreprint,
    cited_preprint,
    cites_preprint,
    has_other_doi,
    preprint_of_doi,
    without_preprint,
)
from .queries import (
    alike_queries,
    author_clause_query,
    author_title_query,
    cited_journal_query,
    cited_place_query,
    clause_query,
    locator_query,
    metadata_query,
    place_query,
    raw_text_query,
    title_word_query,
)
from .readings import clauses, read_against, without_review_label
from .reference_list import ListedReference, cites_work, holds_several_works, listed_references, split_reference_list
from .unlinked_errata import add_unlinked_errata
from .unresolved import (
    broader_search,
    cited_place,
    closest_records,
    crossref_container,
    crossref_date,
    crossref_work,
    journals_named,
    names_of_other_journals,
    pending_follow_up,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

    from .unresolved import CrossrefTitleSearch

logger = logging.getLogger(__name__)

ReferenceStatus = Literal[
    "verified",
    "partial_match",
    "unresolved",
    "invalid_input",
    "source_unavailable",
    "not_checked",
]
ResolutionMethod = Literal[
    "pmid",
    "doi_search",
    "ecitmatch",
    "title_search",
    "metadata_search",
    "clause_search",
    "locator_search",
    "place_search",
    "text_search",
    "broad_search",
]

MAX_REFERENCE_TEXT_CHARS = 200_000
MAX_REFERENCE_TEXT_BYTES = 400_000
MAX_REFERENCE_CHARS = 4_000
MAX_REFERENCE_BYTES = 8_000
MAX_SOURCE_NAME_CHARS = 255
MAX_SOURCE_NAME_BYTES = 512
MAX_REFERENCES = 200
DEFAULT_MAX_CONCURRENCY = 8
# Crossref throttles anonymous clients that open more connections.
CROSSREF_CONCURRENCY = 2
# NCBI allows three requests a second; more slots would let retry queries overtake the cited places.
PUBMED_FOLLOW_UP_CONCURRENCY = 3
DEFAULT_TOTAL_TIMEOUT_SECONDS = 60.0
# The follow-up is optional evidence: a throttled source must not hold back finished verdicts.
FOLLOW_UP_TIMEOUT_SECONDS = 15.0
# Crossref names the book, the preprint or the online date of one accepted record; without an answer that is said.
BOOK_LOOKUP_TIMEOUT_SECONDS = 10.0
# Every list waits for the erratum search, which takes a second or two when nothing is wrong, and some for the lookup
# of a journal's name or of the versions of a Cochrane review.
LIST_SEARCH_SHARE = 1 / 3
LIST_SEARCH_MAX_SECONDS = 15.0
PUBLISHED_AS_FIELDS = ("pmid", "journal_abbrev", "year")
ONLINE_DATE_SOURCE = "Crossref online date"
PREPRINT_SOURCE = "Crossref preprint lookup"
CITED_DOI_SOURCE = "Crossref lookup of the cited DOI"
ERRATUM_SOURCE = "PubMed erratum search"
JOURNAL_SOURCE = "PubMed journal lookup"
VERSIONS_SOURCE = "PubMed search for versions of Cochrane reviews"
SEARCH_CANDIDATE_LIMIT = 10
DOI_CANDIDATES = 3
MAX_ALTERNATIVE_NOTES = 3
# Records of one journal that share the cited title: the parts of a series, or the issues of a yearly paper.
ALIKE_LIMIT = 50
SEVERAL_FIT = "several PubMed records match about equally well; confirm which one is intended"
ALIKE_SOURCE = "PubMed title search"
MORE_MAY_FIT = "other PubMed records may match as well, and they could not all be compared"
SEVERAL_REFERENCES = "This entry seems to hold more than one reference; put each on a line of its own"
UNREADABLE = "This entry could not be read because of an error in this program; check it by hand"
_T = TypeVar("_T")

_UNSAFE_SOURCE_NAME_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_UNSAFE_REFERENCE_TEXT_RE = re.compile(r"[\x00\u202a-\u202e\u2066-\u2069]")
_ECITMATCH_UNSAFE_RE = re.compile(r"[|\r\n\t]")

_STRATEGY_LABELS: dict[str, str] = {
    "pmid": "explicit PMID lookup",
    "doi_search": "DOI search",
    "ecitmatch": "NCBI citation match (ECitMatch)",
    "title_search": "title-word search without a year restriction",
    "metadata_search": "first-author + journal + volume/first-page search without a year restriction",
    "clause_search": "title-word search with a clause of the text and the first author or two of year, volume and first page",
    "locator_search": "first-author search with two of year, volume and first page",
    "place_search": "search with volume, first page and year alone",
    "text_search": "search with the words of the whole text in any field",
    "broad_search": "search with the main title words, the first author around the year, or the DOI that Crossref has",
}
_STRATEGY_REQUIREMENTS: dict[str, str] = {
    "ecitmatch": "needs a journal and year",
    "title_search": "needs a parsed title with at least two distinctive words",
    "metadata_search": "needs a first author, journal, and volume or first page",
}
# What each strategy matched by construction, in correction-withholding notes.
_LOOKUP_KEY_LABELS: dict[str, str] = {
    "pmid": "cited PMID",
    "doi_search": "cited DOI",
    "ecitmatch": "journal and year matched by ECitMatch",
    "title_search": "title words it was found by",
    "metadata_search": "first author, journal and volume/first page it was found by",
    "clause_search": "title words it was found by",
    "locator_search": "first author and two of year, volume and first page it was found by",
    "place_search": "year, volume and first page it was found by",
    "text_search": "words it was found by",
    "broad_search": "title words it was found by",
}


class ReferenceVerificationInputError(PublicRequestError):
    """Raised when a reference-verification request exceeds a hard boundary."""


@dataclass(frozen=True, slots=True)
class _SearchSelection:
    """Best accepted year-tolerant search hit plus context for review notes."""

    article: dict[str, Any] | None = None
    alternatives: tuple[dict[str, Any], ...] = ()
    ambiguous: bool = False
    #: Whether *article* has a title that many works share, and another first author and first page than the cited one.
    namesake: bool = False
    #: Whether the *alternatives* are all the records that agree with the text as well as *article* does.
    alike: bool = False
    rejected_article: dict[str, Any] | None = None
    rejected_reason: str = ""


@dataclass(frozen=True, slots=True)
class _IdentifierCheck:
    """A cited PMID/DOI whose PubMed record the other cited fields do not corroborate.

    The identifier is only the lookup key, so its own match proves nothing
    about the citation. When the record is another paper, the identifier is
    probably wrong (a typo or a fabricated reference).
    """

    method: Literal["pmid", "doi_search"]
    article: dict[str, Any]
    evidence: IdentityEvidence

    @property
    def field(self) -> Literal["pmid", "doi"]:
        """Cited identifier field that was looked up."""
        return "pmid" if self.method == "pmid" else "doi"

    @property
    def probably_wrong(self) -> bool:
        """Whether the record is a different paper from the cited one."""
        return self.evidence.different_work


@dataclass(frozen=True, slots=True)
class _ResolutionOutcome:
    """Internal resolution result that preserves upstream availability."""

    article: dict[str, Any] | None
    method: ResolutionMethod | None
    unavailable_sources: tuple[str, ...] = ()
    attempted: tuple[ResolutionMethod, ...] = ()
    skipped: tuple[ResolutionMethod, ...] = ()
    selection: _SearchSelection | None = None
    identifier_check: _IdentifierCheck | None = None
    #: The record at the cited place or identifier, when *article* is another one that has the cited title.
    displaced: dict[str, Any] | None = None
    #: A record that has the cited title, when too much else speaks for *article*.
    same_title: dict[str, Any] | None = None
    #: Why *article* may not be the cited work although no field speaks against it.
    doubt: str = ""
    #: The preprint that is cited, when *article* is a journal article of the same title.
    preprint: CitedPreprint | None = None


#: The reading and the outcome that a row was made of, by the index of the row.
_Judged = dict[int, tuple[ParsedReference, _ResolutionOutcome]]


def _with_cited_journal(article: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """Note whether the *names* of the journals that PubMed knows by a cited one are the record's or all another's."""
    container = article.get("container") or {}
    same = [is_journal_name(name, article) for name in names]
    if same == [True]:
        return article | {"container": {**container, "books": [], "journal": True}}
    if names and not any(same) and not (container.get("books") or container.get("failed")):
        return article | {"container": {**container, "journal": False}}
    return article


def _without_their_notices(parsed: ParsedReference, records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each record once, without the notices about others of them: an erratum often has the title of its paper.

    It is the cited work itself when its place or identifier is cited.
    """
    distinct = {str(item.get("pmid")): item for item in records}
    return [
        item
        for item in distinct.values()
        if distinct.keys().isdisjoint(pubmed_notice_subjects(item))
        or is_singled_out(build_comparison(read_against(parsed, item), item))
    ]


def _notice_at_place(parsed: ParsedReference, integrity: dict[str, Any]) -> dict[str, str]:
    """The notice about a work that stands at the cited volume and first page, by PubMed's citation of it.

    PubMed has no PMID for many older ones.
    """
    kinds = {STATUS_CORRECTED: "correction", STATUS_EXPRESSION_OF_CONCERN: "expression of concern"}
    for notice in integrity["notices"]:
        # "Lancet. 2023 Apr 15;401(10384):1266. doi: 10.1016/..."
        place = read_place(notice.get("citation", "").partition(" doi:")[0].rstrip(" .")).locator
        if (
            "version" not in notice
            and place.volume
            and (place.volume, place.first_page) == (parsed.volume, parsed.first_page)
        ):
            pmid = {"pmid": notice["pmid"]} if notice.get("pmid") else {}
            return {**pmid, "kind": kinds.get(notice["status"], "retraction notice")}
    return {}


def _differing_fields(comparison: dict[str, bool | None]) -> set[str]:
    """The cited fields that a record contradicts, but for the title and an identifier, which may be wrong for all."""
    return {field for field, agrees in comparison.items() if agrees is False} - {"title", "doi", "pmid"}


def _decided_by_place(
    parsed: ParsedReference, records: Iterable[dict[str, Any]], *, nearly: bool
) -> list[dict[str, Any]]:
    """The records with the cited title, or *nearly* so, volume and first page whose year at most is another one.

    It is empty while PubMed has no volume or page for one that contradicts no more: that may be the cited place.
    """
    standing: list[dict[str, Any]] = []
    for item in {str(record.get("pmid")): record for record in records}.values():
        reading = read_against(parsed, item)
        comparison = build_comparison(reading, item)
        if comparison["title"] is False and not (nearly and fits_title(reading, item)):
            continue
        if _differing_fields(comparison) <= {"year"}:
            if not (comparison["volume"] and comparison["first_page"]):
                return []
            standing.append(item)
    return standing


class ReferenceVerificationService:
    """Verify reference-list entries against PubMed evidence.

    The service uses existing infrastructure already present in the repository:
    explicit PMID lookup, DOI-based PubMed search, ECitMatch, then title and
    first-author/journal/locator searches that do not pin the cited year, so a
    real but mis-cited record can be found and its differing fields reported as
    corrections. Results are returned with field-level evidence rather than a
    binary pass/fail only.

    A row left unresolved is followed up once every verdict is known, under a
    short limit of its own, so the extra lookups never cost another row its
    check or the caller a long wait.

    Args:
        searcher: Existing LiteratureSearcher instance.
        crossref: Crossref title search for works PubMed does not index.
    """

    def __init__(
        self,
        searcher: LiteratureSearcher,
        *,
        crossref: CrossrefTitleSearch | None = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        total_timeout_seconds: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
        follow_up_timeout_seconds: float = FOLLOW_UP_TIMEOUT_SECONDS,
    ):
        if (
            isinstance(max_concurrency, bool)
            or not isinstance(max_concurrency, int)
            or not 1 <= max_concurrency <= MAX_REFERENCES
        ):
            raise ReferenceVerificationInputError(f"max_concurrency must be between 1 and {MAX_REFERENCES}")
        if (
            isinstance(total_timeout_seconds, bool)
            or not isinstance(total_timeout_seconds, (int, float))
            or not math.isfinite(total_timeout_seconds)
            or total_timeout_seconds <= 0
        ):
            raise ReferenceVerificationInputError("total_timeout_seconds must be finite and greater than zero")
        self._searcher = searcher
        self._crossref = crossref
        self._max_concurrency = max_concurrency
        self._total_timeout_seconds = total_timeout_seconds
        self._follow_up_timeout_seconds = follow_up_timeout_seconds
        self._task_supervisor = BoundedTaskSupervisor(max_pending=MAX_REFERENCES * 4)

    def extract_references(self, reference_text: str, *, limit: int = 100) -> list[str]:
        """Split a plain-text reference block into individual entries.

        Args:
            reference_text: Plain text containing one reference list.
            limit: Maximum number of extracted entries to return.

        Returns:
            List of reference entry strings, preserving original order.
        """
        self._validate_limit(limit)
        self._validate_reference_text(reference_text)
        entries = split_reference_list(reference_text)[:limit]
        self._validate_entries(entries)
        return entries

    def parse_reference(self, reference_text: str, *, index: int) -> ParsedReference:
        """Extract minimal verification fields from one reference entry.

        Args:
            reference_text: One reference string.
            index: 1-based position in the input list.

        Returns:
            ParsedReference containing heuristically extracted fields.
        """
        self._validate_reference_entry(reference_text, index=index)
        return without_review_label(parse_reference_text(reference_text, index=index))

    async def verify_reference_list(
        self,
        reference_text: str,
        *,
        source_name: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        """Verify a plain-text reference list.

        Args:
            reference_text: Plain text where each line or numbered block is one
                reference entry.
            source_name: Optional label such as a filename for reporting.
            limit: Maximum references to process in one call.

        Returns:
            Structured verification report with per-reference evidence.
        """
        self._validate_request(reference_text, source_name=source_name, limit=limit)
        entries = listed_references(reference_text)
        if len(entries) > limit:
            raise ReferenceVerificationInputError(f"reference_text contains more than max_references ({limit}) entries")
        return await self.verify_references(entries, source_name=source_name)

    def split_references(self, reference_text: str) -> list[ListedReference]:
        """Every valid entry of a plain-text list, however long the list is, with its number in the list.

        Raises:
            ReferenceVerificationInputError: An entry is too long or has forbidden characters.
        """
        entries = listed_references(reference_text)
        for position, entry in enumerate(entries, start=1):
            self._validate_reference_text_entry(entry.text, index=position)
        return entries

    async def verify_references(
        self, entries: Sequence[ListedReference | str], *, source_name: str = ""
    ) -> dict[str, Any]:
        """Verify up to :data:`MAX_REFERENCES` entries that are already separate.

        A row has the ``number`` that the list gives its entry, besides its position, the ``index``.
        """
        listed = [ListedReference(entry) if isinstance(entry, str) else entry for entry in entries]
        texts = [entry.text for entry in listed]
        if not texts:
            return {
                "success": False,
                "status": "invalid_input",
                "partial": False,
                "mode": "reference_list_verification",
                "source_name": source_name.strip(),
                "reference_count": 0,
                "assessed_count": 0,
                "not_assessed_count": 0,
                "timed_out": False,
                "degraded_sources": [],
                "summary": {
                    "verified": 0,
                    "partial_match": 0,
                    "unresolved": 0,
                    "invalid_input": 0,
                    "source_unavailable": 0,
                    "not_checked": 0,
                },
                "results": [],
                "error": "No reference entries found",
                "hint": "Provide one reference per line or a numbered reference list",
            }

        self._validate_entries(texts)

        parsed_entries = [self.parse_reference(entry, index=i) for i, entry in enumerate(texts, start=1)]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._total_timeout_seconds
        timed_out = False

        try:
            prefetched_citation_pmids = await self._await_owned(
                self._prefetch_citation_matches(parsed_entries),
                timeout=self._remaining_seconds(deadline),
            )
            prefetched_articles = await self._await_owned(
                self._prefetch_articles(
                    {
                        *{parsed.pmid for parsed in parsed_entries if parsed.pmid},
                        *{pmid for pmid in prefetched_citation_pmids.values() if pmid},
                    }
                ),
                timeout=self._remaining_seconds(deadline),
            )
        except asyncio.TimeoutError:
            prefetched_citation_pmids = {}
            prefetched_articles = {}
            timed_out = True

        results_by_index: dict[int, dict[str, Any]] = {}
        seen: dict[int, list[dict[str, Any]]] = {parsed.index: [] for parsed in parsed_entries}
        judged: _Judged = {}
        tasks: dict[asyncio.Future[Any], ParsedReference] = {}
        if not timed_out:
            semaphore = asyncio.Semaphore(self._max_concurrency)
            for parsed in parsed_entries:
                task = self._task_supervisor.schedule(
                    self._verify_with_semaphore(
                        parsed,
                        semaphore=semaphore,
                        prefetched_citation_pmid=prefetched_citation_pmids.get(parsed.index),
                        article_cache=prefetched_articles,
                        seen=seen[parsed.index],
                        judged=judged,
                    )
                )
                if task is None:
                    results_by_index[parsed.index] = self._not_checked_row(
                        parsed, reason="Verification task capacity was exhausted"
                    )
                else:
                    tasks[task] = parsed

            try:
                done, pending = (
                    await asyncio.wait(tasks, timeout=max(0.0, deadline - loop.time())) if tasks else (set(), set())
                )
                timed_out = bool(pending)
                for task in done:
                    parsed = tasks[task]
                    if task.cancelled():
                        results_by_index[parsed.index] = self._source_unavailable_row(
                            parsed, _ResolutionOutcome(None, None, ("PubMed verification",))
                        )
                        continue
                    try:
                        results_by_index[parsed.index] = task.result()
                    except Exception:
                        # The lookups report a source that fails themselves, so no source is to blame here.
                        logger.exception("Reference %s could not be checked", parsed.index)
                        results_by_index[parsed.index] = self._recordless_row(parsed, "not_checked", [UNREADABLE])
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                # The shared supervisor retains and reaps cancellation-resistant work.
                await asyncio.sleep(0)

        for parsed in parsed_entries:
            if parsed.index not in results_by_index:
                results_by_index[parsed.index] = self._not_checked_row(
                    parsed,
                    reason="The reference-list verification time budget was exhausted",
                )

        results = [results_by_index[index] for index in sorted(results_by_index)]
        await self._follow_up(parsed_entries, results, seen, judged, deadline=deadline)
        # A row that the broader search finds is written anew.
        for entry, row in zip(listed, results, strict=True):
            if entry.number:
                row["number"] = entry.number
        summary = {
            status: sum(1 for row in results if row["status"] == status)
            for status in (
                "verified",
                "partial_match",
                "unresolved",
                "invalid_input",
                "source_unavailable",
                "not_checked",
            )
        }
        degraded_sources = sorted(
            {
                source
                for row in results
                for item in [*(row.get("source_errors") or []), *(row.get("source_warnings") or [])]
                if isinstance(item, dict)
                for source in [str(item.get("source", ""))]
                if source
            }
        )
        unavailable_count = summary["source_unavailable"] + summary["not_checked"]
        assessed_count = len(results) - unavailable_count
        is_partial = bool(unavailable_count or degraded_sources)
        report_status = "ok"
        if assessed_count == 0:
            report_status = "timeout" if timed_out else "source_unavailable"
        if is_partial and (assessed_count or not (timed_out or summary["source_unavailable"])):
            report_status = "partial"
        integrity_alerts = [
            {"index": row["index"], **self._flagged_work(row), "status": row["integrity"]["status"]}
            for row in results
            if row["integrity"]["caution"] or row["integrity"]["status"] == STATUS_CORRECTED
        ]
        return {
            "success": assessed_count > 0,
            "status": report_status,
            "partial": is_partial,
            "mode": "reference_list_verification",
            "source_name": source_name.strip(),
            "reference_count": len(results),
            "assessed_count": assessed_count,
            "not_assessed_count": unavailable_count,
            "timed_out": timed_out,
            "degraded_sources": degraded_sources,
            "summary": summary,
            "integrity_alerts": integrity_alerts,
            "results": results,
            "next_steps": [
                "Report integrity_alerts (retractions, expressions of concern, errata) to the user first",
                "Apply a row's corrections only after confirming matched_article is the intended work",
                "Retry source_unavailable and not_checked rows before treating them as unresolved",
                "An unresolved row is not proof of fabrication: read its cited_place and crossref evidence",
            ],
        }

    async def verify_reference(self, reference_text: str, *, index: int) -> dict[str, Any]:
        """Verify one parsed reference entry against PubMed evidence.

        Args:
            reference_text: One reference string.
            index: 1-based position in the input list.

        Returns:
            Structured row describing parsed fields, evidence, and match status.
        """
        self._validate_reference_entry(reference_text, index=index)
        parsed = self.parse_reference(reference_text, index=index)
        deadline = asyncio.get_running_loop().time() + self._total_timeout_seconds
        seen: list[dict[str, Any]] = []
        judged: _Judged = {}
        try:
            row = await self._await_owned(
                self._verify_parsed_reference(parsed, seen=seen, judged=judged),
                timeout=self._total_timeout_seconds,
            )
            await self._follow_up([parsed], [row], {parsed.index: seen}, judged, deadline=deadline)
            return row
        except asyncio.TimeoutError:
            return self._not_checked_row(
                parsed,
                reason="The reference verification time budget was exhausted",
            )

    async def _follow_up(
        self,
        parsed_entries: list[ParsedReference],
        results: list[dict[str, Any]],
        seen: dict[int, list[dict[str, Any]]],
        judged: _Judged,
        *,
        deadline: float,
    ) -> None:
        """Investigate unresolved rows and name integrity notices within the follow-up limit.

        ``seen`` holds the records that the searches for each reference returned, ``judged`` what each row was made of.
        """
        loop = asyncio.get_running_loop()
        follow_up_deadline = min(deadline, loop.time() + self._follow_up_timeout_seconds)
        pubmed_slots = asyncio.Semaphore(PUBMED_FOLLOW_UP_CONCURRENCY)
        crossref_slots = asyncio.Semaphore(CROSSREF_CONCURRENCY)

        answers: dict[tuple[int, str], dict[str, Any]] = {}

        async def look_up(
            key: str,
            slots: asyncio.Semaphore,
            lookup: Callable[..., Awaitable[Any]],
            parsed: ParsedReference,
            source: Any,
        ) -> None:
            async with slots:
                answers[parsed.index, key] = answer = await lookup(parsed, source)
            if key == "crossref" and "work" in answer:
                async with pubmed_slots:
                    answer["record"] = await self._record_of_doi(answer["work"]["doi"])
                    if published := answer.get("published_as"):
                        # Only a lead: when it cannot be looked up, its DOI stays.
                        with contextlib.suppress(Exception):
                            article = await self._record_of_doi(published["doi"])
                            published |= {key: str(article[key]) for key in PUBLISHED_AS_FIELDS if article.get(key)}

        tasks: list[asyncio.Future[Any]] = []
        unresolved = [pair for pair in zip(parsed_entries, results, strict=True) if pair[1]["status"] == "unresolved"]
        for _parsed, row in unresolved:
            row.update(pending_follow_up("no answer within the time limit; verify this reference on its own"))
        # The slots are first come, first served: every row's cited place goes before any broader search.
        for key, slots, lookup, source in (
            ("cited_place", pubmed_slots, cited_place, self._search),
            ("crossref", crossref_slots, crossref_work, self._crossref),
            ("broader_search", pubmed_slots, broader_search, self._search),
        ):
            for parsed, _row in unresolved:
                if (task := self._task_supervisor.schedule(look_up(key, slots, lookup, parsed, source))) is not None:
                    tasks.append(task)
        if tasks:
            try:
                await asyncio.wait(tasks, timeout=max(0.0, follow_up_deadline - loop.time()))
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.sleep(0)
        for parsed, row in unresolved:
            if crossref := answers.get((parsed.index, "crossref")):
                record = crossref.pop("record", None)
                if "work" in crossref and record is None:
                    self._warn(row, "PubMed DOI search")
                elif record:
                    crossref["work"]["pmid"] = str(record["pmid"])
                    seen[parsed.index].append(record)
                if crossref.pop("as_chapter", False) and crossref["status"] == "found":
                    row["parsed_reference"] = as_chapter(parsed).to_dict()
            if broader := answers.get((parsed.index, "broader_search")):
                row["retry_queries"] = broader["queries"]
                seen[parsed.index] += broader["records"]
                if broader["failed"]:
                    self._warn(row, "PubMed broader search")
                elif broader["searched"]:
                    row["attempted_strategies"].append("broad_search")
            found = await self._found_by_broader_search(parsed, row, seen[parsed.index], judged, deadline=deadline)
            if found is not None:
                warnings = {"source_warnings": row["source_warnings"]} if row.get("source_warnings") else {}
                row.clear()
                row.update(found | warnings)
                continue
            for key in ("cited_place", "crossref"):
                if evidence := answers.get((parsed.index, key)):
                    self._add_evidence(row, key, evidence)
            place = row["cited_place"]
            at_place = {item["pmid"] for key in ("starts_here", "without_letter") for item in place.get(key, [])}
            others = [article for article in seen[parsed.index] if str(article.get("pmid")) not in at_place]
            if closest := closest_records(parsed, others, few=broader["few"] if broader else ()):
                row["closest_records"] = closest

        reviews = await self._look_up_names_and_versions(results, judged, deadline=deadline)
        reports = [row["integrity"] for row in results]
        reports += [row["preprint"]["article_integrity"] for row in results if self._cites_other_work(row)]
        await self._name_notices(reports, timeout=self._remaining_seconds(deadline), reviews=reviews)
        # Last, because a request that hangs also holds up those after it.
        await self._add_unlinked_errata(results, deadline=deadline)

    async def _look_up_names_and_versions(
        self, results: list[dict[str, Any]], judged: _Judged, *, deadline: float
    ) -> ReviewVersions:
        """Judge anew what names another journal, and link outdated Cochrane reviews to their newest version.

        One search each asks for the whole list, and only when it has such a name or review. Without an answer in time
        the verdicts stand, and the source is named.
        """
        found: dict[int, dict[str, Any]] = {}
        cited: dict[int, tuple[str, str]] = {}
        for row in results:
            parsed, outcome = judged.get(row["index"], (None, None))
            if not (parsed and outcome and outcome.article and row["matched_article"]) or outcome.preprint:
                continue
            found[row["index"]] = article = outcome.article
            reading = read_against(parsed, article)
            is_settled = row["comparison"]["journal"] and "corrections_withheld_reason" not in row
            if is_settled and not reading.book and may_be_another_journal(reading.journal, article):
                cited[row["index"]] = reading.journal, str(article["pmid"])
        reviews = ReviewVersions()
        timeout = self._list_search_seconds(deadline)
        others, failure = await asyncio.gather(
            self._await_owned(names_of_other_journals(cited.values(), self._search), timeout=timeout),
            self._await_owned(reviews.read(found.values(), self._search), timeout=timeout),
            return_exceptions=True,
        )
        for problem in (others, failure):
            if isinstance(problem, BaseException):
                logger.warning("Journals or versions of reviews could not be looked up (%s)", type(problem).__name__)
        for row in results:
            if (index := row["index"]) not in found:
                continue
            article = found[index]
            if index in cited and isinstance(others, BaseException):
                self._warn(row, JOURNAL_SOURCE)
            elif not isinstance(others, BaseException) and cited.get(index) in others:
                self._judge_anew(row, *judged[index])
            if reviews.unread(article):
                self._warn(row, VERSIONS_SOURCE)
            elif (linked := reviews.linked(article)) is not article:
                row["integrity"] = pubmed_integrity(linked)
        return reviews

    def _judge_anew(self, row: dict[str, Any], parsed: ParsedReference, outcome: _ResolutionOutcome) -> None:
        """Compare a reference again whose journal is another one than that of its record.

        No other record is looked for: a slow search would take back the verdict on this one.
        """
        article = cast("dict[str, Any]", outcome.article)
        container = {**(article.get("container") or {}), "other_journal": True}
        outcome = replace(outcome, article=article | {"container": container})
        kept = {key: row[key] for key in ("identifier_assessment", "source_warnings") if key in row}
        fresh = self._assessed_row(parsed, outcome)
        warnings = [*kept.get("source_warnings", []), *fresh.get("source_warnings", [])]
        row.clear()
        row.update(fresh | kept)
        if warnings:
            row["source_warnings"] = list({item["source"]: item for item in warnings}.values())

    def _list_search_seconds(self, deadline: float) -> float:
        """How long the verdicts may wait for one search about the whole list."""
        limit = min(self._follow_up_timeout_seconds * LIST_SEARCH_SHARE, LIST_SEARCH_MAX_SECONDS)
        return min(limit, self._remaining_seconds(deadline))

    async def _name_notices(
        self, reports: list[dict[str, Any]], *, timeout: float, reviews: ReviewVersions | None = None
    ) -> None:
        if reports := [report for report in reports if report["notices"]]:
            named = add_notice_titles(reports, self._searcher.fetch_details, reviews)
            with contextlib.suppress(asyncio.TimeoutError):
                await self._await_owned(named, timeout=timeout)

    @staticmethod
    def _cites_other_work(row: dict[str, Any]) -> bool:
        """Whether a preprint is cited that Crossref links to another publication than the article in PubMed."""
        return "article_integrity" in row.get("preprint", {})

    async def _add_unlinked_errata(self, results: list[dict[str, Any]], *, deadline: float) -> None:
        """Look for errata of the works that PubMed shows no notice for but a newer version, and disclose a failed search."""
        rows = [
            row
            for row in results
            if row["matched_article"]
            and row["integrity"]["status"] in {STATUS_NONE_FOUND, STATUS_UPDATED}
            and not row["integrity"].get("is_notice")
            and not self._cites_other_work(row)
        ]
        if not rows:
            return
        errata: dict[str, list[str]] = {}
        try:
            await self._await_owned(
                add_unlinked_errata(errata, [row["matched_article"] for row in rows], self._search),
                timeout=self._list_search_seconds(deadline),
            )
        except Exception as exc:
            logger.warning("Errata without a link could not be searched (%s)", type(exc).__name__)
            for row in rows:
                self._warn(row, ERRATUM_SOURCE)
        found = [
            self._with_errata(row, errata[pmid])
            for row in rows
            if (pmid := str(row["matched_article"]["pmid"])) in errata
        ]
        await self._name_notices(found, timeout=self._list_search_seconds(deadline))

    @staticmethod
    def _with_errata(row: dict[str, Any], pmids: list[str]) -> dict[str, Any]:
        """Put the errata before the notices of *row*, and return the report on them alone."""
        known = row["integrity"]
        errata = pubmed_integrity({"comments_corrections": [{"ref_type": "ErratumIn", "pmid": pmid} for pmid in pmids]})
        row["integrity"] = errata | {
            "notices": [*errata["notices"], *known["notices"]],
            "checked_sources": known["checked_sources"],
            "marks": [*errata["marks"], *known.get("marks", [])],
        }
        return errata

    @staticmethod
    def _flagged_work(row: dict[str, Any]) -> dict[str, str]:
        """What a notice is about: the preprint that is cited, when Crossref has it there, and not its journal article."""
        preprint = row.get("preprint") or {}
        if preprint.get("integrity") == row["integrity"]["status"]:
            return {"pmid": "", "doi": preprint["doi"]}
        return {"pmid": (row.get("matched_article") or {}).get("pmid", "")}

    @staticmethod
    def _warn(row: dict[str, Any], source: str) -> None:
        row.setdefault("source_warnings", []).append({"source": source, "error": "upstream source unavailable"})

    def _add_evidence(self, row: dict[str, Any], key: str, evidence: Any) -> None:
        """Merge one follow-up lookup into its unresolved row, disclosing a failed one."""
        row[key] = evidence
        if evidence["status"] == "unavailable":
            self._warn(row, "Crossref title search" if key == "crossref" else "PubMed cited-place search")
        elif evidence["status"] == "found":
            row["integrity"] = evidence.pop("integrity")

    async def _found_by_broader_search(
        self,
        parsed: ParsedReference,
        row: dict[str, Any],
        records: list[dict[str, Any]],
        judged: _Judged,
        *,
        deadline: float,
    ) -> dict[str, Any] | None:
        """The row of a reference whose work only a broader search has found, or ``None``."""
        # Two searches may have returned the same record, which is no rival of itself.
        distinct = {str(record.get("pmid")): record for record in records}
        selection = self._select_search_candidate(parsed, list(distinct.values()))
        if selection.article is None:
            return None
        attempted = tuple(row["attempted_strategies"])
        outcome = _ResolutionOutcome(selection.article, "broad_search", attempted=attempted, selection=selection)
        outcome = await self._among_alike(parsed, outcome, records, deadline=deadline)
        outcome = await self._with_container(parsed, outcome, deadline=deadline)
        if (article := outcome.article) is None:
            return None
        if (doubted := row.get("identifier_assessment")) is None:
            outcome = await self._with_crossref_evidence(parsed, outcome, deadline=deadline)
            judged[parsed.index] = parsed, outcome
            return self._assessed_row(parsed, outcome)
        reading = read_against(parsed, article)
        comparison = build_comparison(reading, article)
        evidence = identity_evidence(reading, article, comparison, method="broad_search")
        if correction_blocker(reading, article, comparison, evidence=evidence) is not None:
            return None
        judged[parsed.index] = parsed, outcome
        replaced = doubted | {"replaced_by_pmid": str(article.get("pmid") or "")}
        return self._assessed_row(parsed, outcome) | {"identifier_assessment": replaced}

    async def _record_of_doi(self, doi: str) -> dict[str, Any]:
        """The PubMed record of the work that Crossref has; empty when there is none."""
        page = await self._search(f'"{doi}"[AID]', DOI_CANDIDATES) if doi else None
        wanted = normalize_article_doi(doi)
        return (
            next((item for item in page.items if normalize_article_doi(item.get("doi")) == wanted), {}) if page else {}
        )

    async def _search(self, query: str, limit: int) -> SourceSearchPage[dict[str, Any]]:
        """Run one bounded PubMed search and reject malformed pages."""
        page = await self._searcher.search_page(query, limit=limit)
        self._validated_search_items(page)
        return page

    async def _await_owned(self, awaitable: Awaitable[_T], *, timeout: float) -> _T:
        """Bound the response deadline while retaining unfinished provider work."""
        task = self._task_supervisor.schedule(awaitable)
        if task is None:
            raise asyncio.TimeoutError("Verification task capacity was exhausted")
        try:
            done, _pending = await asyncio.wait({task}, timeout=max(0.0, timeout))
            if not done:
                raise asyncio.TimeoutError
            return cast("_T", task.result())
        finally:
            if not task.done():
                task.cancel()
                await asyncio.sleep(0)

    async def _verify_parsed_reference(
        self,
        parsed: ParsedReference,
        *,
        prefetched_citation_pmid: str | None = None,
        article_cache: dict[str, dict[str, Any]] | None = None,
        seen: list[dict[str, Any]] | None = None,
        judged: _Judged | None = None,
    ) -> dict[str, Any]:
        """Verify one parsed reference, optionally reusing batch-prefetched data.

        ``prefetched_citation_pmid`` is ``None`` when the batch ECitMatch did not
        cover this row, ``""`` when it ran without a match, or the matched PMID.
        The records that its searches return are added to ``seen``, and what the row was made of to ``judged``.
        """
        if not parsed.cleaned_text:
            return self._recordless_row(
                parsed, "invalid_input", ["Reference entry is empty after normalization"], review_required=False
            )

        seen = seen if seen is not None else []
        outcome = await self._resolve_reference(
            parsed, prefetched_citation_pmid=prefetched_citation_pmid, article_cache=article_cache, seen=seen
        )
        outcome = await self._with_container(parsed, await self._among_alike(parsed, outcome, seen))
        if outcome.article is None and parsed.chapter:
            # PubMed has no such article, and the text may cite a chapter, or the other way round.
            other = replace(as_article(parsed), journal="") if parsed.book else as_chapter(parsed)
            second = await self._resolve_reference(other, article_cache=article_cache, seen=seen)
            second = await self._with_container(other, await self._among_alike(other, second, seen))
            if second.article is not None:
                parsed, outcome = parsed if parsed.book else other, second
            else:
                outcome = replace(
                    outcome,
                    attempted=tuple(dict.fromkeys((*outcome.attempted, *second.attempted))),
                    unavailable_sources=(*outcome.unavailable_sources, *second.unavailable_sources),
                )
        if outcome.article is None and outcome.unavailable_sources:
            row = self._source_unavailable_row(parsed, outcome)
            if outcome.identifier_check is not None:
                row["notes"].insert(0, self._identifier_note(parsed, outcome))
                row["identifier_assessment"] = self._identifier_assessment(parsed, outcome)
            return row
        outcome = await self._with_crossref_evidence(parsed, outcome)
        if judged is not None:
            judged[parsed.index] = parsed, outcome
        return self._assessed_row(parsed, outcome)

    async def _among_alike(
        self,
        parsed: ParsedReference,
        outcome: _ResolutionOutcome,
        seen: list[dict[str, Any]],
        *,
        deadline: float | None = None,
    ) -> _ResolutionOutcome:
        """Look for other records that share the title, when they may agree with the text as well as the found one.

        A main title without its subtitle and an online year prove nothing while another part of the series or another
        issue has them too (:func:`rests_on_weak_evidence`), and an author, journal, year or volume that differs may be
        right for a namesake, the copy in another journal or another issue of a yearly paper. A record that agrees better
        is the cited work. Among equals, which one is meant stays open.

        A DOI, a PMID or the volume with the first page decides before all that: only the year of a yearly paper that
        stands at the cited place is wrong, although another issue has that year. The place excuses no other field, and
        counts for nothing while PubMed has none for a record that agrees as well: the versions of a Cochrane review
        share their page, and those before 2016 often have no volume. Those of one year may differ in the issue alone
        (:func:`leaves_version_open`), and then they are compared too.
        """
        if (article := outcome.article) is None:
            return outcome
        reading = read_against(parsed, article)
        comparison = build_comparison(reading, article)
        version_open = leaves_version_open(reading, article, comparison)
        settled = is_singled_out(comparison) and comparison["year"] is not False and not version_open
        if comparison["doi"] or comparison["pmid"] or settled:
            return outcome
        differs = bool(_differing_fields(comparison))
        placed = await self._at_cited_place(parsed, article, seen, deadline=deadline) if differs else []
        if placed is not None and len(placed) == 1:
            return self._settled_by_place(outcome, placed[0])
        weak = rests_on_weak_evidence(reading, article, comparison)
        wrong = [field for field in ("first_author", "journal", "year", "volume") if comparison[field] is False]
        # Nothing but the issue is open then, and a version of another year has a wrong field more.
        only_that_year = version_open and not (weak or wrong)
        weak = weak or version_open
        if not (weak or wrong or placed is None or pubmed_notice_subjects(article)):
            return outcome
        items, complete = ([], None) if placed is None else await self._alike(reading, article, deadline=deadline)
        seen += items
        attempted = tuple(dict.fromkeys((*outcome.attempted, "title_search")))
        failed = outcome.unavailable_sources if complete is not None else (*outcome.unavailable_sources, ALIKE_SOURCE)
        outcome = replace(outcome, attempted=attempted, unavailable_sources=failed)

        ranked: dict[tuple[int, bool], list[dict[str, Any]]] = {}
        exact: dict[int, list[dict[str, Any]]] = {}
        titled: list[dict[str, Any]] = []
        same = [item for item in seen if opens_with_cited_title(read_against(parsed, item), item)]
        for item in _without_their_notices(parsed, (*same, article)):
            other = read_against(parsed, item)
            compared = build_comparison(other, item)
            if only_that_year and compared["year"] is False:
                continue
            conflicts = sum(agree is False for field, agree in compared.items() if field != "title")
            # A year is cited wrongly more often than the first author.
            conflicts += compared["first_author"] is False
            has_title = compared["title"] is not False or lacks_only_the_year(other, item)
            is_weak = not has_title or rests_on_weak_evidence(other, item, compared)
            ranked.setdefault((conflicts, is_weak), []).append(item)
            if has_title:
                titled.append(item)
            if has_exact_title(other, item, compared):
                exact.setdefault(conflicts, []).append(item)
        (conflicts, best_is_weak), best = min(ranked.items(), key=lambda entry: entry[0])
        if not weak and article in best and not any(self._is_right_where(parsed, item, wrong) for item in best):
            return replace(outcome, doubt=MORE_MAY_FIT) if complete is None else outcome
        # What only opens with the cited words, ``Title in children``, raises a doubt and is no match of its own.
        first = [article] if article in best else []
        near = exact.get(conflicts + 1, [])
        chosen = next((item for item in (*first, *best, *near) if item in titled), article)
        # What has the whole title and one wrong field more, as the paper of another year, is no equal and only named.
        nearly = near if best_is_weak else ranked.get((conflicts, True), [])
        if chosen in exact.get(conflicts, []) and best_is_weak:
            nearly = [item for item in nearly if str(item.get("year")) == parsed.year]
        # The record found first is named too when it has the title, as the copy of a guideline in another journal.
        found_first = [article] if article in titled else []
        others = list({item["pmid"]: item for item in (*best, *nearly, *found_first)}.values())
        others = [item for item in others if item is not chosen]
        more_may_fit = (best_is_weak and not complete) or ((conflicts or version_open) and complete is None)
        # A wrong field and a title without its subtitle are no better than the whole title with one wrong field more.
        several = best != [chosen] or (best_is_weak and conflicts and nearly)
        doubt = SEVERAL_FIT if several else MORE_MAY_FIT if more_may_fit else ""
        if chosen is article and not others:
            return replace(outcome, doubt=doubt)
        return replace(
            outcome,
            article=chosen,
            method=outcome.method if chosen is article else "title_search",
            selection=_SearchSelection(article=chosen, alternatives=tuple(others), alike=True),
            doubt=doubt,
        )

    async def _at_cited_place(
        self, parsed: ParsedReference, article: dict[str, Any], seen: list[dict[str, Any]], *, deadline: float | None
    ) -> list[dict[str, Any]] | None:
        """The records at the cited volume and first page that only the year speaks against; ``None`` without an answer.

        A title that is nearly the cited one counts only while *article* has no better one. When *article* stands
        elsewhere, PubMed is asked for the place, or for the volume alone if no page is cited.
        """
        reading = read_against(parsed, article)
        comparison = build_comparison(reading, article)
        nearly = comparison["title"] is False
        is_there = all(comparison[field] or not getattr(parsed, field) for field in ("volume", "first_page"))

        query = None if is_there else cited_place_query(reading.title, parsed)
        if (placed := _decided_by_place(parsed, (*seen, article), nearly=nearly)) or query is None:
            return placed
        try:
            seen += (await self._search_until(query, deadline)).items
        except Exception:
            return None
        return _decided_by_place(parsed, (*seen, article), nearly=nearly)

    @staticmethod
    def _settled_by_place(outcome: _ResolutionOutcome, article: dict[str, Any]) -> _ResolutionOutcome:
        """The outcome with the one record that stands at the cited place, and the one found before named beside it."""
        if article is outcome.article:
            return outcome
        return replace(
            outcome,
            article=article,
            method="title_search",
            attempted=tuple(dict.fromkeys((*outcome.attempted, "title_search"))),
            selection=_SearchSelection(article=article, alternatives=(cast("dict[str, Any]", outcome.article),)),
            displaced=None,
            same_title=None,
        )

    async def _search_until(self, query: str, deadline: float | None) -> SourceSearchPage[dict[str, Any]]:
        search = self._search(query, ALIKE_LIMIT)
        if deadline is None:
            return await search
        return await self._await_owned(search, timeout=deadline - asyncio.get_running_loop().time())

    @staticmethod
    def _is_right_where(parsed: ParsedReference, article: dict[str, Any], wrong: list[str]) -> bool:
        """Whether a record agrees with a field that is *wrong* by another record."""
        comparison = build_comparison(read_against(parsed, article), article)
        return any(comparison[field] for field in wrong)

    async def _alike(
        self, reading: ParsedReference, article: dict[str, Any], *, deadline: float | None
    ) -> tuple[list[dict[str, Any]], bool | None]:
        """The records that share title, journal, year and first author with one, and whether these are all of them.

        A search that does not find the record itself, as in another journal or by the name of a group, says nothing
        about the others there; the next one is wider. ``None`` stands for a search that failed.
        """
        items: list[dict[str, Any]] = []
        complete = True
        for query in alike_queries(reading, article):
            try:
                page = await self._search_until(query, deadline)
            except Exception:
                return items, None
            items += page.items
            complete = complete and page.total is not None and page.total <= len(page.items)
            if any(item.get("pmid") == article.get("pmid") for item in page.items):
                return items, complete
        return items, False

    async def _with_container(
        self, parsed: ParsedReference, outcome: _ResolutionOutcome, *, deadline: float | None = None
    ) -> _ResolutionOutcome:
        """Look up what the record says nothing about: the book that Crossref has for it, and what the cited name is.

        PubMed names a series or a journal only. A name that no source has for the record leaves its journal open,
        unless PubMed knows it as a journal: then the entry cites an article, and in the right or in another journal.
        A search hit of another first author is the chapter only when the book is the cited one.
        Without a ``deadline`` the caller bounds the whole; after it, a lookup counts as failed and is not started.
        """
        clock = asyncio.get_running_loop().time

        async def in_time(lookup: Callable[[], Awaitable[_T]], seconds: float = math.inf) -> _T:
            if deadline is not None:
                seconds = min(seconds, deadline - clock())
            if seconds <= 0:
                raise asyncio.TimeoutError
            return await (lookup() if seconds == math.inf else self._await_owned(lookup(), timeout=seconds))

        article = outcome.article
        if article is None or not (book := (reading := read_against(parsed, article)).book):
            return outcome
        comparison = build_comparison(reading, article)
        if comparison["journal"] is not None:
            return outcome
        failed: list[str] = []
        doi = normalize_article_doi(article.get("doi") or "")
        if doi and (crossref := self._crossref) is not None:
            try:
                work = await in_time(lambda: crossref.get_work(doi), BOOK_LOOKUP_TIMEOUT_SECONDS)
            except Exception:
                failed.append("Crossref book lookup")
                article = article | {"container": {"failed": True}}
            else:
                article = article | {"container": crossref_container(work or {}, book, article)}
        in_book = build_comparison(read_against(parsed, article), article)["journal"]
        if in_book is None and not (parsed.chapter and parsed.chapter.named):
            try:
                article = _with_cited_journal(article, await in_time(lambda: journals_named(book, self._search)))
            except Exception:
                failed.append(JOURNAL_SOURCE)
        outcome = replace(outcome, unavailable_sources=(*outcome.unavailable_sources, *failed))
        by_search = outcome.method not in {"pmid", "doi_search", "ecitmatch"}
        in_book = build_comparison(read_against(parsed, article), article)["journal"]
        if in_book or comparison["first_author"] is not False or not by_search:
            return replace(outcome, article=article)
        reason = f"{where_it_is(article)}, and the cited first author is another one"
        rejected = _SearchSelection(rejected_article=article, rejected_reason=reason)
        return replace(outcome, article=None, method=None, selection=rejected)

    async def _with_crossref_evidence(
        self, parsed: ParsedReference, outcome: _ResolutionOutcome, *, deadline: float | None = None
    ) -> _ResolutionOutcome:
        """Ask Crossref about a right citation that PubMed would call wrong: one of a preprint, or by the online year.

        PubMed has the journal article where the entry names a preprint server or the DOI of a preprint, and for some
        articles no date of the online publication. That is asked only when nothing but the year is wrong and it could
        be the online one. A lookup that fails is named, and nothing is confirmed by it.
        """
        article = outcome.article
        if article is None:
            return outcome
        seconds = BOOK_LOOKUP_TIMEOUT_SECONDS
        if deadline is not None:
            seconds = min(seconds, deadline - asyncio.get_running_loop().time())

        def without_answer(source: str) -> _ResolutionOutcome:
            return replace(outcome, unavailable_sources=(*outcome.unavailable_sources, source))

        if cites_preprint(parsed, article):
            try:
                return await self._await_owned(self._with_preprint(parsed, outcome, article), timeout=seconds)
            except Exception:
                unconfirmed = without_preprint(parsed, article, NO_ANSWER)
                return replace(without_answer(PREPRINT_SOURCE), preprint=unconfirmed)
        elif self._crossref is not None and has_other_doi(parsed, article):
            try:
                return await self._await_owned(
                    self._with_preprint(parsed, outcome, article, by_type=True), timeout=seconds
                )
            except Exception:
                return without_answer(CITED_DOI_SOURCE)
        doi = normalize_article_doi(article.get("doi") or "")
        if (
            self._crossref is None
            or not doi
            or article.get("epub_date")
            or outcome.doubt
            or not may_cite_online_year(read_against(parsed, article), article)
        ):
            return outcome
        try:
            work = await self._await_owned(self._crossref.get_work(doi), timeout=seconds)
            online = crossref_date(work or {}, "published-online")
        except Exception:
            return without_answer(ONLINE_DATE_SOURCE)
        return replace(outcome, article=article | {"crossref_online_date": online}) if online else outcome

    async def _with_preprint(
        self, parsed: ParsedReference, outcome: _ResolutionOutcome, article: dict[str, Any], *, by_type: bool = False
    ) -> _ResolutionOutcome:
        """The outcome with the preprint that is cited, and with the article that Crossref names as its publication.

        ``by_type`` leaves it to Crossref whether the cited DOI is that of a preprint.
        """
        if by_type and self._crossref:
            preprint = await preprint_of_doi(parsed, self._crossref)
        else:
            preprint = await cited_preprint(parsed, article, self._crossref)
        if preprint is None:
            return outcome
        if preprint.unconfirmed:
            return replace(outcome, preprint=preprint)
        with contextlib.suppress(Exception):
            for doi in preprint.other_publications(article):
                if publication := await self._record_of_doi(doi):
                    article = publication
                    break
        # Which record has the title no longer matters: the cited work itself was found.
        return replace(outcome, article=article, preprint=preprint, doubt="", selection=None, same_title=None)

    def _assessed_row(self, parsed: ParsedReference, outcome: _ResolutionOutcome) -> dict[str, Any]:
        """Compare a reference with the record that was found for it and say what follows from it."""
        found = outcome.article
        method = outcome.method
        preprint = outcome.preprint
        # A preprint is compared with its own record; the journal article found for it is only named.
        article = preprint.record if preprint else found
        if article is not None:
            parsed = preprint.reading if preprint else read_against(parsed, article)
        comparison = build_comparison(parsed, article)
        several_works = holds_several_works(
            parsed.cleaned_text,
            title=parsed.title if comparison["title"] is True else "",
            books=(parsed.book, parsed.series),
        ) or cites_work(parsed.remark, parsed.cleaned_text)
        matched_fields = [field for field, matched in comparison.items() if matched is True]
        mismatched_fields = [field for field, matched in comparison.items() if matched is False]
        unchecked = fields_not_checked(parsed, article, comparison) if article is not None else {}
        if preprint and preprint.unconfirmed:
            unchecked = {field: ONLY_THE_ARTICLE if why == NOT_IN_RECORD else why for field, why in unchecked.items()}
        status = self._determine_status(article, comparison, unchecked)
        if (several_works or parsed.unread or outcome.doubt) and status == "verified":
            status = "partial_match"
        corrections, withheld_reason = self._corrections_for(parsed, outcome, comparison, status)
        if several_works:
            corrections = []
            withheld_reason = "only the first of its references was compared" if article is not None else ""

        notes = self._build_notes(
            parsed,
            outcome,
            status,
            matched_fields,
            mismatched_fields,
            corrections=corrections,
            withheld_reason=withheld_reason,
        )
        result: dict[str, Any] = {
            "index": parsed.index,
            "status": status,
            "resolution_method": method,
            "attempted_strategies": list(outcome.attempted),
            "input_reference": parsed.raw_text,
            "parsed_reference": parsed.to_dict(),
            "matched_article": self._serialize_article(found),
            "comparison": comparison,
            "matched_fields": matched_fields,
            "mismatched_fields": mismatched_fields,
            "fields_not_checked": unchecked,
            "corrections": corrections,
            "notes": notes,
            "review_required": status in {"partial_match", "unresolved"},
        }
        if preprint:
            result["preprint"] = preprint.to_dict(found or {})
            if not preprint.unconfirmed:
                result["fields_not_checked"] = {
                    field: NOT_IN_CROSSREF if why in {NOT_IN_RECORD, NO_PAGES} else why
                    for field, why in unchecked.items()
                }
        if ONLINE_DATE_SOURCE in outcome.unavailable_sources:
            result["online_year_not_checked"] = True
        if CITED_DOI_SOURCE in outcome.unavailable_sources:
            result["cited_doi_not_checked"] = True
        if article is not None and (unread := parsed.unread or parsed.remark):
            result["text_not_read"] = unread
        if several_works:
            result["holds_several_references"] = True
            notes.insert(0, SEVERAL_REFERENCES)
        if article is not None:
            authors = check_co_authors(parsed.authors_text, article)
            if authors.reordered:
                result["author_order_differs"] = True
            if authors.other_initials:
                result["author_initials_differ"] = [
                    {"cited": cited, "pubmed": recorded} for cited, recorded in authors.other_initials
                ]
        if article is not None and withheld_reason:
            result["corrections_withheld_reason"] = withheld_reason
            result["differences"] = build_corrections(parsed, article, comparison)
        if article is None and (numbers := sorted(number.value for number in trial_numbers(parsed.raw_text))):
            result["trial_registrations"] = numbers
        if article is not None:
            only_in, group = group_only_in_one_title(parsed.title, article) if comparison["title"] is True else ("", "")
            if group:
                result["title_group"] = {"only_in": only_in, "group": group}
            elif comparison["title"] is True and (subtitle := omitted_subtitle(parsed, article)):
                result["subtitle_not_cited"] = subtitle
            if comparison["year"] is True and parsed.year == online_year(article) != article.get("electronic_year"):
                result["cites_online_year"] = {"online": parsed.year, "issue": str(article["year"])} | (
                    {"source": "crossref"} if article.get("crossref_online_date") else {}
                )
            if parsed.other_volume:
                cites = "year" if parsed.other_volume == str(article["year"]) else "issue"
                result["volume_cited_as"] = {"cited": parsed.other_volume, "is_the": cites}
        if outcome.displaced is not None:
            result["at_cited_place"] = self._named(outcome.displaced)
        if outcome.same_title is not None:
            result["has_cited_title"] = self._named(outcome.same_title)
        if outcome.selection is not None:
            result |= self._other_candidates(parsed, outcome.selection, matched=article is not None)
        integrity = pubmed_integrity(found) if found is not None else integrity_not_checked()
        flagged, flagged_in = "Cited work", "PubMed"
        if found is not None and preprint:
            of_preprint = assess_integrity([("crossref", preprint.work)] if preprint.work else [])
            if result["preprint"].get("match_is_its_article") is False:
                # Crossref names another publication: what PubMed says of this article is no more than a remark.
                result["preprint"]["article_integrity"] = integrity
                integrity = of_preprint.to_dict()
            elif of_preprint.flagged:
                # The cited work is the preprint; what PubMed says about the article comes with it.
                integrity = assess_integrity([("pubmed", found), ("crossref", preprint.work or {})]).to_dict()
            if of_preprint.flagged:
                result["preprint"]["integrity"] = of_preprint.label
            if of_preprint.status == integrity["status"]:
                flagged_in = "Crossref"
            else:
                flagged = "The journal article of the cited preprint"
        result["integrity"] = integrity
        if {"volume", "first_page"}.intersection(mismatched_fields) and (notice := _notice_at_place(parsed, integrity)):
            result["place_of_notice"] = notice
        if integrity["caution"]:
            notes.insert(
                0,
                f"{flagged} is flagged {integrity['status'].replace('_', ' ')} in {flagged_in}; "
                "do not cite it as valid evidence without disclosing the notice",
            )
        elif integrity.get("is_notice"):
            notes.insert(0, "Matched record is a published notice (erratum or retraction), not the original article")
        if outcome.identifier_check is not None:
            result["identifier_assessment"] = self._identifier_assessment(parsed, outcome)
        if outcome.unavailable_sources:
            result["source_warnings"] = [
                {"source": source, "error": "upstream source unavailable"} for source in outcome.unavailable_sources
            ]
        return result

    @staticmethod
    def _other_candidates(parsed: ParsedReference, selection: _SearchSelection, *, matched: bool) -> dict[str, Any]:
        """Name the same-title records besides the match, or the same-title hit that was not accepted."""
        if matched:
            others = [
                {"pmid": item.get("pmid", ""), "year": item.get("year", "")}
                | ({"title_goes_on": behind} if (behind := words_behind_cited_title(parsed, item)) else {})
                for item in selection.alternatives[: ALIKE_LIMIT if selection.alike else MAX_ALTERNATIVE_NOTES]
            ]
            return {"same_title_records": others} if others else {}
        nearest = selection.article or selection.rejected_article
        if nearest is None or (parsed.title and not fits_title(parsed, nearest)):
            return {}
        reason = selection.rejected_reason or "too few cited fields agree with it"
        return {
            "closest_candidate": {"pmid": nearest.get("pmid", ""), "title": nearest.get("title", ""), "reason": reason}
        }

    @staticmethod
    def _named(article: dict[str, Any]) -> dict[str, str]:
        return {"pmid": str(article.get("pmid") or ""), "title": str(article.get("title") or "")}

    async def _verify_with_semaphore(
        self,
        parsed: ParsedReference,
        *,
        semaphore: asyncio.Semaphore,
        prefetched_citation_pmid: str | None,
        article_cache: dict[str, dict[str, Any]],
        seen: list[dict[str, Any]],
        judged: _Judged,
    ) -> dict[str, Any]:
        """Run one reference under the list-level concurrency cap."""
        async with semaphore:
            return await self._verify_parsed_reference(
                parsed,
                prefetched_citation_pmid=prefetched_citation_pmid,
                article_cache=article_cache,
                seen=seen,
                judged=judged,
            )

    def _source_unavailable_row(
        self,
        parsed: ParsedReference,
        outcome: _ResolutionOutcome,
    ) -> dict[str, Any]:
        """Build a row that cannot be adjudicated because evidence sources failed; it names the record found so far."""
        sources = list(dict.fromkeys(outcome.unavailable_sources))
        notes = [
            f"Verification could not be completed because an upstream evidence source was unavailable: {', '.join(sources)}",
            "Retry this row before classifying it as unresolved",
        ]
        candidate = self._other_candidates(parsed, outcome.selection, matched=False) if outcome.selection else {}
        if nearest := candidate.get("closest_candidate"):
            notes.insert(
                1, f'PMID {nearest["pmid"]} "{nearest["title"]}" may be the cited work, but {nearest["reason"]}'
            )
        row = self._recordless_row(parsed, "source_unavailable", notes, attempted=outcome.attempted) | candidate
        row["source_errors"] = [{"source": source, "error": "upstream source unavailable"} for source in sources]
        return row

    def _not_checked_row(self, parsed: ParsedReference, *, reason: str) -> dict[str, Any]:
        """Build a deterministic row for work cancelled by the total time budget."""
        return self._recordless_row(
            parsed, "not_checked", [reason, "Retry this row before classifying it as unresolved"]
        )

    @staticmethod
    def _recordless_row(
        parsed: ParsedReference,
        status: ReferenceStatus,
        notes: list[str],
        *,
        attempted: tuple[ResolutionMethod, ...] = (),
        review_required: bool = True,
    ) -> dict[str, Any]:
        """Build the row of a reference that was never compared with a record."""
        return {
            "index": parsed.index,
            "status": status,
            "resolution_method": None,
            "attempted_strategies": list(attempted),
            "input_reference": parsed.raw_text,
            "parsed_reference": parsed.to_dict(),
            "matched_article": None,
            "comparison": {},
            "matched_fields": [],
            "mismatched_fields": [],
            "fields_not_checked": {},
            "corrections": [],
            "notes": notes,
            "review_required": review_required,
            "integrity": integrity_not_checked(),
        }

    @staticmethod
    def _remaining_seconds(deadline: float) -> float:
        """Return the remaining positive operation budget for ``asyncio.wait_for``."""
        return max(0.0, deadline - asyncio.get_running_loop().time())

    def _validate_request(self, reference_text: str, *, source_name: str, limit: int) -> None:
        """Validate all list-level boundaries before parsing or network access."""
        self._validate_limit(limit)
        self._validate_reference_text(reference_text)
        if not isinstance(source_name, str):
            raise ReferenceVerificationInputError("source_name must be a string")
        if len(source_name) > MAX_SOURCE_NAME_CHARS:
            raise ReferenceVerificationInputError(f"source_name must not exceed {MAX_SOURCE_NAME_CHARS} characters")
        if len(source_name.encode("utf-8")) > MAX_SOURCE_NAME_BYTES:
            raise ReferenceVerificationInputError(f"source_name must not exceed {MAX_SOURCE_NAME_BYTES} UTF-8 bytes")
        if _UNSAFE_SOURCE_NAME_RE.search(source_name):
            raise ReferenceVerificationInputError(
                "source_name must be a single-line label without control or bidi override characters"
            )

    @staticmethod
    def _validate_limit(limit: int) -> None:
        """Reject invalid or over-large reference-count limits."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_REFERENCES:
            raise ReferenceVerificationInputError(f"max_references must be an integer between 1 and {MAX_REFERENCES}")

    @staticmethod
    def _validate_reference_text(reference_text: str) -> None:
        """Enforce bounded, unambiguous text input before splitting."""
        if not isinstance(reference_text, str):
            raise ReferenceVerificationInputError("reference_text must be a string")
        if len(reference_text) > MAX_REFERENCE_TEXT_CHARS:
            raise ReferenceVerificationInputError(
                f"reference_text must not exceed {MAX_REFERENCE_TEXT_CHARS} characters"
            )
        if len(reference_text.encode("utf-8")) > MAX_REFERENCE_TEXT_BYTES:
            raise ReferenceVerificationInputError(
                f"reference_text must not exceed {MAX_REFERENCE_TEXT_BYTES} UTF-8 bytes"
            )
        if _UNSAFE_REFERENCE_TEXT_RE.search(reference_text):
            raise ReferenceVerificationInputError("reference_text contains forbidden NUL or bidi override characters")

    def _validate_entries(self, entries: list[str]) -> None:
        """Validate each extracted reference before parsing or upstream calls."""
        for index, entry in enumerate(entries, start=1):
            self._validate_reference_entry(entry, index=index)

    @classmethod
    def _validate_reference_entry(cls, reference_text: str, *, index: int) -> None:
        """Enforce per-reference size and index boundaries."""
        if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= MAX_REFERENCES:
            raise ReferenceVerificationInputError(f"reference index must be an integer between 1 and {MAX_REFERENCES}")
        cls._validate_reference_text_entry(reference_text, index=index)

    @staticmethod
    def _validate_reference_text_entry(reference_text: str, *, index: int) -> None:
        """Enforce the size and characters of one entry, whatever its position."""
        if not isinstance(reference_text, str):
            raise ReferenceVerificationInputError(f"reference entry {index} must be a string")
        if _UNSAFE_REFERENCE_TEXT_RE.search(reference_text):
            raise ReferenceVerificationInputError(
                f"reference entry {index} contains forbidden NUL or bidi override characters"
            )
        if len(reference_text) > MAX_REFERENCE_CHARS:
            raise ReferenceVerificationInputError(
                f"reference entry {index} must not exceed {MAX_REFERENCE_CHARS} characters"
            )
        if len(reference_text.encode("utf-8")) > MAX_REFERENCE_BYTES:
            raise ReferenceVerificationInputError(
                f"reference entry {index} must not exceed {MAX_REFERENCE_BYTES} UTF-8 bytes"
            )

    @staticmethod
    def _validated_search_items(page: object) -> list[dict[str, Any]]:
        """Return article items from the sole typed PubMed page contract."""
        if not isinstance(page, SourceSearchPage) or page.source != "pubmed":
            raise TypeError("PubMed search returned an invalid page")
        if page.total is not None and (
            not isinstance(page.total, int) or isinstance(page.total, bool) or page.total < len(page.items)
        ):
            raise RuntimeError("PubMed search returned an invalid total")
        if any(not isinstance(item, dict) for item in page.items):
            raise RuntimeError("PubMed search returned an invalid article collection")
        results = [dict(item) for item in page.items]
        if any(not str(item.get("pmid") or "").strip() for item in results):
            raise RuntimeError("PubMed search returned an invalid article row")
        return results

    async def _resolve_reference(
        self,
        parsed: ParsedReference,
        *,
        prefetched_citation_pmid: str | None = None,
        article_cache: dict[str, dict[str, Any]] | None = None,
        seen: list[dict[str, Any]],
    ) -> _ResolutionOutcome:
        """Resolve one parsed reference to the best PubMed article candidate.

        Order: explicit PMID, exact DOI, ECitMatch, then two searches that do
        not pin the cited year (title words; first author + journal + volume or
        first page). A wrong year is the most common citation error, so the
        year-tolerant searches let a real but mis-cited record be found and
        reported with field-level corrections instead of looking fabricated.
        Four more searches do not depend on where the parser put the title,
        the journal and the authors. When records match equally, the remaining
        searches are used to tell them apart.

        A cited PMID/DOI is only a lookup key. When the record it resolves to
        conflicts with the other cited fields and fewer than two of them agree,
        resolution continues; a later record replaces it only when that record
        is itself anchored strongly enough to correct the citation. Otherwise
        the identifier record is kept for review (one agreeing field) or the
        row is unresolved with the identifier reported as probably wrong (no
        agreeing field).

        A record at the cited identifier or place that has another title is
        taken only after a search for the cited one: papers of one study stand
        side by side, and then the page is wrong and not the title.
        """
        unavailable_sources: list[str] = []
        attempted: list[ResolutionMethod] = []
        skipped: list[ResolutionMethod] = []
        identifier_check: _IdentifierCheck | None = None

        def outcome(
            article: dict[str, Any] | None,
            method: ResolutionMethod | None,
            selection: _SearchSelection | None = None,
        ) -> _ResolutionOutcome:
            return _ResolutionOutcome(
                article,
                method,
                tuple(unavailable_sources),
                attempted=tuple(attempted),
                skipped=tuple(skipped),
                selection=selection,
                identifier_check=identifier_check,
            )

        def accepts(article: dict[str, Any], method: ResolutionMethod) -> bool:
            """Whether a later hit may stand in for an uncorroborated identifier record."""
            if identifier_check is None:
                return True
            if str(article.get("pmid") or "") == str(identifier_check.article.get("pmid") or ""):
                return False
            reading = read_against(parsed, article)
            comparison = build_comparison(reading, article)
            evidence = identity_evidence(reading, article, comparison, method=method)
            return correction_blocker(reading, article, comparison, evidence=evidence) is None

        identifier_lookups: list[tuple[Literal["pmid", "doi_search"], str]] = []
        if parsed.pmid:
            identifier_lookups.append(("pmid", "PubMed article details"))
        if parsed.doi:
            identifier_lookups.append(("doi_search", "PubMed DOI search"))
        for identifier_method, source_label in identifier_lookups:
            attempted.append(identifier_method)
            try:
                if identifier_method == "pmid":
                    article = await self._fetch_article_by_pmid(parsed.pmid, article_cache=article_cache)
                else:
                    article = await self._resolve_by_doi(parsed)
            except Exception:
                unavailable_sources.append(source_label)
                article = None
            if not article or not accepts(article, identifier_method):
                continue
            check = self._uncorroborated_identifier(parsed, article, identifier_method)
            if check is None:
                return await self._or_paper_with_cited_title(parsed, outcome(article, identifier_method), seen)
            identifier_check = identifier_check or check

        # The paper at the cited place when its title is another one: the cited work may stand elsewhere.
        # When its first author is another one too, it is only the occupant of a wrong or invented place.
        at_place: dict[str, Any] | None = None
        if parsed.journal and parsed.year and not parsed.book:
            attempted.append("ecitmatch")
            try:
                article = await self._resolve_by_citation(
                    parsed,
                    prefetched_pmid=prefetched_citation_pmid,
                    article_cache=article_cache,
                )
            except Exception:
                unavailable_sources.append("NCBI ECitMatch")
                article = None
            if article and accepts(article, "ecitmatch"):
                reading = read_against(parsed, article)
                if not reading.title or fits_title(reading, article):
                    return await self._or_paper_with_cited_title(parsed, outcome(article, "ecitmatch"), seen)
                if not reading.first_author or build_comparison(reading, article)["first_author"] is not False:
                    at_place = article
        else:
            skipped.append("ecitmatch")

        found_by: dict[str, ResolutionMethod] = {}
        candidates: list[dict[str, Any]] = []
        selection = _SearchSelection()
        searches: tuple[tuple[ResolutionMethod, str | None, str], ...] = (
            ("title_search", title_word_query(parsed.title) if parsed.title else None, "PubMed title search"),
            ("title_search", cited_journal_query(parsed), "PubMed title search"),
            ("metadata_search", metadata_query(parsed), "PubMed metadata search"),
            ("title_search", author_title_query(parsed), "PubMed title search"),
            # The parser may have misread the entry: ask again in ways that do not need its boundaries.
            ("clause_search", clause_query(clauses(parsed), parsed), "PubMed title search"),
            ("locator_search", locator_query(parsed), "PubMed metadata search"),
            ("place_search", place_query(parsed), "PubMed metadata search"),
            ("clause_search", author_clause_query(clauses(parsed), parsed), "PubMed metadata search"),
            (
                "text_search",
                raw_text_query(f"{parsed.first_author} {parsed.title} {parsed.journal}"),
                "PubMed text search",
            ),
        )
        queried: set[str] = set()
        chosen: _ResolutionOutcome | None = None
        for method, query, source_label in searches:
            if query is None or query in queried:
                if method not in attempted:
                    skipped.append(method)
                continue
            queried.add(query)
            if method not in attempted:
                attempted.append(method)
            try:
                items = await self._search_candidates(query)
            except Exception:
                unavailable_sources.append(source_label)
                continue
            for item in items:
                pmid = str(item.get("pmid") or "").strip()
                if pmid not in found_by:
                    found_by[pmid] = method
                    candidates.append(item)
                    seen.append(item)
            selection = self._select_search_candidate(parsed, candidates)
            if selection.article is not None:
                chosen_pmid = str(selection.article.get("pmid") or "").strip()
                chosen_method = found_by.get(chosen_pmid, method)
                if accepts(selection.article, chosen_method):
                    chosen = outcome(selection.article, chosen_method, selection)
                    if not (selection.ambiguous or selection.namesake):
                        return await self._or_paper_with_cited_title(parsed, chosen, seen, queried)
        # Several records matched equally in every search that could have told them apart, or only a namesake was found.
        if chosen is not None:
            return chosen
        if at_place is not None:
            return outcome(at_place, "ecitmatch")

        if identifier_check is not None and not identifier_check.probably_wrong:
            return outcome(identifier_check.article, identifier_check.method)
        return outcome(None, None, selection)

    async def _or_paper_with_cited_title(
        self,
        parsed: ParsedReference,
        outcome: _ResolutionOutcome,
        seen: list[dict[str, Any]],
        queried: Collection[str] = (),
    ) -> _ResolutionOutcome:
        """Keep the record at the cited place unless another one has exactly the cited title.

        One wrong field, the page or the identifier, makes the paper with the title the cited one. When several
        fields speak for the record at the place, or the paper with the title has other authors, another journal or a
        year far from the cited one, which of the two is meant stays open. What a search in ``queried`` found is in
        ``seen``.
        """
        article = outcome.article
        reading = read_against(parsed, article or {})
        if article is None or build_comparison(reading, article)["title"] is not False:
            return outcome
        # Read against the record, which is nearly the cited one, the title is without what the parser left in it.
        query = title_word_query(reading.title)
        if query is None:
            return outcome
        items = list(seen)
        if query not in queried:
            try:
                items = await self._search_candidates(query)
            except Exception:
                failed = (*outcome.unavailable_sources, "PubMed title search")
                return replace(outcome, unavailable_sources=failed)
            seen += items
        elsewhere: list[dict[str, Any]] = []
        for item in items:
            other = read_against(parsed, item)
            comparison = build_comparison(other, item)
            if str(item.get("pmid")) == str(article.get("pmid")):
                continue
            if not has_cited_title(other, item, comparison):
                if lacks_only_the_year(reading, article):
                    # The right issue of a yearly paper; another one has the title without a year.
                    continue
                if has_exact_title(other, item, comparison) and not is_common_title(other.title):
                    elsewhere.append(item)
                continue
            wrong = [field for field in ("pmid", "doi", "year", "volume", "first_page") if comparison[field] is False]
            if len(wrong) > 1:
                return replace(outcome, same_title=item)
            attempted = tuple(dict.fromkeys((*outcome.attempted, "title_search")))
            return replace(
                outcome, article=item, method="title_search", attempted=attempted, displaced=article if wrong else None
            )
        if elsewhere:
            nearest = min(elsewhere, key=lambda item: year_gap(reading.year, item.get("year", "")) or 0)
            return replace(outcome, same_title=nearest)
        return outcome

    @staticmethod
    def _uncorroborated_identifier(
        parsed: ParsedReference,
        article: dict[str, Any],
        method: Literal["pmid", "doi_search"],
    ) -> _IdentifierCheck | None:
        """Flag an identifier record that conflicts with the citation and is not corroborated."""
        parsed = read_against(parsed, article)
        evidence = identity_evidence(parsed, article, build_comparison(parsed, article), method=method)
        if not evidence.conflicting or (evidence.corroborated and not evidence.different_work):
            return None
        return _IdentifierCheck(method, article, evidence)

    async def _resolve_by_doi(self, parsed: ParsedReference) -> dict[str, Any] | None:
        """Resolve by DOI using PubMed search results and exact DOI filtering."""
        page = await self._searcher.search_page(f'"{parsed.doi}"[AID]', limit=DOI_CANDIDATES)
        results = self._validated_search_items(page)
        exact_matches = [article for article in results if normalize_article_doi(article.get("doi")) == parsed.doi]
        return self._choose_best_candidate(parsed, exact_matches)

    async def _resolve_by_citation(
        self,
        parsed: ParsedReference,
        *,
        prefetched_pmid: str | None = None,
        article_cache: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Resolve by ECitMatch, reusing a batch result (including a batch miss) when present."""
        pmid = prefetched_pmid
        if pmid is None:
            pmid = await self._searcher.find_by_citation(**self._citation_payload(parsed))
        if not pmid:
            return None
        return await self._fetch_article_by_pmid(pmid, article_cache=article_cache)

    async def _search_candidates(self, query: str) -> list[dict[str, Any]]:
        """Run one bounded PubMed search without a publication-year filter."""
        page = await self._search(query, SEARCH_CANDIDATE_LIMIT)
        return [dict(item) for item in page.items]

    @staticmethod
    def _citation_payload(parsed: ParsedReference) -> dict[str, str]:
        """Build ECitMatch fields; the pipe-delimited protocol needs ASCII-safe values."""

        def clean(value: str) -> str:
            return _ECITMATCH_UNSAFE_RE.sub(" ", value).strip()

        return {
            "journal": clean(parsed.journal),
            "year": clean(parsed.year),
            "volume": clean(parsed.volume),
            "first_page": clean(parsed.first_page),
            "author": clean(fold_ascii(parsed.first_author)),
            "title": clean(parsed.title),
        }

    async def _fetch_article_by_pmid(
        self,
        pmid: str,
        *,
        article_cache: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Fetch one PubMed article and reject malformed source payloads."""
        if article_cache and pmid in article_cache:
            cached = article_cache[pmid]
            if str(cached.get("pmid") or "").strip() != pmid:
                raise RuntimeError("PubMed article cache returned an invalid article row")
            return cached

        details = await self._searcher.fetch_details([pmid])
        if not isinstance(details, list):
            raise TypeError("PubMed article details returned an invalid response")
        if not details:
            return None
        article = details[0]
        if not isinstance(article, dict):
            raise TypeError("PubMed article details returned an invalid response")
        if str(article.get("pmid") or "").strip() != pmid:
            raise RuntimeError("PubMed article details returned an invalid article row")
        return article

    async def _prefetch_citation_matches(self, parsed_entries: list[ParsedReference]) -> dict[int, str]:
        """Batch-resolve citation-like references via the ECitMatch workflow.

        Returns ``{index: pmid}`` for matches and ``{index: ""}`` for rows the
        batch checked without a match, so those rows are not re-sent to
        ECitMatch individually. Rows missing from the mapping were not covered.
        """
        if not hasattr(self._searcher, "verify_references"):
            return {}

        ecitmatch_candidates = [
            parsed
            for parsed in parsed_entries
            if not parsed.pmid and not parsed.doi and not parsed.book and parsed.journal and parsed.year
        ]
        if not ecitmatch_candidates:
            return {}

        payload = [self._citation_payload(parsed) for parsed in ecitmatch_candidates]
        try:
            matches = await self._searcher.verify_references(payload)
        except Exception:
            return {}

        if not isinstance(matches, list):
            return {}
        prefetched: dict[int, str] = {}
        for parsed, match in zip(ecitmatch_candidates, matches, strict=False):
            if not isinstance(match, dict):
                continue
            pmid = str(match.get("pmid", "") or "")
            verified = match.get("verified")
            if pmid and (verified is True or verified == "True"):
                prefetched[parsed.index] = pmid
            elif not pmid and (verified is False or verified == "False"):
                prefetched[parsed.index] = ""
        return prefetched

    async def _prefetch_articles(self, pmids: set[str]) -> dict[str, dict[str, Any]]:
        """Warm a PMID->article cache for references already resolved upstream."""
        clean_pmids = sorted({pmid for pmid in pmids if pmid})
        if not clean_pmids:
            return {}

        try:
            details = await self._searcher.fetch_details(clean_pmids)
        except Exception:
            return {}

        if not isinstance(details, list):
            return {}
        cache: dict[str, dict[str, Any]] = {}
        for article in details:
            if not isinstance(article, dict):
                continue
            pmid = str(article.get("pmid", "") or "")
            if pmid in pmids:
                cache[pmid] = article
        return cache

    def _choose_best_candidate(
        self, parsed: ParsedReference, candidates: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Choose the highest-scoring candidate from a small PubMed result set."""
        scored: list[tuple[float, dict[str, Any]]] = []
        for article in candidates:
            if not isinstance(article, dict) or not str(article.get("pmid") or "").strip():
                continue
            reading = read_against(parsed, article)
            score = score_candidate(reading, article, build_comparison(reading, article))
            if score > 0:
                scored.append((score, article))

        if not scored:
            return None

        scored.sort(key=lambda row: row[0], reverse=True)
        return scored[0][1]

    def _select_search_candidate(self, parsed: ParsedReference, candidates: list[dict[str, Any]]) -> _SearchSelection:
        """Pick the best year-tolerant search hit that passes the identity gate.

        Ranking prefers the closest publication year, cited author order,
        volume/page/issue agreement, and title similarity, so an updated
        version of a review (same title, newer year) beats an older one when
        the cited year is closer to it.
        """
        accepted: list[tuple[bool, float, int, dict[str, Any]]] = []
        rejected: list[tuple[float, int, dict[str, Any], str]] = []
        for position, article in enumerate(candidates):
            reading = read_against(parsed, article)
            comparison = build_comparison(reading, article)
            score = score_candidate(reading, article, comparison)
            reason = search_candidate_rejection(reading, article, comparison)
            if reason is None:
                accepted.append((has_cited_title(reading, article, comparison), score, position, article))
            else:
                rejected.append((score, position, article, reason))

        if not accepted:
            if not rejected:
                return _SearchSelection()
            _score, _position, closest, reason = min(rejected, key=lambda row: (-row[0], row[1]))
            return _SearchSelection(rejected_article=closest, rejected_reason=reason)

        papers = _without_their_notices(parsed, (row[-1] for row in accepted))
        accepted = [row for row in accepted if row[-1] in papers]
        # Of papers of one study the one with exactly the cited title comes first, whatever page is cited.
        accepted.sort(key=lambda row: (not row[0], -row[1], row[2]))
        exact, best_score, _position, best = accepted[0]
        comparison = build_comparison(read_against(parsed, best), best)
        ambiguous = (
            len(accepted) > 1 and accepted[1][0] == exact and best_score - accepted[1][1] < AMBIGUITY_SCORE_MARGIN
        )
        return _SearchSelection(
            article=best,
            alternatives=tuple(row[-1] for row in accepted[1:]),
            ambiguous=ambiguous,
            namesake=is_common_title(parsed.title)
            and comparison["first_author"] is False
            and comparison["first_page"] is False,
        )

    @staticmethod
    def _determine_status(
        article: dict[str, Any] | None,
        comparison: dict[str, bool | None],
        unchecked: dict[str, str],
    ) -> ReferenceStatus:
        """Determine the overall status; a cited field PubMed cannot confirm rules out ``verified``.

        A DOI does not when the rest identifies the article: PubMed has none for many older ones.
        """
        if article is None:
            return "unresolved"

        mismatches = [field for field, matched in comparison.items() if matched is False]
        matched_fields = [field for field, matched in comparison.items() if matched is True]

        # Neither the authors nor a title could be read: a wrong title may stand among the names.
        unread = unchecked.get("authors") == NOT_JUDGED and unchecked.get("title") == NOT_IN_CITATION
        unconfirmed = {NOT_IN_RECORD, BOOK_UNKNOWN, BOOK_NEARLY_NAMED, BOOK_LOOKUP_FAILED}
        lacking = {field for field, reason in unchecked.items() if reason in unconfirmed}
        if all(comparison.get(field) is True for field in ("title", "journal", "year", "first_page")):
            lacking.discard("doi")
        if mismatches or unread or lacking:
            return "partial_match" if matched_fields else "unresolved"

        if comparison.get("doi") is True or comparison.get("pmid") is True:
            return "verified"

        dated = comparison.get("year") is True or (
            unchecked.get("year") == LAST_REVISION_ONLY and comparison.get("title") is True
        )
        if (
            dated
            and (comparison.get("journal") is True or unchecked.get("journal") == SERIES_ONLY)
            and (
                comparison.get("first_page") is True
                or comparison.get("first_author") is True
                or comparison.get("volume") is True
            )
        ):
            return "verified"

        if matched_fields:
            return "partial_match"

        return "unresolved"

    @staticmethod
    def _corrections_for(
        parsed: ParsedReference,
        outcome: _ResolutionOutcome,
        comparison: dict[str, bool | None],
        status: ReferenceStatus,
    ) -> tuple[list[dict[str, str]], str]:
        """Return field corrections, or the reason they were withheld."""
        article = outcome.article
        if article is None or status != "partial_match":
            return [], ""
        if preprint := outcome.preprint:
            corrections = build_corrections(parsed, preprint.record, comparison, source="crossref")
            return ([], preprint.unconfirmed) if preprint.unconfirmed else (corrections, "")
        if outcome.doubt:
            return [], outcome.doubt
        if not any(matched is False for matched in comparison.values()):
            return [], ""
        pmid = article.get("pmid", "")
        if outcome.same_title is not None:
            return [], (
                f"the cited title is that of PMID {outcome.same_title.get('pmid', '')}, "
                f"but other cited fields are those of PMID {pmid}"
            )
        anchored = any(comparison[field] for field in ("first_page", "volume", "doi", "pmid"))
        if parsed.book and not comparison["journal"] and not anchored:
            if comparison["journal"] is False:
                return [], "the book is another one, and neither page nor volume says that this is the cited chapter"
            gap = year_gap(parsed.year, article.get("year", ""))
            if not comparison["title"] or (gap or 0) > NEAR_YEAR_TOLERANCE:
                return [], "it may cite a book, and neither page nor volume says that this is the cited work"
        evidence = identity_evidence(parsed, article, comparison, method=outcome.method)
        blocker = correction_blocker(parsed, article, comparison, evidence=evidence)
        if blocker == "title_conflict":
            return [], (
                f"the cited title does not match PMID {pmid}; the identifier or locator may point to a different work"
            )
        if blocker == "few_locators":
            return [], "too few cited fields agree with the PubMed record to confirm it is the cited work"
        if blocker == "other_place":
            return [], f"the title of PMID {pmid} agrees in part only, and its place is not the cited one"
        if blocker == "weak_corroboration":
            return [], ReferenceVerificationService._weak_corroboration_reason(evidence, pmid, outcome.method)
        if outcome.selection is not None and outcome.selection.ambiguous:
            return [], SEVERAL_FIT
        if outcome.selection is not None and outcome.selection.namesake:
            return [], "many works have so short a title, and neither the first author nor the first page agrees"
        return build_corrections(parsed, article, comparison), ""

    @staticmethod
    def _weak_corroboration_reason(evidence: IdentityEvidence, pmid: object, method: ResolutionMethod | None) -> str:
        """Explain that too few independent fields corroborate the record to correct the citation."""
        key = _LOOKUP_KEY_LABELS.get(method or "", "lookup key")
        if evidence.agreeing:
            agreeing = ", ".join(evidence.agreeing)
            verb = "agrees" if len(evidence.agreeing) == 1 else "agree"
            found = f"only {agreeing} {verb} with PMID {pmid} besides the {key}"
        else:
            found = f"no cited field agrees with PMID {pmid} besides the {key}"
        disagreeing = f" ({', '.join(evidence.conflicting)} differ)" if evidence.conflicting else ""
        return (
            f"{found}{disagreeing}; at least {MIN_CORROBORATING_FIELDS} independent cited fields must agree "
            "before corrections are proposed, so confirm this is the cited work rather than a different paper"
        )

    def _build_notes(
        self,
        parsed: ParsedReference,
        outcome: _ResolutionOutcome,
        status: ReferenceStatus,
        matched_fields: list[str],
        mismatched_fields: list[str],
        *,
        corrections: list[dict[str, str]],
        withheld_reason: str,
    ) -> list[str]:
        """Build concise evidence notes for one verification row."""
        article = outcome.article
        notes: list[str] = []
        if outcome.method:
            notes.append(f"Resolved via {outcome.method}")
        if outcome.identifier_check is not None:
            notes.append(self._identifier_note(parsed, outcome))
        if article is None:
            notes.extend(self._unresolved_notes(parsed, outcome))
            return notes

        if preprint := outcome.preprint:
            source = "title and authors of the journal article only" if preprint.unconfirmed else "Crossref's record"
            notes.append(f"The reference cites a preprint and was compared with {source}")
        if status == "verified":
            source = "Crossref" if preprint else "PubMed"
            notes.append(f"{source} bibliographic evidence matches this reference; claim support has not been assessed")
        elif status == "partial_match":
            notes.append("A PubMed candidate was found, but bibliographic evidence is insufficient or conflicting")
        else:
            notes.append("A PubMed candidate was found, but evidence is too weak to verify")

        if matched_fields:
            notes.append(f"Matched fields: {', '.join(matched_fields)}")
        if mismatched_fields:
            notes.append(f"Mismatched fields: {', '.join(mismatched_fields)}")
        if corrections:
            doi = str((preprint.record if preprint else article).get("doi") or "")
            record = "Crossref" if preprint else f"PubMed PMID {article.get('pmid', '')}"
            record += f" (DOI {doi})" if doi else ""
            changes = "; ".join(
                f"{item['field']} {item['cited']} -> {item.get('pubmed') or item['crossref']}" for item in corrections
            )
            notes.append(f"Cited fields differ from {record}: {changes}")
        elif withheld_reason:
            notes.append(f"No field corrections proposed: {withheld_reason}")

        selection = outcome.selection
        if selection is not None and selection.alternatives:
            others = ", ".join(
                f"PMID {alternative.get('pmid', '')} ({alternative.get('year', '') or 'year unknown'})"
                for alternative in selection.alternatives[:MAX_ALTERNATIVE_NOTES]
            )
            notes.append(f"Other PubMed records with a matching title: {others}")
        return notes

    @staticmethod
    def _unresolved_notes(parsed: ParsedReference, outcome: _ResolutionOutcome) -> list[str]:
        """Explain what was tried for a row with no accepted PubMed record."""
        if not outcome.attempted:
            return ["Insufficient structured metadata for PubMed resolution"]
        notes: list[str] = []
        identifier_field = outcome.identifier_check.field if outcome.identifier_check is not None else ""
        if parsed.doi and "doi_search" in outcome.attempted and identifier_field != "doi":
            notes.append("No PubMed candidate resolved from the provided DOI")
        tried = "; ".join(_STRATEGY_LABELS[method] for method in outcome.attempted)
        notes.append(f"No PubMed record was found after: {tried}")
        not_run = [
            f"{_STRATEGY_LABELS[method]} ({_STRATEGY_REQUIREMENTS[method]})"
            for method in outcome.skipped
            if method in _STRATEGY_REQUIREMENTS
        ]
        if not_run and not parsed.book:
            notes.append(f"Not attempted because the parsed reference lacks fields: {'; '.join(not_run)}")
        selection = outcome.selection
        if selection is not None and selection.article is not None:
            notes.append(
                f"PubMed search hit PMID {selection.article.get('pmid', '')} was not reported instead because "
                "too few cited fields corroborate it either"
            )
        elif selection is not None and selection.rejected_article is not None:
            rejected = selection.rejected_article
            notes.append(
                f"Closest PubMed search hit PMID {rejected.get('pmid', '')} was not accepted because "
                f"{selection.rejected_reason}"
            )
        notes.append(
            "Absence from PubMed does not by itself prove the reference is fabricated; check the DOI, "
            "publisher site, or non-PubMed indexes before rejecting it"
        )
        return notes

    @staticmethod
    def _replacement_pmid(outcome: _ResolutionOutcome) -> str:
        """PMID reported instead of an uncorroborated identifier record, or ``""``."""
        check, article = outcome.identifier_check, outcome.article
        if check is None or article is None:
            return ""
        pmid = str(article.get("pmid") or "")
        return "" if pmid == str(check.article.get("pmid") or "") else pmid

    def _identifier_assessment(self, parsed: ParsedReference, outcome: _ResolutionOutcome) -> dict[str, Any]:
        """Structured evidence for a cited identifier that the other cited fields do not corroborate."""
        check = outcome.identifier_check
        if check is None:
            return {}
        return {
            "field": check.field,
            "cited": getattr(parsed, check.field),
            "assessment": "probably_wrong" if check.probably_wrong else "weakly_corroborated",
            "agreeing_fields": list(check.evidence.agreeing),
            "conflicting_fields": list(check.evidence.conflicting),
            "resolved_article": self._serialize_article(check.article),
            "replaced_by_pmid": self._replacement_pmid(outcome) or None,
        }

    def _identifier_note(self, parsed: ParsedReference, outcome: _ResolutionOutcome) -> str:
        """Explain why a cited identifier did not settle the row."""
        check = outcome.identifier_check
        if check is None:
            return ""
        label = check.field.upper()
        record = check.article
        journal = str(record.get("journal_abbrev") or record.get("journal") or "")
        where = " ".join(part for part in (journal, str(record.get("year") or "")) if part)
        resolved = f"PMID {record.get('pmid', '')}" + (f" ({where})" if where else "")
        conflicting = ", ".join(check.evidence.conflicting)
        if check.probably_wrong:
            finding = (
                f"The cited {label} {getattr(parsed, check.field)} resolves to {resolved}, which disagrees on "
                f"{conflicting}; the {label} is probably wrong"
            )
        else:
            finding = (
                f"The cited {label} {getattr(parsed, check.field)} resolves to {resolved}, which agrees only on "
                f"{', '.join(check.evidence.agreeing)} and disagrees on {conflicting}; the {label} may be wrong"
            )
        if replacement := self._replacement_pmid(outcome):
            return (
                f"{finding}; PMID {replacement} found via {outcome.method} is corroborated by the other cited "
                "fields and is reported instead"
            )
        return f"{finding}; no other resolution strategy found a better-corroborated record"

    @staticmethod
    def _serialize_article(article: dict[str, Any] | None) -> dict[str, Any] | None:
        """Return the article subset used for user-facing evidence reporting."""
        if article is None:
            return None
        return {
            "pmid": article.get("pmid", ""),
            "doi": article.get("doi", ""),
            "title": article.get("title", ""),
            **({"original_title": original} if (original := article.get("original_title")) else {}),
            "journal": article.get("journal", ""),
            "journal_abbrev": article.get("journal_abbrev", ""),
            **({"book": books[0]} if (books := (article.get("container") or {}).get("books")) else {}),
            "year": article.get("year", ""),
            "volume": article.get("volume", ""),
            "issue": article.get("issue", ""),
            "pages": article.get("pages", ""),
            **({"online_year": online} if (online := online_year(article)) else {}),
            "first_author": article_first_author(article),
        }
