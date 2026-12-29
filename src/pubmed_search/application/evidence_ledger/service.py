"""Evidence ledger: claims, records, decisions and findings that several agents share.

Design:
    One ledger per research question (``docs/design/EVIDENCE_LEDGER_AND_HUB.md``).
    The agent judges meaning; this service keeps the books and checks:

    * **Screening.** A record needs ``reviews_per_record`` include/exclude
      dispositions from distinct agents. The latest disposition per agent
      counts; agreeing reviews make the record's effective decision,
      disagreeing ones a conflict until adjudicated.
      A decision says so when the ledger showed that agent only the title.
    * **Extraction.** Every included study (a record, or several report PMIDs
      an agent linked into one study) needs a finding for every claim: a
      direction and, unless the claim is not addressed, a verbatim quote. A
      quote from the title or abstract is checked at write time; a full-text
      quote is accepted as unverified. Findings with different directions on
      one study and claim are a conflict.
    * **Work queue.** ``next_batch`` leases items to an agent for the ledger's
      lease time inside one write transaction, so concurrent agents never get
      the same item; an expired lease returns the item to the queue.
      Submissions carry an idempotency key; a retry is a replay.
    * **Recall completion.** ``expand`` rounds (``expansion``) add the records
      best tied to the ledger's includes. Each round is a logged search whose
      records carry ``expand:round-N`` as their origin, so the yield of every
      round is derived from the decisions. next_batch serves an open round
      before the rest of the queue, and the stopping rules, which assume one
      ranked queue, look only at the records seeded otherwise.
    * **Closure.** A ledger closes only when every record has its decision,
      every included study has a finding per claim and no conflict is open,
      unless the closing agent forces it with a note; the status then says
      ``incomplete``.

Maintenance:
    Storage is ``infrastructure.evidence_ledger`` (one transaction per
    command). Record text comes from the searcher's ``fetch_details`` (through
    the shared record cache); integrity-sensitive checks read fresh records.
    Purpose recipes that seed a ledger live in ``purposes``.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.deciders.screening import (
    LEARNED,
    MODEL,
    POLICY_VERSION,
    ScreeningDeciders,
    ScreeningRanking,
    rank_screening,
)
from pubmed_search.application.deciders.stopping import stop_signal
from pubmed_search.application.decision_model import (
    POINT_SCREENING_PRIORITY,
    DecisionModelPort,
    DecisionQuestion,
    ask_decision_model,
    recorded_probabilities,
)
from pubmed_search.application.event_log import EventLogError, integrity_observations, record_events
from pubmed_search.application.evidence_check import EvidenceCheckService, EvidenceItem, quote_problem
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.services.quote_grounding import quote_in_source
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.value_objects.domain_events import (
    NOTABLE_INTEGRITY,
    decision_policy_applied,
    integrity_observed,
)
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from contextlib import AbstractContextManager

    from pubmed_search.application.event_log import EventLog

DECISIONS = ("include", "exclude")
DIRECTIONS = ("supports", "refutes", "no_difference", "mixed", "not_addressed")
QUOTE_FIELDS = ("title", "abstract", "full_text")
KINDS = ("screen", "extract", "adjudicate")
DEFAULT_BATCH = 15
MAX_BATCH = 200
MAX_SEED_PMIDS = 10_000
MAX_CLAIMS = 20
MAX_ITEMS_PER_RECORD_CALL = 200
DEFAULT_LEASE_SECONDS = 900
_FETCH_BATCH = 200
#: Open records the decision model scores per next_batch call (the rest wait for later calls):
#: at least this many, and at least SCREENING_WINDOW_PER_BATCH times the batch size. Replaying
#: the policy on CLEF TAR topics, a window of 4x the batch ranked as well as scoring the whole
#: queue at once; 2x lost WSS@95 (docs/reports/decision_model_difference_2026-12-09.md).
SCREENING_SCORE_WINDOW = 64
SCREENING_WINDOW_PER_BATCH = 4
#: Abstract characters sent to the decision model; its encoder reads far fewer tokens.
_MODEL_ABSTRACT_CHARS = 4_000
#: Open records the local deciders rank per next_batch call, in queue order; later ones wait.
SCREENING_RANK_LIMIT = 4_000
#: Decided records the learner trains on (every include, then excludes in queue order).
SCREENING_TRAIN_LIMIT = 4_000
#: The learner's word statistics cover the queue from its start in blocks of this many records.
SCREENING_TEXT_BLOCK = 1_000
#: Leading PMIDs of a ranking kept in its decision.policy_applied event.
_RANKING_EVENT_HEAD = 50
_INCLUDE_KEY = "include"
#: Origin of a record that recall-completion round N added: ``expand:round-N``.
_EXPANSION_SOURCE = re.compile(r"^expand:round-([1-9][0-9]*)$")
#: Submission ids of decisions made elsewhere and imported with the records.
_IMPORTED = "imported:"
#: Consecutive fully screened rounds without an include that end recall completion.
EMPTY_ROUNDS_TO_STOP = 2
_LEDGER_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_AGENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")
_CLAIM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
_SUBMISSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
_PMID = re.compile(r"^[1-9][0-9]{0,9}$")


class EvidenceLedgerError(PublicRequestError):
    """A ledger request that cannot be applied; the message says what to change."""


class LedgerUnit(Protocol):
    """One command's snapshot of a ledger and its writes, inside one transaction."""

    ledger_id: str | None

    def ledger(self) -> dict[str, Any] | None: ...
    def list_ledgers(self, *, offset: int, limit: int) -> list[dict[str, Any]]: ...
    def claims(self) -> list[dict[str, Any]]: ...
    def records(self) -> list[dict[str, Any]]: ...
    def searches(self) -> list[dict[str, Any]]: ...
    def dispositions(self) -> list[dict[str, Any]]: ...
    def findings(self) -> list[dict[str, Any]]: ...
    def links(self) -> list[dict[str, Any]]: ...
    def adjudications(self) -> list[dict[str, Any]]: ...
    def active_leases(self, now_ts: float) -> list[dict[str, Any]]: ...
    def submission(self, table: str, submission_id: str) -> dict[str, Any] | None: ...
    def insert_ledger(self, row: dict[str, Any]) -> None: ...
    def insert_claim(self, row: dict[str, Any]) -> None: ...
    def upsert_record(self, pmid: str, found_by: list[Any], at: str) -> bool: ...
    def set_metadata(self, pmid: str, metadata: dict[str, Any]) -> None: ...
    def insert_search(self, row: dict[str, Any]) -> None: ...
    def insert_disposition(self, row: dict[str, Any]) -> None: ...
    def insert_finding(self, row: dict[str, Any]) -> None: ...
    def insert_link(self, row: dict[str, Any]) -> None: ...
    def insert_adjudication(self, row: dict[str, Any]) -> None: ...
    def lease(self, kind: str, item: str, agent: str, leased_at: str, expires_ts: float) -> None: ...
    def mark_abstract_shown(self, item: str, agent: str) -> None: ...
    def leased_title_only(self, item: str, agent: str) -> bool | None: ...
    def release(self, kind: str, item: str, agent: str) -> None: ...
    def close(self, closed_at: str, status: str, note: str | None) -> None: ...


class LedgerStore(Protocol):
    def unit(self, ledger_id: str | None, *, write: bool) -> AbstractContextManager[LedgerUnit]: ...


