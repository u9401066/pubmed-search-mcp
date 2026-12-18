"""Optional decision model: off by default, order-only for screening, fill-only for designs.

The laya-serve wire format is replayed from a captured response; only HTTP and
PubMed are replaced.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from pubmed_search.application.chronicle.assembler import MODEL_STUDY_DESIGN_KEY, _entry_label, _study_design_for
from pubmed_search.application.chronicle.service import MODEL_DESIGN_MIN_PROBABILITY, ChronicleService
from pubmed_search.application.decision_model import (
    POINT_SCREENING_PRIORITY,
    POINT_STUDY_DESIGN,
    DecisionAnswer,
    DecisionModelInfo,
    DecisionQuestion,
    NullDecisionModel,
    ask_decision_model,
    recorded_probabilities,
)
from pubmed_search.application.evidence_ledger import EvidenceLedgerService
from pubmed_search.application.evidence_ledger import service as ledger_service_module
from pubmed_search.domain.entities.timeline import MilestoneType, ResearchTimeline, TimelineEvent
from pubmed_search.domain.services.study_design import (
    BASIS_MODEL,
    MODEL_FAMILY_DESCRIPTIONS,
    MODEL_FAMILY_LABELS,
    classify_study_design,
    with_model_design,
)
from pubmed_search.domain.value_objects.domain_events import DECISION_MODEL_ANSWERED
from pubmed_search.infrastructure.decision_model import (
    MAX_STATES_PER_REQUEST,
    STATES_PER_REQUEST,
    LayaDecisionModel,
    decision_model_from_settings,
    parse_answer,
)
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from pubmed_search.shared.settings import AppSettings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

INCLUDE = DecisionQuestion(key="inc", kind="noul", instructions="Include?")
DESIGN = DecisionQuestion(key="design", kind="choice", instructions="Design?", criteria=MODEL_FAMILY_DESCRIPTIONS)


def _settings(**values: Any) -> AppSettings:
    return AppSettings.model_validate(values)


# -- configuration -----------------------------------------------------------


def test_no_endpoint_means_no_model() -> None:
    model = decision_model_from_settings(_settings())

    assert isinstance(model, NullDecisionModel)
    assert not model.enabled_for(POINT_SCREENING_PRIORITY)


@pytest.mark.parametrize("url", ["https://models.example.org", "http://10.0.0.5:8000", "ftp://127.0.0.1"])
def test_record_text_stays_on_the_machine_unless_remote_is_allowed(url: str) -> None:
    assert isinstance(decision_model_from_settings(_settings(PUBMED_DECISION_MODEL_URL=url)), NullDecisionModel)


def test_loopback_endpoint_and_points_are_configurable() -> None:
    model = decision_model_from_settings(
        _settings(PUBMED_DECISION_MODEL_URL="http://127.0.0.1:8000", PUBMED_DECISION_MODEL_POINTS="study_design")
    )
    remote = decision_model_from_settings(
        _settings(PUBMED_DECISION_MODEL_URL="https://models.example.org", PUBMED_DECISION_MODEL_ALLOW_REMOTE=True)
    )

    assert isinstance(model, LayaDecisionModel)
    assert model.enabled_for(POINT_STUDY_DESIGN)
    assert not model.enabled_for(POINT_SCREENING_PRIORITY)
    assert isinstance(remote, LayaDecisionModel)
    # Naming study designs is opt-in: measured zero-shot accuracy was too low to fill them by default.
    assert remote.enabled_for(POINT_SCREENING_PRIORITY)
    assert not remote.enabled_for(POINT_STUDY_DESIGN)


# -- wire format ---------------------------------------------------------------

# Captured from laya-serve 0.5.13 (english checkpoint), trimmed to the read fields.
NOUL_ANSWER = {"type": "noul", "noul": 0.7769, "confidence": 0.7769, "answer_confidence": 0.7769}
CHOICE_ANSWER = {
    "type": "choice",
    "choice": "evidence_synthesis",
    "probabilities": {"trial": 0.0706, "evidence_synthesis": 0.6965, "review": 0.1732},
    "confidence": 0.4569,
    "answer_confidence": 0.6965,
    "x_jev_confidence": 0.6359,
}


def test_answers_are_read_or_abstain() -> None:
    noul = parse_answer("inc", INCLUDE, NOUL_ANSWER)
    choice = parse_answer("design", DESIGN, CHOICE_ANSWER)

    assert noul is not None and noul.probability == pytest.approx(0.7769)
    assert choice is not None and (choice.value, choice.probability) == ("evidence_synthesis", pytest.approx(0.6965))
    assert parse_answer("design", DESIGN, {**CHOICE_ANSWER, "choice": "astrology"}) is None
    assert parse_answer("inc", INCLUDE, {**NOUL_ANSWER, "abstained": True}) is None
    assert parse_answer("inc", INCLUDE, {"type": "noul", "noul": 1.7}) is None
    assert parse_answer("inc", INCLUDE, None) is None


async def test_batches_are_split_to_the_server_limit_and_revision_is_recorded() -> None:
    posted: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "revisions": {"english": "55cf4c4"}})
        body = json.loads(request.content)
        posted.append(body)
        return httpx.Response(200, json={"results": [{"answers": {"inc": NOUL_ANSWER}} for _ in body["states"]]})

    model = LayaDecisionModel(
        "http://127.0.0.1:8000",
        api_key="local-token",
        client_factory=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs),
    )
    states = [{"title": f"Record {index}", "abstract": ""} for index in range(STATES_PER_REQUEST + 6)]

    info, answers = await model.decide(states, [INCLUDE])

    assert STATES_PER_REQUEST <= MAX_STATES_PER_REQUEST
    assert [len(body["states"]) for body in posted] == [STATES_PER_REQUEST, 6]
    assert posted[0]["questions"] == {"inc": {"type": "noul", "instructions": "Include?"}}
    assert posted[0]["model"] == "english"
    assert info == DecisionModelInfo(provider="laya", model="english", revision="55cf4c4")
    assert len(answers) == len(states)
    assert answers[0]["inc"].probability == pytest.approx(0.7769)


# -- the safe call -------------------------------------------------------------


class ScriptedModel:
    """Answers from a table keyed by title; records what it was asked."""

    enabled = True

    def __init__(self, answers: Mapping[str, Any], *, points: Sequence[str] = (POINT_SCREENING_PRIORITY,)) -> None:
        self.answers = answers
        self.points = set(points)
        self.asked: list[str] = []

    def enabled_for(self, point: str) -> bool:
        return point in self.points

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        results = []
        for state in states:
            title = str(state["title"])
            self.asked.append(title)
            value = self.answers.get(title)
            question = questions[0]
            if value is None:
                results.append({})
            elif question.kind == "noul":
                results.append({question.key: DecisionAnswer(key=question.key, kind="noul", probability=value)})
            else:
                family, probability = value
                results.append(
                    {
                        question.key: DecisionAnswer(
                            key=question.key, kind="choice", probability=probability, value=family
                        )
                    }
                )
        return DecisionModelInfo(provider="test", model="scripted", revision="r1"), results


class FailingModel(ScriptedModel):
    async def decide(self, states: Any, questions: Any) -> Any:
        raise httpx.ConnectError("laya-serve is not running")


async def test_a_slow_model_keeps_the_chunks_it_finished() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "revisions": {"english": "r"}})
        calls += 1
        if calls == 2:
            raise httpx.ReadTimeout("model too slow", request=request)
        body = json.loads(request.content)
        return httpx.Response(200, json={"results": [{"answers": {"inc": NOUL_ANSWER}} for _ in body["states"]]})

    model = LayaDecisionModel(
        "http://127.0.0.1:8000",
        states_per_request=2,
        client_factory=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs),
    )
    states = [{"title": f"Record {index}", "abstract": ""} for index in range(5)]

    _, answers = await model.decide(states, [INCLUDE])

    assert calls == 2
    assert [bool(answer) for answer in answers] == [True, True, False, False, False]


async def test_a_model_that_fails_at_once_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(503)
        raise httpx.ReadTimeout("model too slow", request=request)

    model = LayaDecisionModel(
        "http://127.0.0.1:8000",
        client_factory=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs),
    )

    with pytest.raises(httpx.ReadTimeout):
        await model.decide([{"title": "Record", "abstract": ""}], [INCLUDE])
    with pytest.raises(ValueError, match="states_per_request"):
        LayaDecisionModel("http://127.0.0.1:8000", states_per_request=MAX_STATES_PER_REQUEST + 1)


async def test_a_failing_model_abstains_instead_of_failing_the_caller(tmp_path: Path) -> None:
    log = SQLiteEventLog(tmp_path)

    batch = await ask_decision_model(
        FailingModel({}),
        point=POINT_SCREENING_PRIORITY,
        pmids=["1"],
        states=[{"title": "Record 1"}],
        questions=[INCLUDE],
        events=log,
        producer="test",
    )

    assert batch.answered == 0 and batch.info is None
    assert log.read(types=[DECISION_MODEL_ANSWERED]) == []


async def test_answers_are_logged_once_and_can_be_read_back(tmp_path: Path) -> None:
    log = SQLiteEventLog(tmp_path)
    model = ScriptedModel({"Record 1": 0.9, "Record 2": None})
    arguments: dict[str, Any] = {
        "point": POINT_SCREENING_PRIORITY,
        "pmids": ["1", "2"],
        "states": [{"title": "Record 1"}, {"title": "Record 2"}],
        "questions": [INCLUDE],
        "events": log,
        "producer": "test",
        "context": "ledger-a",
    }

    await ask_decision_model(model, **arguments)
    await ask_decision_model(model, **arguments)

    recorded = log.read(types=[DECISION_MODEL_ANSWERED])
    assert [event.event.subject for event in recorded] == ["pmid:1"]
    data = recorded[0].event.data
    assert data["model"] == {"provider": "test", "model": "scripted", "revision": "r1"}
    assert data["answers"] == {"inc": {"value": None, "probability": 0.9}}
    assert len(data["input_sha256"]) == 64
    known = recorded_probabilities(log, point=POINT_SCREENING_PRIORITY, context="ledger-a", key="inc", pmids=["1", "2"])
    assert known == {"1": 0.9}
    assert recorded_probabilities(log, point=POINT_SCREENING_PRIORITY, context="other", key="inc", pmids=["1"]) == {}


# -- screening priority ----------------------------------------------------------


class Records:
    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        return [{"pmid": pmid, "title": f"Record {pmid}", "abstract": "Abstract."} for pmid in id_list]


def _ledger(tmp_path: Path, model: Any) -> EvidenceLedgerService:
    service = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path), Records(), events=SQLiteEventLog(tmp_path), decision_model=model
    )
    service.create("delirium", "Does dexmedetomidine prevent delirium?")
    service.seed_pmids("delirium", [str(pmid) for pmid in range(1, 11)], agent="planner")
    return service


def _pmids(batch: dict[str, Any]) -> list[str]:
    return [item["pmid"] for item in batch["items"]]


async def test_without_a_model_the_queue_keeps_insertion_order(tmp_path: Path) -> None:
    batch = await _ledger(tmp_path, NullDecisionModel()).next_batch("delirium", agent="a", kind="screen", limit=3)

    assert _pmids(batch) == ["1", "2", "3"]
    assert "prioritized_by" not in batch
    assert all("model_priority" not in item for item in batch["items"])


async def test_a_model_orders_screening_but_never_removes_a_record(tmp_path: Path) -> None:
    scores = {f"Record {pmid}": pmid / 100 for pmid in range(1, 11)}
    service = _ledger(tmp_path, ScriptedModel(scores))

    first = await service.next_batch("delirium", agent="a", kind="screen", limit=3)

    assert _pmids(first) == ["10", "9", "8"]
    assert first["items"][0]["model_priority"] == {"score": 0.1}
    assert "not a probability" in first["prioritized_by"]["note"]
    assert first["prioritized_by"]["scored"] == 10
    assert first["prioritized_by"]["open"] == 10
    assert "nothing was excluded" in first["prioritized_by"]["note"]
    assert first["progress"]["awaiting_screening"] == 10

    leased: list[str] = _pmids(first)
    for agent in ("b", "c", "d"):
        leased += _pmids(await service.next_batch("delirium", agent=agent, kind="screen", limit=3))
    assert sorted(leased, key=int) == [str(pmid) for pmid in range(1, 11)]


async def test_scores_are_reused_from_the_event_log(tmp_path: Path) -> None:
    model = ScriptedModel({f"Record {pmid}": pmid / 100 for pmid in range(1, 11)})
    service = _ledger(tmp_path, model)

    await service.next_batch("delirium", agent="a", kind="screen", limit=3)
    await service.next_batch("delirium", agent="b", kind="screen", limit=3)

    assert len(model.asked) == 10


class OffLoopLog:
    """An event log that notes which thread each call ran on."""

    def __init__(self, inner: SQLiteEventLog) -> None:
        self.inner = inner
        self.threads: list[int] = []

    def append(self, events: Any) -> Any:
        self.threads.append(threading.get_ident())
        return self.inner.append(events)

    def read(self, **kwargs: Any) -> Any:
        self.threads.append(threading.get_ident())
        return self.inner.read(**kwargs)


async def test_screening_priority_reads_and_writes_the_event_log_off_the_event_loop(tmp_path: Path) -> None:
    log = OffLoopLog(SQLiteEventLog(tmp_path))
    service = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path),
        Records(),
        events=log,
        decision_model=ScriptedModel({f"Record {pmid}": pmid / 100 for pmid in range(1, 11)}),
    )
    service.create("delirium", "Does dexmedetomidine prevent delirium?")
    service.seed_pmids("delirium", [str(pmid) for pmid in range(1, 11)], agent="planner")

    batch = await service.next_batch("delirium", agent="a", kind="screen", limit=3)

    assert "prioritized_by" in batch
    assert len(log.threads) >= 3  # recorded scores read, answers written, ranking written
    assert threading.get_ident() not in log.threads


async def test_the_scoring_window_grows_with_the_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A window much larger than the batch keeps early batches close to a ranking of the whole queue.
    monkeypatch.setattr(ledger_service_module, "SCREENING_SCORE_WINDOW", 2)
    model = ScriptedModel({f"Record {pmid}": pmid / 100 for pmid in range(1, 11)})
    service = _ledger(tmp_path, model)

    batch = await service.next_batch("delirium", agent="a", kind="screen", limit=2)

    assert len(model.asked) == 8
    assert _pmids(batch) == ["8", "7"]


class SlowModel(ScriptedModel):
    """Takes longer than the ledger's lease to answer."""

    def __init__(self, answers: Mapping[str, Any], clock: list[float]) -> None:
        super().__init__(answers)
        self.clock = clock

    async def decide(self, states: Any, questions: Any) -> Any:
        self.clock[0] += 1_000
        return await super().decide(states, questions)


