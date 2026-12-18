"""
Async Utilities for Efficient API Calls.

Python 3.10-compatible async patterns:
- Deterministic parallel execution with explicit cancellation cleanup
- TypeVar-based generic helpers
- Modern async context managers

Provides:
- Parallel API calls with ordered results and structured cleanup
- Rate limiting with token bucket
- Connection pooling
- Circuit breaker for fault tolerance
- Shared transport/resilience kernel for external I/O execution

Note:
    The transport kernel centralizes retry, timeout, Retry-After,
    rate limiting, circuit breaker, and concurrency bulkhead policies.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, TypeVar
from weakref import WeakKeyDictionary

from typing_extensions import Self

from .exceptions import (
    RateLimitError,
    is_retryable_error,
)
from .transient_errors import classify_transient_error, is_programming_error

if TYPE_CHECKING:
    from asyncio import AbstractEventLoop
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, MutableMapping, Sequence

logger = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class RetryPolicy:
    """Retry policy for external operations."""

    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: bool = True
    respect_retry_after: bool = True
    retry_after_cap: float = 120.0
    retryable_status_codes: frozenset[int] = field(
        default_factory=lambda: frozenset({408, 425, 429, 500, 502, 503, 504})
    )
    retryable_messages: tuple[str, ...] = (
        "rate limit",
        "too many requests",
        "temporarily unavailable",
        "service unavailable",
        "backend failed",
        "connection reset",
        "timeout",
        "database is not supported",
    )
    retry_on_timeouts: bool = True
    retry_on_transport_errors: bool = True


@dataclass(frozen=True)
class RateLimitPolicy:
    """Rate limiting policy for a named external service."""

    name: str
    rate: float
    per: float = 1.0


@dataclass(frozen=True)
class CircuitBreakerPolicy:
    """Circuit breaker policy for a named external service."""

    name: str
    failure_threshold: int = 5
    recovery_timeout: float = 30.0
    half_open_max_calls: int = 3


@dataclass(frozen=True)
class RequestExecutionPolicy:
    """Unified execution policy for external operations."""

    service_name: str
    timeout: float | None = None
    total_timeout: float | None = None
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    rate_limit: RateLimitPolicy | None = None
    circuit_breaker: CircuitBreaker | None = None
    circuit_breaker_policy: CircuitBreakerPolicy | None = None
    concurrency_limit: int | None = None
    concurrency_name: str | None = None


class OperationBudgetExceeded(asyncio.TimeoutError):
    """Raised when the overall execution budget is exhausted."""


class RetryableOperationError(Exception):
    """Signal that an operation should be retried by the transport kernel.

    ``cooldown_seconds`` is informational only: the shared cooldown a client
    already applied after exhausting retries. Retry scheduling never reads it.
    ``failure_kind`` and ``upstream_type`` optionally keep the query-safe
    transient class (``timeout``/``transport``/``http``/``retryable``) and the
    original exception class name after a sanitizing boundary drops the cause.
    """

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        status_code: int | None = None,
        cooldown_seconds: float | None = None,
        failure_kind: str | None = None,
        upstream_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.status_code = status_code
        self.cooldown_seconds = cooldown_seconds
        self.failure_kind = failure_kind
        self.upstream_type = upstream_type


def parse_retry_after(value: str | None) -> float | None:
    """Parse Retry-After header values in seconds or HTTP-date form."""
    if not value:
        return None

    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except (TypeError, ValueError):
        pass

    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None

    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)

    delay = (retry_at - datetime.now(tz=timezone.utc)).total_seconds()
    return max(0.0, delay)


# =============================================================================
# Rate Limiter (Token Bucket Algorithm)
# =============================================================================


def _validate_rate_budget(rate: float, per: float) -> None:
    if not math.isfinite(rate) or not math.isfinite(per) or rate <= 0 or per <= 0:
        raise ValueError(f"RateLimiter needs a finite positive budget, got rate={rate}, per={per}")


@dataclass
class RateLimiter:
    """
    Token bucket rate limiter for API calls.

    NCBI allows:
    - Without API key: 3 requests/second
    - With API key: 10 requests/second

    Example:
        limiter = RateLimiter(rate=10, per=1.0)
        async with limiter:
            await make_api_call()
    """

    rate: float = 3.0  # requests per period
    per: float = 1.0  # period in seconds
    _tokens: float = field(init=False)
    _last_update: float = field(init=False)
    _cooldown_until: float = field(init=False, default=0.0)
    _lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        _validate_rate_budget(self.rate, self.per)
        self._tokens = self.rate
        self._last_update = time.monotonic()

    async def acquire(self) -> None:
        """Wait without holding the state lock so new cooldowns take effect."""
        while True:
            async with self._lock:
                now = time.monotonic()
                if now < self._cooldown_until:
                    wait_time = self._cooldown_until - now
                else:
                    elapsed = max(0.0, now - self._last_update)
                    self._tokens = min(max(1.0, self.rate), self._tokens + elapsed * (self.rate / self.per))
                    self._last_update = now
                    if self._tokens >= 1:
                        self._tokens -= 1
                        return
                    wait_time = (1 - self._tokens) * (self.per / self.rate)
            # Recheck both token availability and any new cooldown after waking.
            await asyncio.sleep(wait_time)

    async def apply_cooldown(self, retry_after: float) -> None:
        """Async-compatible entrypoint for an atomic loop-local safety update."""
        self.defer(retry_after)

    def cooldown_remaining(self) -> float:
        """Seconds until an applied cooldown ends; 0.0 when none is active.

        Callers that must not block for a long upstream back-off (for example a
        fallback source inside a request deadline) can fail fast with this
        value instead of waiting in :meth:`acquire`.
        """
        return max(0.0, self._cooldown_until - time.monotonic())

    def defer(self, retry_after: float) -> None:
        """Record cooldown atomically on this loop, even after a caller times out.

        Background threads must dispatch this through loop.call_soon_threadsafe.
        No await occurs here or inside acquire's state-mutation block.
        """
        if not math.isfinite(retry_after) or retry_after <= 0:
            return
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + retry_after)
        # A cooldown must not fill a bucket and release a burst on expiry.
        self._tokens = 1.0
        self._last_update = self._cooldown_until

    def reconfigure(self, *, rate: float, per: float = 1.0) -> None:
        """Update limiter throughput for an existing shared limiter."""
        _validate_rate_budget(rate, per)
        self.rate = rate
        self.per = per
        self._tokens = min(self._tokens, self.rate)

    async def __aenter__(self) -> Self:
        await self.acquire()
        return self

    async def __aexit__(self, *args: object) -> None:
        pass


class ConcurrencyLimiter:
    """FIFO capacity shared by service; later callers may only tighten it.

    Existing admissions drain naturally when the limit falls. Reservations for
    awakened tasks count as active, and cancellation refunds them exactly once.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._active = 0
        self._waiters: deque[asyncio.Future[bool]] = deque()
        self.tighten(limit)

    def tighten(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("Concurrency limit must be a positive integer")
        self._limit = min(self._limit, limit)

    def locked(self) -> bool:
        return self._active >= self._limit or bool(self._waiters)

    async def acquire(self) -> bool:
        if not self.locked():
            self._active += 1
            return True
        waiter: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        self._wake_waiters()
        try:
            return await waiter
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                self._active -= 1
            if waiter in self._waiters:
                self._waiters.remove(waiter)
            self._wake_waiters()
            raise

    def release(self) -> None:
        if self._active < 1:
            raise RuntimeError("Concurrency slot released without an admission")
        self._active -= 1
        self._wake_waiters()

    def _wake_waiters(self) -> None:
        while self._waiters and self._active < self._limit:
            waiter = self._waiters.popleft()
            if not waiter.done():
                self._active += 1
                waiter.set_result(True)

    async def __aenter__(self) -> Self:
        await self.acquire()
        return self

    async def __aexit__(self, *args: object) -> None:
        self.release()


# Concurrency primitives are scoped to the event loop that owns them. The loop
# object itself is the key, never id(loop): CPython recycles ids, so an id-keyed
# registry can hand a brand new loop the stale limiter or tripped breaker that
# belonged to a loop it happens to share an address with. Weak keys also let a
# finished loop's entries be collected instead of accumulating forever.
_rate_limiters: WeakKeyDictionary[AbstractEventLoop, dict[str, RateLimiter]] = WeakKeyDictionary()
_circuit_breakers: WeakKeyDictionary[AbstractEventLoop, dict[str, CircuitBreaker]] = WeakKeyDictionary()
_bulkheads: WeakKeyDictionary[AbstractEventLoop, dict[str, ConcurrencyLimiter]] = WeakKeyDictionary()

# Used when no loop is running, e.g. during synchronous construction.
_rate_limiters_no_loop: dict[str, RateLimiter] = {}
_circuit_breakers_no_loop: dict[str, CircuitBreaker] = {}
_bulkheads_no_loop: dict[str, ConcurrencyLimiter] = {}

_PrimitiveT = TypeVar("_PrimitiveT")


def _loop_scoped(
    registry: MutableMapping[AbstractEventLoop, dict[str, _PrimitiveT]],
    fallback: dict[str, _PrimitiveT],
) -> dict[str, _PrimitiveT]:
    """Return the name-to-primitive table belonging to the running event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return fallback

    scoped = registry.get(loop)
    if scoped is None:
        scoped = {}
        registry[loop] = scoped
    return scoped


def get_rate_limiter(
    api_name: str,
    rate: float = 3.0,
    per: float = 1.0,
    *,
    conservative: bool = False,
) -> RateLimiter:
    """Get or create the event-loop-wide rate limiter for an API.

    The limiter is shared by every caller of *api_name* on the current event
    loop. That is the point: upstreams meter us per API key or per IP, so a
    parallel fan-out across sources or agents must draw from one budget rather
    than one budget each.

    Args:
        api_name: Logical upstream name, e.g. ``"ncbi-entrez"``.
        rate: Requests allowed per *per* seconds.
        per: Length of the accounting window in seconds.
        conservative: When True, an existing limiter is only ever slowed down,
            never sped up. Use this when several clients of the same upstream
            may be configured differently (for example with and without an API
            key) and the safest budget must win.

    Returns:
        The shared limiter for *api_name*.
    """
    _validate_rate_budget(rate, per)
    table = _loop_scoped(_rate_limiters, _rate_limiters_no_loop)
    limiter = table.get(api_name)
    if limiter is None:
        limiter = RateLimiter(rate=rate, per=per)
        table[api_name] = limiter
        return limiter

    if limiter.rate != rate or limiter.per != per:
        if conservative and _throughput(rate, per) >= _throughput(limiter.rate, limiter.per):
            return limiter
        limiter.reconfigure(rate=rate, per=per)
    return limiter


def _throughput(rate: float, per: float) -> float:
    """Return requests per second, guarding against a zero-length window."""
    return rate / per if per > 0 else float("inf")


def get_circuit_breaker(
    name: str,
    *,
    failure_threshold: int = 5,
    recovery_timeout: float = 30.0,
    half_open_max_calls: int = 3,
) -> CircuitBreaker:
    """Get or create a shared circuit breaker for a service."""
    table = _loop_scoped(_circuit_breakers, _circuit_breakers_no_loop)
    breaker = table.get(name)
    if breaker is None:
        breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            recovery_timeout=recovery_timeout,
            half_open_max_calls=half_open_max_calls,
        )
        table[name] = breaker
    return breaker


def get_bulkhead(name: str, limit: int) -> ConcurrencyLimiter:
    """Share the smallest requested capacity instead of first-caller-wins."""
    table = _loop_scoped(_bulkheads, _bulkheads_no_loop)
    semaphore = table.get(name)
    if semaphore is None:
        semaphore = ConcurrencyLimiter(limit)
        table[name] = semaphore
    else:
        semaphore.tighten(limit)
    return semaphore


def get_tenant_bulkhead(tenant_id: str, limit: int) -> ConcurrencyLimiter:
    """Get or create the in-flight request cap for one tenant.

    Upstream rate limiters stay global on purpose: NCBI and friends meter us per
    API key, not per caller. This cap is the complementary fairness control - it
    stops one agent from occupying the whole global budget while other agents
    wait.

    Args:
        tenant_id: Normalized tenant identifier.
        limit: Maximum concurrent operations for that tenant.

    Returns:
        A capacity limiter private to the tenant and the running event loop.
    """
    return get_bulkhead(f"tenant:{tenant_id}", limit)


@asynccontextmanager
async def tenant_slot(limit: int, tenant_id: str | None = None) -> AsyncIterator[str]:
    """Hold a fair-share slot for the calling tenant.

    Args:
        limit: Maximum concurrent operations per tenant. Values below 1 disable
            the cap entirely.
        tenant_id: Tenant to charge. Defaults to the tenant bound to the current
            request context.

    Yields:
        The tenant id that the slot was charged to.
    """
    from pubmed_search.shared.tenancy import current_tenant_id

    resolved = tenant_id or current_tenant_id()
    if limit < 1:
        yield resolved
        return

    async with get_tenant_bulkhead(resolved, limit):
        yield resolved


# Outer layers register what must happen to the process environment before
# httpx reads it (for example the NO_PROXY cleanup in proxy_env). This layer
# never reads os.environ itself; infrastructure registers the cleanup when it
# is imported, and every outbound client is created through this factory.
_HTTP_CLIENT_PREPARERS: dict[str, Callable[[], None]] = {}


def register_http_client_preparer(name: str, prepare: Callable[[], None]) -> None:
    """Run *prepare* before each client the factory creates; one per *name*."""
    _HTTP_CLIENT_PREPARERS[name] = prepare


def create_async_http_client(
    *,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
    max_connections: int = 20,
    max_keepalive_connections: int = 10,
    keepalive_expiry: float = 30.0,
) -> Any:
    """Create a configured httpx.AsyncClient with consistent transport defaults."""
    import httpx

    # Hosts may export bracketed IPv6 NO_PROXY entries that httpx rejects; the
    # registered preparers clean them before httpx reads the environment.
    for prepare in tuple(_HTTP_CLIENT_PREPARERS.values()):
        prepare()
    return httpx.AsyncClient(
        timeout=timeout,
        headers=headers or {},
        follow_redirects=follow_redirects,
        limits=httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive_connections,
            keepalive_expiry=keepalive_expiry,
        ),
    )


class TransportExecutionKernel:
    """Unified execution kernel for resilient external operations."""

    async def execute(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        policy: RequestExecutionPolicy,
        should_retry: Callable[[BaseException], bool] | None = None,
    ) -> T:
        attempts = max(1, policy.retry.max_attempts)
        deadline = self._build_deadline(policy.total_timeout)

        for attempt in range(attempts):
            limiter = self._resolve_rate_limiter(policy)
            breaker = self._resolve_circuit_breaker(policy)
            bulkhead = self._resolve_bulkhead(policy)

            self._raise_if_budget_exhausted(policy, deadline)

            try:
                async with self._bulkhead_context(bulkhead, policy=policy, deadline=deadline):
                    if limiter is not None:
                        await self._await_with_budget(
                            limiter.acquire,
                            policy=policy,
                            deadline=deadline,
                            phase="rate limit wait",
                        )
                    try:
                        async with self._breaker_context(breaker):
                            return await self._execute_operation_with_budget(
                                operation, policy=policy, deadline=deadline
                            )
                    except Exception as exc:
                        retry_after = self._extract_retry_after(exc)
                        # Even a header-less 429 pauses sibling requests from
                        # the first failure, including the final attempt.
                        cooldown = retry_after
                        if cooldown is None and getattr(exc, "status_code", None) == HTTPStatus.TOO_MANY_REQUESTS:
                            cooldown = max(1.0, self._compute_retry_delay(policy.retry, attempt, None))
                        if limiter is not None and cooldown is not None:
                            await limiter.apply_cooldown(cooldown)
                        raise
            except OperationBudgetExceeded:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                retry_after = self._extract_retry_after(exc)
                if attempt + 1 >= attempts or not self._is_retryable(exc, policy.retry, should_retry):
                    raise
                # A local willingness-to-wait cap cannot shorten an upstream
                # Retry-After. Fail this operation and keep the shared cooldown.
                if retry_after is not None and retry_after > policy.retry.retry_after_cap:
                    raise
                delay = self._compute_retry_delay(policy.retry, attempt, retry_after)
                logger.warning(
                    "%s attempt %s/%s failed (%s); retrying in %.2fs",
                    policy.service_name,
                    attempt + 1,
                    attempts,
                    type(exc).__name__,
                    delay,
                )
                await self._sleep_with_budget(delay, policy=policy, deadline=deadline)

        raise RuntimeError(f"{policy.service_name} transport execution exhausted unexpectedly")

    @staticmethod
    def _build_deadline(total_timeout: float | None) -> float | None:
        if total_timeout is None:
            return None
        return time.monotonic() + total_timeout

    @staticmethod
    def _remaining_budget(deadline: float | None) -> float | None:
        if deadline is None:
            return None
        return deadline - time.monotonic()

    @classmethod
    def _raise_if_budget_exhausted(
        cls,
        policy: RequestExecutionPolicy,
        deadline: float | None,
    ) -> None:
        remaining = cls._remaining_budget(deadline)
        if remaining is None or remaining > 0:
            return
        raise OperationBudgetExceeded(cls._budget_message(policy, "overall execution budget"))

    @staticmethod
    def _budget_message(policy: RequestExecutionPolicy, phase: str) -> str:
        if policy.total_timeout is None:
            return f"{policy.service_name} timed out during {phase}"
        return f"{policy.service_name} exceeded total timeout of {policy.total_timeout:.2f}s during {phase}"

    @classmethod
    async def _await_with_budget(
        cls,
        awaitable_factory: Callable[[], Awaitable[T]],
        *,
        policy: RequestExecutionPolicy,
        deadline: float | None,
        phase: str,
    ) -> T:
        remaining = cls._remaining_budget(deadline)
        if remaining is None:
            return await awaitable_factory()
        if remaining <= 0:
            raise OperationBudgetExceeded(cls._budget_message(policy, phase))
        try:
            return await asyncio.wait_for(awaitable_factory(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise OperationBudgetExceeded(cls._budget_message(policy, phase)) from exc

    @classmethod
    async def _execute_operation_with_budget(
        cls,
        operation: Callable[[], Awaitable[T]],
        *,
        policy: RequestExecutionPolicy,
        deadline: float | None,
    ) -> T:
        remaining = cls._remaining_budget(deadline)
        timeout = policy.timeout
        if remaining is not None:
            if remaining <= 0:
                raise OperationBudgetExceeded(cls._budget_message(policy, "operation"))
            timeout = remaining if timeout is None else min(timeout, remaining)

        if timeout is None:
            return await operation()

        try:
            return await asyncio.wait_for(operation(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            remaining_after_timeout = cls._remaining_budget(deadline)
            if remaining_after_timeout is not None and remaining_after_timeout <= 0:
                raise OperationBudgetExceeded(cls._budget_message(policy, "operation")) from exc
            raise

    @classmethod
    async def _sleep_with_budget(
        cls,
        delay: float,
        *,
        policy: RequestExecutionPolicy,
        deadline: float | None,
    ) -> None:
        remaining = cls._remaining_budget(deadline)
        if remaining is None:
            await asyncio.sleep(delay)
            return
        if remaining <= 0 or delay > remaining:
            raise OperationBudgetExceeded(cls._budget_message(policy, "retry backoff"))
        await asyncio.sleep(delay)

    @staticmethod
    def _resolve_rate_limiter(policy: RequestExecutionPolicy) -> RateLimiter | None:
        rate_policy = policy.rate_limit
        if rate_policy is None:
            return None
        return get_rate_limiter(
            rate_policy.name,
            rate=rate_policy.rate,
            per=rate_policy.per,
            conservative=True,
        )

    @staticmethod
    def _resolve_circuit_breaker(policy: RequestExecutionPolicy) -> CircuitBreaker | None:
        if policy.circuit_breaker is not None:
            return policy.circuit_breaker

        breaker_policy = policy.circuit_breaker_policy
        if breaker_policy is None:
            return None

        return get_circuit_breaker(
            breaker_policy.name,
            failure_threshold=breaker_policy.failure_threshold,
            recovery_timeout=breaker_policy.recovery_timeout,
            half_open_max_calls=breaker_policy.half_open_max_calls,
        )

    @staticmethod
    def _resolve_bulkhead(policy: RequestExecutionPolicy) -> ConcurrencyLimiter | None:
        if policy.concurrency_limit is None:
            return None
        name = policy.concurrency_name or policy.service_name
        return get_bulkhead(name, policy.concurrency_limit)

    @classmethod
    @asynccontextmanager
    async def _bulkhead_context(
        cls,
        semaphore: ConcurrencyLimiter | None,
        *,
        policy: RequestExecutionPolicy,
        deadline: float | None,
    ) -> AsyncIterator[None]:
        if semaphore is None:
            yield
            return

        await cls._await_with_budget(
            semaphore.acquire,
            policy=policy,
            deadline=deadline,
            phase="concurrency wait",
        )
        try:
            yield
        finally:
            semaphore.release()

    @staticmethod
    @asynccontextmanager
    async def _breaker_context(breaker: CircuitBreaker | None) -> AsyncIterator[None]:
        if breaker is None:
            yield
            return

        async with breaker:
            yield

    @staticmethod
    def _extract_retry_after(error: BaseException) -> float | None:
        if isinstance(error, RetryableOperationError):
            return error.retry_after

        if isinstance(error, RateLimitError) and error.context.retry_after is not None:
            return float(error.context.retry_after)

        retry_after = getattr(error, "retry_after", None)
        if isinstance(retry_after, (int, float)):
            return float(retry_after)

        return None

    @staticmethod
    def _is_retryable(
        error: BaseException,
        retry_policy: RetryPolicy,
        should_retry: Callable[[BaseException], bool] | None,
    ) -> bool:
        if isinstance(error, RetryableOperationError):
            return True

        if isinstance(error, RateLimitError):
            return True

        if should_retry is not None and should_retry(error):
            return True

        if retry_policy.retry_on_timeouts and isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            return True

        try:
            import httpx
        except Exception:  # noqa: BLE001
            httpx = None  # type: ignore[assignment]

        if httpx is not None:
            if retry_policy.retry_on_timeouts and isinstance(error, httpx.TimeoutException):
                return True
            if retry_policy.retry_on_transport_errors and isinstance(error, httpx.RequestError):
                return True

        # Bio.Entrez runs with max_tries=1 so this kernel owns NCBI retries. Its
        # stdlib failures (URLError, ConnectionResetError, RemoteDisconnected,
        # IncompleteRead, socket timeouts) must be retried like httpx ones.
        transient = classify_transient_error(error)
        if transient is not None and transient.kind == "timeout":
            return retry_policy.retry_on_timeouts
        if transient is not None and transient.kind == "transport":
            return retry_policy.retry_on_transport_errors
        if is_programming_error(error):
            return False

        error_str = str(error).lower()
        if any(message in error_str for message in retry_policy.retryable_messages):
            return True

        return is_retryable_error(error if isinstance(error, Exception) else Exception(str(error)))

    @staticmethod
    def _compute_retry_delay(retry_policy: RetryPolicy, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_policy.respect_retry_after:
            return float(min(retry_after, retry_policy.retry_after_cap))

        delay = min(retry_policy.base_delay * (2**attempt), retry_policy.max_delay)
        if retry_policy.jitter:
            delay = random.uniform(delay / 2, delay)  # noqa: S311
        return float(delay)


_transport_kernel: TransportExecutionKernel | None = None


def get_transport_kernel() -> TransportExecutionKernel:
    """Get the shared transport execution kernel."""
    global _transport_kernel
    if _transport_kernel is None:
        _transport_kernel = TransportExecutionKernel()
    return _transport_kernel


# =============================================================================
# Parallel Execution (Python 3.10+)
# =============================================================================


async def gather_with_errors(
    *coros: Awaitable[T],
    return_exceptions: bool = False,
) -> list[T | Exception]:
    """
    Execute awaitables in parallel while preserving their input order.

    This uses Python 3.10-compatible asyncio primitives with explicit structured
    cleanup: if an error or caller cancellation is propagated, unfinished child
    tasks are cancelled and drained before the error is re-raised. Normal
    ``Exception`` instances are returned in place when ``return_exceptions`` is
    enabled; cancellation is always propagated.

    Args:
        *coros: Coroutines to execute
        return_exceptions: If True, return exceptions instead of raising

    Returns:
        List of results (or exceptions if return_exceptions=True)

    Example:
        results = await gather_with_errors(
            fetch_pmid("123"),
            fetch_pmid("456"),
            return_exceptions=True
        )
    """
    if not coros:
        return []

    async def run(coro: Awaitable[T]) -> T | Exception:
        try:
            return await coro
        except Exception as error:
            if return_exceptions:
                return error
            raise

    tasks = [asyncio.ensure_future(run(coro)) for coro in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def batch_process(
    items: Sequence[T],
    processor: Callable[[T], Awaitable[R]],
    batch_size: int = 10,
    rate_limiter: RateLimiter | None = None,
) -> list[R | Exception]:
    """
    Process items in batches with rate limiting.

    Args:
        items: Items to process
        processor: Async function to process each item
        batch_size: Number of items per batch
        rate_limiter: Optional rate limiter

    Returns:
        List of results (exceptions for failed items)

    Example:
        results = await batch_process(
            pmids,
            fetch_article_details,
            batch_size=10,
            rate_limiter=ncbi_limiter
        )
    """
    all_results: list[R | Exception] = []

    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    for i in range(0, len(items), batch_size):
        batch = items[i : i + batch_size]

        async def process_with_limit(item: T) -> R:
            if rate_limiter:
                await rate_limiter.acquire()
            return await processor(item)

        batch_results = await gather_with_errors(*[process_with_limit(item) for item in batch], return_exceptions=True)
        all_results.extend(batch_results)

        # Small delay between batches
        if i + batch_size < len(items):
            await asyncio.sleep(0.1)

    return all_results


# =============================================================================
# Circuit Breaker Pattern
# =============================================================================


@dataclass
class CircuitBreaker:
    """
    Circuit breaker for fault tolerance.

    Protects against cascading failures when external APIs are down.
    Used by BaseAPIClient to automatically stop calling failing services.

    States:
    - CLOSED: Normal operation, requests pass through
    - OPEN: Service is failing, reject requests immediately
    - HALF_OPEN: Testing if service recovered

    Example:
        breaker = CircuitBreaker(failure_threshold=5)

        async with breaker:
            result = await risky_api_call()
    """

    failure_threshold: int = 5
    recovery_timeout: float = 30.0
    half_open_max_calls: int = 3

    _failure_count: int = field(init=False, default=0)
    _last_failure_time: float | None = field(init=False, default=None)
    _state: str = field(init=False, default="closed")
    _half_open_calls: int = field(init=False, default=0)
    _lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    @property
    def state(self) -> str:
        """Current circuit breaker state."""
        return self._state

    @property
    def is_open(self) -> bool:
        """Check if circuit is open (rejecting requests)."""
        if self._state != "open":
            return False
        # Check if recovery timeout passed
        return not (
            self._last_failure_time is not None and time.monotonic() - self._last_failure_time > self.recovery_timeout
        )

    async def __aenter__(self) -> Self:
        async with self._lock:
            if self.is_open:
                raise RateLimitError("Circuit breaker is open", retry_after=self.recovery_timeout)

            if self._state == "open":
                self._state = "half_open"
                self._half_open_calls = 0

            if self._state == "half_open":
                if self._half_open_calls >= self.half_open_max_calls:
                    raise RateLimitError(
                        "Circuit breaker is half-open (max calls reached)",
                        retry_after=self.recovery_timeout / 2,
                    )
                self._half_open_calls += 1

        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        async with self._lock:
            if isinstance(exc_val, asyncio.CancelledError):
                if self._state == "half_open":
                    self._half_open_calls = max(0, self._half_open_calls - 1)
                return
            if exc_val is not None:
                self._failure_count += 1
                self._last_failure_time = time.monotonic()

                if self._failure_count >= self.failure_threshold:
                    self._state = "open"
                    logger.warning(f"Circuit breaker opened after {self._failure_count} failures")
            # Success
            elif self._state == "half_open":
                self._state = "closed"
                self._failure_count = 0
                logger.info("Circuit breaker closed (recovered)")
            elif self._state == "closed":
                self._failure_count = max(0, self._failure_count - 1)


# =============================================================================
# Shared Async HTTP Client
# =============================================================================


@dataclass(slots=True)
class SharedAsyncClientRuntime:
    """Own the general-purpose HTTP pool for one application/server runtime."""

    _client: Any | None = field(default=None, init=False, repr=False)

    def get(self) -> Any:
        """Return this runtime's reusable client, creating it lazily."""
        if self._client is None or self._client.is_closed:
            self._client = create_async_http_client(
                timeout=30.0,
                follow_redirects=True,
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=30.0,
            )
        return self._client

    async def close(self) -> None:
        """Close and forget this runtime's HTTP pool."""
        client = self._client
        self._client = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except RuntimeError as exc:
                if "Event loop is closed" not in str(exc):
                    raise
                logger.debug("Ignoring shared async client close after event loop shutdown")


_ACTIVE_SHARED_HTTP_RUNTIME: ContextVar[SharedAsyncClientRuntime | None] = ContextVar(
    "pubmed_shared_http_runtime",
    default=None,
)


def get_shared_async_client_runtime() -> SharedAsyncClientRuntime:
    """Return the bound runtime or create an ambient context-local owner."""
    runtime = _ACTIVE_SHARED_HTTP_RUNTIME.get()
    if runtime is None:
        runtime = SharedAsyncClientRuntime()
        _ACTIVE_SHARED_HTTP_RUNTIME.set(runtime)
    return runtime


@contextmanager
def bind_shared_async_client_runtime(runtime: SharedAsyncClientRuntime) -> Iterator[None]:
    """Bind one server's general-purpose HTTP pool to the current context."""
    if not isinstance(runtime, SharedAsyncClientRuntime):
        raise TypeError("runtime must be a SharedAsyncClientRuntime")
    token: Token[SharedAsyncClientRuntime | None] = _ACTIVE_SHARED_HTTP_RUNTIME.set(runtime)
    try:
        yield
    finally:
        _ACTIVE_SHARED_HTTP_RUNTIME.reset(token)


def get_shared_async_client() -> Any:
    """
    Get the context-bound reusable httpx client for general-purpose requests.

    Replaces per-call ``httpx.AsyncClient(...)`` creation in tools like
    vision_search, openurl, and PDF download. Each server owns one long-lived
    pool, so repeated calls reuse connections while overlapping servers remain
    lifecycle-isolated.

    The client is configured with:
    - follow_redirects=True (needed by most callers)
    - 30 s default timeout (override per-request with ``timeout=`` kwarg)
    - Connection pool limits matching BaseAPIClient

    Returns:
        A reusable ``httpx.AsyncClient`` instance.

    Example::

        client = get_shared_async_client()
        response = await client.get(url, timeout=10.0)
    """
    return get_shared_async_client_runtime().get()


async def close_shared_async_client() -> None:
    """Close the HTTP client owned by the currently bound runtime."""
    await get_shared_async_client_runtime().close()


# =============================================================================
# Utility Functions
# =============================================================================


async def timeout_with_fallback(
    coro: Awaitable[T],
    timeout: float,
    fallback: T | Callable[[], T],
) -> T:
    """
    Execute coroutine with timeout and fallback.

    Args:
        coro: Coroutine to execute
        timeout: Timeout in seconds
        fallback: Value or callable to return on timeout

    Returns:
        Result or fallback value
    """
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        if callable(fallback):
            return fallback()
        return fallback
