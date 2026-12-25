"""Fulltext fetch phase for HTTP retrieval and landing-page resolution.

Design:
    This module accepts discovered candidate URLs and is responsible for the
    network-facing part of retrieval: rate limiting, retry policy, stream
    handling, landing-page parsing, and PDF detection.

Maintenance:
    Keep transport and retry behavior centralized here so discovery modules do
    not grow HTTP concerns. HTML heuristics should remain conservative because
    they are shared by direct downloads and resolver landing pages.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

import httpx

from pubmed_search.application.fulltext.coverage import (
    LINK_NOT_OPENED,
    PDF_NOT_READABLE,
    PDF_PREVIEW,
    PDF_TOO_SLOW,
    PDF_WITHOUT_TEXT,
)
from pubmed_search.infrastructure.http.safe_outbound import (
    AddressResolver,
    OutboundResponseTooLargeError,
    SafeFetchPolicy,
    SafeOutboundError,
    UnsafeOutboundURLError,
    fetch_public_url,
    resolve_host_addresses,
)
from pubmed_search.shared.async_utils import (
    RequestExecutionPolicy,
    RetryableOperationError,
    get_rate_limiter,
    parse_retry_after,
)

from .fulltext_models import DownloadResult, PDFSource, Transfer

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    #: Given a PDF and what the page that links to it says, the reason not to take it, or None.
    RefusePdf = Callable[[bytes, "LinkingPage"], Awaitable[str | None]]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LinkingPage:
    """What a page says about the PDF it links to.

    Attributes:
        titles: What the page calls its article.
        declares_pdf: Whether the metadata of the page names this PDF as that of the article.
        article_pages: How many pages the article has in its journal, when the metadata says so.
    """

    titles: tuple[str, ...] = ()
    declares_pdf: bool = False
    article_pages: int | None = None


def _normalize_candidate_url(base_url: str, candidate_url: str) -> str | None:
    raw_url = candidate_url.strip()
    if not raw_url or raw_url.startswith(("#", "javascript:", "mailto:")):
        return None
    return urljoin(base_url, raw_url)


def _has_explicit_pdf_signal(candidate_url: str) -> bool:
    normalized = candidate_url.lower()
    return any(signal in normalized for signal in (".pdf", "/pdf", "pdf=", "articlepdf", "full.pdf"))


def may_be_preview(url: str) -> bool:
    """Whether an address has a word for the first pages of an article.

    The address proves nothing: file names hold the title of an article, and some repositories serve every
    file below "/preview/". It is a reason to compare the number of pages.
    """
    return re.search(r"preview|first-?page", urlsplit(url).path, re.IGNORECASE) is not None


def pages_in_range(first: str, last: str) -> int | None:
    """How many pages an article has in its journal; None when the numbers do not tell, as in "1307-13" or "e5"."""
    if not (first.isdecimal() and last.isdecimal()):
        return None
    pages = int(last) - int(first) + 1
    return pages if pages > 0 else None


def _looks_like_pdf_candidate(candidate_url: str, context: str = "") -> bool:
    normalized_context = context.lower()
    if _has_explicit_pdf_signal(candidate_url):
        return True
    return any(keyword in normalized_context for keyword in ("pdf", "download", "full text", "fulltext"))


class _LandingPageCandidateParser(HTMLParser):
    _META_PRIORITIES = {
        "citation_pdf_url": 0,
        "wkhealth_pdf_url": 0,
        "pdf_url": 1,
        "eprints.document_url": 1,
    }

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._candidates: list[tuple[int, str]] = []
        self._heading: list[str] | None = None
        #: The links the page's metadata names as the PDF of its article; any other link is a guess.
        self.declared: set[str] = set()
        #: What the page calls its article: titles in the metadata and main headings.
        self.titles: list[str] = []
        self._first_page = self._last_page = ""

    def about(self, candidate_url: str) -> LinkingPage:
        pages = pages_in_range(self._first_page, self._last_page)
        return LinkingPage(tuple(self.titles), candidate_url in self.declared, pages)

    def _add_candidate(self, candidate_url: str, priority: int) -> str | None:
        normalized = _normalize_candidate_url(self._base_url, candidate_url)
        if normalized:
            self._candidates.append((priority, normalized))
        return normalized

    def handle_data(self, data: str) -> None:
        if self._heading is not None:
            self._heading.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"h1", "title"} and self._heading is not None:
            self.titles.append("".join(self._heading))
            self._heading = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {str(key).lower(): str(value) for key, value in attrs if key and value}

        if tag in {"h1", "title"}:
            self._heading = []
            return

        if tag == "meta":
            name = (attributes.get("name") or attributes.get("property") or "").lower()
            content = attributes.get("content", "").strip()
            priority = self._META_PRIORITIES.get(name)
            if content and priority is not None and (declared := self._add_candidate(content, priority)):
                self.declared.add(declared)
            elif name in {"citation_title", "dc.title"}:
                self.titles.append(content)
            elif name == "citation_firstpage":
                self._first_page = content
            elif name == "citation_lastpage":
                self._last_page = content
            return

        if tag not in {"a", "link"}:
            return

        href = attributes.get("href", "").strip()
        if not href:
            return

        context = " ".join(
            value
            for value in (
                attributes.get("title", ""),
                attributes.get("aria-label", ""),
                attributes.get("type", ""),
                attributes.get("rel", ""),
                attributes.get("class", ""),
            )
            if value
        )
        if _looks_like_pdf_candidate(href, context):
            priority = 1 if _has_explicit_pdf_signal(href) else 2
            self._add_candidate(href, priority)

    def get_candidates(self) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()
        host = httpx.URL(self._base_url).host

        def rank(item: tuple[int, str]) -> tuple[int, bool, bool]:
            # Within one kind the page's own files come first, and what is named a supplement comes last.
            return item[0], urlsplit(item[1]).hostname != host, "suppl" in item[1].lower()

        for _, candidate in sorted(self._candidates, key=rank):
            if candidate in seen:
                continue
            seen.add(candidate)
            ordered.append(candidate)
        return ordered


class FulltextFetchPhase:
    """Fetch phase for downloading PDF content or resolving landing pages."""

    def __init__(
        self,
        *,
        client_getter: Callable[[], Awaitable[httpx.AsyncClient]],
        execution_policy_factory: Callable[[], RequestExecutionPolicy],
        transport_kernel: Any,
        max_pdf_size: int,
        chunk_size: int,
        retryable_status_codes: set[int],
        max_concurrent: int,
        request_timeout: float,
        address_resolver: AddressResolver = resolve_host_addresses,
    ) -> None:
        self._get_client = client_getter
        self._build_execution_policy = execution_policy_factory
        self._transport_kernel = transport_kernel
        self._max_pdf_size = max_pdf_size
        self._chunk_size = chunk_size
        self._retryable_status_codes = retryable_status_codes
        self._max_concurrent = max_concurrent
        self._request_timeout = min(max(float(request_timeout), 0.001), 120.0)
        self._address_resolver = address_resolver

    @staticmethod
    def extract_status_code(error: str | None) -> int | None:
        if not error:
            return None
        match = re.search(r"\b(\d{3})\b", error)
        if not match:
            return None
        return int(match.group(1))

    async def wait_for_rate_limit(self) -> None:
        limiter = get_rate_limiter("fulltext-download", rate=max(float(self._max_concurrent), 1.0), per=1.0)
        await limiter.acquire()

    @staticmethod
    def looks_like_html(content_type: str, content: bytes) -> bool:
        preview = content[:2000].lower()
        return "html" in content_type.lower() or b"<html" in preview or b"<!doctype html" in preview

    def extract_pdf_candidates_from_html(
        self, base_url: str, html_text: str, *, parser: _LandingPageCandidateParser | None = None
    ) -> list[str]:
        parser = parser or _LandingPageCandidateParser(base_url)
        try:
            parser.feed(html_text)
        except Exception as exc:
            logger.debug("Landing page parse failed (%s)", type(exc).__name__)

        candidates = parser.get_candidates()
        regex_candidates = re.findall(r'["\']([^"\'#]+\.pdf(?:\?[^"\']*)?)["\']', html_text, flags=re.IGNORECASE)
        for candidate in regex_candidates:
            normalized = _normalize_candidate_url(base_url, candidate)
            if normalized and normalized not in candidates:
                candidates.append(normalized)
        return candidates[:5]

    async def download_with_retry(
        self,
        url: str,
        source: PDFSource,
        headers: dict | None = None,
        transfer: Transfer | None = None,
        deadline: float | None = None,
        refuse: RefusePdf | None = None,
    ) -> DownloadResult:
        """Download one candidate, again after a transient refusal.

        With a *deadline* one request may last until then as long as the host is not silent for the
        request timeout. Without one it ends after the request timeout and is asked again, which starts
        a slow file from the beginning.
        """
        policy = self._build_execution_policy()
        if deadline is not None:
            policy = replace(policy, timeout=None)

        async def perform_download() -> DownloadResult:
            result = await self.download_from_url_impl(
                url, source, headers, deadline=deadline, transfer=transfer, refuse=refuse
            )
            if result.success:
                return result

            status_code = self.extract_status_code(result.error)
            if status_code in self._retryable_status_codes:
                raise RetryableOperationError(
                    result.error or f"HTTP {status_code}",
                    retry_after=result.retry_after,
                    status_code=status_code,
                )
            return result

        try:
            return await self._transport_kernel.execute(perform_download, policy=policy)
        except httpx.TimeoutException:
            return DownloadResult(success=False, error="Max retries exceeded: Download timeout", url=url, source=source)
        except Exception:
            return DownloadResult(success=False, error="PDF download failed after retry budget", url=url, source=source)

    async def download_from_url_impl(
        self,
        url: str,
        source: PDFSource,
        headers: dict | None = None,
        depth: int = 0,
        visited: frozenset[str] | None = None,
        deadline: float | None = None,
        transfer: Transfer | None = None,
        refuse: RefusePdf | None = None,
        found_on: LinkingPage | None = None,
    ) -> DownloadResult:
        """Fetch a PDF candidate through the fail-closed outbound HTTP kernel.

        A page has links to other PDFs too: instructions for authors, cited reports, a certificate, the
        first pages of the article. *found_on* holds what the page says about the article, and *refuse*
        tells from the file why it is not to be taken.

        The same absolute deadline is carried through HTML-discovered candidates,
        preventing recursive landing-page resolution from multiplying the request
        budget. HTTP redirects remain inside ``fetch_public_url``, where every hop
        is independently resolved, pinned, and checked for a public destination.
        """
        try:
            effective_deadline = deadline or (time.monotonic() + self._request_timeout)
            remaining = effective_deadline - time.monotonic()
            if remaining <= 0:
                return DownloadResult(success=False, error="Download timeout", url=url, source=source)

            visited_urls = set(visited or ())
            if url in visited_urls:
                return DownloadResult(
                    success=False, error="Landing-page resolution loop detected", url=url, source=source
                )

            visited_urls.add(url)
            client = await self._get_client()
            req_headers = dict(headers or {})
            if "ncbi.nlm.nih.gov" in url:
                req_headers["Accept"] = "application/pdf"

            def note_transfer(response: httpx.Response) -> None:
                content_type = response.headers.get("Content-Type", "").lower()
                if transfer is not None and response.status_code == 200:
                    transfer.receiving = "pdf" in content_type or "octet-stream" in content_type

            fetched = await fetch_public_url(
                url,
                policy=SafeFetchPolicy(
                    max_bytes=self._max_pdf_size,
                    total_timeout=min(remaining, 120.0),
                    silence_timeout=self._request_timeout,
                ),
                headers=req_headers,
                resolver=self._address_resolver,
                client=client,
                on_response=note_transfer,
            )
            response = fetched.response
            resolved_url = str(response.url)
            if response.status_code != 200:
                return DownloadResult(
                    success=False,
                    error=f"HTTP {response.status_code}",
                    url=resolved_url,
                    source=source,
                    retry_after=parse_retry_after(response.headers.get("Retry-After")),
                )

            content_type = response.headers.get("Content-Type", "")
            content = response.content
            if content[:4] == b"%PDF":
                if refuse is not None and found_on is not None and (reason := await refuse(content, found_on)):
                    return DownloadResult(success=False, error=reason, url=resolved_url, source=source)
                return DownloadResult(
                    success=True,
                    content=content,
                    content_type=content_type,
                    source=source,
                    url=resolved_url,
                    file_size=len(content),
                )

            if self.looks_like_html(content_type, content):
                if depth >= 2:
                    return DownloadResult(
                        success=False,
                        error="Received HTML instead of PDF after resolver fallback",
                        url=resolved_url,
                        source=source,
                        content_type="text/html",
                    )

                html_text = content[:500000].decode("utf-8", errors="ignore")
                page = _LandingPageCandidateParser(resolved_url)
                candidate_urls = self.extract_pdf_candidates_from_html(resolved_url, html_text, parser=page)
                unsafe_candidate_error: DownloadResult | None = None
                unread: DownloadResult | None = None
                for candidate_url in candidate_urls:
                    if candidate_url in visited_urls:
                        continue
                    candidate_result = await self.download_from_url_impl(
                        candidate_url,
                        source,
                        headers=(
                            headers
                            if httpx.URL(candidate_url).netloc == httpx.URL(url).netloc
                            and httpx.URL(candidate_url).scheme == httpx.URL(url).scheme
                            else None
                        ),
                        depth=depth + 1,
                        visited=frozenset(visited_urls),
                        deadline=effective_deadline,
                        transfer=transfer,
                        refuse=refuse,
                        # A link without proof stays without it on the pages that follow.
                        found_on=page.about(candidate_url) if found_on is None or found_on.declares_pdf else found_on,
                    )
                    if candidate_result.success and candidate_result.is_pdf:
                        return candidate_result
                    if candidate_result.error and candidate_result.error.startswith("Unsafe outbound URL"):
                        unsafe_candidate_error = candidate_result
                    if candidate_result.error in {PDF_WITHOUT_TEXT, PDF_NOT_READABLE, PDF_TOO_SLOW, PDF_PREVIEW}:
                        unread = unread or candidate_result
                    status_code = self.extract_status_code(candidate_result.error)
                    if status_code in self._retryable_status_codes:
                        return candidate_result

                if unsafe_candidate_error is not None:
                    return unsafe_candidate_error
                if unread is not None:
                    return unread
                return DownloadResult(
                    success=False,
                    error="Received HTML instead of PDF (landing page with no direct PDF link)",
                    url=resolved_url,
                    source=source,
                    content_type="text/html",
                )

            return DownloadResult(
                success=False,
                error=f"Received non-PDF content ({content_type or 'unknown'})",
                url=resolved_url,
                source=source,
                content_type=content_type or None,
            )
        except UnsafeOutboundURLError:
            return DownloadResult(success=False, error="Unsafe outbound URL rejected", url=url, source=source)
        except OutboundResponseTooLargeError:
            return DownloadResult(
                success=False,
                error=f"PDF too large (>{self._max_pdf_size / 1024 / 1024:.0f}MB)",
                url=url,
                source=source,
            )
        except SafeOutboundError:
            return DownloadResult(success=False, error=LINK_NOT_OPENED, url=url, source=source)
        except httpx.TimeoutException:
            return DownloadResult(success=False, error="Download timeout", url=url, source=source)
        except Exception:
            return DownloadResult(success=False, error="PDF download failed", url=url, source=source)


__all__ = ["FulltextFetchPhase", "LinkingPage", "may_be_preview", "pages_in_range"]
