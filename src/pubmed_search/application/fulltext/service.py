"""Application service for policy-driven fulltext retrieval orchestration.

Design:
    This module chooses retrieval policy, coordinates source adapters, and
    shapes a tool-friendly result object. It sits above infrastructure clients
    and below the MCP presentation layer, making DDD boundaries explicit.

Maintenance:
    Add policy or orchestration changes here, not in the presentation layer.
    Keep source-specific transport logic delegated to infrastructure factories
    so this service remains testable with pure doubles.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pubmed_search.application.records import labelled_abstract
from pubmed_search.domain.value_objects.article_identifiers import (
    IdentifierValidationError,
    normalize_doi,
    normalize_pmcid,
    normalize_pmid,
    parse_article_identifier,
    try_normalize_doi,
    try_normalize_pmcid,
)
from pubmed_search.shared.article_identity import doi_resolver_url
from pubmed_search.shared.exceptions import ParseError

from .article_ids import EUROPE_PMC_IDS, NCBI_IDS, embargo_until, known_not_in_pmc, look_up_article_ids
from .cited_items import tables_elsewhere
from .coverage import (
    LINK_NOT_REACHED,
    PDF_PREVIEW,
    PDF_READER_MISSING,
    PDF_WITHOUT_TEXT,
    FulltextSkippedSource,
    FulltextSkipReason,
    FulltextSourceError,
    FulltextSourceNotice,
    FulltextSourceNoticeCode,
    classify_link_discovery_error,
    classify_source_failure,
    deadline_exceeded,
    make_notice,
    make_skipped,
    require_source_key,
)
from .doi_check import REGISTRY, DoiCheck
from .explain import table_gap_note, version_note
from .images import PAGE_REFUSED
from .plan import FulltextAccessContext, build_fulltext_plan
from .racing import MIN_USEFUL_BUDGET_SECONDS, FulltextDeadline, HedgedAttempt, HedgedOutcome, run_hedged
from .registry import FulltextRegistry, get_fulltext_registry
from .sections import SectionSelection, render_sections, select_sections

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .sections import FulltextSection
    from .supplied import SuppliedFulltextRecord

SuppliedFulltextLookup = Callable[[list[tuple[str, str]]], Awaitable["SuppliedFulltextRecord | None"]]

logger = logging.getLogger(__name__)

LogLevel = Literal["debug", "info", "warning", "error"]
ProgressCallback = Callable[[float, float, str], Awaitable[None]]
LogCallback = Callable[[LogLevel, str], Awaitable[None]]

# Mirrors shared.settings.DEFAULT_FULLTEXT_DEADLINE_SECONDS; importing settings here
# would load pydantic-settings on every tool import (see tests/test_import_surface.py).
# Overall get_fulltext budget; sources not started in time are reported as skipped.
DEFAULT_FULLTEXT_DEADLINE_SECONDS = 60.0
# Wait this long for one structured source before also asking the next; NCBI's answer within half a second.
DEFAULT_STRUCTURED_HEDGE_SECONDS = 2.0
# An article for which no source has shown a text by now is refused; what is still running is named.
# What a source lists as open (an article by Europe PMC's record, a file being asked for) and a file that is
# arriving may use the whole deadline.
DEFAULT_REFUSAL_SECONDS = 15.0
#: How long the abstract of an article without text, or the image addresses of one with text, may add.
_EXTRA_SECONDS = 8.0
#: How long a text that is there waits to learn whether a DOI is of it.
_DOI_OF_TEXT_SECONDS = 2.0
#: Supplementary files named; an article can have dozens.
_NAMED_FILES = 5
# After this long without an answer the next optional source is asked too.
_OPTIONAL_HEDGE_SECONDS = 1.5
# Silent XML sources keep the optional ones waiting no longer than this.
_XML_LEAD_SECONDS = 8.0
# Europe PMC serves the XML it has within a moment as a rule; after that its record is consulted.
_RECORD_CHECK_SECONDS = 1.5
# Request budget kept back from the downloader so it can return and clean up in time.
_DOWNLOADER_RESERVE_SECONDS = 1.0
_STRUCTURED_STEPS = {
    "pmc_open_access": (2.0, "Trying the PMC Open Access files..."),
    "ncbi_pmc": (2.25, "Trying NCBI PMC (E-utilities) fulltext..."),
    "europe_pmc": (2.5, "Trying Europe PMC fulltext..."),
    "pmc_html": (2.75, "Reading the public PMC article page..."),
}
_STRUCTURED_SOURCES = frozenset({"pmc_open_access", "ncbi_pmc", "europe_pmc", "pmc_html"})
_MAX_PAGE_DOCUMENT_CHARS = 8 * 1024 * 1024
# What belongs to one retrieved text and must come from a single source.
_TEXT_FIELDS = (
    "title",
    "section_selection",
    "content_sections",
    "fulltext_content",
    "references",
    "reference_count",
    "supplements",
    "fulltext_source_name",
    "fulltext_canonical_host",
    "fulltext_provenance",
    "fulltext_license",
    "fulltext_retrieval",
    "fulltext_origin",
    "plain_text",
    "structured_xml",
)


@dataclass(frozen=True)
class FulltextRequest:
    """Normalized request envelope consumed by the fulltext application service."""

    identifier: str | None = None
    pmcid: str | None = None
    pmid: str | None = None
    doi: str | None = None
    sections: str | None = None
    include_figures: bool = False
    extended_sources: bool = False
    allow_browser_session: bool | None = None
    include_pdf_links: bool = True
    explicit_article_read: bool = False
    """The caller explicitly asked to read this one article.

    Only such a request may use per-article sources that must never run in
    batch, search prefetch or other systematic retrieval (the public PMC
    article page). Every other caller keeps the default ``False``.
    """
    max_section_chars: int = 0
    """Split a longer section into parts that can be requested one by one (0: never)."""
    figure_images: bool = False
    """Look up where the images of the requested figures are, and the supplements of a whole article (one request)."""
    not_pmids: tuple[str, ...] = ()
    """PubMed records that Europe PMC gives this DOI by mistake."""
    use_registered_fulltext: bool = True
    """Serve text registered with ``register_fulltext`` instead of re-querying providers."""

    def normalized(self) -> FulltextRequest:
        """Return a strict, canonical request with exactly one public identifier.

        A bare numeric ``identifier`` is always a PMID.  PMCID auto-detection
        therefore requires an explicit ``PMC`` prefix; this prevents long
        PMIDs from silently being reinterpreted as PMC identifiers.
        """
        supplied = [
            name
            for name, value in (
                ("identifier", self.identifier),
                ("pmcid", self.pmcid),
                ("pmid", self.pmid),
                ("doi", self.doi),
            )
            if value is not None
        ]
        if len(supplied) != 1:
            raise IdentifierValidationError("provide exactly one of identifier, pmcid, pmid, or doi")
        if not isinstance(getattr(self, supplied[0]), str):
            raise IdentifierValidationError("article identifiers must be strings")

        if self.identifier is not None:
            parsed = parse_article_identifier(self.identifier)
            return replace(
                self,
                identifier=None,
                pmcid=parsed.value if parsed.kind == "pmcid" else None,
                pmid=parsed.value if parsed.kind == "pmid" else None,
                doi=parsed.value if parsed.kind == "doi" else None,
            )
        if self.pmcid is not None:
            return replace(self, pmcid=normalize_pmcid(self.pmcid))
        if self.pmid is not None:
            return replace(self, pmid=normalize_pmid(self.pmid))
        if self.doi is not None:
            return replace(self, doi=normalize_doi(self.doi))
        raise AssertionError("identifier one-of validation is exhaustive")


@dataclass(frozen=True, slots=True)
class FulltextDownloadNotice:
    """Download facts for presentation; no Markdown or infrastructure types."""

    source: str | None
    source_name: str | None
    retrieved_url: str | None
    has_text: bool
    error: bool
    cut_off: bool = False
    """Some links had not answered when the retrieval was stopped."""


@dataclass
class FulltextServiceResult:
    """Normalized result returned to the tool formatting layer."""

    identifier: str | None = None
    section_selection: SectionSelection | None = None
    pmcid: str | None = None
    pmid: str | None = None
    doi: str | None = None
    unchecked_doi: str | None = None
    """The DOI from Europe PMC, when the registry did not say whether it is of this article."""
    policy_key: str | None = None
    title: str | None = None
    fulltext_content: str | None = None
    content_sections: list[dict[str, Any]] = field(default_factory=list)
    pdf_links: list[dict[str, Any]] = field(default_factory=list)
    sources_tried: list[str] = field(default_factory=list)
    sources_completed: list[str] = field(default_factory=list)
    source_errors: list[FulltextSourceError] = field(default_factory=list)
    source_notices: list[FulltextSourceNotice] = field(default_factory=list)
    sources_skipped: list[FulltextSkippedSource] = field(default_factory=list)
    sources_without_copy: list[str] = field(default_factory=list)
    """Sources that answered and have no copy or link of this article."""
    declared_doi: str | None = None
    """The DOI that the article's own record in PMC names."""
    pmc_embargo_until: str = ""
    """The date from which PMC will show the article, while it does not yet."""
    failed_links: list[tuple[str, str]] = field(default_factory=list)
    """Download links that were tried without getting text, each with a short reason."""
    figures: list[dict[str, Any]] = field(default_factory=list)
    reference_count: int = 0
    references: list[dict[str, Any]] = field(default_factory=list)
    """The parsed reference list (``label``, ``text``, ``pmid``, ``doi``); empty when the source has none."""
    supplements: list[str] = field(default_factory=list)
    """The names of the supplementary files, which are not part of the text."""
    fulltext_source_name: str | None = None
    fulltext_canonical_host: str | None = None
    fulltext_provenance: Literal["direct", "indirect", "derived", "mixed", "supplied"] | None = None
    fulltext_license: dict[str, str] | None = None
    fulltext_retrieval: dict[str, Any] | None = None
    """How the returned body was obtained (source, URL, retrieved_at, license text)."""
    fulltext_origin: Literal["provider", "agent_supplied", "user_supplied"] | None = None
    plain_text: tuple[str, str] | None = None
    """Title and text of a body that came without section structure, as from a PDF."""
    structured_xml: str | None = field(default=None, repr=False)
    """The XML that the text was read from, in which the figures are too."""
    fulltext_plan: list[dict[str, Any]] = field(default_factory=list)
    """Ordered next steps for the host agent when no usable body was obtained."""
    fulltext_plan_reason: Literal["no_body", "unstructured_text"] | None = None
    abstract: str | None = None
    """The abstract of an article whose body was not obtained; ``None`` when there is a body."""
    supplied_fulltext: dict[str, Any] | None = None
    """A registration found for the article but not served (it has no body text)."""
    extended_sources_attempted: bool = False
    fallback_notice: FulltextDownloadNotice | None = None
    deadline_seconds: float | None = None
    waited_seconds: float | None = None
    """How long a source without any sign of the text was waited for; the reader is told what was cut off."""

    def __post_init__(self) -> None:
        for field_name, sources in (
            ("sources_tried", self.sources_tried),
            ("sources_completed", self.sources_completed),
        ):
            for source in sources:
                require_source_key(source)
            if len(sources) != len(set(sources)):
                msg = f"FulltextServiceResult.{field_name} must not contain duplicate source keys"
                raise ValueError(msg)
        attempted = set(self.sources_tried)
        if not set(self.sources_completed).issubset(attempted):
            msg = "Completed fulltext sources must be a subset of attempted sources"
            raise ValueError(msg)
        if any(error.source not in attempted for error in self.source_errors):
            msg = "Fulltext source errors must belong to attempted sources"
            raise ValueError(msg)
        if any(notice.source not in attempted for notice in self.source_notices):
            msg = "Fulltext source notices must belong to attempted sources"
            raise ValueError(msg)
        if any(skipped.source in attempted for skipped in self.sources_skipped):
            msg = "Skipped fulltext sources cannot also be attempted"
            raise ValueError(msg)

    @property
    def unanswered_hosts(self) -> list[str]:
        """Hosts of download links that were not waited for; they neither refused nor failed."""
        return sorted(
            {urlsplit(url).hostname or url for url, reason in self.failed_links if reason == LINK_NOT_REACHED}
        )

    @property
    def has_retrieved_text(self) -> bool:
        """A missing section is not a failed download and must not fan out to PDFs."""
        return bool(self.fulltext_content or (self.section_selection and self.section_selection.body_available))

    @property
    def coverage_status(self) -> Literal["complete", "partial", "unavailable"]:
        """Describe whether every source the policy wanted actually completed.

        A source skipped at the deadline is unchecked, so coverage cannot be
        complete even though nothing failed.
        """
        if not self.source_errors and not self.sources_skipped:
            return "complete"
        if self.sources_completed or self.fulltext_content or self.pdf_links or self.figures:
            return "partial"
        return "unavailable"

    def record_source_attempted(self, source: str) -> None:
        source = require_source_key(source)
        if any(skipped.source == source for skipped in self.sources_skipped):
            msg = "A skipped fulltext source cannot be attempted"
            raise ValueError(msg)
        if source not in self.sources_tried:
            self.sources_tried.append(source)

    def record_source_completed(self, source: str) -> None:
        source = require_source_key(source)
        if source not in self.sources_tried:
            msg = "A fulltext source must be attempted before it can complete"
            raise ValueError(msg)
        if source not in self.sources_completed:
            self.sources_completed.append(source)

    def record_source_error(self, source: str, error: FulltextSourceError | None = None) -> None:
        """Record the first classified failure of an attempted source."""
        source = require_source_key(source)
        if source not in self.sources_tried:
            msg = "A fulltext source must be attempted before it can fail"
            raise ValueError(msg)
        if error is not None and error.source != source:
            msg = "A fulltext source error must describe the failing source"
            raise ValueError(msg)
        if all(issue.source != source for issue in self.source_errors):
            self.source_errors.append(error or FulltextSourceError(source=source))

    def record_source_notice(self, source: str, code: FulltextSourceNoticeCode, message: str = "") -> None:
        """Record a non-error outcome the agent must not misread as fulltext."""
        source = require_source_key(source)
        if source not in self.sources_tried:
            msg = "A fulltext source must be attempted before it can carry a notice"
            raise ValueError(msg)
        if all(notice.source != source or notice.code != code for notice in self.source_notices):
            self.source_notices.append(make_notice(source, code, message))

    def record_source_skipped(self, source: str, reason: FulltextSkipReason = "deadline") -> None:
        """Record a policy source that was never started."""
        source = require_source_key(source)
        if source in self.sources_tried:
            msg = "An attempted fulltext source cannot be skipped"
            raise ValueError(msg)
        if all(skipped.source != source for skipped in self.sources_skipped):
            self.sources_skipped.append(make_skipped(source, reason))


