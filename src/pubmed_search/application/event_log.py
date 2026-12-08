"""Tenant event log: how bounded contexts learn each other's facts.

Why a log and not a broker. The server runs as several short-lived processes
(one stdio process per MCP host, several hosts per agent team, optionally an
HTTP service) that share one tenant data directory, and there is no daemon. An
in-process publish/subscribe bus cannot reach another agent's process, and an
external broker (Redis, NATS, RabbitMQ) would be an operational dependency of
a pip-installed tool. What the contexts actually need is narrower: a durable,
ordered record of facts, readable later by whichever process asks. That is an
append-only log in the tenant directory; consumers pull by subject or by
sequence when they serve a request.

Contract:

- Ordering: one sequence per tenant; ``recorded_at`` is the transaction time.
- Idempotency: an event whose ``dedupe_key`` is recorded is not recorded again,
  so the first observation of a fact is the one kept and retries are safe.
- Delivery: consumers read; nothing is pushed. A consumer that is not running
  misses nothing.
- Durability: the log is written after the producing context committed its own
  state, so a crash in between can lose an event. The facts recorded today are
  observations of PubMed that the next build or check observes again, so a
  lost event costs latency, not correctness.
- Failure: logging never fails the producing operation (:func:`record_events`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.value_objects.domain_events import INTEGRITY_OBSERVED, pmid_subject

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from pubmed_search.domain.value_objects.domain_events import DomainEvent, RecordedEvent

logger = logging.getLogger(__name__)

#: Subjects per read query; keeps SQL parameter lists small.
_SUBJECT_CHUNK = 400

#: Events returned by one read unless the caller asks for fewer.
DEFAULT_READ_LIMIT = 500


class EventLogError(Exception):
    """The event log could not be read or written."""


class EventLog(Protocol):
    """Append-only, tenant-scoped log of domain events."""

    def append(self, events: Sequence[DomainEvent]) -> list[RecordedEvent]:
        """Record *events* in order and return the ones newly recorded."""
        ...

    def read(
        self,
        *,
        after: int = 0,
        types: Collection[str] | None = None,
        subjects: Collection[str] | None = None,
        limit: int = DEFAULT_READ_LIMIT,
    ) -> list[RecordedEvent]:
        """Return recorded events after sequence *after*, oldest first."""
        ...


def record_events(log: EventLog | None, events: Sequence[DomainEvent]) -> list[RecordedEvent]:
    """Append *events* without letting the log fail the caller.

    Returns the newly recorded events, or an empty list when there is no log,
    nothing to record, or the log is unavailable.
    """
    if log is None or not events:
        return []
    try:
        return log.append(events)
    except EventLogError as exc:
        logger.warning("Event log unavailable; %d event(s) not recorded (%s)", len(events), exc)
        return []


def recorded_before(recorded_at: str, moment: str) -> bool | None:
    """Return whether ISO timestamp *recorded_at* is earlier than *moment*; ``None`` if either is invalid."""
    try:
        first, second = datetime.fromisoformat(recorded_at), datetime.fromisoformat(moment)
    except ValueError:
        return None
    first = first if first.tzinfo is not None else first.replace(tzinfo=timezone.utc)
    second = second if second.tzinfo is not None else second.replace(tzinfo=timezone.utc)
    return first < second


def integrity_observations(log: EventLog, pmids: Iterable[str]) -> list[dict[str, Any]]:
    """Return integrity facts recorded about *pmids*, oldest first.

    Raises:
        EventLogError: If the log cannot be read.
    """
    subjects = sorted({pmid_subject(pmid) for pmid in pmids if pmid})
    found: list[RecordedEvent] = []
    for offset in range(0, len(subjects), _SUBJECT_CHUNK):
        found.extend(
            log.read(types=[INTEGRITY_OBSERVED], subjects=subjects[offset : offset + _SUBJECT_CHUNK], limit=10_000)
        )
    observations: list[dict[str, Any]] = []
    for recorded in sorted(found, key=lambda item: item.sequence):
        observations.append(
            {
                "pmid": recorded.event.data.get("pmid"),
                "status": recorded.event.data.get("status"),
                "recorded_at": recorded.recorded_at,
                "producer": recorded.event.producer,
                "context": recorded.event.data.get("context") or {},
                "sequence": recorded.sequence,
            }
        )
    return observations


__all__ = [
    "DEFAULT_READ_LIMIT",
    "EventLog",
    "EventLogError",
    "integrity_observations",
    "record_events",
    "recorded_before",
]
