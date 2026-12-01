"""Background installation and periodic update of the local MeSH vocabulary.

Design:
    One asyncio task per process wakes hourly (or when a lookup finds the
    local store missing or stale) and runs an update when the last check is
    older than the configured interval, the store is missing, or the last
    attempt failed more than an hour ago. The update itself is synchronous
    and CPU-bound, so it runs in a worker thread and never blocks requests;
    readers switch to the new version when it is published.

Ownership:
    Servers in one process that share an installation and resolver share one
    maintenance. Each lifespan ``acquire``s it and ``release``s it on exit; the
    task stops only when the last owner releases it. A task left on an event
    loop that is no longer the caller's is replaced on the caller's loop.

Maintenance:
    Requests are debounced: a lookup that keeps finding a missing store
    cannot start more than one update at a time, and a failed attempt is not
    retried for an hour.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from .updater import MeshUpdater, UpdateResult

logger = logging.getLogger(__name__)

WAKE_SECONDS = 3600.0
RETRY_FAILED_SECONDS = 3600.0


def _seconds_since(timestamp: object) -> float | None:
    if not isinstance(timestamp, str):
        return None
    try:
        moment = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - moment).total_seconds()


class MeshMaintenance:
    """Keep one installation current from a background task."""

    def __init__(
        self,
        updater: MeshUpdater,
        *,
        interval_hours: float,
        year: int | None = None,
        on_published: Callable[[], None] | None = None,
    ) -> None:
        self.updater = updater
        self.interval_seconds = interval_hours * 3600
        self.year = year
        self._on_published = on_published
        self._task: asyncio.Task[None] | None = None
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._owners = 0
        self._owners_lock = threading.Lock()
        self.last_result: UpdateResult | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def due(self) -> bool:
        """Whether an update attempt should run now."""
        installation = self.updater.installation
        if installation.current() is None:
            state = installation.read_state()
            since = _seconds_since(state.get("last_check"))
            return not (state.get("last_result") == "failed" and since is not None and since < RETRY_FAILED_SECONDS)
        state = installation.read_state()
        since_check = _seconds_since(state.get("last_check"))
        if state.get("last_result") == "failed":
            return since_check is None or since_check >= RETRY_FAILED_SECONDS
        return since_check is None or since_check >= self.interval_seconds

    def start(self) -> None:
        """Start the background task on the running loop (idempotent per loop)."""
        loop = asyncio.get_running_loop()
        if self.running and self._loop is loop:
            return
        # A task bound to another loop cannot be awaited or woken from this one;
        # cancel it there (if that loop still exists) and run here instead.
        self._cancel_elsewhere()
        self._loop = loop
        self._wake = asyncio.Event()
        self._task = loop.create_task(self._run(), name="mesh-maintenance")

    def acquire(self) -> None:
        """Register one owner (a server lifespan) and make sure the task runs."""
        with self._owners_lock:
            self._owners += 1
        self.start()

    async def release(self) -> None:
        """Drop one owner; the last owner to leave stops the task."""
        with self._owners_lock:
            self._owners = max(0, self._owners - 1)
            last = self._owners == 0
        if last:
            await self.stop()

    def _cancel_elsewhere(self) -> None:
        task, loop = self._task, self._loop
        self._task = None
        if task is None or task.done() or loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # loop closed in between
            loop.call_soon_threadsafe(task.cancel)

    def request(self) -> None:
        """Ask for an early check; safe to call from any thread or without a running task."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or not self.running:
            return
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(wake.set)

    async def stop(self) -> None:
        if self._loop is not asyncio.get_running_loop():
            self._cancel_elsewhere()
            return
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def run_once(self) -> UpdateResult:
        result = await asyncio.to_thread(self.updater.update, year=self.year)
        self.last_result = result
        if result.status in {"installed", "updated"} and self._on_published is not None:
            self._on_published()
        if result.status == "failed":
            logger.warning("Local MeSH maintenance: update failed (%s)", result.error)
        return result

    async def _run(self) -> None:
        wake = self._wake
        if wake is None:  # pragma: no cover - start() sets it before creating the task
            return
        while True:
            try:
                if await asyncio.to_thread(self.due):
                    await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # keep the task alive; the next wake retries
                logger.warning("Local MeSH maintenance error (%s)", type(exc).__name__)
            wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=WAKE_SECONDS)


__all__ = ["MeshMaintenance"]
