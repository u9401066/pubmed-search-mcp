"""
Entrez Base Module - Configuration and Shared Utilities

Provides base class with Entrez configuration and common functionality.
Includes rate limiting to respect NCBI API limits.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from contextvars import ContextVar
from dataclasses import dataclass, replace
from enum import Enum
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar
from urllib.error import HTTPError

from pubmed_search.domain.services.mathml import plain_formulas
from pubmed_search.shared.article_identity import plain_title
from pubmed_search.shared.async_utils import (
    CircuitBreakerPolicy,
    RateLimitPolicy,
    RequestExecutionPolicy,
    RetryableOperationError,
    RetryPolicy,
    get_rate_limiter,
    get_transport_kernel,
    parse_retry_after,
)
from pubmed_search.shared.exceptions import APIError, ErrorContext, is_retryable_error
from pubmed_search.shared.transient_errors import classify_transient_error

from . import entrez

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pubmed_search.shared.async_utils import RateLimiter

#: The module by the name that the other modules and the tests know it by.
Entrez = entrez

T = TypeVar("T")
_MISSING = object()
DEFAULT_ENTREZ_TOOL = "pubmed-search-mcp"
logger = logging.getLogger(__name__)


class NCBIInfrastructureError(APIError):
    """Sanitized failure raised by the NCBI infrastructure boundary.

    The public message is deliberately independent of the upstream exception
    value, which may contain a query, URL, credential, or response fragment.
    ``upstream_type`` and the chained cause remain available for diagnostics
    without turning an outage into an article-shaped compatibility row.
    ``failure_kind`` is the transient class (``timeout``/``transport``/``http``/
    ``retryable``) of a retryable failure and ``None`` for a non-transient one.
    """

    def __init__(
        self,
        operation: str,
        *,
        upstream_type: str,
        retryable: bool,
        retry_after: float | None = None,
        status_code: int | None = None,
        execution_metadata: dict[str, Any] | None = None,
        failure_kind: str | None = None,
    ) -> None:
        self.operation = operation
        self.upstream_type = upstream_type
        self.retry_after = retry_after
        self.status_code = status_code
        self.execution_metadata = dict(execution_metadata or {})
        self.failure_kind = failure_kind if retryable else None
        super().__init__(
            f"NCBI {operation} failed",
            context=ErrorContext(
                operation=operation,
                retry_after=retry_after,
                metadata={"upstream_type": upstream_type, **self.execution_metadata},
            ),
            retryable=retryable,
        )


class NCBIProviderSchemaError(NCBIInfrastructureError):
    """Typed, query-safe failure for a malformed NCBI response payload."""

    def __init__(self, operation: str) -> None:
        super().__init__(
            operation,
            upstream_type="ProviderSchemaError",
            retryable=False,
        )


def raise_ncbi_infrastructure_error(
    operation: str,
    error: Exception,
    *,
    execution_metadata: dict[str, Any] | None = None,
) -> NoReturn:
    """Raise one query-safe NCBI failure while retaining diagnostic lineage."""
    if isinstance(error, NCBIInfrastructureError):
        upstream_type = error.upstream_type
        retryable = error.retryable
        retry_after = error.retry_after
        status_code = error.status_code
        inherited_metadata = error.execution_metadata
        failure_kind = error.failure_kind
    else:
        upstream_type = getattr(error, "upstream_type", None) or type(error).__name__
        # URLError, connection resets, socket timeouts and HTTP 429/5xx are
        # transient: the identical request may succeed when repeated.
        transient = classify_transient_error(error)
        retryable = transient is not None or is_retryable_error(error)
        raw_retry_after = getattr(error, "retry_after", None)
        retry_after = float(raw_retry_after) if isinstance(raw_retry_after, (int, float)) else None
        raw_status_code = error.code if isinstance(error, HTTPError) else getattr(error, "status_code", None)
        status_code = raw_status_code if isinstance(raw_status_code, int) else None
        if status_code is None and transient is not None:
            status_code = transient.status_code
        inherited_metadata = {}
        failure_kind = transient.kind if transient is not None else ("retryable" if retryable else None)

    merged_metadata = {**inherited_metadata, **(execution_metadata or {})}

    logger.warning("NCBI %s failed (%s)", operation, upstream_type)
    raise NCBIInfrastructureError(
        operation,
        upstream_type=upstream_type,
        retryable=retryable,
        retry_after=retry_after,
        status_code=status_code,
        execution_metadata=merged_metadata,
        failure_kind=failure_kind,
    ) from error


class SearchStrategy(Enum):
    """Search strategy options for literature search."""

    RECENT = "recent"
    MOST_CITED = "most_cited"
    RELEVANCE = "relevance"
    IMPACT = "impact"
    AGENT_DECIDED = "agent_decided"


_entrez_runtime_lock = threading.Lock()


@dataclass(frozen=True)
class _EntrezAttempt:
    """Attempt cancellation and a loop-safe route for late upstream cooldowns."""

    cancelled: threading.Event
    loop: asyncio.AbstractEventLoop
    limiter: RateLimiter | None


_entrez_attempt: ContextVar[_EntrezAttempt | None] = ContextVar("entrez_attempt", default=None)


async def _guard_entrez_attempt(operation: Callable[[], Awaitable[T]], policy: RequestExecutionPolicy) -> T:
    """Propagate cancellation into queued to_thread work without blocking exit."""
    rate = policy.rate_limit
    limiter = get_rate_limiter(rate.name, rate=rate.rate, per=rate.per, conservative=True) if rate else None
    attempt = _EntrezAttempt(threading.Event(), asyncio.get_running_loop(), limiter)
    token = _entrez_attempt.set(attempt)
    try:
        return await operation()
    finally:
        attempt.cancelled.set()
        _entrez_attempt.reset(token)


_NCBI_RETRYABLE_MESSAGES = (
    "database is not supported",
    "backend failed",
    "temporarily unavailable",
    "service unavailable",
    "rate limit",
    "too many requests",
    "server error",
)


#: NCBI allows three requests a second, and ten with an API key.
SECONDS_BETWEEN_REQUESTS = 1.0 / 3.0
SECONDS_BETWEEN_REQUESTS_WITH_KEY = 1.0 / 10.0


def build_ncbi_execution_policy(
    *,
    api_key: str | None = None,
    service_name: str = "ncbi-entrez",
    timeout: float = 45.0,
    total_timeout: float | None = None,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> RequestExecutionPolicy:
    """Build the shared transport policy used by all Entrez operations."""
    return RequestExecutionPolicy(
        service_name=service_name,
        timeout=timeout,
        total_timeout=total_timeout if total_timeout is not None else _derive_total_timeout(timeout, max_attempts),
        retry=RetryPolicy(
            max_attempts=max_attempts,
            base_delay=base_delay,
            max_delay=max(base_delay * 8, 30.0),
            retryable_messages=_NCBI_RETRYABLE_MESSAGES,
        ),
        rate_limit=RateLimitPolicy(
            name="ncbi-entrez", rate=1.0, per=SECONDS_BETWEEN_REQUESTS_WITH_KEY if api_key else SECONDS_BETWEEN_REQUESTS
        ),
        # NCBI limits how many requests start per second, not how many are open; it sends one answer at about
        # 3 MB/s, so a long list of records is read three times as fast this way.
        concurrency_limit=3,
        concurrency_name="ncbi-entrez",
        circuit_breaker_policy=CircuitBreakerPolicy(
            name="ncbi-entrez",
            failure_threshold=8,
            recovery_timeout=60.0,
            half_open_max_calls=2,
        ),
    )


def _attempt_entrez(callable_obj: Any, *args: Any, **kwargs: Any) -> Any:
    """Run one Entrez request; a cancelled attempt is dropped, an HTTP failure keeps the server's cooldown."""
    attempt = _entrez_attempt.get()
    if attempt is not None and attempt.cancelled.is_set():
        raise TimeoutError("Cancelled Entrez operation did not start")
    try:
        result = callable_obj(*args, **kwargs)
        if attempt is not None and attempt.cancelled.is_set():
            close = getattr(result, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
            raise TimeoutError("Cancelled Entrez operation completed")
        return result
    except HTTPError as exc:
        if exc.code not in RetryPolicy().retryable_status_codes:
            raise
        # urllib exposes headers rather than retry_after. Keep
        # server cooldowns visible to the shared transport before retrying.
        retry_after = parse_retry_after(exc.headers.get("Retry-After")) if exc.headers else None
        exc.close()
        # A cancelled asyncio waiter cannot relay this response. Publish
        # cooldown to the owning loop even if its thread finishes late.
        cooldown = retry_after if retry_after is not None else 1.0 if exc.code == HTTPStatus.TOO_MANY_REQUESTS else None
        if attempt is not None and attempt.limiter is not None and cooldown is not None:
            with contextlib.suppress(RuntimeError):  # loop may have shut down
                attempt.loop.call_soon_threadsafe(attempt.limiter.defer, cooldown)
        raise RetryableOperationError(f"NCBI HTTP {exc.code}", status_code=exc.code, retry_after=retry_after) from None


def asked_again_when_refused(func: Callable[..., T]) -> Callable[..., T]:
    """*func*, whose first HTTP 400 is worth another attempt: NCBI now and then refuses a list of valid PMIDs.

    For one request of identifiers known to be well formed; a second refusal stands.
    """
    refused = False

    def ask(*args: Any, **kwargs: Any) -> T:
        nonlocal refused
        try:
            return func(*args, **kwargs)
        except HTTPError as exc:
            if refused or exc.code != HTTPStatus.BAD_REQUEST:
                raise
            refused = True
            exc.close()
            raise RetryableOperationError(f"NCBI HTTP {exc.code}", status_code=exc.code) from None

    return ask


def run_entrez_callable(
    entrez_module: Any,
    callable_obj: Any,
    *args: Any,
    email: str | None,
    api_key: str | None,
    tool: str = DEFAULT_ENTREZ_TOOL,
    **kwargs: Any,
) -> Any:
    """Execute an Entrez callable with isolated runtime configuration."""

    with _entrez_runtime_lock:
        snapshot = {
            "email": getattr(entrez_module, "email", _MISSING),
            "api_key": getattr(entrez_module, "api_key", _MISSING),
            "tool": getattr(entrez_module, "tool", _MISSING),
            "max_tries": getattr(entrez_module, "max_tries", _MISSING),
            "sleep_between_tries": getattr(entrez_module, "sleep_between_tries", _MISSING),
        }

        entrez_module.email = email
        entrez_module.api_key = api_key
        entrez_module.tool = tool
        entrez_module.max_tries = 1
        entrez_module.sleep_between_tries = 0
        try:
            return _attempt_entrez(callable_obj, *args, **kwargs)
        finally:
            for attr, value in snapshot.items():
                if value is _MISSING:
                    with contextlib.suppress(AttributeError):
                        delattr(entrez_module, attr)
                    continue
                setattr(entrez_module, attr, value)


async def execute_entrez_operation(
    operation: Callable[[], Awaitable[T]],
    *,
    api_key: str | None = None,
    service_name: str = "ncbi-entrez",
    timeout: float = 45.0,
    total_timeout: float | None = None,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> T:
    """Execute an Entrez operation through the shared transport kernel."""
    policy = build_ncbi_execution_policy(
        api_key=api_key,
        service_name=service_name,
        timeout=timeout,
        total_timeout=total_timeout,
        max_attempts=max_attempts,
        base_delay=base_delay,
    )
    return await get_transport_kernel().execute(partial(_guard_entrez_attempt, operation, policy), policy=policy)


class EntrezBase:
    """
    Base class for Entrez API interactions.

    Handles configuration and provides shared utilities for all Entrez operations.

    Attributes:
        email: Email address required by NCBI Entrez API.
        api_key: Optional NCBI API key for higher rate limits.
    """

    def __init__(self, email: str = "your.email@example.com", api_key: str | None = None):
        """
        Initialize Entrez configuration.

        Args:
            email: Email address required by NCBI Entrez API.
            api_key: Optional NCBI API key for higher rate limits (10/sec vs 3/sec).
        """
        # NOTE: Entrez global state (email, api_key, tool) is intentionally NOT set here.
        # run_entrez_callable() snapshot-sets-restores per call with a threading lock,
        # which is safe under concurrent asyncio tasks. Setting globals in __init__ was
        # a no-op in the face of that mechanism and created race conditions under
        # concurrent instantiation.
        self._email = email
        self._api_key = api_key
        self._tool = DEFAULT_ENTREZ_TOOL
        self._transport_kernel = get_transport_kernel()

    def _build_entrez_policy(
        self,
        *,
        service_name: str = "ncbi-entrez",
        timeout: float = 45.0,
        total_timeout: float | None = None,
        max_attempts: int = 3,
        base_delay: float = 1.0,
    ) -> RequestExecutionPolicy:
        return build_ncbi_execution_policy(
            api_key=self._api_key,
            service_name=service_name,
            timeout=timeout,
            total_timeout=total_timeout,
            max_attempts=max_attempts,
            base_delay=base_delay,
        )

    async def _execute_entrez_call(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        service_name: str = "ncbi-entrez",
        timeout: float = 45.0,
        total_timeout: float | None = None,
        max_attempts: int = 3,
        base_delay: float = 1.0,
    ) -> T:
        policy = self._build_entrez_policy(
            service_name=service_name,
            timeout=timeout,
            total_timeout=total_timeout,
            max_attempts=max_attempts,
            base_delay=base_delay,
        )
        return await self._transport_kernel.execute(partial(_guard_entrez_attempt, operation, policy), policy=policy)

    async def _rate_limited_call(self, func, *args, **kwargs):
        """Execute an Entrez call through the shared transport kernel."""

        async def call() -> Any:
            return await asyncio.to_thread(
                run_entrez_callable,
                Entrez,
                func,
                *args,
                email=self._email,
                api_key=self._api_key,
                tool=self._tool,
                **kwargs,
            )

        return await self._execute_entrez_call(call)

    async def _parallel_entrez_call(
        self, func: Callable[..., Any], *, name: str, limit: int, breaker: bool = True, **kwargs: Any
    ) -> Any:
        """An Entrez call that may run beside *limit* - 1 others of its *name*, started at the rate all calls share.

        It names the caller in the request itself, so it needs neither the module's settings nor their lock.
        For requests that NCBI works on for seconds. Without *breaker* its failures do not hold up the other calls.
        """
        policy = replace(self._build_entrez_policy(), concurrency_name=name, concurrency_limit=limit)
        if not breaker:
            policy = replace(policy, circuit_breaker_policy=None)
        named = {"email": self._email, "api_key": self._api_key, "tool": self._tool, **kwargs}

        async def call() -> Any:
            return await asyncio.to_thread(_attempt_entrez, func, **named)

        return await self._transport_kernel.execute(partial(_guard_entrez_attempt, call, policy), policy=policy)

    @property
    def email(self) -> str:
        """Get configured email."""
        return self._email

    @property
    def api_key(self) -> str | None:
        """Get configured API key."""
        return self._api_key


def article_title(article_data: dict[str, Any]) -> str:
    """The title of a PubMed article; the original one when PubMed prints ``[Not Available].`` for the translation."""
    title = str(article_data.get("ArticleTitle", "No title"))
    if title.strip(" .") == "[Not Available]":
        title = str(article_data.get("VernacularTitle") or title)
    return plain_title(plain_formulas(title))


def original_title(article_data: dict[str, Any]) -> str:
    """The title in the language of the article, or ``""`` when PubMed has none besides its own title."""
    title = plain_title(plain_formulas(str(article_data.get("VernacularTitle") or "")))
    return "" if title == article_title(article_data) else title


def _derive_total_timeout(timeout: float, max_attempts: int) -> float:
    """Cap end-to-end Entrez waits so retries do not amplify into minutes."""
    if max_attempts <= 1:
        return timeout
    return max(timeout, min(timeout * 2, timeout + 30.0))