async def test_the_lease_starts_after_model_scoring(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    service = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path),
        Records(),
        events=SQLiteEventLog(tmp_path),
        decision_model=SlowModel({f"Record {pmid}": pmid / 100 for pmid in range(1, 11)}, clock),
        clock=lambda: clock[0],
    )
    service.create("delirium", "Does dexmedetomidine prevent delirium?", lease_seconds=60)
    service.seed_pmids("delirium", [str(pmid) for pmid in range(1, 11)], agent="planner")

    first = await service.next_batch("delirium", agent="a", kind="screen", limit=3)
    second = await service.next_batch("delirium", agent="b", kind="screen", limit=3)

    # Scoring took 1,000 s, longer than the 60 s lease: the lease runs from when it was taken.
    assert first["lease_expires_at"] == datetime.fromtimestamp(1_800_001_060, tz=timezone.utc).isoformat(
        timespec="seconds"
    )
    assert not set(_pmids(first)) & set(_pmids(second))


async def test_unscored_records_keep_their_place_after_scored_ones(tmp_path: Path) -> None:
    service = _ledger(tmp_path, ScriptedModel({"Record 7": 0.8}))

    batch = await service.next_batch("delirium", agent="a", kind="screen", limit=3)

    assert _pmids(batch) == ["7", "1", "2"]
    assert "model_priority" not in batch["items"][1]


