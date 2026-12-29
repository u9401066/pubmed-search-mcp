"""Per-source fulltext coverage facts and sanitized failure classification.

Design:
    ``get_fulltext`` reports, for every retrieval source, whether it was
    attempted, completed, failed (with a typed reason), skipped because the
    request deadline elapsed, or completed with a notable non-error outcome.
    Agents use these facts to decide whether absence of fulltext is evidence
    or merely an incomplete check, so a local cache problem, an upstream outage,
    a rate limit, a timeout and the overall deadline must never collapse into
    one generic "unavailable" bucket.

Maintenance:
    Classification relies only on shared exception types and duck-typed,
    already-sanitized attributes (``status_code``, ``retry_after``, ``reason``)
    so this application module never imports infrastructure. Messages are
    fixed strings plus numbers; upstream exception text is never rendered.
"""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import BrowserCheckError, ParseError, RateLimitError

from .cache import FulltextCacheError

if TYPE_CHECKING:
    from collections.abc import Sequence

_SOURCE_KEY_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")

FulltextSourceErrorCode = Literal[
    "source_unavailable",
    "upstream_retries_exhausted",
    "rate_limited",
    "browser_check",
    "upstream_http_error",
    "upstream_connection_error",
    "timeout",
    "deadline_exceeded",
    "invalid_response",
    "cache_error",
    "configuration_required",
]
FulltextSourceNoticeCode = Literal[
    "no_body",
    "not_open_access",
    "front_matter_only",
    "superseded",
    "supplied_not_verified",
    "supplied_no_body",
    "pdf_only",
    "licence_notice",
    "other_version",
    "table_incomplete",
    "conference_abstract",
    "texts_left_out",
    "supplements_not_read",
    "image_addresses_missing",
    "tables_elsewhere",
    "text_from_pdf",
    "publication_status",
    "abstract_page_only",
    "publisher_page_undecided",
    "no_pdf_reader",
    "pdf_without_text",
    "pdf_preview",
]
FulltextSkipReason = Literal["deadline"]

#: Failures of the moment, which say nothing about the article.
TRANSIENT_CODES: frozenset[FulltextSourceErrorCode] = frozenset(
    {
        "rate_limited",
        "browser_check",
        "upstream_retries_exhausted",
        "upstream_connection_error",
        "timeout",
        "deadline_exceeded",
        "cache_error",
    }
)

#: Why a download link gave no text when it was not waited for; every other reason is an answer or a failure.
LINK_NOT_REACHED = "not reached in time"
#: Why a download link gave no text when the connection itself failed.
LINK_NOT_OPENED = "PDF request failed"
#: Why a PDF that was there gave no text. Only the second says something about the PDF's contents.
PDF_READER_MISSING = "PDFs cannot be read on this system"
PDF_WITHOUT_TEXT = "no text in the PDF"
PDF_NOT_READABLE = "the PDF could not be read"
PDF_TOO_SLOW = "reading the PDF took too long"
OTHER_DOCUMENT = "the PDF is another document"
PDF_PREVIEW = "the PDF is only a preview"
#: Why, for :data:`PDF_READER_MISSING`: the package is installed with this one wherever there is a build of it.
NO_PDF_READER = "pypdfium2, which reads PDFs, is missing or has no build for this system"


class PdfTextError(RuntimeError):
    """A PDF was there but not read; the message is one of the reasons above."""


_GENERIC_UNAVAILABLE = "The upstream source was unavailable during this request."


def require_source_key(source: str) -> str:
    """Reject display labels and unstable aliases in coverage fields."""
    if not isinstance(source, str) or _SOURCE_KEY_RE.fullmatch(source) is None:
        msg = "Fulltext coverage sources must use stable lowercase underscore keys"
        raise ValueError(msg)
    return source


@dataclass(frozen=True, slots=True)
class FulltextSourceError:
    """Sanitized source failure safe to expose in an MCP response."""

    source: str
    code: FulltextSourceErrorCode = "source_unavailable"
    message: str = _GENERIC_UNAVAILABLE
    retry_after: float | None = None
    status_code: int | None = None

    def __post_init__(self) -> None:
        require_source_key(self.source)

    def to_dict(self) -> dict[str, str | float | int]:
        payload: dict[str, str | float | int] = {"source": self.source, "code": self.code, "message": self.message}
        if self.retry_after is not None:
            payload["retry_after_seconds"] = self.retry_after
        if self.status_code is not None:
            payload["status_code"] = self.status_code
        return payload


@dataclass(frozen=True, slots=True)
class FulltextSourceNotice:
    """A completed or superseded check whose outcome the agent must not misread."""

    source: str
    code: FulltextSourceNoticeCode
    message: str

    def __post_init__(self) -> None:
        require_source_key(self.source)

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "code": self.code, "message": self.message}