def _supplements_note(pmcid: str, files: Sequence[str], addresses: Mapping[str, str | None] | None = None) -> str:
    """Which supplementary files were not read, and where they are.

    That is their folder among the files that PMC gives to programs, when *addresses* has all of them there, and
    else the page of the article.
    """
    unnamed = len(files) - _NAMED_FILES
    named = ", ".join(files[:_NAMED_FILES]) + (f" and {unnamed} more" if unnamed > 0 else "")
    page = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
    found = [(addresses or {}).get(name) or "" for name in files]
    folders = {
        url.removesuffix(name) if url.endswith(f"/{name}") else "" for name, url in zip(files, found, strict=True)
    }
    place = f"at {page}"
    if len(folders) == 1 and (folder := folders.pop()):
        place = f"at {found[0]}" if len(files) == 1 else f"each at {folder} + its name"
        place = f"all named at {page}, {place}" if unnamed > 0 else place
    return f"{len(files)} supplementary file{'s' if len(files) > 1 else ''} not read: {named}; {place}"


def _request_identifiers(request: FulltextRequest) -> list[tuple[str, str]]:
    return [(kind, str(value)) for kind in ("pmcid", "pmid", "doi") if (value := getattr(request, kind))]


def _supplied_host(record: SuppliedFulltextRecord) -> str:
    url = record.provenance.source_url
    if url:
        host = url.split("://", 1)[-1].split("/", 1)[0].split("@")[-1]
        return f"{host} (via {record.origin})"
    return f"Local file (via {record.origin})"


@dataclass(frozen=True, slots=True)
class _StructuredDocument:
    """Parsed JATS (or PMC page) from one structured source, before section selection."""

    parsed: dict[str, Any] | None
    restricted: bool = False
    page: dict[str, str] | None = None
    """PMC article-page facts: url, retrieved_at, pdf_url, courtesy_note."""
    pdf_only: bool = False
    """The source itself says that it has the text only as a PDF (for example of a scanned article)."""
    xml: str | None = None
    licence_notice: bool = False
    """PMC shows only a notice that the licence of the preprint does not allow a copy there."""
    not_open: bool = False
    """The source's record rules out a text there, so its answer was not waited for."""

    @property
    def has_body(self) -> bool:
        if not self.parsed or self.restricted or self.pdf_only or self.licence_notice:
            return False
        return any(str(section.get("content") or "").strip() for section in self.parsed.get("sections", []))


def _named_doi(parsed: Mapping[str, Any]) -> object:
    """The DOI that a parsed text names as its own."""
    return (parsed.get("article_ids") or parsed).get("doi")