# -- study design ------------------------------------------------------------------


def test_the_model_fills_only_designs_nothing_else_recognized() -> None:
    unknown = classify_study_design([], [], title="Remimazolam in practice", abstract="We describe our experience.")
    indexed = classify_study_design(["Randomized Controlled Trial"], [])

    filled = with_model_design(unknown, "observational", 0.81)

    assert filled.basis == BASIS_MODEL
    assert filled.model_derived and not filled.indexed and not filled.heuristic
    assert filled.display_label == "Observational Study [model]"
    assert filled.to_dict()["model_derived"] is True
    assert with_model_design(indexed, "review", 0.99) is indexed
    assert with_model_design(unknown, "astrology", 0.99) is unknown
    assert "model_derived" not in indexed.to_dict()
    assert set(MODEL_FAMILY_DESCRIPTIONS) == set(MODEL_FAMILY_LABELS)


def _event(pmid: str, title: str, publication_types: list[str]) -> TimelineEvent:
    return TimelineEvent(
        pmid=pmid,
        year=2020,
        title=title,
        milestone_type=MilestoneType.OTHER,
        milestone_label="Publication",
        metadata={"publication_types": publication_types, "abstract": "We describe our experience."},
    )


async def test_chronicle_asks_only_about_unclassified_records(tmp_path: Path) -> None:
    model = ScriptedModel(
        {"Unclassified A": ("observational", 0.95), "Unclassified B": ("review", 0.85)}, points=(POINT_STUDY_DESIGN,)
    )
    service = ChronicleService(evidence_provider=None, store=None, decision_model=model)  # type: ignore[arg-type]
    timeline = ResearchTimeline(
        topic="remimazolam",
        events=[
            _event("1", "Indexed trial", ["Randomized Controlled Trial"]),
            _event("2", "Unclassified A", []),
            _event("3", "Unclassified B", []),
        ],
    )

    updated, summary = await service._with_model_study_designs(timeline, "chronicle-1")

    assert model.asked == ["Unclassified A", "Unclassified B"]
    assert summary is not None
    assert {key: summary[key] for key in ("asked", "answered", "filled")} == {"asked": 2, "answered": 2, "filled": 1}
    # Below the measured default threshold an answer leaves the design unknown.
    assert summary["min_probability"] == MODEL_DESIGN_MIN_PROBABILITY == 0.9
    assert updated.events[1].metadata[MODEL_STUDY_DESIGN_KEY] == {"family": "observational", "probability": 0.95}
    assert MODEL_STUDY_DESIGN_KEY not in updated.events[2].metadata
    assert MODEL_STUDY_DESIGN_KEY not in timeline.events[1].metadata
    design = _study_design_for(updated.events[1])
    assert design.display_label == "Observational Study [model]"
    assert _entry_label(updated.events[1], design) == ("Observational Study [model]", "study_design:decision_model")
    assert _study_design_for(updated.events[0]).indexed


async def test_design_threshold_is_configurable_and_validated() -> None:
    model = ScriptedModel({"Unclassified B": ("review", 0.85)}, points=(POINT_STUDY_DESIGN,))
    service = ChronicleService(
        evidence_provider=None,  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        decision_model=model,
        model_design_min_probability=0.8,
    )
    timeline = ResearchTimeline(topic="remimazolam", events=[_event("3", "Unclassified B", [])])

    updated, summary = await service._with_model_study_designs(timeline, "chronicle-1")

    assert summary is not None and summary["filled"] == 1
    assert updated.events[0].metadata[MODEL_STUDY_DESIGN_KEY]["family"] == "review"
    with pytest.raises(ValueError, match="model_design_min_probability"):
        ChronicleService(evidence_provider=None, store=None, model_design_min_probability=0)  # type: ignore[arg-type]


async def test_chronicle_without_a_model_is_unchanged() -> None:
    service = ChronicleService(evidence_provider=None, store=None)  # type: ignore[arg-type]
    timeline = ResearchTimeline(topic="remimazolam", events=[_event("2", "Unclassified A", [])])

    assert await service._with_model_study_designs(timeline, "chronicle-1") == (timeline, None)
