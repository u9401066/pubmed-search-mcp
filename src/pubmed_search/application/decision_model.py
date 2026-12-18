"""Optional decision model: fast, typed judgments the server may ask for.

Why a model at all. Some decisions are made many times per call and have a
typed answer: which of 200 open records an agent should screen first, which
study design an unindexed article reports. The server makes the first by
insertion order and the second by text patterns. A small, fast model
(System-1, e.g. a laya-serve endpoint) can do better at both without an LLM
turn, while the agent keeps every judgment that matters.

What it may decide, and what it may not:

- It may *order* work (screening priority) and *fill* a label the server would
  otherwise leave unknown or heuristic (study design), always disclosed as
  model-derived with its probability.
- It never excludes a record, never answers a check or verification, never
  touches identity, rights, quotas or validation. An agent or an indexed
  PubMed field always outranks it.

Contract:

- Off by default. Without a configured endpoint the port is
  :class:`NullDecisionModel`, which abstains, and every caller behaves exactly
  as it did without the model.
- Abstention is normal: a timeout, an error, an answer below the policy's
  confidence or a missing answer all mean "no decision", never a failure of
  the calling operation (:func:`ask_decision_model`).
- Every answer the server acts on is recorded in the tenant event log as
  ``decision.model_answered``: point, model, revision, answer, probability and
  a hash of the input. That makes a decision replayable and gives the labels
  (agent dispositions, PubMed indexing) something to calibrate against.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pubmed_search.domain.value_objects.domain_events import DECISION_MODEL_ANSWERED, DomainEvent, pmid_subject

from .event_log import EventLog, EventLogError, record_events

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)

DecisionKind = Literal["noul", "choice"]

#: Decision point: order open screening work by predicted inclusion.
POINT_SCREENING_PRIORITY = "screening_priority"
#: Decision point: study design for records PubMed has not indexed.
POINT_STUDY_DESIGN = "study_design"
DECISION_MODEL_POINTS = (POINT_SCREENING_PRIORITY, POINT_STUDY_DESIGN)


@dataclass(frozen=True, slots=True)
class DecisionQuestion:
    """One typed question asked of every state in a request."""

    key: str
    kind: DecisionKind
    instructions: str
    criteria: Mapping[str, str] = field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": self.kind, "instructions": self.instructions}
        if self.criteria:
            payload["criteria"] = dict(self.criteria)
        return payload


@dataclass(frozen=True, slots=True)
class DecisionAnswer:
    """The model's answer to one question about one state.

    ``probability`` is P(true) for a ``noul`` question and P(choice) for a
    ``choice`` question; ``value`` is the chosen label (``None`` for ``noul``).
    """

    key: str
    kind: DecisionKind
    probability: float
    value: str | None = None
    probabilities: Mapping[str, float] = field(default_factory=dict)
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class DecisionModelInfo:
    """Which model answered: recorded with every decision."""

    provider: str
    model: str
    revision: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "revision": self.revision}


class DecisionModelPort(Protocol):
    """A fast typed-decision model behind an outer-layer adapter."""

    @property
    def enabled(self) -> bool:
        """Whether this port can answer at all."""
        ...

    def enabled_for(self, point: str) -> bool:
        """Whether the configuration lets the model decide at *point*."""
        ...

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        """Answer every question for every state, one result mapping per state, in order.

        May raise; callers go through :func:`ask_decision_model`.
        """
        ...


class NullDecisionModel:
    """The default: no model configured, every question abstains."""

    enabled = False

    def enabled_for(self, point: str) -> bool:
        return False

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        return DecisionModelInfo(provider="none", model="none"), [{} for _ in states]


@dataclass(frozen=True, slots=True)
class DecisionBatch:
    """Answers for one decision point; ``answers[i]`` belongs to ``subjects[i]``."""

    point: str
    info: DecisionModelInfo | None
    subjects: tuple[str, ...]
    answers: tuple[dict[str, DecisionAnswer], ...]

    @property
    def answered(self) -> int:
        return sum(1 for answer in self.answers if answer)

    def for_subject(self, subject: str) -> dict[str, DecisionAnswer]:
        try:
            return self.answers[self.subjects.index(subject)]
        except ValueError:
            return {}


def input_fingerprint(state: Mapping[str, Any], questions: Sequence[DecisionQuestion]) -> str:
    """Stable hash of what the model saw, so a recorded decision can be replayed."""
    canonical = json.dumps(
        {"state": state, "questions": {question.key: question.to_wire() for question in questions}},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _abstain(point: str, pmids: Sequence[str]) -> DecisionBatch:
    return DecisionBatch(point=point, info=None, subjects=tuple(pmids), answers=tuple({} for _ in pmids))


async def ask_decision_model(
    model: DecisionModelPort | None,
    *,
    point: str,
    pmids: Sequence[str],
    states: Sequence[Mapping[str, Any]],
    questions: Sequence[DecisionQuestion],
    events: EventLog | None = None,
    producer: str,
    context: str = "",
) -> DecisionBatch:
    """Ask the model about each record; abstain on anything unexpected.

    ``pmids[i]`` names the record ``states[i]`` describes. Answers are recorded
    in the event log (first answer per point, context, record, model revision
    and input wins); the log never fails the call.
    """
    if model is None or not model.enabled_for(point) or not states:
        return _abstain(point, pmids)
    if len(pmids) != len(states):
        msg = "one PMID per decision state is required"
        raise ValueError(msg)
    try:
        info, answers = await model.decide(states, questions)
    except Exception as exc:
        # A missing or slow model is the configured fallback, not an error of the caller.
        logger.warning("Decision model abstained at %s (%s)", point, type(exc).__name__)
        return _abstain(point, pmids)
    if len(answers) != len(states):
        logger.warning("Decision model returned %s results for %s states; abstaining", len(answers), len(states))
        return _abstain(point, pmids)
    recorded = []
    for pmid, state, answer in zip(pmids, states, answers, strict=True):
        if not answer:
            continue
        fingerprint = input_fingerprint(state, questions)
        recorded.append(
            DomainEvent(
                type=DECISION_MODEL_ANSWERED,
                subject=pmid_subject(pmid),
                producer=producer,
                data={
                    "point": point,
                    "context": context,
                    "model": info.to_dict(),
                    "answers": {
                        key: {
                            "value": item.value,
                            "probability": item.probability,
                            **({"confidence": item.confidence} if item.confidence is not None else {}),
                        }
                        for key, item in answer.items()
                    },
                    "input_sha256": fingerprint,
                },
                dedupe_key=f"{DECISION_MODEL_ANSWERED}:{point}:{context}:{pmid}:{info.revision}:{fingerprint}",
            )
        )
    if recorded:
        await asyncio.to_thread(record_events, events, recorded)
    return DecisionBatch(point=point, info=info, subjects=tuple(pmids), answers=tuple(answers))


_SUBJECT_CHUNK = 400


def recorded_probabilities(
    log: EventLog | None, *, point: str, context: str, key: str, pmids: Sequence[str]
) -> dict[str, float]:
    """Probabilities the model already gave for *pmids* at *point* in *context* (latest wins).

    Lets a caller score a long queue a window at a time without asking twice.
    An unreadable log means nothing is known yet.
    """
    if log is None or not pmids:
        return {}
    subjects = sorted({pmid_subject(pmid) for pmid in pmids})
    found: dict[str, float] = {}
    try:
        for offset in range(0, len(subjects), _SUBJECT_CHUNK):
            for recorded in log.read(
                types=[DECISION_MODEL_ANSWERED], subjects=subjects[offset : offset + _SUBJECT_CHUNK], limit=10_000
            ):
                data = recorded.event.data
                answer = (data.get("answers") or {}).get(key) if isinstance(data, dict) else None
                if data.get("point") != point or data.get("context") != context or not isinstance(answer, dict):
                    continue
                probability = answer.get("probability")
                if isinstance(probability, int | float) and not isinstance(probability, bool):
                    found[recorded.event.subject.removeprefix("pmid:")] = float(probability)
    except EventLogError:
        return {}
    return found


__all__ = [
    "DECISION_MODEL_POINTS",
    "POINT_SCREENING_PRIORITY",
    "POINT_STUDY_DESIGN",
    "DecisionAnswer",
    "DecisionBatch",
    "DecisionKind",
    "DecisionModelInfo",
    "DecisionModelPort",
    "DecisionQuestion",
    "NullDecisionModel",
    "ask_decision_model",
    "input_fingerprint",
    "recorded_probabilities",
]
