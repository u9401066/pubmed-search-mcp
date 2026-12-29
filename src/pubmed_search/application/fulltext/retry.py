"""A second attempt for the articles of a batch that a moment's failure kept from being read."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, TypeVar

from .explain import temporary_failures

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .service import FulltextServiceResult

T = TypeVar("T")

#: An article is asked for again no later than this after it failed.
_WINDOW_SECONDS = 60.0
#: The pause after a refusal that names none; the clients keep away from the service as long.
_COOLDOWN_SECONDS = 30.0
_PAUSE_SECONDS = 1.0


class SecondAttempts:
    """The second attempts of one batch, one at a time, so that they do not run into the same limit together."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._slot = asyncio.Semaphore(1)
        self._clock = clock

    async def after(self, result: FulltextServiceResult, read: Callable[[], Awaitable[T]]) -> T | None:
        """*read* once more when *result* failed only for the moment; ``None`` when it did not, or it is too late."""
        failures = temporary_failures(result)
        if not failures:
            return None
        waits = [
            _COOLDOWN_SECONDS if error.retry_after is None else error.retry_after
            for error in result.source_errors
            if error.source in failures and error.code in {"rate_limited", "browser_check"}
        ]
        pause = _PAUSE_SECONDS + max(waits, default=0.0)
        latest = self._clock() + _WINDOW_SECONDS
        if pause > _WINDOW_SECONDS:
            return None
        await asyncio.sleep(pause)
        async with self._slot:
            return await read() if self._clock() <= latest else None


__all__ = ["SecondAttempts"]