@dataclass(frozen=True, slots=True)
class FulltextSkippedSource:
    """A policy source that was not started; it was neither checked nor failed."""

    source: str
    reason: FulltextSkipReason = "deadline"
    message: str = "Not attempted: the get_fulltext deadline elapsed before this source started."

    def __post_init__(self) -> None:
        require_source_key(self.source)

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "reason": self.reason, "message": self.message}


NOTICE_MESSAGES: dict[FulltextSourceNoticeCode, str] = {
    "no_body": "Completed, but this source provided no article body.",
    "not_open_access": (
        "Not waited for: this source's record does not list the article as open access, so its text is not "
        "offered for download there. It may still be readable on the source's website."
    ),
    "front_matter_only": (
        "The publisher does not allow XML download from PMC; only front matter was returned, "
        "so it is not presented as fulltext."
    ),
    "superseded": "Stopped waiting after another source gave a definitive answer first.",
    "supplied_not_verified": (
        "Served text registered by the host agent or user with register_fulltext; providers were not "
        "re-queried and the text was not verified against a provider copy."
    ),
    "supplied_no_body": (
        "A registration exists for this article but has no body text (for example only an abstract), so it "
        "was not served; providers were queried as usual. See supplied_fulltext for its origin."
    ),
    "pdf_only": "This source has the text of the article only as a PDF or as pictures of its pages (for example a scan).",
    "licence_notice": (
        "The licence of this preprint does not allow a copy in PMC; the full text is on the preprint server."
    ),
    "other_version": "This text is not the version the PubMed record describes.",
    "table_incomplete": "Not every row of a table in the source is in this text.",
    "conference_abstract": "This record in PMC is a conference abstract; the abstract is all of its text.",
    "texts_left_out": "This record also holds texts about the article, which are not part of this one.",
    "supplements_not_read": "This article has supplementary files, which were not read.",
    "tables_elsewhere": "The text cites a table that the source has under another heading.",
    "publication_status": "PubMed names a retraction, a concern or a correction of this article.",
    "text_from_pdf": (
        "This text was extracted from a PDF, whose pages can also hold parts of other articles; "
        "check that a passage belongs to this one."
    ),
    "abstract_page_only": (
        "The publisher's page was read, but it shows only an abstract or a preview, not the article."
    ),
    "publisher_page_undecided": (
        "The publisher's page was read, but it could not be told whether its text is the whole article; "
        "open the page to see."
    ),
    "no_pdf_reader": f"A PDF was found but not read: {NO_PDF_READER}.",
    "pdf_without_text": "A PDF was found, but it has no text, as a scan has none.",
    "pdf_preview": "A PDF was found, but it holds only the first pages of the article, so it is not presented as fulltext.",
}

SKIP_MESSAGES: dict[FulltextSkipReason, str] = {
    "deadline": "Not attempted: the get_fulltext deadline elapsed before this source started.",
}


def make_skipped(source: str, reason: FulltextSkipReason) -> FulltextSkippedSource:
    """Build a skipped-source row with its canonical, fixed message."""
    return FulltextSkippedSource(source=source, reason=reason, message=SKIP_MESSAGES[reason])


def make_notice(source: str, code: FulltextSourceNoticeCode, message: str = "") -> FulltextSourceNotice:
    """Build a notice with its canonical, fixed message, or a more specific one."""
    return FulltextSourceNotice(source=source, code=code, message=message or NOTICE_MESSAGES[code])


def deadline_exceeded(
    source: str, waited_seconds: float | None, unanswered_hosts: Sequence[str] = ()
) -> FulltextSourceError:
    """Report a source that was not waited for any longer, with the hosts it was still asking."""
    waited = f" after {_seconds(waited_seconds)}s" if waited_seconds is not None else ""
    hosts = f" No answer yet from: {', '.join(unanswered_hosts)}." if unanswered_hosts else ""
    return FulltextSourceError(
        source=source,
        code="deadline_exceeded",
        message=f"get_fulltext stopped waiting{waited}, before this source finished.{hosts}",
    )


