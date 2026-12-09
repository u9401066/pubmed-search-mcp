"""Domain events: facts one bounded context learns that others need.

A domain event records that the system observed something, and when. It is
not a command and carries no instruction: a consumer decides what the fact
means for its own state. Events are named in the past tense.

Four events exist because four cross-context facts exist today:

- ``record.integrity_observed``: a PubMed record was seen retracted, partially
  retracted or under an expression of concern. The chronicle, the evidence
  ledger and an agent's answer may all rest on that record, and each would
  otherwise learn it only when it next re-reads PubMed itself.
- ``chronicle.revision_recorded``: a chronicle revision was persisted. It marks
  the revision's transaction time in the same sequence as every other fact,
  so "what was learned after this revision" is an exact read.
- ``decision.model_answered``: an optional decision model answered a typed
  question about a record (screening priority, study design) and the server
  acted on it. It keeps the answer, the model revision and a hash of the input,
  so a model-influenced result can be replayed and calibrated against what
  agents and PubMed indexing later decided.
- ``decision.policy_applied``: a decision policy combined its deciders (local
  rankers and classifiers, the optional model) into what the server did, such
  as the order of a screening queue. It keeps the policy version, which
  deciders answered and a hash of the outcome, so a run can be audited.

An event's ``dedupe_key`` makes observing the same fact twice a no-op, so the
first observation, the moment the system learned it, is the one kept.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

#: Serialization contract of a recorded event.
EVENT_SCHEMA = "pubmed-search-event/v1"

#: A record's integrity status was observed (hindsight about the record).
INTEGRITY_OBSERVED = "record.integrity_observed"

#: A chronicle revision was persisted.
CHRONICLE_REVISION_RECORDED = "chronicle.revision_recorded"

#: An optional decision model answered a question the server acted on.
DECISION_MODEL_ANSWERED = "decision.model_answered"

#: A decision policy combined its deciders into an action the server took.
DECISION_POLICY_APPLIED = "decision.policy_applied"

#: Integrity statuses that are worth telling other contexts about.
NOTABLE_INTEGRITY = frozenset({"retracted", "partially_retracted", "expression_of_concern"})


@dataclass(frozen=True)
class DomainEvent:
    """One observed fact, before it is recorded.

    Attributes:
        type: Event type, e.g. :data:`INTEGRITY_OBSERVED`.
        subject: What the fact is about: ``pmid:<PMID>`` or ``chronicle:<ID>``.
        producer: The bounded context that observed it.
        data: JSON-ready details.
        dedupe_key: Appending an event whose key is already recorded is a no-op.
    """

    type: str
    subject: str
    producer: str
    data: dict[str, Any] = field(default_factory=dict)
    dedupe_key: str | None = None


@dataclass(frozen=True)
class RecordedEvent:
    """A recorded event: its place in the tenant's sequence and its transaction time."""

    sequence: int
    recorded_at: str
    event: DomainEvent

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready form."""
        return {
            "schema": EVENT_SCHEMA,
            "sequence": self.sequence,
            "recorded_at": self.recorded_at,
            "type": self.event.type,
            "subject": self.event.subject,
            "producer": self.event.producer,
            "data": dict(self.event.data),
        }


def pmid_subject(pmid: str) -> str:
    """Return the subject string of a PubMed record."""
    return f"pmid:{pmid}"


def integrity_observed(pmid: str, status: str, *, producer: str, context: dict[str, Any] | None = None) -> DomainEvent:
    """Return the event for a record seen with a notable integrity status.

    The status is part of the dedupe key: a record observed under an expression
    of concern and later as retracted yields two facts.
    """
    if status not in NOTABLE_INTEGRITY:
        msg = f"Integrity status {status!r} is not one of {sorted(NOTABLE_INTEGRITY)}"
        raise ValueError(msg)
    return DomainEvent(
        type=INTEGRITY_OBSERVED,
        subject=pmid_subject(pmid),
        producer=producer,
        data={"pmid": pmid, "status": status, "context": dict(context or {})},
        dedupe_key=f"{INTEGRITY_OBSERVED}:{pmid}:{status}",
    )


def chronicle_revision_recorded(
    chronicle_id: str, revision: int, *, topic: str, recorded_at: str, as_of_year: int | None
) -> DomainEvent:
    """Return the event for a persisted chronicle revision."""
    return DomainEvent(
        type=CHRONICLE_REVISION_RECORDED,
        subject=f"chronicle:{chronicle_id}",
        producer="chronicle",
        data={"revision": revision, "topic": topic, "revision_recorded_at": recorded_at, "as_of_year": as_of_year},
        dedupe_key=f"{CHRONICLE_REVISION_RECORDED}:{chronicle_id}:{revision}",
    )


def decision_policy_applied(
    *, point: str, subject: str, producer: str, data: dict[str, Any], order: list[str]
) -> DomainEvent:
    """Return the event for a decision policy's outcome at *point* about *subject*.

    *order* is the outcome (for a ranking, the ranked identifiers); only its
    hash is kept, and the same outcome for the same subject is recorded once.
    """
    digest = hashlib.sha256("\n".join(order).encode("utf-8")).hexdigest()
    return DomainEvent(
        type=DECISION_POLICY_APPLIED,
        subject=subject,
        producer=producer,
        data={"point": point, **data, "outcome_sha256": digest},
        dedupe_key=f"{DECISION_POLICY_APPLIED}:{point}:{subject}:{digest}",
    )


__all__ = [
    "CHRONICLE_REVISION_RECORDED",
    "DECISION_MODEL_ANSWERED",
    "DECISION_POLICY_APPLIED",
    "EVENT_SCHEMA",
    "INTEGRITY_OBSERVED",
    "NOTABLE_INTEGRITY",
    "DomainEvent",
    "RecordedEvent",
    "chronicle_revision_recorded",
    "decision_policy_applied",
    "integrity_observed",
    "pmid_subject",
]
