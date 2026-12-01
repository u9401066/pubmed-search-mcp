"""A source in a long upstream cooldown fails fast instead of blocking a request."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import httpx
import pytest

from pubmed_search.infrastructure.sources.base_client import BaseAPIClient
from pubmed_search.shared.async_utils import RateLimiter, RetryableOperationError, get_rate_limiter

if TYPE_CHECKING:
    from collections.abc import Callable


class _CoolingClient(BaseAPIClient):
    _service_name = "Cooldown Test API"
    _MAX_RETRIES = 0

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        super().__init__(base_url="https://api.example.test", min_interval=0.01)
        self._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _limiter_for(client: _CoolingClient) -> RateLimiter:
    policy = client._build_execution_policy()
    assert policy.rate_limit is not None
    return get_rate_limiter(
        policy.rate_limit.name, rate=policy.rate_limit.rate, per=policy.rate_limit.per, conservative=True
    )


async def test_long_cooldown_fails_fast_with_retry_after_and_sends_nothing() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={}, request=request)

    client = _CoolingClient(handler)
    try:
        await _limiter_for(client).apply_cooldown(30.0)
        started = time.monotonic()
        with pytest.raises(RetryableOperationError) as caught:
            await client._make_request("/records")
        elapsed = time.monotonic() - started
    finally:
        await client.close()

    assert elapsed < 1.0
    assert sent == []
    assert caught.value.status_code == 429
    assert caught.value.retry_after is not None
    assert 25.0 < caught.value.retry_after <= 30.0
    assert str(caught.value) == "Cooldown Test API request failed"


async def test_short_cooldown_still_waits_and_sends() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True}, request=request)

    client = _CoolingClient(handler)
    try:
        await _limiter_for(client).apply_cooldown(0.2)
        result = await client._make_request("/records")
    finally:
        await client.close()

    assert result == {"ok": True}