class RecordSource(Protocol):
    async def fetch_details(
        self, id_list: list[str], *, max_age_seconds: float | None = None
    ) -> list[dict[str, Any]]: ...


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _text(value: Any, name: str, maximum: int, *, required: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise EvidenceLedgerError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise EvidenceLedgerError(f"{name} must be text")
    text: str = value.strip()
    if len(text) > maximum:
        raise EvidenceLedgerError(f"{name} is longer than {maximum} characters")
    return text


def _checked(pattern: re.Pattern[str], value: Any, name: str, hint: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        raise EvidenceLedgerError(f"{name} must be {hint}")
    return value.strip()


def ledger_id_of(value: Any) -> str:
    return _checked(_LEDGER_ID, value, "ledger", "1-64 lowercase letters, digits, '.', '_' or '-'")


def agent_of(value: Any) -> str:
    return _checked(_AGENT, value, "agent", "a 1-64 character label (letters, digits, _ . @ -)")


def _pmid(value: Any) -> str:
    return _checked(_PMID, str(value) if isinstance(value, int) else value, "pmid", "a PubMed ID")


#: How a record listed by title reads; the title is last because it may hold the separator.
TITLE_COLUMNS = "pmid | year | title"


def title_line(pmid: str, year: Any, title: Any, *signals: str) -> str:
    text = " ".join(str(title or "").split()) or "(no title: PubMed returned no record)"
    return " | ".join([pmid, str(year or "year unknown"), *signals, text])


def record_metadata(row: dict[str, Any], read_at: str) -> dict[str, Any]:
    """Signals the ledger keeps per record: bibliographic line, design family and integrity status."""
    design = classify_study_design(
        row.get("publication_types"), row.get("mesh_terms"), title=row.get("title"), abstract=row.get("abstract")
    )
    return {
        "title": row.get("title") or "",
        "year": str(row.get("year") or ""),
        "journal": row.get("journal") or "",
        "design": design.family,
        "design_basis": design.basis,
        "integrity": assess_integrity([("pubmed", row)]).status,
        "read_at": read_at,
    }


# --------------------------------------------------------------------------
# Snapshot rules
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _ScreeningOrder:
    """The screening order one next_batch call uses, and how it was made."""

    order: list[str] = field(default_factory=list)
    ranking: ScreeningRanking | None = None
    model_scores: dict[str, float] = field(default_factory=dict)
    described: dict[str, Any] | None = None
    # The deciders would order the queue, but what is left fits in one batch.
    fits_in_batch: bool = False


def _training_labels(state: LedgerState) -> dict[str, int]:
    """Screening decisions the learner may train on: 1 include, 0 exclude.

    A record's effective decision counts; before it has one (a ledger asking
    for two reviews per record), agreeing reviews count too. Conflicts do not.
    At most :data:`SCREENING_TRAIN_LIMIT` records: includes first (at most
    half), then excludes, each in queue order.
    """
    includes: list[str] = []
    excludes: list[str] = []
    for row in state.records:
        position = state.screen[row["pmid"]]
        decision = position.effective
        if decision is None and not position.conflict and position.by_agent:
            decisions = {review["decision"] for review in position.by_agent.values()}
            decision = decisions.pop() if len(decisions) == 1 else None
        if decision == "include":
            includes.append(row["pmid"])
        elif decision == "exclude":
            excludes.append(row["pmid"])
    includes = includes[: SCREENING_TRAIN_LIMIT // 2]
    excludes = excludes[: SCREENING_TRAIN_LIMIT - len(includes)]
    return {**dict.fromkeys(includes, 1), **dict.fromkeys(excludes, 0)}


def _learner_records(state: LedgerState, needed: Collection[str]) -> list[str]:
    """Records whose texts the learner counts words over: *needed* and their neighbours in the queue.

    Preparing the texts is half the work of a batch and is reused while they
    stay the same. *needed* changes with every batch: a colleague's leased
    records are not open to this agent, and a long queue is ranked in a window
    that moves as records are decided. The queue from its start to the last
    needed record, in whole blocks, changes rarely. Where that is much more than
    can be ranked and trained on, only *needed* is used.
    """
    wanted = set(needed)
    last = max(index for index, row in enumerate(state.records) if row["pmid"] in wanted)
    end = (last // SCREENING_TEXT_BLOCK + 1) * SCREENING_TEXT_BLOCK
    if end > SCREENING_RANK_LIMIT + SCREENING_TRAIN_LIMIT + SCREENING_TEXT_BLOCK:
        return list(dict.fromkeys(needed))
    return [row["pmid"] for row in state.records[:end]]


def _ranking_text(pmid: str, rows: dict[str, dict[str, Any]], state: LedgerState) -> str:
    """Title and abstract a local decider reads; the stored title when PubMed returned nothing."""
    row = rows.get(pmid)
    if row is None:
        metadata = state.record_by_pmid.get(pmid, {}).get("metadata") or {}
        return str(metadata.get("title") or "")
    return f"{row.get('title') or ''} {row.get('abstract') or ''}"


@dataclass(frozen=True)
class ExpansionRound:
    """One recall-completion round and what screening it has yielded so far."""

    number: int
    added: int
    included: int
    open: int


@dataclass(frozen=True)
class ExpansionPlan:
    """Where recall completion stands: its rounds, the seeds of the next one and what is known."""

    rounds: tuple[ExpansionRound, ...]
    seeds: list[str]
    known: frozenset[str]
    open_records: list[str]

    @property
    def empty_rounds(self) -> int:
        """Fully screened rounds without an include since the last one that had any."""
        count = 0
        for item in reversed(self.rounds):
            if item.included or item.open:
                break
            count += 1
        return count

    @property
    def finished(self) -> bool:
        exhausted = bool(self.rounds) and self.rounds[-1].added == 0
        return exhausted or self.empty_rounds >= EMPTY_ROUNDS_TO_STOP

    def describe(self) -> dict[str, Any]:
        return {
            "rounds": [
                {"round": item.number, "added": item.added, "included": item.included, "open": item.open}
                for item in self.rounds
            ],
            "recovered": sum(item.included for item in self.rounds),
            "empty_rounds": self.empty_rounds,
            "finished": self.finished,
        }


@dataclass
class _Position:
    effective: str | None = None
    conflict: bool = False
    by_agent: dict[str, dict[str, Any]] = field(default_factory=dict)
    adjudicated: bool = False


@dataclass
class LedgerState:
    """Everything one command needs to know about a ledger, derived from one snapshot."""

    ledger: dict[str, Any]
    claims: list[dict[str, Any]]
    records: list[dict[str, Any]]
    dispositions: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    links: list[dict[str, Any]]
    adjudications: list[dict[str, Any]]
    leases: list[dict[str, Any]]
    searches: list[dict[str, Any]]

    @classmethod
    def load(cls, unit: LedgerUnit, now_ts: float) -> LedgerState:
        ledger = unit.ledger()
        if ledger is None:
            raise EvidenceLedgerError(f"No ledger named {unit.ledger_id!r}; create it first")
        return cls(
            ledger,
            unit.claims(),
            unit.records(),
            unit.dispositions(),
            unit.findings(),
            unit.links(),
            unit.adjudications(),
            unit.active_leases(now_ts),
            unit.searches(),
        )

    def __post_init__(self) -> None:
        self.record_by_pmid = {row["pmid"]: row for row in self.records}
        self.claim_ids = [row["claim_id"] for row in self.claims]
        parent: dict[str, str] = {}
        for link in self.links:  # latest link per report wins
            parent[link["report_pmid"]] = link["study_pmid"]
        self._parent = parent
        self._study_by_pmid = {row["pmid"]: self.study_of(row["pmid"]) for row in self.records}
        self._reports_by_study: dict[str, list[str]] = {}
        for row in self.records:  # record order within each study
            self._reports_by_study.setdefault(self._study_by_pmid[row["pmid"]], []).append(row["pmid"])
        self.resolutions: dict[str, dict[str, Any]] = {}
        for row in self.adjudications:
            self.resolutions[row["conflict"]] = row
        self.screen = self._screen_positions()
        self.included_studies = self._included_studies()
        self.extraction = self._finding_positions()

    def study_of(self, pmid: str) -> str:
        seen = {pmid}
        while pmid in self._parent and self._parent[pmid] not in seen:
            pmid = self._parent[pmid]
            seen.add(pmid)
        return pmid

    def reports_of(self, study: str) -> list[str]:
        return list(self._reports_by_study.get(study, ()))

    def _screen_positions(self) -> dict[str, _Position]:
        needed = int(self.ledger["reviews_per_record"])
        positions = {row["pmid"]: _Position() for row in self.records}
        for row in self.dispositions:
            if row["pmid"] in positions:
                positions[row["pmid"]].by_agent[row["agent"]] = row
        for pmid, position in positions.items():
            resolution = self.resolutions.get(f"screen:{pmid}")
            decisions = {row["decision"] for row in position.by_agent.values()}
            if resolution is not None:
                position.effective, position.adjudicated = resolution["resolution"], True
            elif len(position.by_agent) >= needed and len(decisions) == 1:
                position.effective = decisions.pop()
            elif len(decisions) > 1:
                position.conflict = True
        return positions

    def _included_studies(self) -> list[str]:
        studies: dict[str, None] = {}
        for row in self.records:
            if self.screen[row["pmid"]].effective == "include":
                studies.setdefault(self._study_by_pmid[row["pmid"]], None)
        return list(studies)

    def _finding_positions(self) -> dict[tuple[str, str], _Position]:
        positions = {(study, claim): _Position() for study in self.included_studies for claim in self.claim_ids}
        for row in self.findings:
            key = (self.study_of(row["pmid"]), row["claim_id"])
            if key in positions:
                positions[key].by_agent[row["agent"]] = row
        for (study, claim), position in positions.items():
            resolution = self.resolutions.get(f"finding:{study}:{claim}")
            directions = {row["direction"] for row in position.by_agent.values()}
            if resolution is not None:
                position.effective, position.adjudicated = resolution["resolution"], True
            elif len(directions) == 1:
                position.effective = directions.pop()
            elif len(directions) > 1:
                position.conflict = True
        return positions

    # -- work ----------------------------------------------------------------

    def leased_by_others(self, kind: str, item: str, agent: str) -> list[dict[str, Any]]:
        return [
            lease
            for lease in self.leases
            if lease["kind"] == kind and lease["item"] == item and lease["agent"] != agent
        ]

    def held_by(self, kind: str, agent: str) -> list[str]:
        return [lease["item"] for lease in self.leases if lease["kind"] == kind and lease["agent"] == agent]

    def conflicts(self) -> list[str]:
        keys = [f"screen:{pmid}" for pmid, position in self.screen.items() if position.conflict]
        keys += [
            f"finding:{study}:{claim}" for (study, claim), position in self.extraction.items() if position.conflict
        ]
        return keys

    def open_items(self, kind: str, agent: str) -> list[str]:
        if kind == "screen":
            needed = int(self.ledger["reviews_per_record"])
            items = []
            for pmid, position in self.screen.items():
                if position.effective is not None or position.conflict or agent in position.by_agent:
                    continue
                if len(position.by_agent) + len(self.leased_by_others("screen", pmid, agent)) < needed:
                    items.append(pmid)
            return items
        if kind == "extract":
            return [
                study
                for study in self.included_studies
                if any(
                    not self.extraction[(study, claim)].by_agent and not self.extraction[(study, claim)].adjudicated
                    for claim in self.claim_ids
                )
                and not self.leased_by_others("extract", study, agent)
            ]
        return [key for key in self.conflicts() if not self.leased_by_others("adjudicate", key, agent)]

    def progress(self) -> dict[str, Any]:
        decided = Counter(position.effective for position in self.screen.values() if position.effective)
        missing_findings = sum(
            1 for position in self.extraction.values() if position.effective is None and not position.conflict
        )
        title_only = sum(
            1
            for position in self.screen.values()
            if position.effective
            and not position.adjudicated
            and position.by_agent
            and all(row.get("title_only") for row in position.by_agent.values())
        )
        return {
            "records": len(self.records),
            "decided": sum(decided.values()),
            **({"decided_on_title_only": title_only} if title_only else {}),
            "included": decided.get("include", 0),
            "excluded": decided.get("exclude", 0),
            "awaiting_screening": sum(
                1 for position in self.screen.values() if position.effective is None and not position.conflict
            ),
            "studies": len(self.included_studies),
            "claims": len(self.claims),
            "findings_needed": missing_findings,
            "open_conflicts": len(self.conflicts()),
            "active_leases": len(self.leases),
        }

    def _queued(self) -> list[str]:
        """Records of the one ranked queue: neither imported decisions nor recall-completion rounds."""
        imported = {row["pmid"] for row in self.dispositions if str(row["submission_id"]).startswith(_IMPORTED)}
        return [
            row["pmid"]
            for row in self.records
            if row["pmid"] not in imported and self.expansion_round_of(row["pmid"]) is None
        ]

    def queue_size(self) -> int:
        """How many records the stopping rules reason about."""
        return len(self._queued())

    def screening_sequence(self) -> list[int]:
        """Screening decisions in the order records were first decided: 1 include, 0 exclude.

        Imported decisions and recall-completion rounds are left out: the
        stopping rules read one ranked queue, and neither was screened in it.

        A record counts once, at its first review. Its value is its effective
        decision; before it has one, 1 if any review included it, so an open
        disagreement delays a stopping rule rather than hastening it.
        """
        order: dict[str, None] = {}
        queued = set(self._queued())
        for row in self.dispositions:
            if row["pmid"] in queued:
                order.setdefault(row["pmid"], None)
        sequence = []
        for pmid in order:
            position = self.screen[pmid]
            if position.effective is not None:
                sequence.append(1 if position.effective == "include" else 0)
            else:
                sequence.append(int(any(row["decision"] == "include" for row in position.by_agent.values())))
        return sequence

    def expansion_round_of(self, pmid: str) -> int | None:
        """The recall-completion round that brought *pmid* into the ledger, if one did."""
        origin = (self.record_by_pmid[pmid]["found_by"] or [{}])[0]
        match = _EXPANSION_SOURCE.match(str(origin.get("source") or "")) if isinstance(origin, dict) else None
        return int(match.group(1)) if match else None

    def expansion_plan(self) -> ExpansionPlan:
        rounds = sum(row["purpose"] == "expand" for row in self.searches)
        members: dict[int, list[str]] = {number: [] for number in range(1, rounds + 1)}
        for row in self.records:
            number = self.expansion_round_of(row["pmid"])
            if number is not None:
                members.setdefault(number, []).append(row["pmid"])
        open_records = [pmid for pmids in members.values() for pmid in pmids if self.screen[pmid].effective is None]
        return ExpansionPlan(
            rounds=tuple(
                ExpansionRound(
                    number=number,
                    added=len(pmids),
                    included=sum(self.screen[pmid].effective == "include" for pmid in pmids),
                    open=sum(self.screen[pmid].effective is None for pmid in pmids),
                )
                for number, pmids in sorted(members.items())
            ),
            seeds=[pmid for pmid, position in self.screen.items() if position.effective == "include"],
            known=frozenset(self.record_by_pmid),
            open_records=open_records,
        )

    def blockers(self) -> dict[str, list[str]]:
        return {
            "undecided_records": [
                pmid for pmid, position in self.screen.items() if position.effective is None and not position.conflict
            ],
            "open_conflicts": self.conflicts(),
            "studies_missing_findings": sorted(
                {
                    study
                    for (study, _claim), position in self.extraction.items()
                    if position.effective is None and not position.conflict
                }
            ),
        }


# --------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------


class EvidenceLedgerService:
    """Shared, checked evidence state for one tenant's research questions."""

    def __init__(
        self,
        store: LedgerStore,
        records: RecordSource | None,
        *,
        clock: Callable[[], float] = time.time,
        pipeline_pmids: Callable[[str], list[str]] | None = None,
        events: EventLog | None = None,
        decision_model: DecisionModelPort | None = None,
        screening_deciders: ScreeningDeciders | None = None,
    ) -> None:
        self._store = store
        self._records = records
        self._clock = clock
        self._pipeline_pmids = pipeline_pmids
        self._events = events
        self._decision_model = decision_model
        self._screening_deciders = screening_deciders if screening_deciders is not None else ScreeningDeciders()

    # -- helpers ---------------------------------------------------------------

    def _write(self, ledger_id: str) -> AbstractContextManager[LedgerUnit]:
        return self._store.unit(ledger_id, write=True)

    def _snapshot(self, ledger_id: str) -> LedgerState:
        with self._store.unit(ledger_id, write=False) as unit:
            return LedgerState.load(unit, self._clock())

    def _open_state(self, unit: LedgerUnit, now: float) -> LedgerState:
        state = LedgerState.load(unit, now)
        if state.ledger["closed_at"]:
            raise EvidenceLedgerError(
                f"Ledger {state.ledger['ledger_id']!r} was closed ({state.ledger['close_status']}); it is read-only"
            )
        return state

    async def fetch(self, pmids: Sequence[str], *, fresh: bool = False) -> dict[str, dict[str, Any]]:
        """PubMed records by PMID; one PubMed does not return is absent."""
        if self._records is None or not pmids:
            return {}
        found: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(pmids))
        for offset in range(0, len(unique), _FETCH_BATCH):
            rows = await self._records.fetch_details(
                unique[offset : offset + _FETCH_BATCH], max_age_seconds=0 if fresh else None
            )
            for row in rows or []:
                if isinstance(row, dict) and row.get("pmid"):
                    found[str(row["pmid"])] = row
        return found

    def _store_metadata(self, ledger_id: str, rows: dict[str, dict[str, Any]]) -> None:
        if not rows:
            return
        read_at = _iso(self._clock())
        with self._write(ledger_id) as unit:
            for pmid, row in rows.items():
                unit.set_metadata(pmid, record_metadata(row, read_at))

    # -- create / read -----------------------------------------------------------

    def create(
        self,
        ledger_id: str,
        question: str,
        claims: Sequence[dict[str, Any] | str] = (),
        *,
        reviews_per_record: int = 1,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> dict[str, Any]:
        ledger_id = ledger_id_of(ledger_id)
        question = _text(question, "question", 2_000, required=True) or ""
        if reviews_per_record not in (1, 2):
            raise EvidenceLedgerError("reviews_per_record must be 1 or 2")
        if not 60 <= lease_seconds <= 7_200:
            raise EvidenceLedgerError("lease_seconds must be between 60 and 7200")
        if len(claims) > MAX_CLAIMS:
            raise EvidenceLedgerError(f"At most {MAX_CLAIMS} claims per ledger")
        now = _iso(self._clock())
        with self._write(ledger_id) as unit:
            existing = unit.ledger()
            created = existing is None
            if existing is None:
                unit.insert_ledger(
                    {
                        "ledger_id": ledger_id,
                        "question": question,
                        "reviews_per_record": reviews_per_record,
                        "lease_seconds": lease_seconds,
                        "created_at": now,
                    }
                )
            elif existing["question"] != question:
                raise EvidenceLedgerError(f"Ledger {ledger_id!r} exists with another question; use another ledger name")
            known = {row["claim_id"]: row for row in unit.claims()}
            closed_status = existing["close_status"] if existing is not None and existing["closed_at"] else None
            added: list[str] = []
            for raw in claims:
                claim = self._claim(raw, default_id="")
                if not claim["claim_id"]:
                    # A claim sent again without an id is the claim with the same text.
                    same = next((cid for cid, row in known.items() if row["text"] == claim["text"]), None)
                    claim["claim_id"] = same or next(f"c{n}" for n in range(1, MAX_CLAIMS + 2) if f"c{n}" not in known)
                if claim["claim_id"] in known:
                    if known[claim["claim_id"]]["text"] != claim["text"]:
                        raise EvidenceLedgerError(f"Claim {claim['claim_id']!r} exists with another text")
                    continue
                if closed_status:
                    raise EvidenceLedgerError(
                        f"Ledger {ledger_id!r} was closed ({closed_status}); it takes no new claims"
                    )
                if len(known) >= MAX_CLAIMS:
                    raise EvidenceLedgerError(f"At most {MAX_CLAIMS} claims per ledger")
                position = len(known) + 1
                unit.insert_claim({**claim, "ledger_id": ledger_id, "position": position, "created_at": now})
                added.append(claim["claim_id"])
                known[claim["claim_id"]] = claim
        result: dict[str, Any] = {
            "ledger": ledger_id,
            "created": created,
            "claims_added": added,
            "claims": list(known),
        }
        if created:
            result["next"] = (
                "seed records to screen. If screening is already done, seed the includes with decision include, then "
                "the rest with decision exclude, and call expand to find studies the search missed."
            )
        return result

    @staticmethod
    def _claim(raw: Any, *, default_id: str) -> dict[str, Any]:
        if isinstance(raw, str):
            raw = {"text": raw}
        if not isinstance(raw, dict):
            raise EvidenceLedgerError("Each claim is text or an object with text")
        claim_id = raw.get("claim_id") or default_id
        return {
            "claim_id": _checked(_CLAIM_ID, claim_id, "claim_id", "1-32 letters, digits, '.', '_' or '-'")
            if claim_id
            else "",
            "text": _text(raw.get("text"), "claim text", 1_000, required=True),
            **{key: _text(raw.get(key), key, 300) for key in ("population", "intervention", "comparator", "outcome")},
        }

    def list_ledgers(self, *, offset: int = 0, limit: int = 20) -> dict[str, Any]:
        with self._store.unit(None, write=False) as unit:
            rows = unit.list_ledgers(offset=offset, limit=limit + 1)
        page = [
            {
                "ledger": row["ledger_id"],
                "question": row["question"],
                "records": row["records"],
                "status": row["close_status"] or "open",
                "created_at": row["created_at"],
            }
            for row in rows[:limit]
        ]
        return {"ledgers": page, "next_offset": offset + limit if len(rows) > limit else None}

    def read(self, ledger_id: str) -> dict[str, Any]:
        ledger_id = ledger_id_of(ledger_id)
        with self._store.unit(ledger_id, write=False) as unit:
            state = LedgerState.load(unit, self._clock())
        ledger = state.ledger
        return {
            "ledger": ledger_id,
            "question": ledger["question"],
            "status": ledger["close_status"] or "open",
            "reviews_per_record": ledger["reviews_per_record"],
            "lease_seconds": ledger["lease_seconds"],
            "claims": [
                {
                    key: row[key]
                    for key in ("claim_id", "text", "population", "intervention", "comparator", "outcome")
                    if row[key]
                }
                for row in state.claims
            ],
            "searches": [self._search_row(row) for row in state.searches],
            "progress": state.progress(),
        }

    @staticmethod
    def _search_row(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in ("purpose", "arm", "query", "total", "retrieved", "added", "searched_at")}

    # -- seed --------------------------------------------------------------------

    def add_records(
        self,
        ledger_id: str,
        pmids: Sequence[Any],
        *,
        found_by: dict[str, Any],
        search: dict[str, Any] | None = None,
        imported: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """Add records (and optionally the search that found them) in one transaction.

        ``imported`` is ``(agent, decision)`` for records screened before this
        ledger existed. It never overrides a decision the ledger already holds.
        """
        ledger_id = ledger_id_of(ledger_id)
        clean = list(dict.fromkeys(_pmid(pmid) for pmid in pmids))
        if len(clean) > MAX_SEED_PMIDS:
            raise EvidenceLedgerError(f"At most {MAX_SEED_PMIDS} records per seed; narrow the search")
        now = self._clock()
        with self._write(ledger_id) as unit:
            decided = {pmid for pmid, position in self._open_state(unit, now).screen.items() if position.by_agent}
            added = sum(unit.upsert_record(pmid, [found_by], _iso(now)) for pmid in clean)
            new_decisions = [pmid for pmid in clean if pmid not in decided] if imported else []
            for pmid in new_decisions:
                unit.insert_disposition(
                    {
                        "ledger_id": ledger_id,
                        "submission_id": f"{_IMPORTED}{pmid}",
                        "pmid": pmid,
                        "decision": imported[1] if imported else "",
                        "reason": "screened before this ledger",
                        "agent": imported[0] if imported else "",
                        "at": _iso(now),
                    }
                )
            if search is not None:
                unit.insert_search(
                    {
                        **search,
                        "ledger_id": ledger_id,
                        "added": added,
                        "retrieved": len(clean),
                        "searched_at": _iso(now),
                    }
                )
        result = {"ledger": ledger_id, "added": added, "already_present": len(clean) - added}
        return {**result, "decisions_imported": len(new_decisions)} if imported else result

    def seed_pmids(
        self, ledger_id: str, pmids: Sequence[Any], *, agent: str, decision: str | None = None
    ) -> dict[str, Any]:
        return self._seed(ledger_id, pmids, source="pmids", agent=agent, decision=decision)

    def _seed(
        self, ledger_id: str, pmids: Sequence[Any], *, source: str, agent: str, decision: str | None
    ) -> dict[str, Any]:
        agent = agent_of(agent)
        if decision is not None and decision not in DECISIONS:
            raise EvidenceLedgerError("decision must be include or exclude")
        return self.add_records(
            ledger_id,
            pmids,
            found_by={"source": source, "agent": agent},
            imported=(agent, decision) if decision else None,
        )

    def expansion_plan(self, ledger_id: str) -> ExpansionPlan:
        """Where the ledger's recall completion stands."""
        return self._snapshot(ledger_id_of(ledger_id)).expansion_plan()

    def add_expansion_round(
        self, ledger_id: str, pmids: Sequence[str], *, agent: str, number: int, candidates: int, query: str
    ) -> dict[str, Any]:
        """Add recall-completion round *number*, unless another agent added it meanwhile."""
        now = self._clock()
        with self._write(ledger_id) as unit:
            plan = self._open_state(unit, now).expansion_plan()
            if len(plan.rounds) != number - 1:
                return {
                    "expanded": False,
                    "recall": plan.describe(),
                    "note": f"Another agent added round {len(plan.rounds)} meanwhile; screen it with next_batch.",
                }
            origin = {"source": f"expand:round-{number}", "agent": agent}
            fresh = [pmid for pmid in pmids if pmid not in plan.known]
            added = sum(unit.upsert_record(pmid, [origin], _iso(now)) for pmid in fresh)
            unit.insert_search(
                {
                    "ledger_id": ledger_id,
                    "search_id": f"expand:round-{number}",
                    "purpose": "expand",
                    "arm": f"round-{number}",
                    "query": query,
                    "total": candidates,
                    "added": added,
                    "retrieved": len(pmids),
                    "searched_at": _iso(now),
                }
            )
            plan = self._open_state(unit, now).expansion_plan()
        if added:
            note = (
                "Exclude what the title rules out (recorded as decided on the title alone), screen the rest with "
                "next_batch (they come first), then call expand again."
            )
        else:
            note = "The includes lead to no record outside the ledger: recall completion is finished."
        return {
            "expanded": bool(added),
            "round": number,
            "added": added,
            "added_pmids": fresh,
            "recall": plan.describe(),
            "note": note,
        }

    @staticmethod
    def _recall_hint(state: LedgerState, agent: str) -> dict[str, Any] | None:
        """Recall-completion status, with the call that starts the next round while one is worthwhile."""
        plan = state.expansion_plan()
        if not plan.seeds:
            return None
        described = plan.describe()
        if not plan.finished and not plan.open_records:
            described["next"] = (
                "Your searches may have missed studies. evidence_ledger(request="
                f'{{"action":"expand","ledger":"{state.ledger["ledger_id"]}","agent":"{agent}"}}) adds the records '
                f"most closely tied to the {len(plan.seeds)} includes by citation and similarity. Stop after "
                f"{EMPTY_ROUNDS_TO_STOP} rounds without an include."
            )
        return described

    def seed_pipeline(
        self, ledger_id: str, pipeline: str, *, agent: str, decision: str | None = None
    ) -> dict[str, Any]:
        if self._pipeline_pmids is None:
            raise EvidenceLedgerError("Pipeline persistence is not enabled on this server")
        pmids = self._pipeline_pmids(pipeline)
        if not pmids:
            raise EvidenceLedgerError(f"Pipeline {pipeline!r} has no persisted records; run it first")
        return self._seed(ledger_id, pmids, source=f"pipeline:{pipeline}", agent=agent, decision=decision)

    # -- work queue ----------------------------------------------------------------

    async def next_batch(
        self, ledger_id: str, *, agent: str, kind: str = "auto", limit: int = DEFAULT_BATCH, titles_only: bool = False
    ) -> dict[str, Any]:
        """Lease the next items to *agent*; ``titles_only`` returns screening items as one line each.

        Leased records count as seen by title until :meth:`mark_shown`
        reports that their abstracts reached the agent.
        """
        ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
        if kind not in (*KINDS, "auto"):
            raise EvidenceLedgerError(f"kind must be one of {', '.join((*KINDS, 'auto'))}")
        if not 1 <= limit <= MAX_BATCH:
            raise EvidenceLedgerError(f"limit must be between 1 and {MAX_BATCH}")
        ordering = _ScreeningOrder()
        if kind in {"screen", "auto"}:
            ordering = await self._screening_priority(ledger_id, agent, limit)
        rank_of = {pmid: index for index, pmid in enumerate(ordering.order)}

        def lease_items() -> tuple[LedgerState, str, list[str], float]:
            with self._write(ledger_id) as unit:
                # Read the clock inside the transaction: model scoring above can
                # outlast a short lease, and a stale "now" would hand out a batch
                # that is already expired.
                now = self._clock()
                state = self._open_state(unit, now)
                chosen_kind, items = kind, []
                for candidate in KINDS if kind == "auto" else (kind,):
                    open_items = state.open_items(candidate, agent)
                    # Items this agent already holds come first, so a repeated call returns the same batch.
                    held = [item for item in state.held_by(candidate, agent) if item in open_items]
                    rest = [item for item in open_items if item not in held]
                    if candidate == "screen":
                        # Order only: an open recall-completion round first, then ranked
                        # records, then the rest as inserted.
                        position = {item: index for index, item in enumerate(rest)}
                        rest.sort(
                            key=lambda item: (
                                state.expansion_round_of(item) is None,
                                item not in rank_of,
                                rank_of.get(item, 0),
                                position[item],
                            )
                        )
                    items = (held + rest)[:limit]
                    if items:
                        chosen_kind = candidate
                        break
                expires = now + int(state.ledger["lease_seconds"])
                for item in items:
                    unit.lease(chosen_kind, item, agent, _iso(now), expires)
                return state, chosen_kind, items, expires

        # SQLite may wait on another process's transaction: keep that off the event loop.
        state, chosen_kind, items, expires = await asyncio.to_thread(lease_items)
        progress = state.progress()
        if not items:
            recall = self._recall_hint(state, agent) if progress["awaiting_screening"] == 0 else None
            return {
                "ledger": ledger_id,
                "agent": agent,
                "kind": kind,
                "items": [],
                **({"recall": recall} if recall else {}),
                "progress": progress,
                "done": progress["awaiting_screening"] == 0
                and progress["findings_needed"] == 0
                and progress["open_conflicts"] == 0,
                "note": "No unleased work of this kind is left for this agent. Items leased to other agents return when their lease expires.",
            }
        pmids = self._batch_pmids(state, chosen_kind, items)
        rows = await self.fetch(pmids)
        unread = {pmid: row for pmid, row in rows.items() if not state.record_by_pmid[pmid]["metadata"]}
        await asyncio.to_thread(self._store_metadata, ledger_id, unread)
        titles_only = titles_only and chosen_kind == "screen"
        payload_items: list[Any]
        if titles_only:
            records = [self._record_text(item, rows, state) for item in items]
            payload_items = [title_line(row["pmid"], row.get("year"), row["title"]) for row in records]
        else:
            payload_items = [self._item_payload(state, chosen_kind, item, rows) for item in items]
        response: dict[str, Any] = {
            "ledger": ledger_id,
            "agent": agent,
            "kind": chosen_kind,
            "lease_expires_at": _iso(expires),
            **({"titles_only": True, "columns": TITLE_COLUMNS} if titles_only else {}),
            "items": payload_items,
            "progress": progress,
            "submit": self._submit_hint(ledger_id, agent, chosen_kind),
        }
        if chosen_kind == "screen" and ordering.described is not None:
            for item, payload in zip(items, () if titles_only else payload_items, strict=not titles_only):
                if item in rank_of:
                    payload["priority_rank"] = rank_of[item] + 1
                if item in ordering.model_scores:
                    payload["model_priority"] = {"score": round(ordering.model_scores[item], 4)}
            response["prioritized_by"] = ordering.described
            await asyncio.to_thread(self._record_ranking, ledger_id, ordering)
        if (
            chosen_kind == "extract"
            and progress["awaiting_screening"] == 0
            and (recall := self._recall_hint(state, agent))
        ):
            response["recall"] = recall
        from_round = chosen_kind == "screen" and any(state.expansion_round_of(item) is not None for item in items)
        if from_round:
            response["recall"] = state.expansion_plan().describe()
        elif chosen_kind == "screen" and (ordering.described is not None or ordering.fits_in_batch):
            # Stopping rules assume prioritized order; insertion order gets none. The
            # last records need no sorting, but the screening before them was ordered.
            stopping = stop_signal(state.screening_sequence(), state.queue_size()).describe()
            if stopping["met"] and (recall := self._recall_hint(state, agent)):
                stopping["before_closing"] = recall
            response["stopping"] = stopping
        if titles_only:
            response["note"] = (
                "Decisions on these are recorded as made on the title alone. Record the clear excludes, then "
                "next_batch without titles_only returns the ones you still hold with their abstracts."
            )
        return response

    def mark_shown(self, ledger_id: str, *, agent: str, pmids: Sequence[str]) -> None:
        """Note that these leased records reached *agent* with their abstracts."""
        with self._write(ledger_id) as unit:
            for pmid in pmids:
                unit.mark_abstract_shown(pmid, agent)

    async def _screening_priority(self, ledger_id: str, agent: str, limit: int) -> _ScreeningOrder:
        """An order for open screening records from the configured deciders.

        Policy (``application.deciders.screening``): until the ledger holds an
        include and an exclude, priors rank the queue (BM25 against the ledger
        question, fused by mean rank with the decision model's scores when one
        is configured); from then on a classifier retrained on the ledger's own
        decisions ranks it alone, and the decision model is no longer asked.
        When the classifier abstains (the labelled texts share no term to
        train on), the priors rank the queue again, the model included.
        Only the order changes: every record still needs an agent's decision.
        """
        deciders = self._screening_deciders
        model = self._decision_model
        model_on = model is not None and model.enabled_for(POINT_SCREENING_PRIORITY)
        if self._records is None or not (deciders.lexical or deciders.learned or model_on):
            return _ScreeningOrder()
        state = await asyncio.to_thread(self._snapshot, ledger_id)
        open_items = state.open_items("screen", agent)
        if len(open_items) <= limit:
            return _ScreeningOrder(fits_in_batch=bool(open_items))
        labels = _training_labels(state)
        counts = Counter(labels.values())
        learner_ready = deciders.learned and counts[1] > 0 and counts[0] > 0
        model_scores: dict[str, float] = {}
        model_info: dict[str, Any] | None = None
        if model_on and not learner_ready:
            model_scores, model_info = await self._model_scores(state, ledger_id, open_items, limit)
        ranked = open_items[:SCREENING_RANK_LIMIT]
        texts: dict[str, str] = {}
        if deciders.lexical or deciders.learned:
            needed = _learner_records(state, [*ranked, *labels]) if learner_ready else ranked
            rows = await self.fetch(needed)
            texts = {pmid: _ranking_text(pmid, rows, state) for pmid in needed}
        question = str(state.ledger["question"])
        ranking = await asyncio.to_thread(
            rank_screening, texts, ranked, labels, question, deciders, model_scores=model_scores
        )
        if model_on and learner_ready and (ranking is None or ranking.basis != LEARNED):
            # The classifier abstained: ask the model as on a ledger without decisions.
            model_scores, model_info = await self._model_scores(state, ledger_id, open_items, limit)
            ranking = await asyncio.to_thread(
                rank_screening, texts, ranked, labels, question, deciders, model_scores=model_scores
            )
        if ranking is None:
            return _ScreeningOrder()
        described = {"point": POINT_SCREENING_PRIORITY, **ranking.describe(open_count=len(open_items))}
        if len(ranked) < len(open_items):
            described["ranked"] = len(ranked)
            described["note"] += f" Only the first {len(ranked)} open records in queue order were ranked."
        used_model = MODEL in ranking.deciders
        if used_model:
            described["scored"] = sum(1 for pmid in ranked if pmid in model_scores)
            if model_info is not None:
                described["model"] = model_info
            described["note"] += " model_priority.score ranks records; it is not a probability of inclusion."
        return _ScreeningOrder(
            order=ranking.order,
            ranking=ranking,
            model_scores=model_scores if used_model else {},
            described=described,
        )

    async def _model_scores(
        self, state: LedgerState, ledger_id: str, open_items: list[str], limit: int
    ) -> tuple[dict[str, float], dict[str, Any] | None]:
        """Decision-model inclusion scores for open records: recorded ones plus the next window."""
        known = await asyncio.to_thread(
            recorded_probabilities,
            self._events,
            point=POINT_SCREENING_PRIORITY,
            context=ledger_id,
            key=_INCLUDE_KEY,
            pmids=open_items,
        )
        window_size = max(SCREENING_SCORE_WINDOW, SCREENING_WINDOW_PER_BATCH * limit)
        window = [pmid for pmid in open_items if pmid not in known][:window_size]
        info = None
        if window:
            rows = await self.fetch(window)
            scorable = [pmid for pmid in window if pmid in rows]
            question = DecisionQuestion(
                key=_INCLUDE_KEY,
                kind="noul",
                instructions=(
                    "Should this record be included in a systematic review answering this question: "
                    f"{state.ledger['question']}"
                ),
            )
            batch = await ask_decision_model(
                self._decision_model,
                point=POINT_SCREENING_PRIORITY,
                pmids=scorable,
                states=[
                    {
                        "title": rows[pmid].get("title") or "",
                        "abstract": str(rows[pmid].get("abstract") or "")[:_MODEL_ABSTRACT_CHARS],
                    }
                    for pmid in scorable
                ],
                questions=[question],
                events=self._events,
                producer="evidence_ledger",
                context=ledger_id,
            )
            info = batch.info
            for pmid, answer in zip(batch.subjects, batch.answers, strict=True):
                if _INCLUDE_KEY in answer:
                    known[pmid] = answer[_INCLUDE_KEY].probability
        scores = {pmid: known[pmid] for pmid in open_items if pmid in known}
        return scores, info.to_dict() if info is not None else None

    def _record_ranking(self, ledger_id: str, ordering: _ScreeningOrder) -> None:
        """Keep how the queue was ordered, so a screening run can be replayed and audited."""
        ranking = ordering.ranking
        if ranking is None:
            return
        record_events(
            self._events,
            [
                decision_policy_applied(
                    point=POINT_SCREENING_PRIORITY,
                    subject=f"ledger:{ledger_id}",
                    producer="evidence_ledger",
                    data={
                        "policy": POLICY_VERSION,
                        "basis": ranking.basis,
                        "deciders": list(ranking.deciders),
                        "labels": dict(ranking.labels),
                        "ranked": len(ordering.order),
                        "head": ordering.order[:_RANKING_EVENT_HEAD],
                    },
                    order=ordering.order,
                )
            ],
        )

    @staticmethod
    def _batch_pmids(state: LedgerState, kind: str, items: list[str]) -> list[str]:
        if kind == "screen":
            return items
        if kind == "extract":
            return [pmid for study in items for pmid in state.reports_of(study)]
        pmids = []
        for key in items:
            parts = key.split(":")
            pmids += [parts[1]] if parts[0] == "screen" else state.reports_of(parts[1])
        return pmids

    @staticmethod
    def _record_text(pmid: str, rows: dict[str, dict[str, Any]], state: LedgerState) -> dict[str, Any]:
        row = rows.get(pmid)
        metadata = state.record_by_pmid.get(pmid, {}).get("metadata") or {}
        if row is None:
            return {
                "pmid": pmid,
                "title": metadata.get("title", ""),
                "abstract": None,
                "note": "PubMed returned no record",
            }
        return {
            "pmid": pmid,
            "title": row.get("title") or "",
            "year": str(row.get("year") or ""),
            "journal": row.get("journal") or "",
            "publication_types": list(row.get("publication_types") or []),
            "abstract": row.get("abstract") or "",
        }

    def _item_payload(
        self, state: LedgerState, kind: str, item: str, rows: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        if kind == "screen":
            return self._record_text(item, rows, state)
        if kind == "extract":
            needed = [
                {"claim_id": claim["claim_id"], "text": claim["text"]}
                for claim in state.claims
                if not state.extraction[(item, claim["claim_id"])].by_agent
            ]
            return {
                "study": item,
                "reports": [self._record_text(pmid, rows, state) for pmid in state.reports_of(item)],
                "claims": needed,
            }
        parts = item.split(":")
        if parts[0] == "screen":
            position = state.screen[parts[1]]
            return {
                "conflict": item,
                "record": self._record_text(parts[1], rows, state),
                "positions": [
                    {"agent": a, "decision": r["decision"], "reason": r["reason"]} for a, r in position.by_agent.items()
                ],
            }
        study, claim = parts[1], parts[2]
        position = state.extraction[(study, claim)]
        return {
            "conflict": item,
            "claim": next(c["text"] for c in state.claims if c["claim_id"] == claim),
            "reports": [self._record_text(pmid, rows, state) for pmid in state.reports_of(study)],
            "positions": [
                {"agent": a, "pmid": r["pmid"], "direction": r["direction"], "effect": r["effect"], "quote": r["quote"]}
                for a, r in position.by_agent.items()
            ],
        }

    @staticmethod
    def _submit_hint(ledger_id: str, agent: str, kind: str) -> str:
        if kind == "screen":
            return (
                f'evidence_ledger(request={{"action":"record","ledger":"{ledger_id}","agent":"{agent}",'
                '"dispositions":[{"pmid":"...","decision":"include|exclude","reason":"..."}],'
                '"exclude":"<the other PMIDs>","reason":"..."})'
            )
        if kind == "extract":
            return (
                f'evidence_ledger(request={{"action":"record","ledger":"{ledger_id}","agent":"{agent}",'
                '"findings":[{"pmid":"<report quoted>","claim_id":"...","direction":"supports|refutes|no_difference|mixed|not_addressed",'
                '"effect":"...","quote":"<verbatim from the abstract>"}]})'
            )
        return (
            f'evidence_ledger(request={{"action":"adjudicate","ledger":"{ledger_id}","agent":"{agent}",'
            '"resolutions":[{"conflict":"...","resolution":"include|exclude|<direction>","note":"..."}]})'
        )

    # -- record --------------------------------------------------------------------

    async def record(
        self,
        ledger_id: str,
        *,
        agent: str,
        dispositions: Sequence[dict[str, Any]] = (),
        findings: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
        if not dispositions and not findings:
            raise EvidenceLedgerError("Provide dispositions or findings")
        if len(dispositions) + len(findings) > MAX_ITEMS_PER_RECORD_CALL:
            raise EvidenceLedgerError(f"At most {MAX_ITEMS_PER_RECORD_CALL} items per call")
        clean_dispositions = [self._disposition(raw) for raw in dispositions]
        clean_findings = [self._finding(raw) for raw in findings]
        sources = await self.fetch([f["pmid"] for f in clean_findings if f["quote_field"] in ("title", "abstract")])
        now = self._clock()

        def write() -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
            with self._write(ledger_id) as unit:
                state = self._open_state(unit, now)
                outcomes = [self._apply_disposition(unit, state, agent, item, _iso(now)) for item in clean_dispositions]
                outcomes += [
                    self._apply_finding(unit, state, agent, item, sources, _iso(now)) for item in clean_findings
                ]
                after = LedgerState.load(unit, now)
                for item in clean_dispositions:
                    unit.release("screen", item["pmid"], agent)
                for study in {after.study_of(item["pmid"]) for item in clean_findings}:
                    positions = [after.extraction.get((study, claim)) for claim in after.claim_ids]
                    if all(position is not None and position.by_agent for position in positions):
                        unit.release("extract", study, agent)
                return outcomes, LedgerState.load(unit, now).progress()

        outcomes, progress = await asyncio.to_thread(write)
        accepted = [payload for status, payload in outcomes if status == "accepted"]
        replayed = [payload for status, payload in outcomes if status == "replayed"]
        rejected = [payload for status, payload in outcomes if status not in {"accepted", "replayed"}]
        return {
            "ledger": ledger_id,
            "agent": agent,
            "accepted": len(accepted),
            **({"on_title_only": titles} if (titles := sum(bool(row.get("title_only")) for row in accepted)) else {}),
            "replayed": len(replayed),
            "rejected": rejected,
            "progress": progress,
            "next": "Call next_batch again for more work."
            if not rejected
            else "Fix the rejected items and resubmit them.",
        }

    @staticmethod
    def _submission_id(raw: dict[str, Any]) -> str | None:
        value = raw.get("submission_id")
        if value is None:
            return None
        return _checked(_SUBMISSION_ID, value, "submission_id", "1-96 letters, digits, '.', '_', ':' or '-'")

    def _disposition(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise EvidenceLedgerError("Each disposition is an object with pmid and decision")
        decision = raw.get("decision")
        if decision not in DECISIONS:
            raise EvidenceLedgerError("decision must be include or exclude")
        return {
            "pmid": _pmid(raw.get("pmid")),
            "decision": decision,
            "reason": _text(raw.get("reason"), "reason", 500),
            "submission_id": self._submission_id(raw),
        }

    def _finding(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise EvidenceLedgerError("Each finding is an object with pmid, claim_id and direction")
        direction = raw.get("direction")
        if direction not in DIRECTIONS:
            raise EvidenceLedgerError(f"direction must be one of {', '.join(DIRECTIONS)}")
        quote = _text(raw.get("quote"), "quote", 2_000)
        quote_field = raw.get("quote_field") or "abstract"
        if quote_field not in QUOTE_FIELDS:
            raise EvidenceLedgerError(f"quote_field must be one of {', '.join(QUOTE_FIELDS)}")
        if direction != "not_addressed" and not quote:
            raise EvidenceLedgerError("A finding needs a verbatim quote unless the claim is not addressed")
        return {
            "pmid": _pmid(raw.get("pmid") or raw.get("study")),
            "claim_id": _checked(_CLAIM_ID, raw.get("claim_id"), "claim_id", "an existing claim id"),
            "direction": direction,
            "effect": _text(raw.get("effect"), "effect", 500),
            "quote": quote,
            "quote_field": quote_field if quote else None,
            "submission_id": self._submission_id(raw),
        }

    @staticmethod
    def _lease_refusal(state: LedgerState, kind: str, item: str, agent: str) -> str | None:
        """Why this agent may not submit an item another agent holds, or ``None``."""
        if any(lease["kind"] == kind and lease["item"] == item and lease["agent"] == agent for lease in state.leases):
            return None
        others = state.leased_by_others(kind, item, agent)
        if not others:
            return None
        # With dual review a second agent may screen a record while the first holds it.
        needed = int(state.ledger["reviews_per_record"])
        if kind == "screen" and len(state.screen[item].by_agent) + len(others) < needed:
            return None
        return f"leased to {others[0]['agent']} until its lease expires"

    def _apply_disposition(
        self, unit: LedgerUnit, state: LedgerState, agent: str, item: dict[str, Any], at: str
    ) -> tuple[str, dict[str, Any]]:
        pmid = item["pmid"]
        content = {"pmid": pmid, "decision": item["decision"], "reason": item["reason"], "agent": agent}
        if pmid not in state.record_by_pmid:
            return "rejected", {**content, "error": "not a record of this ledger; seed it first"}
        if item["submission_id"]:
            existing = unit.submission("dispositions", item["submission_id"])
            if existing is not None:
                same = all(existing[key] == content[key] for key in content)
                return (
                    ("replayed", content)
                    if same
                    else ("rejected", {**content, "error": "submission_id reused with other content"})
                )
        else:
            latest = state.screen[pmid].by_agent.get(agent)
            if latest is not None and latest["decision"] == item["decision"] and latest["reason"] == item["reason"]:
                return "replayed", content
        refusal = self._lease_refusal(state, "screen", pmid, agent)
        if refusal:
            return "rejected", {**content, "error": refusal}
        title_only = unit.leased_title_only(pmid, agent)
        if title_only is None:
            # Never leased to this agent: expand listed its title, and an earlier decision keeps its basis.
            earlier = state.screen[pmid].by_agent.get(agent)
            title_only = bool(earlier["title_only"]) if earlier else state.expansion_round_of(pmid) is not None
        content["title_only"] = title_only
        unit.insert_disposition(
            {
                **content,
                "ledger_id": state.ledger["ledger_id"],
                "submission_id": item["submission_id"] or uuid.uuid4().hex,
                "at": at,
            }
        )
        return "accepted", content

    def _apply_finding(
        self,
        unit: LedgerUnit,
        state: LedgerState,
        agent: str,
        item: dict[str, Any],
        sources: dict[str, dict[str, Any]],
        at: str,
    ) -> tuple[str, dict[str, Any]]:
        pmid, claim = item["pmid"], item["claim_id"]
        content = {key: item[key] for key in ("pmid", "claim_id", "direction", "effect", "quote", "quote_field")}
        content["agent"] = agent
        if pmid not in state.record_by_pmid:
            return "rejected", {**content, "error": "not a record of this ledger"}
        if claim not in state.claim_ids:
            return "rejected", {**content, "error": "unknown claim_id"}
        study = state.study_of(pmid)
        if study not in state.included_studies:
            return "rejected", {**content, "error": "the study is not included; record an include disposition first"}
        if item["submission_id"]:
            existing = unit.submission("findings", item["submission_id"])
            if existing is not None:
                same = all(existing[key] == content[key] for key in content)
                return (
                    ("replayed", content)
                    if same
                    else ("rejected", {**content, "error": "submission_id reused with other content"})
                )
        else:
            latest = state.extraction[(study, claim)].by_agent.get(agent)
            if latest is not None and all(latest[key] == content[key] for key in content):
                return "replayed", content
        refusal = self._lease_refusal(state, "extract", study, agent)
        if refusal:
            return "rejected", {**content, "error": refusal}
        verified = False
        if item["quote"] and item["quote_field"] in ("title", "abstract"):
            row = sources.get(pmid)
            if row is None:
                return "rejected", {**content, "error": "PubMed returned no record to check the quote against; retry"}
            source = " ".join(str(row.get(key) or "") for key in ("title", "abstract"))
            if not quote_in_source(item["quote"], source):
                return "rejected", {
                    **content,
                    "error": f"{quote_problem(item['quote'], source)}; copy it exactly, or set quote_field to full_text",
                }
            verified = True
        unit.insert_finding(
            {
                **content,
                "ledger_id": state.ledger["ledger_id"],
                "submission_id": item["submission_id"] or uuid.uuid4().hex,
                "verified": verified,
                "at": at,
            }
        )
        return "accepted", {**content, "verified": verified}

    # -- adjudicate and link ---------------------------------------------------------

    def adjudicate(self, ledger_id: str, *, agent: str, resolutions: Sequence[dict[str, Any]]) -> dict[str, Any]:
        ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
        if not resolutions:
            raise EvidenceLedgerError("Provide resolutions")
        now = self._clock()
        done, rejected = [], []
        with self._write(ledger_id) as unit:
            state = self._open_state(unit, now)
            for raw in resolutions:
                if not isinstance(raw, dict):
                    raise EvidenceLedgerError("Each resolution is an object with conflict and resolution")
                key, resolution = str(raw.get("conflict") or ""), raw.get("resolution")
                note = _text(raw.get("note"), "note", 500)
                parts = key.split(":")
                allowed = DECISIONS if parts[0] == "screen" else DIRECTIONS
                known = (parts[0] == "screen" and len(parts) == 2 and parts[1] in state.screen) or (
                    parts[0] == "finding" and len(parts) == 3 and (parts[1], parts[2]) in state.extraction
                )
                if not known:
                    rejected.append({"conflict": key, "error": "no such screening record or study and claim"})
                elif resolution not in allowed:
                    rejected.append({"conflict": key, "error": f"resolution must be one of {', '.join(allowed)}"})
                else:
                    unit.insert_adjudication(
                        {
                            "ledger_id": ledger_id,
                            "conflict": key,
                            "resolution": resolution,
                            "note": note,
                            "agent": agent,
                            "at": _iso(now),
                        }
                    )
                    unit.release("adjudicate", key, agent)
                    done.append(key)
            progress = LedgerState.load(unit, now).progress()
        return {"ledger": ledger_id, "resolved": done, "rejected": rejected, "progress": progress}

    def link(self, ledger_id: str, *, agent: str, study: Any, reports: Sequence[Any]) -> dict[str, Any]:
        ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
        study_pmid = _pmid(study)
        report_pmids = [_pmid(pmid) for pmid in reports]
        if not report_pmids:
            raise EvidenceLedgerError("Provide the report PMIDs to link")
        now = self._clock()
        with self._write(ledger_id) as unit:
            state = self._open_state(unit, now)
            missing = [p for p in [study_pmid, *report_pmids] if p not in state.record_by_pmid]
            if missing:
                raise EvidenceLedgerError(f"Not records of this ledger: {', '.join(missing)}")
            root = state.study_of(study_pmid)
            for report in report_pmids:
                unit.insert_link(
                    {
                        "ledger_id": ledger_id,
                        "report_pmid": report,
                        "study_pmid": root if report != root else report,
                        "agent": agent,
                        "at": _iso(now),
                    }
                )
            after = LedgerState.load(unit, now)
        return {"ledger": ledger_id, "study": root, "reports": after.reports_of(root), "progress": after.progress()}

    # -- summary, check, close ----------------------------------------------------------

    async def summary(self, ledger_id: str, *, per_direction: int = 10) -> dict[str, Any]:
        ledger_id = ledger_id_of(ledger_id)
        state = await asyncio.to_thread(self._snapshot, ledger_id)
        missing = [
            pmid
            for study in state.included_studies
            for pmid in state.reports_of(study)
            if not state.record_by_pmid[pmid]["metadata"]
        ]
        if missing:
            rows = await self.fetch(missing)
            if not state.ledger["closed_at"]:
                await asyncio.to_thread(self._store_metadata, ledger_id, rows)
            read_at = _iso(self._clock())
            for pmid, row in rows.items():
                state.record_by_pmid[pmid]["metadata"] = record_metadata(row, read_at)
        claims = []
        for claim in state.claims:
            by_direction: dict[str, list[dict[str, Any]]] = defaultdict(list)
            by_design: dict[str, Counter[str]] = defaultdict(Counter)
            conflicts = []
            for study in state.included_studies:
                position = state.extraction[(study, claim["claim_id"])]
                metadata = state.record_by_pmid[study]["metadata"] or {}
                design = metadata.get("design") or "unspecified"
                if position.conflict:
                    conflicts.append(
                        {"study": study, "positions": {a: r["direction"] for a, r in position.by_agent.items()}}
                    )
                    continue
                if position.effective is None:
                    continue
                by_design[position.effective][design] += 1
                evidence = next(
                    (r for r in position.by_agent.values() if r["direction"] == position.effective),
                    next(iter(position.by_agent.values()), {}),
                )
                by_direction[position.effective].append(
                    {
                        "study": study,
                        "year": metadata.get("year"),
                        "design": design,
                        "integrity": metadata.get("integrity"),
                        "pmid": evidence.get("pmid"),
                        "effect": evidence.get("effect"),
                        "quote": (evidence.get("quote") or "")[:400] or None,
                        "verified": bool(evidence.get("verified")),
                        "adjudicated": position.adjudicated,
                    }
                )
            claims.append(
                {
                    "claim_id": claim["claim_id"],
                    "text": claim["text"],
                    "counts": {direction: len(rows) for direction, rows in by_direction.items()},
                    "by_design": {direction: dict(counter) for direction, counter in by_design.items()},
                    "studies": {direction: rows[:per_direction] for direction, rows in by_direction.items()},
                    "truncated": {
                        d: len(rows) - per_direction for d, rows in by_direction.items() if len(rows) > per_direction
                    },
                    "conflicts": conflicts,
                    "unverified_quotes": sum(
                        1 for rows in by_direction.values() for row in rows if row["quote"] and not row["verified"]
                    ),
                }
            )
        flagged = [
            {"study": study, "integrity": (state.record_by_pmid[study]["metadata"] or {}).get("integrity")}
            for study in state.included_studies
            if (state.record_by_pmid[study]["metadata"] or {}).get("integrity")
            in {"retracted", "partially_retracted", "expression_of_concern"}
        ]
        integrity_events = await asyncio.to_thread(self._integrity_events, state)
        return {
            "ledger": ledger_id,
            "question": state.ledger["question"],
            "status": state.ledger["close_status"] or "open",
            "progress": state.progress(),
            "claims": claims,
            "integrity_flags": flagged,
            **({"integrity_events": integrity_events} if integrity_events is not None else {}),
            "searches": [self._search_row(row) for row in state.searches],
            "agents": dict(Counter(row["agent"] for row in [*state.dispositions, *state.findings])),
            "scope": "Directions are the agents' judgments; quotes marked verified were matched verbatim against PubMed titles and abstracts.",
        }

    def _integrity_events(self, state: LedgerState) -> list[dict[str, Any]] | None:
        """Return event-log integrity facts about included reports that the stored records do not show.

        Facts come from any context: a chronicle build, another ledger's or
        this ledger's ``check``. ``None`` when there is no event log or it
        cannot be read.
        """
        if self._events is None:
            return None
        reports = {pmid: study for study in state.included_studies for pmid in state.reports_of(study)}
        try:
            observations = integrity_observations(self._events, reports)
        except EventLogError:
            return None
        return [
            {**observation, "study": reports[str(observation["pmid"])]}
            for observation in observations
            if str(observation["pmid"]) in reports
            and (state.record_by_pmid[str(observation["pmid"])]["metadata"] or {}).get("integrity")
            != observation["status"]
        ]

    async def check(self, ledger_id: str) -> dict[str, Any]:
        ledger_id = ledger_id_of(ledger_id)
        state = await asyncio.to_thread(self._snapshot, ledger_id)
        effective = []
        for (study, claim), position in state.extraction.items():
            for row in position.by_agent.values():
                if (
                    row["quote"]
                    and row["quote_field"] in ("title", "abstract")
                    and row["direction"] == position.effective
                ):
                    effective.append((study, claim, row))
        if self._records is None:
            raise EvidenceLedgerError("No record source to check against")
        checker = EvidenceCheckService(self._records)
        problems: list[dict[str, Any]] = []
        flags: dict[str, dict[str, str]] = {}
        unknown: set[str] = set()
        for offset in range(0, len(effective), 200):
            chunk = effective[offset : offset + 200]
            report = await checker.check(
                [EvidenceItem(row["pmid"], row["quote"], label=f"{study}/{claim}") for study, claim, row in chunk]
            )
            for problem in report.item_problems:
                study, claim, row = chunk[problem.index - 1]
                problems.append(
                    {
                        "study": study,
                        "claim_id": claim,
                        "pmid": row["pmid"],
                        "agent": row["agent"],
                        "problems": list(problem.problems),
                    }
                )
            for flag in report.flagged:
                flags[flag["pmid"]] = flag
            unknown |= set(report.unknown_pmids)
        included_reports = [pmid for study in state.included_studies for pmid in state.reports_of(study)]
        fresh = await self.fetch(included_reports, fresh=True)
        unknown |= {pmid for pmid in included_reports if pmid not in fresh}
        for pmid, row in fresh.items():
            status = assess_integrity([("pubmed", row)]).status
            if status in {"retracted", "partially_retracted", "expression_of_concern"}:
                flags[pmid] = {"pmid": pmid, "status": status}
        blockers = state.blockers()
        await asyncio.to_thread(
            record_events,
            self._events,
            [
                integrity_observed(pmid, flag["status"], producer="evidence_ledger", context={"ledger": ledger_id})
                for pmid, flag in sorted(flags.items())
                if flag.get("status") in NOTABLE_INTEGRITY
            ],
        )
        return {
            "ledger": ledger_id,
            "passed": not (problems or flags or unknown or any(blockers.values())),
            "checked_findings": len(effective),
            "quote_problems": problems,
            "integrity_flags": sorted(flags.values(), key=lambda flag: flag["pmid"]),
            "unknown_pmids": sorted(unknown),
            "completeness": {key: {"count": len(values), "first": values[:20]} for key, values in blockers.items()},
            "scope": "Quotes re-matched against fresh PubMed titles and abstracts; integrity read fresh for every included report.",
        }

    def close(self, ledger_id: str, *, agent: str, force: bool = False, note: str | None = None) -> dict[str, Any]:
        ledger_id, agent = ledger_id_of(ledger_id), agent_of(agent)
        note = _text(note, "note", 1_000)
        now = self._clock()
        with self._write(ledger_id) as unit:
            state = self._open_state(unit, now)
            blockers = state.blockers()
            complete = not any(blockers.values())
            if not complete and not force:
                return {
                    "ledger": ledger_id,
                    "closed": False,
                    "blockers": {key: {"count": len(values), "first": values[:20]} for key, values in blockers.items()},
                    "note": "Finish these, or close with force and a note to record the ledger as incomplete.",
                }
            if not complete and not note:
                raise EvidenceLedgerError("Closing an incomplete ledger needs a note saying why")
            status = "complete" if complete else "incomplete"
            unit.close(_iso(now), status, f"{agent}: {note}" if note else agent)
            progress = state.progress()
            plan = state.expansion_plan()
        closed = {"ledger": ledger_id, "closed": True, "status": status, "progress": progress}
        return {**closed, "recall": plan.describe()} if plan.seeds else closed


__all__ = [
    "DECISIONS",
    "DEFAULT_BATCH",
    "DIRECTIONS",
    "EMPTY_ROUNDS_TO_STOP",
    "KINDS",
    "MAX_BATCH",
    "MAX_SEED_PMIDS",
    "QUOTE_FIELDS",
    "EvidenceLedgerError",
    "EvidenceLedgerService",
    "ExpansionPlan",
    "ExpansionRound",
    "LedgerState",
    "LedgerStore",
    "LedgerUnit",
    "agent_of",
    "ledger_id_of",
    "record_metadata",
    "title_line",
]
