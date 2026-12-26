"""How far a long read has come, and the request to end it with what there is.

Whoever runs a command binds a :class:`Progress`; the readers below it report to it and stop when it asks.
Without one both functions do nothing, so services need not know who runs them.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable

T = TypeVar("T")


class StoppedError(Exception):
    """The read was asked to end before the answer came."""


@dataclass
class Progress:
    """The state of one command.

    Attributes:
        reached: For each source read, how many of how many items are done.
        partial: Whether ending now still leaves a result that names what it lacks.
        stop: Set to end the reads under way.
        finishing: The result is being put together and written, whole or cut short: let it end.
        writing: The result is being written to a stream, which waits for whoever reads it.
        written: Lines written so far.
        watched: After a signal, a watch ends the writing when nobody reads it.
        exit_code: Set once everything is written.
    """

    reached: dict[str, tuple[int, int]] = field(default_factory=dict)
    partial: bool = False
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    finishing: bool = False
    writing: bool = False
    written: int = 0
    watched: bool = False
    exit_code: int | None = None

    def open_reads(self) -> str:
        """The reads that are not finished: ``PubMed records 400 of 7,713``."""
        return ", ".join(
            f"{what} {done:,} of {total:,}" for what, (done, total) in self.reached.items() if done < total
        )


current_progress: ContextVar[Progress | None] = ContextVar("current_progress", default=None)


def report_progress(what: str, done: int, total: int) -> None:
    if progress := current_progress.get():
        progress.reached[what] = (done, total)


def rows_known() -> None:
    """From here on a stopped reader leaves empty cells, not missing rows."""
    if progress := current_progress.get():
        progress.partial = True


async def unless_stopped(request: Awaitable[T]) -> T:
    """The answer of *request*.

    Raises:
        StoppedError: The command was asked to end first; the request is cancelled.
    """
    progress = current_progress.get()
    if progress is None:
        return await request
    answer = asyncio.ensure_future(request)
    stop = asyncio.ensure_future(progress.stop.wait())
    try:
        await asyncio.wait({answer, stop}, return_when=asyncio.FIRST_COMPLETED)
        if answer.done():
            return answer.result()
        raise StoppedError
    finally:
        answer.cancel()
        stop.cancel()


__all__ = ["Progress", "StoppedError", "current_progress", "report_progress", "rows_known", "unless_stopped"]
