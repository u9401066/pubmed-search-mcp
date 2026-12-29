"""
Unified Exception Hierarchy for PubMed Search MCP.

Python 3.10-compatible exception handling:
- Native ExceptionGroup on Python 3.11+ with a Python 3.10 fallback
- Modern type annotations
- @override decorator compatibility

Exception Hierarchy:
    PubMedSearchError (base)
    ├── APIError
    │   ├── RateLimitError
    │   │   └── BrowserCheckError
    │   ├── NetworkError
    │   └── ServiceUnavailableError
    ├── ValidationError
    │   ├── InvalidPMIDError
    │   ├── InvalidQueryError
    │   └── InvalidParameterError
    ├── DataError
    │   ├── NotFoundError
    │   └── ParseError
    └── ConfigurationError

    PublicRequestError (ValueError): a refusal written for the calling agent
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from typing import Any

from pubmed_search.shared.markdown import escape_markdown_code, escape_markdown_text

# ExceptionGroup is available in Python 3.11+
if sys.version_info >= (3, 11):
    from builtins import ExceptionGroup
else:
    # Fallback for Python 3.10
    class ExceptionGroup(Exception):  # type: ignore[no-redef]  # noqa: N818
        """Fallback ExceptionGroup for Python < 3.11."""

        def __init__(self, message: str, exceptions: list[Exception]) -> None:
            super().__init__(message)
            self.exceptions = exceptions


class ErrorSeverity(Enum):
    """Severity levels for errors."""

    WARNING = auto()  # Recoverable, can continue
    ERROR = auto()  # Failed but can retry
    CRITICAL = auto()  # Cannot continue
    TRANSIENT = auto()  # Temporary, should retry automatically


class ErrorCategory(Enum):
    """Categories for error classification."""

    API = "api"
    VALIDATION = "validation"
    DATA = "data"
    CONFIGURATION = "config"
    NETWORK = "network"


@dataclass(frozen=True, slots=True)
class ErrorContext:
    """
    Rich context for error messages.

    Uses Python 3.10+ slots for memory efficiency.
    """

    tool_name: str | None = None
    operation: str | None = None
    input_value: Any = None
    suggestion: str | None = None
    example: str | None = None
    retry_after: float | None = None
    related_errors: tuple[Exception, ...] = field(default_factory=tuple)
    metadata: dict[str, Any] = field(default_factory=dict)


class PubMedSearchError(Exception):
    """
    Base exception for all PubMed Search errors.

    Provides:
    - Structured error context
    - Severity classification
    - Retry guidance
    - Agent-friendly formatting
    """

    __slots__ = ("category", "context", "retryable", "severity")

    def __init__(
        self,
        message: str,
        *,
        context: ErrorContext | None = None,
        severity: ErrorSeverity = ErrorSeverity.ERROR,
        category: ErrorCategory = ErrorCategory.API,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.context = context or ErrorContext()
        self.severity = severity
        self.category = category
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        result: dict[str, Any] = {
            "error": str(self),
            "category": self.category.value,
            "severity": self.severity.name.lower(),
            "retryable": self.retryable,
        }
        if self.context.tool_name:
            result["tool"] = self.context.tool_name
        if self.context.suggestion:
            result["suggestion"] = self.context.suggestion
        if self.context.example:
            result["example"] = self.context.example
        if self.context.retry_after is not None:
            result["retry_after_seconds"] = self.context.retry_after
        return result

    def to_agent_message(self) -> str:
        """Format for Agent consumption (Markdown)."""
        parts = [f"❌ **Error**: {escape_markdown_text(self)}"]

        if self.context.suggestion:
            parts.append(f"💡 **Suggestion**: {escape_markdown_text(self.context.suggestion)}")
        if self.context.example:
            parts.append(f"📝 **Example**: `{escape_markdown_code(self.context.example)}`")
        if self.retryable:
            if self.context.retry_after is not None:
                parts.append(f"🔄 Retry after {self.context.retry_after:.1f} seconds")
            else:
                parts.append("🔄 This error is retryable")

        return "\n".join(parts)


# =============================================================================
# API Errors
# =============================================================================


class APIError(PubMedSearchError):
    """Base class for API-related errors."""

    def __init__(
        self,
        message: str,
        *,
        context: ErrorContext | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(
            message,
            context=context,
            severity=ErrorSeverity.ERROR,
            category=ErrorCategory.API,
            retryable=retryable,
        )


class RateLimitError(APIError):
    """Raised when API rate limit is exceeded."""

    def __init__(
        self,
        message: str = "API rate limit exceeded",
        *,
        retry_after: float = 1.0,
        context: ErrorContext | None = None,
    ) -> None:
        ctx = context or ErrorContext()
        # Merge retry_after into context
        ctx = replace(
            ctx,
            suggestion=ctx.suggestion or "Wait and retry the request",
            retry_after=retry_after,
        )
        super().__init__(message, context=ctx, retryable=True)
        self.severity = ErrorSeverity.TRANSIENT


class BrowserCheckError(RateLimitError):
    """Raised when a site asks for a person in a browser instead of giving the page."""


class NetworkError(APIError):
    """Raised for network connectivity issues."""

    def __init__(
        self,
        message: str = "Network connection failed",
        *,
        context: ErrorContext | None = None,
    ) -> None:
        super().__init__(message, context=context, retryable=True)


class ServiceUnavailableError(APIError):
    """Raised when the external service is temporarily unavailable."""

    def __init__(
        self,
        message: str = "Service temporarily unavailable",
        *,
        service: str = "NCBI",
        context: ErrorContext | None = None,
    ) -> None:
        super().__init__(f"{service}: {message}", context=context, retryable=True)
        self.severity = ErrorSeverity.TRANSIENT


# =============================================================================
# Validation Errors
# =============================================================================


class ValidationError(PubMedSearchError):
    """Base class for validation errors."""

    def __init__(
        self,
        message: str,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        super().__init__(
            message,
            context=context,
            severity=ErrorSeverity.WARNING,
            category=ErrorCategory.VALIDATION,
            retryable=False,
        )


class InvalidPMIDError(ValidationError):
    """Raised when PMID format is invalid."""

    def __init__(
        self,
        pmid: Any,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        ctx = context or ErrorContext()
        ctx = replace(
            ctx,
            input_value=pmid,
            suggestion="PMID should be a numeric string (e.g., '12345678')",
            example='fetch_article_details(pmids="12345678")',
        )
        super().__init__(f"Invalid PMID format: {pmid!r}", context=ctx)


class InvalidQueryError(ValidationError):
    """Raised when search query is invalid."""

    def __init__(
        self,
        query: str | None,
        reason: str = "Query cannot be empty",
        *,
        context: ErrorContext | None = None,
    ) -> None:
        ctx = context or ErrorContext()
        ctx = replace(
            ctx,
            input_value=query,
            suggestion=ctx.suggestion or "Provide a valid search query",
            example=ctx.example or 'unified_search(query="diabetes treatment")',
        )
        super().__init__(f"Invalid query: {reason}", context=ctx)


class InvalidParameterError(ValidationError):
    """Raised when a parameter value is invalid."""

    def __init__(
        self,
        param_name: str,
        value: Any,
        expected: str,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        ctx = context or ErrorContext()
        ctx = replace(
            ctx,
            input_value=value,
            suggestion=f"Expected {expected}",
        )
        super().__init__(
            f"Invalid parameter '{param_name}': {value!r} (expected {expected})",
            context=ctx,
        )


# =============================================================================
# Data Errors
# =============================================================================


class DataError(PubMedSearchError):
    """Base class for data-related errors."""

    def __init__(
        self,
        message: str,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        super().__init__(
            message,
            context=context,
            severity=ErrorSeverity.ERROR,
            category=ErrorCategory.DATA,
            retryable=False,
        )


class NotFoundError(DataError):
    """Raised when requested data is not found."""

    def __init__(
        self,
        resource: str,
        identifier: str | None = None,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        msg = f"{resource} not found"
        if identifier:
            msg = f"{resource} not found: {identifier}"

        ctx = context or ErrorContext()
        ctx = replace(
            ctx,
            input_value=identifier,
            suggestion=ctx.suggestion or "Check the identifier and try again",
        )
        super().__init__(msg, context=ctx)


class ParseError(DataError):
    """Raised when data parsing fails."""

    def __init__(
        self,
        message: str,
        *,
        source: str | None = None,
        context: ErrorContext | None = None,
    ) -> None:
        full_msg = f"Parse error: {message}"
        if source:
            full_msg = f"Parse error ({source}): {message}"
        super().__init__(full_msg, context=context)


# =============================================================================
# Configuration Errors
# =============================================================================


class ConfigurationError(PubMedSearchError):
    """Raised for configuration-related errors."""

    def __init__(
        self,
        message: str,
        *,
        context: ErrorContext | None = None,
    ) -> None:
        super().__init__(
            message,
            context=context,
            severity=ErrorSeverity.CRITICAL,
            category=ErrorCategory.CONFIGURATION,
            retryable=False,
        )


# =============================================================================
# Public Request Refusals
# =============================================================================


class PublicRequestError(ValueError):
    """A request refusal whose message is written to be shown to the calling agent.

    Raise it (or a subclass) where a service or validator refuses a request
    because of the caller's own arguments, and the message names only those
    arguments and how to fix them. Tool handlers show ``str(exc)`` for this
    class and keep a generic message for any other ``ValueError``, whose text
    may come from a library or carry upstream data.
    """


# =============================================================================
# Multi-Error Handling (Python 3.11+ ExceptionGroup)
# =============================================================================


def create_error_group(
    message: str,
    errors: list[Exception],
) -> ExceptionGroup:  # type: ignore[type-arg]
    """
    Create an ExceptionGroup from multiple errors.

    Uses the native Python 3.11+ type or the compatible Python 3.10 fallback.

    Example:
        results = await asyncio.gather(
            fetch_from_source_a(),
            fetch_from_source_b(),
            return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, Exception)]
        if errors:
            raise create_error_group("Source failures", errors)
    """
    return ExceptionGroup(message, errors)


def is_retryable_error(error: Exception) -> bool:
    """Check if an error should be retried."""
    if isinstance(error, PubMedSearchError):
        return error.retryable

    from .transient_errors import TRANSIENT_MESSAGE_MARKERS, classify_transient_error, is_programming_error

    # Network-level failures (URLError, connection resets, socket timeouts,
    # HTTP 408/425/429/5xx) are transient by type, whatever their message says.
    if classify_transient_error(error) is not None:
        return True
    # A ValueError/TypeError that happens to mention "timeout" is still a bug.
    if is_programming_error(error):
        return False

    # Check for common transient error messages
    error_str = str(error).lower()
    return any(pattern in error_str for pattern in TRANSIENT_MESSAGE_MARKERS)


def retry_after_seconds(error: BaseException) -> float | None:
    """The wait an error asks for (typed context or a transport ``Retry-After``), if any."""
    if isinstance(error, PubMedSearchError):
        value = error.context.retry_after
    else:
        from .async_utils import RetryableOperationError

        value = error.retry_after if isinstance(error, RetryableOperationError) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
        return None
    return float(value)


def get_retry_delay(error: Exception, attempt: int) -> float:
    """
    Calculate retry delay with exponential backoff.

    Args:
        error: The exception that occurred
        attempt: Current attempt number (0-based)

    Returns:
        Delay in seconds before next retry
    """
    base_delay = 1.0

    # Check for specific retry-after in error
    retry_after = retry_after_seconds(error)
    if retry_after is not None:
        base_delay = retry_after

    # Exponential backoff with jitter
    import random

    delay = base_delay * (2**attempt)
    jitter = random.uniform(0, 0.1 * delay)  # noqa: S311

    # Cap at 30 seconds
    return float(min(delay + jitter, 30.0))