class _StructuredProgress:
    """How far the structured PMC copies are, for the sources that would be asked next."""

    def __init__(self, on_doi: Callable[[object], None] | None = None) -> None:
        """*on_doi* is given the DOI that an XML copy names, before the slower copies are read."""
        self._on_doi = on_doi
        self.open_access = False
        self.pdf_only = False
        """An XML copy says that PMC has the text only as a PDF."""
        self._xml_left = 0
        self._no_xml = asyncio.Event()
        self._ended = asyncio.Event()

    def follow_xml(
        self, read: Callable[[], Awaitable[_StructuredDocument]]
    ) -> Callable[[], Awaitable[_StructuredDocument]]:
        self._xml_left += 1

        async def follow() -> _StructuredDocument:
            has_body = False
            try:
                document = await read()
                has_body = document.has_body
                self.pdf_only |= document.pdf_only
                if self._on_doi is not None:
                    self._on_doi(_named_doi(document.parsed or {}))
                return document
            finally:
                self._xml_left -= 1
                if not self._xml_left and not has_body:
                    self._no_xml.set()

        return follow

    def end(self) -> None:
        self._no_xml.set()
        self._ended.set()

    async def ended(self) -> None:
        """Return when no structured copy is being read any more, at the latest when the patience is over."""
        await self._ended.wait()

    async def leaves_room(self) -> None:
        """Return when the next sources should be asked, or when the structured copies are done."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._no_xml.wait(), _XML_LEAD_SECONDS)
        if self.open_access:
            await self._no_xml.wait()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._ended.wait(), _OPTIONAL_HEDGE_SECONDS)


@dataclass(frozen=True, slots=True)
class _Stage:
    """One further source of an article without structured text."""

    collect: Callable[[FulltextServiceResult], Awaitable[None]]
    limit: FulltextDeadline | None = None


class FulltextService:
    """Policy-driven fulltext orchestration application service."""

    def __init__(
        self,
        *,
        registry: FulltextRegistry | None = None,
        europe_pmc_client_factory: Callable[[], Any],
        unpaywall_client_factory: Callable[[], Any],
        core_client_factory: Callable[[], Any],
        downloader_factory: Callable[[], Any],
        figure_client_factory: Callable[[], Any] | None = None,
        institutional_client_factory: Callable[[], Any] | None = None,
        structured_xml_fetcher: Callable[[str], Awaitable[str | None]] | None = None,
        ncbi_pmc_client_factory: Callable[[], Any] | None = None,
        ncbi_xml_fetcher: Callable[[str], Awaitable[str | None]] | None = None,
        pmc_files_client_factory: Callable[[], Any] | None = None,
        pmc_files_xml_fetcher: Callable[[str], Awaitable[str | None]] | None = None,
        cached_structured_sources: Callable[[str], frozenset[str]] | None = None,
        article_page_fetcher: Callable[[str], Awaitable[str | None]] | None = None,
        supplied_fulltext_lookup: SuppliedFulltextLookup | None = None,
        access_context: FulltextAccessContext | None = None,
        deadline_seconds: float | None = DEFAULT_FULLTEXT_DEADLINE_SECONDS,
        structured_hedge_seconds: float = DEFAULT_STRUCTURED_HEDGE_SECONDS,
        refusal_seconds: float = DEFAULT_REFUSAL_SECONDS,
        record_reader: Callable[[str], Awaitable[Mapping[str, Any] | None]] | None = None,
        file_addresses: Callable[[str, Sequence[str], Sequence[str], bool], Awaitable[Mapping[str, str | None]]]
        | None = None,
        registered_doi: Callable[[str], Awaitable[Mapping[str, Any] | None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            isinstance(structured_hedge_seconds, bool)
            or not isinstance(structured_hedge_seconds, (int, float))
            or not 0 <= structured_hedge_seconds < float("inf")
        ):
            raise ValueError("structured_hedge_seconds must be a finite, non-negative number")
        FulltextDeadline(deadline_seconds, clock=clock)  # validate eagerly
        self._registry = registry or get_fulltext_registry()
        self._europe_pmc_client_factory = europe_pmc_client_factory
        self._unpaywall_client_factory = unpaywall_client_factory
        self._core_client_factory = core_client_factory
        self._downloader_factory = downloader_factory
        self._figure_client_factory = figure_client_factory
        self._institutional_client_factory = institutional_client_factory
        self._structured_xml_fetcher = structured_xml_fetcher
        self._ncbi_pmc_client_factory = ncbi_pmc_client_factory
        self._ncbi_xml_fetcher = ncbi_xml_fetcher
        self._pmc_files_client_factory = pmc_files_client_factory
        self._pmc_files_xml_fetcher = pmc_files_xml_fetcher
        self._cached_structured_sources = cached_structured_sources
        self._article_page_fetcher = article_page_fetcher
        self._supplied_lookup = supplied_fulltext_lookup
        self._access_context = access_context or FulltextAccessContext(
            article_page_enabled=article_page_fetcher is not None
        )
        self._deadline_seconds = deadline_seconds
        self._hedge_seconds = float(structured_hedge_seconds)
        self._refusal_seconds = refusal_seconds
        self._record_reader = record_reader
        self._file_addresses = file_addresses
        self._registered_doi = registered_doi
        self._clock = clock

    async def retrieve(
        self,
        request: FulltextRequest,
        *,
        progress: ProgressCallback | None = None,
        log: LogCallback | None = None,
    ) -> FulltextServiceResult:
        """Execute fulltext retrieval according to registry policy.

        Structured PMC sources run first. NCBI is preferred, its Open Access
        files before its E-utilities; Europe PMC is hedged in when both fail,
        have no body, or are slow. Optional
        link/PDF sources then run only while the overall deadline allows, and
        every source's fate (completed, failed with a typed reason, superseded,
        skipped at the deadline) is recorded for the agent.

        Text registered earlier with ``register_fulltext`` for the same
        article is served first (labelled as supplied and unverified) unless
        the request opts out. A registration without body text never stops
        the providers from being queried; it is reported as
        ``supplied_fulltext`` with a ``supplied_no_body`` notice. When no
        usable body is obtained, the result carries an ordered
        ``fulltext_plan`` for the host agent.
        """
        given = request = request.normalized()
        deadline = FulltextDeadline(self._deadline_seconds, clock=self._clock)
        supplied = await self._lookup_supplied(request, _request_identifiers(request))
        if supplied is not None and supplied.has_body:
            result = self._new_result(request, "registered_fulltext", deadline)
            self._apply_supplied(supplied, request, result)
            result.fulltext_plan, result.fulltext_plan_reason = build_fulltext_plan(
                result, request, self._access_context
            )
            return result
        noted = supplied
        known = set(_request_identifiers(request))
        patience = deadline.capped(self._refusal_seconds)
        refusal = deadline.capped(self._refusal_seconds)
        lookup_deadline = deadline.capped(self._refusal_seconds)
        request, metadata_outcomes = await self._resolve_identifiers(request, lookup_deadline)
        doi_check = self._doi_check(request, known, metadata_outcomes, deadline)
        resolved = [pair for pair in _request_identifiers(request) if pair not in known]
        supplied = await self._lookup_supplied(request, resolved) if resolved else None
        if supplied is not None and doi_check is not None:
            request = replace(request, doi=await doi_check.own_doi())
            resolved = [pair for pair in _request_identifiers(request) if pair not in known]
            supplied = await self._lookup_supplied(request, resolved)
        if supplied is not None and await self._has_foreign_record(request, known, metadata_outcomes, [], deadline):
            return await self._without_record(given, request.pmid, progress, log)
        if supplied is not None and supplied.has_body:
            result = self._new_result(request, "registered_fulltext", deadline)
            await self._record_hedged_outcomes(result, metadata_outcomes, log, lookup_deadline)
            self._apply_supplied(supplied, request, result)
            result.fulltext_plan, result.fulltext_plan_reason = build_fulltext_plan(
                result, request, self._access_context
            )
            return result
        noted = noted or supplied
        policy = self._registry.resolve_policy(
            pmcid=request.pmcid,
            pmid=request.pmid,
            doi=request.doi,
            extended_sources=request.extended_sources,
        )
        result = FulltextServiceResult(
            identifier=request.identifier,
            pmcid=request.pmcid,
            pmid=request.pmid,
            doi=request.doi,
            policy_key=policy.key,
            deadline_seconds=deadline.seconds,
        )
        await self._record_hedged_outcomes(result, metadata_outcomes, log, lookup_deadline)
        if not request.pmcid:
            result.pmc_embargo_until = embargo_until(metadata_outcomes)
            if known_not_in_pmc(metadata_outcomes) and not result.pmc_embargo_until:
                result.sources_without_copy.append("pmc")
        if noted is not None:
            result.record_source_attempted("registered_fulltext")
            result.record_source_completed("registered_fulltext")
            result.record_source_notice("registered_fulltext", "supplied_no_body")
            result.supplied_fulltext = noted.note_summary()

        parts = await self._find_text(
            request, result, policy.sources, metadata_outcomes, doi_check, progress, log, patience, deadline
        )
        if await self._has_foreign_record(request, known, metadata_outcomes, parts, deadline):
            return await self._without_record(given, request.pmid, progress, log)
        self._merge_parts(result, parts)
        if not request.doi:
            result.doi = next((doi for part in parts if (doi := try_normalize_doi(part.declared_doi))), None)
        if doi_check is not None:
            only_shown = result.has_retrieved_text and not (request.include_pdf_links or request.extended_sources)
            own_doi = await (doi_check.own_doi(_DOI_OF_TEXT_SECONDS) if only_shown else doi_check.own_doi())
            result.doi = own_doi
            # Without a text it still matters that the sources were asked before the DOI was known.
            if REGISTRY in doi_check.errors and not (doi_check.is_declared and result.has_retrieved_text):
                result.unchecked_doi = doi_check.doi
                for source, error in doi_check.errors.items():
                    result.record_source_attempted(source)
                    result.record_source_error(source, classify_source_failure(source, error))
            request = replace(request, doi=own_doi)
        result.waited_seconds = patience.seconds
        records = [
            row
            for outcome in metadata_outcomes
            if isinstance(row := outcome.value, dict) and row.get("pmid") in {None, "", request.pmid}
        ]
        recorded_title = next((row["title"] for row in records if row.get("title")), None)
        # A source asked by DOI can call the article by another name; only a text comes with its own title.
        result.title = (result.title or recorded_title) if result.has_retrieved_text else recorded_title or result.title
        result.abstract = result.abstract or next((row["abstract"] for row in records if row.get("abstract")), None)
        if result.has_retrieved_text:
            if result.plain_text and result.abstract:
                # The abstract of the record is clean and can be asked for; the running text is neither.
                self._apply_plain_text(*result.plain_text, request, result, abstract=result.abstract)
            result.abstract = None
            await self._add_links(request, result, policy.sources, progress, log, deadline)
            if request.figure_images:
                await self._add_file_addresses(
                    result, whole=not request.sections, on_page=request.explicit_article_read
                )
        else:
            await self._add_abstract(result)

        if request.include_figures and request.pmcid and self._figure_client_factory is not None:
            # Without the XML, the sources of the figures are those that were just asked for the text in vain.
            await self._run_bounded(
                "pmc_figures",
                result,
                deadline if result.structured_xml else refusal,
                partial(self._collect_figures, request, result, log),
            )

        result.pdf_links = self._deduplicate_link_rows(result.pdf_links)
        result.fulltext_plan, result.fulltext_plan_reason = build_fulltext_plan(result, request, self._access_context)
        return result

    async def _without_record(
        self, given: FulltextRequest, pmid: str | None, progress: ProgressCallback | None, log: LogCallback | None
    ) -> FulltextServiceResult:
        """Retrieve again, without the PubMed record that has the caller's DOI by mistake."""
        others = replace(given, not_pmids=(*given.not_pmids, str(pmid)))
        return await self.retrieve(others, progress=progress, log=log)

    async def _add_abstract(self, result: FulltextServiceResult) -> None:
        """Give the reader of an article without a body at least its abstract."""
        if result.abstract or not result.pmid or self._record_reader is None:
            return
        try:
            record = await asyncio.wait_for(self._record_reader(result.pmid), _EXTRA_SECONDS)
            result.abstract = labelled_abstract(record or {})
        except Exception as exc:
            logger.warning("Reading the abstract failed (%s)", type(exc).__name__)

    async def _add_file_addresses(self, result: FulltextServiceResult, *, whole: bool, on_page: bool) -> None:
        """Write under each requested figure caption where its image is, and in the notice where the supplements are.

        A caption also says that no address was found. Nothing is asked for the supplements alone, except for the
        *whole* article. Its PMC page is asked for the images too with *on_page*, which is for one article that was
        asked for.
        """
        selection = result.section_selection
        figures = [section for section in selection.sections if section.images is not None] if selection else []
        if selection is None or not (figures or result.supplements) or not result.pmcid:
            return
        files = [name for section in figures for name in section.images or () if not name.startswith("https://")]
        addresses: Mapping[str, str | None] = {}
        if (files or (whole and result.supplements)) and self._file_addresses is not None:
            try:
                addresses = await asyncio.wait_for(
                    self._file_addresses(result.pmcid, files, result.supplements, on_page), _EXTRA_SECONDS + 1
                )
            except Exception as exc:
                logger.warning("Looking up file addresses failed (%s)", type(exc).__name__)
        result.source_notices = [
            replace(notice, message=_supplements_note(result.pmcid, result.supplements, addresses))
            if notice.code == "supplements_not_read"
            else notice
            for notice in result.source_notices
        ]
        if not figures:
            return

        def with_images(section: FulltextSection) -> FulltextSection:
            names = section.images or ()
            found = {name: name if name.startswith("https://") else addresses.get(name) for name in names}
            known = [url for url in found.values() if url and url != PAGE_REFUSED]
            lines = [f"Image: {url}" for url in known]
            page = f"https://pmc.ncbi.nlm.nih.gov/articles/{result.pmcid}/"
            if not names:
                lines.append(f"Image: none in the source; see {page}")
            elif PAGE_REFUSED in found.values():
                lines.append(f"Image: address not known, {PAGE_REFUSED}; ask again in a few minutes, or open {page}")
            elif any(url is None and name not in addresses for name, url in found.items()):
                lines.append(f"Image: address not known, the lookup did not finish; retry, or see {page}")
            elif None in found.values():
                alone = "not in the PMC Open Access files; read this article alone to look on its page,"
                lines.append(f"Image: {'no address found; see' if on_page else alone} {page}")
            images = tuple(url if url in known else name for name, url in found.items())
            return replace(section, content="\n".join([section.content, *lines]), images=images)

        changed = {section: with_images(section) for section in figures}
        result.section_selection = replace(
            selection,
            outline=tuple(changed.get(section, section) for section in selection.outline),
            sections=tuple(changed.get(section, section) for section in selection.sections),
        )
        result.content_sections = [section.to_dict() for section in result.section_selection.sections]
        result.fulltext_content = render_sections(result.section_selection.sections)

    async def _find_text(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        policy_sources: tuple[str, ...],
        metadata_outcomes: list[HedgedOutcome[dict[str, Any] | None]],
        doi_check: DoiCheck | None,
        progress: ProgressCallback | None,
        log: LogCallback | None,
        patience: FulltextDeadline,
        deadline: FulltextDeadline,
    ) -> list[FulltextServiceResult]:
        """Ask the sources for the text, each on its own part of the result, until one has it.

        The structured PMC copies have precedence: the other sources are asked once every XML copy
        turned out unusable and the article page needs longer than the others would wait, or when the
        XML sources stay silent. From then on each source gets a short lead over the next, so that one
        slow host does not add its whole timeout to the answer. What they find has no sections or tables
        and can be a mere abstract page, so it is used only when no structured copy is being read any more.
        """
        parts: list[FulltextServiceResult] = []
        settled = asyncio.Event()
        structured = _StructuredProgress(doi_check.declared if doi_check is not None else None)

        def new_part() -> FulltextServiceResult:
            parts.append(self._new_result(request, str(result.policy_key), deadline))
            return parts[-1]

        async def read_structured() -> None:
            part = new_part()
            record = next((o.value for o in metadata_outcomes if o.source == EUROPE_PMC_IDS), None)
            try:
                await self._collect_structured(
                    request, part, policy_sources, record, structured, progress, log, patience, deadline, settled
                )
                if doi_check is not None:
                    doi_check.declared(part.declared_doi)
                self._note_other_version(part, metadata_outcomes)
            finally:
                structured.end()
            if part.has_retrieved_text:
                settled.set()

        async def read_others() -> None:
            await structured.leaves_room()
            if settled.is_set():
                return
            own = request if doi_check is None else replace(request, doi=await doi_check.own_doi())
            stages = self._optional_stages(own, policy_sources, progress, log, patience, deadline)
            by_source: dict[str, FulltextServiceResult] = {}

            async def run(source: str, stage: _Stage) -> bool:
                part = by_source[source] = new_part()
                await self._run_bounded(source, part, patience, partial(stage.collect, part), limit=stage.limit)
                return part.has_retrieved_text

            outcomes = await run_hedged(
                [HedgedAttempt(source, partial(run, source, stage)) for source, stage in stages.items()],
                usable=bool,
                hedge_after=_OPTIONAL_HEDGE_SECONDS,
                deadline=deadline,
                until=settled,
            )
            for outcome in outcomes:
                if outcome.error is not None:
                    raise outcome.error
                if outcome.skipped_by_deadline or outcome.stopped is not None:
                    part = by_source.get(outcome.source) or new_part()
                    await self._record_hedged_outcomes(part, [outcome], log, deadline)
            if any(outcome.value for outcome in outcomes):
                await structured.ended()
                settled.set()

        readers = [read_others()]
        if request.pmcid and _STRUCTURED_SOURCES.intersection(policy_sources):
            readers.insert(0, read_structured())
        else:
            structured.end()
        tasks = [asyncio.ensure_future(reader) for reader in readers]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
        return parts

    def _optional_stages(
        self,
        request: FulltextRequest,
        policy_sources: tuple[str, ...],
        progress: ProgressCallback | None,
        log: LogCallback | None,
        patience: FulltextDeadline,
        deadline: FulltextDeadline,
    ) -> dict[str, _Stage]:
        """The sources to ask for an article without structured text, in policy order."""

        def stage(step: float, message: str, collect: Callable[[FulltextServiceResult], Awaitable[None]]) -> _Stage:
            async def announced(part: FulltextServiceResult) -> None:
                await self._report_progress(progress, step, 6, message)
                await collect(part)

            return _Stage(announced)

        def download(source: Literal["extended", "pdf_retrieval_fallback"]) -> _Stage:
            async def collect(part: FulltextServiceResult) -> None:
                extended = source == "extended"
                part.extended_sources_attempted = extended
                message = "Checking extended fulltext sources" if extended else "Trying multi-source PDF retrieval"
                await self._report_progress(progress, 5 if extended else 5.5, 6, f"{message}...")
                await self._collect_download(request, part, log, source=source, patience=patience, deadline=deadline)

            # The downloader keeps to the patience itself, and may finish a file that is arriving.
            return _Stage(collect, limit=deadline)

        stages: dict[str, _Stage] = {}
        for source in policy_sources:
            if source == "unpaywall" and request.doi:
                stages[source] = stage(
                    3, "Checking Unpaywall open-access locations...", partial(self._collect_unpaywall, request, log=log)
                )
            elif source == "institutional" and request.doi and self._institutional_client_factory is not None:
                stages[source] = stage(
                    3,
                    "Trying institutional direct/EZproxy fetch...",
                    partial(self._collect_institutional, request, log=log),
                )
            elif source == "core" and request.doi:
                stages[source] = stage(4, "Trying CORE fallback...", partial(self._collect_core, request, log=log))
            elif source == "extended" and request.extended_sources:
                stages[source] = download("extended")
            elif source == "pdf_retrieval_fallback" and not request.extended_sources:
                stages[source] = download("pdf_retrieval_fallback")
        return stages

    async def _add_links(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        policy_sources: tuple[str, ...],
        progress: ProgressCallback | None,
        log: LogCallback | None,
        deadline: FulltextDeadline,
    ) -> None:
        """Collect the links the caller wants besides a text that has been read."""
        if (
            "unpaywall" in policy_sources
            and request.doi
            and request.include_pdf_links
            and "unpaywall" not in result.sources_tried
        ):
            await self._report_progress(progress, 3, 6, "Checking Unpaywall open-access locations...")
            await self._run_bounded(
                "unpaywall", result, deadline, partial(self._collect_unpaywall, request, result, log=log)
            )
        if "extended" in policy_sources and request.extended_sources and not result.extended_sources_attempted:
            await self._report_progress(progress, 5, 6, "Checking extended fulltext sources...")
            collect = partial(
                self._collect_download, request, result, log, source="extended", patience=deadline, deadline=deadline
            )
            result.extended_sources_attempted = not deadline.expired
            await self._run_bounded("extended", result, deadline, collect)

    @staticmethod
    def _merge_parts(result: FulltextServiceResult, parts: list[FulltextServiceResult]) -> None:
        """Bring together what each source reported; the text comes from the first part that has one."""
        text = next((part for part in parts if part.has_retrieved_text), None)
        if text is None:
            text = next((part for part in parts if part.section_selection is not None), None)
        if text is not None:
            for name in _TEXT_FIELDS:
                setattr(result, name, getattr(text, name))
            result.pmid = result.pmid or text.pmid
        for part in parts:
            if not result.references:
                result.references, result.reference_count = part.references, part.reference_count
            result.structured_xml = result.structured_xml or part.structured_xml
            result.title = result.title or part.title
            result.abstract = result.abstract or part.abstract
            for source in part.sources_tried:
                result.record_source_attempted(source)
            for source in part.sources_completed:
                result.record_source_completed(source)
            for error in part.source_errors:
                result.record_source_error(error.source, error)
            for notice in part.source_notices:
                result.record_source_notice(notice.source, notice.code, notice.message)
            result.sources_without_copy += part.sources_without_copy
            result.failed_links += part.failed_links
            result.pdf_links += part.pdf_links
            result.fallback_notice = result.fallback_notice or part.fallback_notice
            result.extended_sources_attempted |= part.extended_sources_attempted
        for skipped in (skipped for part in parts for skipped in part.sources_skipped):
            if skipped.source not in result.sources_tried:
                result.record_source_skipped(skipped.source, skipped.reason)

    @staticmethod
    def _note_other_version(
        result: FulltextServiceResult, metadata_outcomes: list[HedgedOutcome[dict[str, Any] | None]]
    ) -> None:
        """Compare the title of the text with that of the record, which a PMCID request has not read."""
        if not result.has_retrieved_text:
            return
        record = next((outcome.value for outcome in metadata_outcomes if isinstance(outcome.value, dict)), {})
        if note := version_note(result.title, record):
            result.record_source_notice(result.sources_completed[-1], "other_version", note)

    @staticmethod
    def _new_result(request: FulltextRequest, policy_key: str, deadline: FulltextDeadline) -> FulltextServiceResult:
        return FulltextServiceResult(
            identifier=request.identifier,
            pmcid=request.pmcid,
            pmid=request.pmid,
            doi=request.doi,
            policy_key=policy_key,
            deadline_seconds=deadline.seconds,
        )

    async def _lookup_supplied(
        self, request: FulltextRequest, identifiers: list[tuple[str, str]]
    ) -> SuppliedFulltextRecord | None:
        """Find text registered for this article; a store problem never fails the read."""
        if self._supplied_lookup is None or not request.use_registered_fulltext or not identifiers:
            return None
        try:
            return await self._supplied_lookup(identifiers)
        except Exception as exc:
            logger.warning("Supplied-fulltext lookup failed (%s)", type(exc).__name__)
            return None

    def _apply_supplied(
        self,
        record: SuppliedFulltextRecord,
        request: FulltextRequest,
        result: FulltextServiceResult,
    ) -> None:
        """Serve registered text with its provenance; never as provider-verified fulltext."""
        source = "registered_fulltext"
        result.record_source_attempted(source)
        result.record_source_completed(source)
        result.record_source_notice(source, "supplied_not_verified")
        parsed = record.as_parsed_document()
        selection = self._apply_sections(parsed, request, result)
        result.title = record.title or result.title
        for kind in ("pmid", "pmcid", "doi"):
            if not getattr(result, kind) and record.identifiers.get(kind):
                setattr(result, kind, record.identifiers[kind])
        if not selection.body_available:
            return
        who = "User" if record.origin == "user_supplied" else "Agent"
        result.fulltext_source_name = f"{who}-supplied fulltext (unverified)"
        result.fulltext_canonical_host = _supplied_host(record)
        # Never "indirect": that is the Europe PMC mirror; supplied text is its own class.
        result.fulltext_provenance = "supplied"
        result.fulltext_origin = record.origin
        # A license the supplier saw belongs to the copy's provenance, not the article.
        result.fulltext_license = None
        result.fulltext_retrieval = record.retrieval_summary()

    async def _run_bounded(
        self,
        source: str,
        result: FulltextServiceResult,
        deadline: FulltextDeadline,
        operation: Callable[[], Awaitable[None]],
        *,
        limit: FulltextDeadline | None = None,
    ) -> None:
        """Run one optional source inside the remaining budget.

        Args:
            source: Its key in the coverage report.
            result: Where its fate is recorded.
            deadline: After it the source is not started.
            operation: Collects from the source.
            limit: How long a started source may run, when that is longer than *deadline*.
        """
        if deadline.expired:
            result.record_source_skipped(source)
            return
        limit = limit or deadline
        remaining = limit.remaining()
        result.record_source_attempted(source)
        try:
            if remaining is None:
                await operation()
            else:
                await asyncio.wait_for(operation(), timeout=remaining)
        except asyncio.TimeoutError:
            # Collectors classify their own provider failures; only the
            # request deadline escapes them as a timeout here.
            logger.warning("Fulltext source %s stopped at the request deadline", source)
            result.record_source_error(source, deadline_exceeded(source, limit.seconds))

    async def _resolve_identifiers(
        self, request: FulltextRequest, deadline: FulltextDeadline
    ) -> tuple[FulltextRequest, list[HedgedOutcome[dict[str, Any] | None]]]:
        """Complete a PMID or DOI before policy selection: PMC sources need the PMCID, others the DOI."""
        if not (request.pmid or request.doi):
            return request, []
        found, outcomes = await look_up_article_ids(
            partial(self._fetch_europe_pmc_metadata, request),
            partial(self._fetch_ncbi_metadata, request) if self._ncbi_pmc_client_factory is not None else None,
            hedge_after=self._hedge_seconds,
            deadline=deadline,
        )
        completed = replace(
            request,
            pmcid=request.pmcid or found["pmcid"],
            pmid=request.pmid or found["pmid"],
            doi=request.doi or found["doi"],
        )
        return completed, outcomes

    def _doi_check(
        self,
        request: FulltextRequest,
        known: set[tuple[str, str]],
        outcomes: list[HedgedOutcome[dict[str, Any] | None]],
        deadline: FulltextDeadline,
    ) -> DoiCheck | None:
        """What has to be asked about a DOI that neither the caller nor NCBI gives; None when nothing has."""
        if not request.doi or ("doi", request.doi) in known or self._registered_doi is None:
            return None
        records = {outcome.source: outcome.value for outcome in outcomes if isinstance(outcome.value, dict)}
        if try_normalize_doi(records.get(NCBI_IDS, {}).get("doi")) == request.doi:
            return None
        return DoiCheck(
            request.doi,
            records.get(EUROPE_PMC_IDS, {}),
            self._registered_doi,
            deadline,
            ask_pubmed=partial(self._record_reader, request.pmid) if self._record_reader and request.pmid else None,
        )

    async def _has_foreign_record(
        self,
        request: FulltextRequest,
        known: set[tuple[str, str]],
        outcomes: list[HedgedOutcome[dict[str, Any] | None]],
        parts: list[FulltextServiceResult],
        deadline: FulltextDeadline,
    ) -> bool:
        """Whether Europe PMC has the DOI that the caller gave at the PubMed record of another article."""
        records = {outcome.source: outcome.value for outcome in outcomes if isinstance(outcome.value, dict)}
        record = records.get(EUROPE_PMC_IDS, {})
        if (
            self._registered_doi is None
            or not request.doi
            or ("doi", request.doi) not in known
            or record.get("source") != "MED"
            or record.get("pmid") != request.pmid
            or records.get(NCBI_IDS, {}).get("doi") == request.doi
            or any(part.declared_doi == request.doi for part in parts)
        ):
            return False
        check = DoiCheck(request.doi, record, self._registered_doi, deadline)
        await check.own_doi()
        return check.is_foreign

    async def _fetch_europe_pmc_metadata(self, request: FulltextRequest) -> dict[str, Any] | None:
        client = self._europe_pmc_client_factory()
        if request.pmid:
            article = await client.get_article("MED", request.pmid, result_type="core")
            return article if isinstance(article, dict) else None
        found = await client.search(f'DOI:"{request.doi}"', limit=5)
        rows = [
            row
            for row in found["results"]
            if try_normalize_doi(row.get("doi")) == request.doi and row.get("pmid") not in request.not_pmids
        ]
        return next((row for row in rows if row.get("pmc_id")), rows[0] if rows else None)

    async def _fetch_ncbi_metadata(self, request: FulltextRequest) -> dict[str, Any] | None:
        if self._ncbi_pmc_client_factory is None:
            return None
        client = self._ncbi_pmc_client_factory()
        article = await (
            client.resolve_article_ids(request.pmid) if request.pmid else client.find_article_ids(request.doi)
        )
        return article if isinstance(article, dict) else None

    async def _record_hedged_outcomes(
        self,
        result: FulltextServiceResult,
        outcomes: list[HedgedOutcome[Any]],
        log: LogCallback | None,
        deadline: FulltextDeadline,
    ) -> None:
        """Translate hedged attempt outcomes into coverage facts."""
        for outcome in outcomes:
            if outcome.skipped_by_deadline:
                result.record_source_skipped(outcome.source)
                continue
            if not outcome.started:
                continue
            result.record_source_attempted(outcome.source)
            if outcome.stopped == "superseded":
                result.record_source_notice(outcome.source, "superseded")
            elif outcome.stopped == "deadline":
                result.record_source_error(outcome.source, deadline_exceeded(outcome.source, deadline.seconds))
            elif outcome.error is not None:
                await self._record_failure(result, outcome.source, outcome.error, log)
            else:
                result.record_source_completed(outcome.source)

    async def _record_failure(
        self,
        result: FulltextServiceResult,
        source: str,
        error: BaseException,
        log: LogCallback | None,
    ) -> None:
        """Classify one sanitized source failure and tell the client why."""
        failure = classify_source_failure(source, error)
        logger.warning("Fulltext source %s failed (%s: %s)", source, failure.code, type(error).__name__)
        result.record_source_error(source, failure)
        await self._report_log(log, "warning", f"Fulltext source {source}: {failure.message}")

    async def _collect_structured(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        policy_sources: tuple[str, ...],
        record: dict[str, Any] | None,
        state: _StructuredProgress,
        progress: ProgressCallback | None,
        log: LogCallback | None,
        patience: FulltextDeadline,
        deadline: FulltextDeadline,
        settled: asyncio.Event,
    ) -> None:
        """Race the PMC-family structured sources and apply the first usable body.

        The PMC article page is a last structured resort: it is added only for
        an explicit single-article read, and it starts only after an XML
        attempt has failed, had no body or was front matter only -- never
        merely because the XML sources are slow. Another XML attempt may still
        be running then (for example a slow Europe PMC after NCBI answered
        front matter only, which gets the hedge delay as a head start); the
        first usable body wins and the slower attempt is reported as superseded.

        The patience for sources that show no sign of the article grows to the
        whole deadline once Europe PMC's record says that the text is open:
        its answer can then take longer than a refusal should.
        """
        pmcid = str(request.pmcid)

        def is_open() -> None:
            state.open_access = True
            patience.extend_to(deadline)

        attempts: list[HedgedAttempt[_StructuredDocument]] = []
        for source in policy_sources:
            if source == "europe_pmc":
                read = partial(self._fetch_europe_pmc_document, pmcid, record, is_open)
                attempts.append(HedgedAttempt(source, state.follow_xml(read)))
            elif source == "pmc_open_access" and self._pmc_files_client_factory is not None:
                read = partial(
                    self._fetch_ncbi_document, pmcid, self._pmc_files_client_factory(), self._pmc_files_xml_fetcher
                )
                attempts.append(HedgedAttempt(source, state.follow_xml(read)))
            elif source == "ncbi_pmc" and self._ncbi_pmc_client_factory is not None:
                read = partial(
                    self._fetch_ncbi_document, pmcid, self._ncbi_pmc_client_factory(), self._ncbi_xml_fetcher
                )
                attempts.append(HedgedAttempt(source, state.follow_xml(read)))
            elif source == "pmc_html" and request.explicit_article_read and self._article_page_fetcher is not None:
                attempts.append(
                    HedgedAttempt(
                        source,
                        partial(self._fetch_pmc_page_document, pmcid, request.pmid, state),
                        start_on_hedge=False,
                    )
                )
        if not attempts:
            return
        if self._cached_structured_sources is not None:
            # Copies of one article can be divided differently, so a follow-up request for a
            # section is answered from the copy that the earlier reply was read from.
            cached = self._cached_structured_sources(pmcid)
            attempts.sort(key=lambda attempt: attempt.source not in cached)

        async def on_start(source: str) -> None:
            step, message = _STRUCTURED_STEPS[source]
            await self._report_progress(progress, step, 6, message)

        outcomes = await run_hedged(
            attempts,
            # Only a body ends the race. NCBI's publisher restriction applies to
            # NCBI's XML copy; Europe PMC licenses and serves its own copy (for
            # example funder author manuscripts), so it is asked then and may
            # still return the body. It keeps running until it answers, fails,
            # or the request deadline stops it -- and is never reported as
            # "superseded" by an answer that had no body.
            usable=lambda document: document.has_body,
            hedge_after=self._hedge_seconds,
            deadline=patience,
            on_start=on_start,
            until=settled,
        )
        await self._record_hedged_outcomes(result, outcomes, log, patience)

        chosen: tuple[str, _StructuredDocument] | None = None
        chosen_rank = 0
        for outcome in outcomes:
            document = outcome.value
            if not outcome.answered or document is None:
                continue
            if document.restricted:
                result.record_source_notice(outcome.source, "front_matter_only")
            elif document.licence_notice:
                result.record_source_notice(outcome.source, "licence_notice")
            elif document.pdf_only:
                result.record_source_notice(outcome.source, "pdf_only")
                self._add_page_pdf_link(document, result)
            elif not document.has_body:
                result.record_source_notice(outcome.source, "not_open_access" if document.not_open else "no_body")
            # Prefer the first body; then a publisher restriction (it decides
            # the links shown); then the first parsed record (title,
            # abstract-only XML) exactly as before the fallback existed.
            # A notice that names the preprint server says more than a restriction.
            rank = next(
                (
                    rank
                    for rank, holds in (
                        (4, document.has_body),
                        (3, document.licence_notice),
                        (2, document.restricted),
                        (1, document.parsed),
                    )
                    if holds
                ),
                0,
            )
            if rank > chosen_rank:
                chosen, chosen_rank = (outcome.source, document), rank
        texts = [outcome.value.parsed or {} for outcome in outcomes if outcome.answered and outcome.value is not None]
        result.declared_doi = next((str(doi) for text in texts if (doi := _named_doi(text))), None)
        if chosen is not None:
            self._apply_structured_document(chosen[0], chosen[1], request, result)
            if not (result.references and result.has_retrieved_text):
                # Of a text that is only in the PDF, the PMC page still lists the references.
                result.references = max((list(text.get("references") or ()) for text in texts), key=len, default=[])
                result.reference_count = len(result.references)

    async def _fetch_europe_pmc_document(
        self, pmcid: str, record: dict[str, Any] | None, is_open: Callable[[], None]
    ) -> _StructuredDocument:
        """Read Europe PMC's copy, but do not wait for one its own record rules out.

        Europe PMC offers the XML of its open-access articles only. For the others it returns a server
        error, after anything from half a second to half a minute; its record answers at once.
        """
        if record is not None and record.get("is_open_access") is True:
            is_open()
        reading = asyncio.ensure_future(self._read_europe_pmc_document(pmcid))
        lookup: asyncio.Future[bool | None] | None = None
        try:
            await asyncio.wait({reading}, timeout=_RECORD_CHECK_SECONDS)
            if not reading.done():
                lookup = asyncio.ensure_future(self._open_in_europe_pmc(pmcid, record))
                await asyncio.wait({reading, lookup}, return_when=asyncio.FIRST_COMPLETED)
                if not reading.done():
                    if lookup.result() is False:
                        return _StructuredDocument(None, not_open=True)
                    if lookup.result():
                        is_open()
            return await reading
        finally:
            started = [task for task in (reading, lookup) if task is not None]
            for task in started:
                task.cancel()
            await asyncio.gather(*started, return_exceptions=True)

    async def _open_in_europe_pmc(self, pmcid: str, record: dict[str, Any] | None) -> bool | None:
        """Whether Europe PMC's record lists the article as open access; None when that is unknown."""
        if record is None:
            try:
                found = await self._europe_pmc_client_factory().search(f"PMCID:{pmcid}", limit=1)
                record = next(row for row in found["results"] if try_normalize_pmcid(row.get("pmc_id")) == pmcid)
            except Exception as exc:
                logger.info("Europe PMC record of the article not available (%s)", type(exc).__name__)
                return None
        open_access = record.get("is_open_access")
        return open_access if isinstance(open_access, bool) else None

    async def _read_europe_pmc_document(self, pmcid: str) -> _StructuredDocument:
        client = self._europe_pmc_client_factory()
        xml = (
            await self._structured_xml_fetcher(pmcid)
            if self._structured_xml_fetcher is not None
            else await client.get_fulltext_xml(pmcid)
        )
        if not xml:
            return _StructuredDocument(None)
        parsed = client.parse_fulltext_xml(xml)
        if not parsed:
            return _StructuredDocument(None)
        if not isinstance(parsed, dict):
            raise ParseError("Structured fulltext parser returned no mapping", source="Europe PMC")
        return _StructuredDocument(
            parsed,
            pdf_only=bool(parsed.get("pdf_only")),
            licence_notice=bool(parsed.get("licence_notice")),
            xml=xml,
        )

    @staticmethod
    async def _fetch_ncbi_document(
        pmcid: str, client: Any, fetcher: Callable[[str], Awaitable[str | None]] | None
    ) -> _StructuredDocument:
        """Read one of NCBI's two XML copies: its Open Access file, or the record of E-utilities."""
        xml = await (fetcher or client.get_article_xml)(pmcid)
        if not xml:
            return _StructuredDocument(None)
        parsed = client.parse_article_xml(xml)
        if not isinstance(parsed, dict):
            raise ParseError("Structured fulltext parser returned no mapping", source="NCBI PMC")
        return _StructuredDocument(
            parsed,
            restricted=bool(parsed.get("access_restricted")),
            pdf_only=bool(parsed.get("pdf_only")),
            licence_notice=bool(parsed.get("licence_notice")),
            xml=xml,
        )

    async def _fetch_pmc_page_document(
        self, pmcid: str, pmid: str | None, state: _StructuredProgress
    ) -> _StructuredDocument:
        if self._article_page_fetcher is None:
            return _StructuredDocument(None)
        payload = await self._article_page_fetcher(pmcid)
        if not payload:
            return _StructuredDocument(None)
        if not isinstance(payload, str) or len(payload) > _MAX_PAGE_DOCUMENT_CHARS:
            raise ParseError("PMC article page document was not usable", source="PMC article page")
        try:
            parsed = json.loads(payload)
        except ValueError:
            raise ParseError("PMC article page document was not JSON", source="PMC article page") from None
        if not isinstance(parsed, dict) or not isinstance(parsed.get("sections"), list):
            raise ParseError("PMC article page document had no section list", source="PMC article page")
        declared_pmid = parsed.get("pmid")
        if pmid and isinstance(declared_pmid, str) and declared_pmid.strip() and declared_pmid.strip() != pmid:
            # The page says it is another PubMed record than the one requested.
            raise ParseError("PMC article page declared a different article", source="PMC article page")
        page = {
            key: value
            for key in ("url", "retrieved_at", "pdf_url", "courtesy_note")
            if isinstance(value := parsed.get(key), str) and value
        }
        # The page does not say of a list of abbreviations that it is not the text; the XML does.
        return _StructuredDocument(
            parsed,
            page=page,
            pdf_only=state.pdf_only or bool(parsed.get("pdf_only")),
            licence_notice=bool(parsed.get("licence_notice")),
        )

    @staticmethod
    def _add_page_pdf_link(document: _StructuredDocument, result: FulltextServiceResult) -> None:
        pdf_url = (document.page or {}).get("pdf_url")
        if pdf_url and all(link.get("url") != pdf_url for link in result.pdf_links):
            result.pdf_links.append(
                {"source": "PubMed Central", "url": pdf_url, "type": "pdf", "access": "free_to_read"}
            )

    @staticmethod
    def _apply_sections(
        parsed: dict[str, Any], request: FulltextRequest, result: FulltextServiceResult, *, structured: bool = True
    ) -> SectionSelection:
        """Record the requested part of one document; nothing is shortened here."""
        selection = select_sections(
            parsed, request.sections, structured=structured, max_section_chars=request.max_section_chars
        )
        result.section_selection = selection
        result.content_sections = [section.to_dict() for section in selection.sections]
        result.fulltext_content = render_sections(selection.sections)
        if "references" in parsed:
            result.references = list(parsed["references"] or ())
            result.reference_count = len(result.references)
        return selection

    def _apply_plain_text(
        self, title: str, text: str, request: FulltextRequest, result: FulltextServiceResult, *, abstract: str = ""
    ) -> None:
        """Record text that came without section structure, beside the abstract when that is known."""
        parsed = {"abstract": abstract, "sections": [{"title": title, "content": text, "running_text": True}]}
        self._apply_sections(parsed, request, result, structured=False)
        result.plain_text = (title, text)

    def _apply_structured_document(
        self,
        source: str,
        document: _StructuredDocument,
        request: FulltextRequest,
        result: FulltextServiceResult,
    ) -> None:
        """Project one parsed JATS document into the result without inventing body text."""
        parsed = document.parsed or {}
        selection = self._apply_sections(parsed, request, result)
        result.title = parsed.get("title") or result.title
        result.pmid = result.pmid or (parsed.get("article_ids") or {}).get("pmid")
        result.abstract = str(parsed.get("abstract") or "").strip() or None
        if selection.body_available and (gaps := table_gap_note(parsed)):
            result.record_source_notice(source, "table_incomplete", gaps)
        if parsed.get("abstract_record"):
            result.record_source_notice(source, "conference_abstract")
        if selection.body_available and (left_out := parsed.get("left_out")):
            result.record_source_notice(
                source, "texts_left_out", f"This record also holds, not in this text: {', '.join(left_out)}."
            )
        if selection.body_available:
            self._record_what_is_missing(source, parsed, selection, request, result)
        if selection.body_available or parsed.get("figures"):
            result.structured_xml = document.xml
        if selection.body_available:
            result.fulltext_source_name = self._registry.label_for(source)
            result.fulltext_canonical_host = "PubMed Central"
            # NCBI is PMC's canonical host (its open files, E-utilities and
            # article pages); Europe PMC mirrors the same record.
            result.fulltext_provenance = "indirect" if source == "europe_pmc" else "direct"
            result.fulltext_origin = "provider"
            license_info = parsed.get("license")
            result.fulltext_license = (
                {str(key): value for key, value in license_info.items() if isinstance(value, str)}
                if isinstance(license_info, dict)
                else None
            )

        if document.licence_notice:
            if result.doi or request.doi:
                result.pdf_links.append(
                    {
                        "source": "Preprint server",
                        "url": doi_resolver_url(result.doi or request.doi or ""),
                        "type": "landing_page",
                        "access": "free_to_read",
                    }
                )
            return
        pmc_num = str(request.pmcid).replace("PMC", "")
        if source == "pmc_html":
            self._apply_page_provenance(document, result, pmc_num)
            return
        if document.restricted:
            # Readable on the PMC site, but the publisher withholds XML reuse:
            # point the reader there rather than presenting front matter.
            result.pdf_links.append(
                {
                    "source": "PubMed Central (article page)",
                    "url": f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmc_num}/",
                    "type": "landing_page",
                    "access": "free_to_read",
                }
            )
            return
        result.pdf_links.append(
            {
                "source": "PubMed Central",
                "url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{pmc_num}/pdf/",
                "type": "pdf",
                "access": "open_access",
            }
        )

    @staticmethod
    def _record_what_is_missing(
        source: str,
        parsed: Mapping[str, Any],
        selection: SectionSelection,
        request: FulltextRequest,
        result: FulltextServiceResult,
    ) -> None:
        """Say what belongs to the article and is not in this text, so that it is not taken for absent."""
        if files := parsed.get("supplements"):
            result.supplements = list(files)
            result.record_source_notice(
                source, "supplements_not_read", _supplements_note(str(request.pmcid), result.supplements)
            )
        if request.sections:
            numbers, elsewhere = tables_elsewhere(selection.sections, selection.outline)
            if numbers:
                names = ", ".join(f"Table {number}" for number in numbers)
                result.record_source_notice(source, "tables_elsewhere", f'{elsewhere}; ask for "{names}" too')

    @staticmethod
    def _apply_page_provenance(document: _StructuredDocument, result: FulltextServiceResult, pmc_num: str) -> None:
        """Record where a PMC page body came from and the links the page itself declares."""
        page = document.page or {}
        url = page.get("url") or f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmc_num}/"
        if result.section_selection is not None and result.section_selection.body_available:
            result.fulltext_retrieval = {
                "source": "pmc_html",
                "method": "server_fetch",
                "url": url,
                "retrieved_at": page.get("retrieved_at"),
                "license_text": (result.fulltext_license or {}).get("text"),
                "courtesy_note": page.get("courtesy_note"),
                "access": "free_to_read",
                "usage": "individual_reading",
            }
        result.pdf_links.append(
            {
                "source": "PubMed Central (article page)",
                "url": url,
                "type": "landing_page",
                "access": "free_to_read",
            }
        )
        if page.get("pdf_url"):
            result.pdf_links.append(
                {"source": "PubMed Central", "url": page["pdf_url"], "type": "pdf", "access": "free_to_read"}
            )

    async def _collect_unpaywall(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        log: LogCallback | None,
    ) -> None:
        source = "unpaywall"
        try:
            unpaywall = self._unpaywall_client_factory()
            oa_info = await unpaywall.get_oa_status(request.doi)
            if not oa_info or not oa_info.get("is_oa"):
                result.sources_without_copy.append(source)
                result.record_source_completed(source)
                return

            if not result.title:
                result.title = oa_info.get("title")

            best_loc = oa_info.get("best_oa_location", {})
            if best_loc:
                if best_loc.get("url_for_pdf"):
                    result.pdf_links.append(
                        {
                            "source": f"Unpaywall ({best_loc.get('host_type', 'unknown')})",
                            "url": best_loc["url_for_pdf"],
                            "type": "pdf",
                            "access": oa_info.get("oa_status", "open_access"),
                            "version": best_loc.get("version", "unknown"),
                            "license": best_loc.get("license"),
                        }
                    )
                elif best_loc.get("url"):
                    result.pdf_links.append(
                        {
                            "source": f"Unpaywall ({best_loc.get('host_type', 'unknown')})",
                            "url": best_loc["url"],
                            "type": "landing_page",
                            "access": oa_info.get("oa_status", "open_access"),
                            "version": best_loc.get("version", "unknown"),
                        }
                    )

            for loc in oa_info.get("oa_locations", [])[:3]:
                if loc != best_loc and loc.get("url_for_pdf"):
                    result.pdf_links.append(
                        {
                            "source": f"Unpaywall ({loc.get('host_type', 'repository')})",
                            "url": loc["url_for_pdf"],
                            "type": "pdf",
                            "access": "alternative",
                            "version": loc.get("version"),
                        }
                    )
            result.record_source_completed(source)
        except Exception as exc:
            await self._record_failure(result, source, exc, log)

    async def _collect_institutional(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        log: LogCallback | None,
    ) -> None:
        if self._institutional_client_factory is None or not request.doi:
            return
        source = "institutional"
        try:
            client = self._institutional_client_factory()
            outcome = await client.get_fulltext_by_doi(request.doi)
        except Exception as exc:
            await self._record_failure(result, source, exc, log)
            return

        result.record_source_completed(source)
        page_link = {
            # The DOI and not the address read: that one can carry the token of a session.
            "url": doi_resolver_url(request.doi),
            "type": "landing_page",
        }
        page_shows = getattr(outcome, "page_shows", None)
        if page_shows in {"abstract", "undecided"}:
            result.record_source_notice(
                source, "abstract_page_only" if page_shows == "abstract" else "publisher_page_undecided"
            )
            result.pdf_links.append({"source": "Publisher page", "access": "unknown", **page_link})
        if not getattr(outcome, "success", False):
            return
        text = getattr(outcome, "text", None)
        if not text:
            return

        self._apply_plain_text("Publisher Page Text", text, request, result)
        title = getattr(outcome, "title", None)
        if title and not result.title:
            result.title = title

        through_library = getattr(outcome, "source_used", None) == "ezproxy"
        result.fulltext_source_name = "Publisher page (EZproxy)" if through_library else "Publisher page"
        result.fulltext_canonical_host = "Publisher (institutional access)" if through_library else "Publisher"
        result.fulltext_provenance = "direct"
        result.fulltext_origin = "provider"
        result.pdf_links.append(
            {
                "source": result.fulltext_source_name,
                "access": "institutional" if through_library else "unknown",
                **page_link,
            }
        )

    async def _collect_core(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        log: LogCallback | None,
    ) -> None:
        source = "core"
        try:
            core = self._core_client_factory()
            matches = await core.search(f'doi:"{request.doi}"', limit=1)
            if not matches or not matches.get("results"):
                result.sources_without_copy.append(source)
                result.record_source_completed(source)
                return

            work = matches["results"][0]
            if not result.title:
                result.title = work.get("title")

            if work.get("full_text") and not result.fulltext_content:
                self._apply_plain_text("Repository Text", str(work["full_text"]), request, result)
                result.fulltext_source_name = self._registry.label_for("core")
                result.fulltext_canonical_host = "Repository / OA host"
                result.fulltext_provenance = "indirect"
                result.fulltext_origin = "provider"

            if work.get("download_url"):
                result.pdf_links.append(
                    {
                        "source": "CORE",
                        "url": work["download_url"],
                        "type": "pdf",
                        "access": "open_access",
                    }
                )
            if work.get("source_fulltext_urls"):
                for url in work["source_fulltext_urls"][:2]:
                    result.pdf_links.append(
                        {
                            "source": "CORE (source)",
                            "url": url,
                            "type": "fulltext",
                            "access": "open_access",
                        }
                    )
            result.record_source_completed(source)
        except Exception as exc:
            await self._record_failure(result, source, exc, log)

    async def _collect_download(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        log: LogCallback | None,
        *,
        source: Literal["extended", "pdf_retrieval_fallback"],
        patience: FulltextDeadline,
        deadline: FulltextDeadline,
    ) -> None:
        """Share discovery, extraction, coverage, and cleanup across both policies.

        The downloader receives what is left of the patience (minus a small
        reserve for wrap-up and cleanup) as its own end-to-end timeout, and
        what is left of the deadline for a file that is already arriving or a
        copy that is listed as open. It then stops on its own and returns the
        links it already found, instead of being cancelled with nothing.
        """
        downloader: Any | None = None
        try:
            downloader = self._downloader_factory()
            budget: dict[str, float] = {}
            for name, remaining in (
                ("total_timeout", patience.remaining()),
                ("transfer_timeout", deadline.remaining()),
            ):
                if remaining is not None:
                    reserve = min(_DOWNLOADER_RESERVE_SECONDS, remaining * 0.25)
                    budget[name] = max(MIN_USEFUL_BUDGET_SECONDS, remaining - reserve)
            extended_result = await downloader.get_fulltext(
                pmid=request.pmid,
                pmcid=request.pmcid,
                doi=request.doi,
                strategy="links_only" if result.has_retrieved_text else "extract_text",
                allow_browser_session=request.allow_browser_session,
                **budget,
            )
            link_discovery = extended_result.require_link_discovery()
            result.failed_links += extended_result.failed_links
            reasons = {reason for _, reason in extended_result.failed_links}
            if PDF_READER_MISSING in reasons:
                result.record_source_notice(source, "no_pdf_reader")
            if PDF_WITHOUT_TEXT in reasons:
                result.record_source_notice(source, "pdf_without_text")
            if PDF_PREVIEW in reasons:
                result.record_source_notice(source, "pdf_preview")
            unanswered_hosts = [] if extended_result.text_content else result.unanswered_hosts
            if source == "pdf_retrieval_fallback":
                result.fallback_notice = FulltextDownloadNotice(
                    source=extended_result.source_used.source_id if extended_result.source_used else None,
                    source_name=extended_result.source_used.display_name if extended_result.source_used else None,
                    retrieved_url=extended_result.retrieved_url,
                    has_text=bool(extended_result.text_content),
                    error=bool(extended_result.error),
                    cut_off=bool(unanswered_hosts),
                )

            for attempted_source in link_discovery.attempted_sources:
                result.record_source_attempted(attempted_source)
            for completed_source in link_discovery.completed_sources:
                result.record_source_completed(completed_source)
            result.sources_without_copy += link_discovery.empty_sources
            for source_error in link_discovery.source_errors:
                result.record_source_error(
                    source_error.source,
                    classify_link_discovery_error(
                        source_error.source,
                        kind=getattr(source_error, "kind", None),
                        status_code=getattr(source_error, "status_code", None),
                    ),
                )

            if not result.has_retrieved_text and extended_result.text_content:
                self._apply_plain_text("Extracted PDF Text", extended_result.text_content, request, result)
                result.record_source_notice(source, "text_from_pdf")
                result.fulltext_source_name = (
                    extended_result.source_used.display_name
                    if extended_result.source_used
                    else "Extended fulltext download"
                )
                result.fulltext_canonical_host = result.fulltext_source_name
                result.fulltext_provenance = "derived"
                result.fulltext_origin = "provider"

            if not result.title and extended_result.title:
                result.title = extended_result.title
            seen_urls = {link["url"] for link in result.pdf_links}
            for ext_link in link_discovery.links:
                if not ext_link.url or ext_link.url in seen_urls:
                    continue
                seen_urls.add(ext_link.url)
                result.pdf_links.append(
                    {
                        "source": ext_link.source.display_name,
                        "url": ext_link.url,
                        "type": "pdf" if ext_link.is_direct_pdf else "landing_page",
                        "access": ext_link.access_type,
                        "version": ext_link.version,
                        "license": ext_link.license,
                    }
                )
            if unanswered_hosts:
                result.record_source_error(source, deadline_exceeded(source, patience.seconds, unanswered_hosts))
            elif link_discovery.coverage_status != "unavailable" or extended_result.text_content:
                result.record_source_completed(source)
        except Exception as exc:
            await self._record_failure(result, source, exc, log)
        finally:
            if downloader is not None and hasattr(downloader, "close"):
                try:
                    await downloader.close()
                except Exception as exc:
                    logger.warning("Extended source cleanup failed (%s)", type(exc).__name__)
                    await self._report_log(log, "warning", "Extended fulltext cleanup failed")

    async def _collect_figures(
        self,
        request: FulltextRequest,
        result: FulltextServiceResult,
        log: LogCallback | None,
    ) -> None:
        if self._figure_client_factory is None:
            return
        source = "pmc_figures"
        try:
            figure_client = self._figure_client_factory()
            figure_result = await figure_client.get_article_figures(
                pmcid=request.pmcid,
                pmid=request.pmid,
                xml=result.structured_xml,
            )
            if figure_result.figures:
                result.figures = [figure.to_dict() for figure in figure_result.figures]
                if not all(figure.get("image_url") for figure in result.figures) and figure_result.notes:
                    result.record_source_notice(source, "image_addresses_missing", "; ".join(figure_result.notes))
            if figure_result.error:
                result.record_source_error(source)
            else:
                result.record_source_completed(source)
        except Exception as exc:
            await self._record_failure(result, source, exc, log)

    @staticmethod
    async def _report_progress(
        callback: ProgressCallback | None,
        progress: float,
        total: float,
        message: str,
    ) -> None:
        if callback is not None:
            await callback(progress, total, message)

    @staticmethod
    async def _report_log(callback: LogCallback | None, level: LogLevel, message: str) -> None:
        if callback is not None:
            await callback(level, message)

    @staticmethod
    def _deduplicate_link_rows(pdf_links: list[dict[str, Any]]) -> list[dict[str, Any]]:
        deduped: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for link in pdf_links:
            url = str(link.get("url") or "").strip()
            # Letter case makes no difference in a DOI, and sources write the same one differently.
            key = url.lower() if url.startswith("https://doi.org/") else url
            if not url or key in seen_urls:
                continue
            seen_urls.add(key)
            deduped.append(link)
        return deduped