def classify_source_failure(source: str, error: BaseException) -> FulltextSourceError:
    """Map one sanitized exception to a typed, user-safe source error."""
    if isinstance(error, FulltextCacheError):
        return FulltextSourceError(
            source=source,
            code="cache_error",
            message="The local fulltext cache could not serve this request; upstream status is unknown.",
        )
    if isinstance(error, ParseError):
        return _invalid_response(source)
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
        return _timeout(source)
    status_code = _int_attribute(error, "status_code")
    retry_after = _retry_after(error)
    if isinstance(error, BrowserCheckError):
        return FulltextSourceError(
            source=source,
            code="browser_check",
            message=(
                "The site asked for a browser check instead of giving the page. Open the page in a browser, "
                "or retry this one article after some minutes."
            ),
            retry_after=retry_after,
        )
    if isinstance(error, RateLimitError) or status_code == 429:
        return _rate_limited(source, retry_after, status_code)
    if isinstance(error, RetryableOperationError):
        suffix = f" (HTTP {status_code})" if status_code is not None else ""
        return FulltextSourceError(
            source=source,
            code="upstream_retries_exhausted",
            message=f"The upstream source kept failing after retries{suffix}.",
            retry_after=retry_after,
            status_code=status_code,
        )
    reason = getattr(error, "reason", None)
    if reason == "timeout":
        return _timeout(source)
    if reason == "transport":
        return FulltextSourceError(
            source=source,
            code="upstream_connection_error",
            message="The connection to the upstream source failed (for example reset or hung up).",
        )
    if reason == "contact_required":
        return FulltextSourceError(
            source=source,
            code="configuration_required",
            message=(
                "Not checked: this source refuses requests without the operator's own contact email. "
                "Set UNPAYWALL_EMAIL or NCBI_EMAIL to a real address."
            ),
            status_code=status_code,
        )
    if reason in {"invalid_response", "too_large"}:
        return _invalid_response(source)
    if status_code is not None:
        return FulltextSourceError(
            source=source,
            code="upstream_http_error",
            message=f"The upstream source returned HTTP {status_code}.",
            status_code=status_code,
        )
    return FulltextSourceError(source=source)


def classify_link_discovery_error(
    source: str,
    *,
    kind: object,
    status_code: object,
) -> FulltextSourceError:
    """Translate a downloader link-source error into the same vocabulary."""
    status = status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None
    if status == 429:
        return _rate_limited(source, None, status)
    if kind == "timeout":
        return _timeout(source)
    if kind == "transport":
        return FulltextSourceError(
            source=source,
            code="upstream_connection_error",
            message="The connection to the upstream source failed (for example reset or hung up).",
        )
    if kind == "retryable":
        suffix = f" (HTTP {status})" if status is not None else ""
        return FulltextSourceError(
            source=source,
            code="upstream_retries_exhausted",
            message=f"The upstream source kept failing after retries{suffix}.",
            status_code=status,
        )
    if kind == "validation":
        return _invalid_response(source)
    if kind == "http" and status is not None:
        return FulltextSourceError(
            source=source,
            code="upstream_http_error",
            message=f"The upstream source returned HTTP {status}.",
            status_code=status,
        )
    return FulltextSourceError(source=source)


def _rate_limited(source: str, retry_after: float | None, status_code: int | None) -> FulltextSourceError:
    cooldown = f" (cooldown {_seconds(retry_after)}s)" if retry_after is not None else ""
    return FulltextSourceError(
        source=source,
        code="rate_limited",
        message=f"Rate limited by the upstream source{cooldown}; retry after the cooldown.",
        retry_after=retry_after,
        status_code=status_code,
    )


def _timeout(source: str) -> FulltextSourceError:
    return FulltextSourceError(
        source=source,
        code="timeout",
        message="The upstream source did not answer within its timeout.",
    )


def _invalid_response(source: str) -> FulltextSourceError:
    return FulltextSourceError(
        source=source,
        code="invalid_response",
        message="The upstream source returned a response that could not be used.",
    )


def _int_attribute(error: BaseException, name: str) -> int | None:
    value = getattr(error, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _retry_after(error: BaseException) -> float | None:
    value = getattr(error, "retry_after", None)
    if value is None:
        # The shared cooldown a client applied after exhausting its retries.
        value = getattr(error, "cooldown_seconds", None)
    if value is None and isinstance(error, RateLimitError):
        value = error.context.retry_after
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _seconds(value: float | None) -> str:
    return f"{value:.0f}" if value is not None else "?"


__all__ = [
    "LINK_NOT_REACHED",
    "NO_PDF_READER",
    "PDF_NOT_READABLE",
    "PDF_PREVIEW",
    "PDF_READER_MISSING",
    "PDF_TOO_SLOW",
    "PDF_WITHOUT_TEXT",
    "TRANSIENT_CODES",
    "FulltextSkippedSource",
    "FulltextSourceError",
    "FulltextSourceErrorCode",
    "FulltextSourceNotice",
    "FulltextSourceNoticeCode",
    "PdfTextError",
    "classify_link_discovery_error",
    "classify_source_failure",
    "deadline_exceeded",
    "make_notice",
    "make_skipped",
    "require_source_key",
]
