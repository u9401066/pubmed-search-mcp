"""Local study-design classifier: indexed records of the population teach the records nothing else classified.

Measurements behind the thresholds are in the 0.17.0 addendum of
``docs/reports/decision_model_difference_2026-12-09.md``. These tests pin the
contract: the cascade order (indexing, text patterns, this classifier, the
optional model), abstention when training is too small or uncertain, the
``[learned]`` marker, and the recorded decision.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from pubmed_search.application.chronicle.assembler import (
    LEARNED_STUDY_DESIGN_KEY,
    MODEL_STUDY_DESIGN_KEY,
    _entry_label,
    _study_design_for,
)
from pubmed_search.application.chronicle.service import DESIGN_TRAINING_SAMPLE, ChronicleService
from pubmed_search.application.deciders.study_design import (
    MIN_MARGIN,
    MIN_TRAINING_RECORDS,
    POLICY_VERSION,
    predict_designs,
)
from pubmed_search.application.decision_model import (
    POINT_STUDY_DESIGN,
    DecisionAnswer,
    DecisionModelInfo,
    DecisionQuestion,
)
from pubmed_search.domain.entities.timeline import MilestoneType, ResearchTimeline, TimelineEvent
from pubmed_search.domain.services.study_design import (
    BASIS_LEARNED,
    classify_study_design,
    with_learned_design,
)
from pubmed_search.domain.value_objects.domain_events import DECISION_POLICY_APPLIED
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.shared.exceptions import NetworkError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

# Invented vocabularies, so the text heuristic recognizes none of them and only the classifier can.
TRIAL_WORDS = ["zorvex", "kalden", "brimmet", "tolvar", "quensit"]
CASE_WORDS = ["fennick", "marlow", "dussel", "pratch", "wellum"]
TRIAL_TEXT = "zorvex kalden brimmet tolvar"
CASE_TEXT = "fennick marlow dussel pratch"
MIXED_TEXT = "zorvex kalden fennick marlow"


def _text(words: list[str], index: int) -> str:
    return " ".join(words[(index + offset) % len(words)] for offset in range(4))


def _training(per_family: int) -> list[tuple[str, str]]:
    return [(_text(TRIAL_WORDS, i), "trial") for i in range(per_family)] + [
        (_text(CASE_WORDS, i), "case_report") for i in range(per_family)
    ]


def test_the_vocabularies_are_invisible_to_the_text_heuristic() -> None:
    for text in (TRIAL_TEXT, CASE_TEXT, MIXED_TEXT):
        assert not classify_study_design([], [], title=text, abstract=text).classified


def test_a_clear_record_is_named_and_an_ambiguous_one_is_left_alone() -> None:
    result = predict_designs(_training(60), {"1": TRIAL_TEXT, "2": CASE_TEXT, "3": MIXED_TEXT})

    assert {pmid: item.family for pmid, item in result.predictions.items()} == {"1": "trial", "2": "case_report"}
    assert all(item.margin >= MIN_MARGIN for item in result.predictions.values())
    assert result.describe() == {
        "policy": POLICY_VERSION,
        "trained_on": 120,
        "families": {"case_report": 60, "trial": 60},
        "asked": 3,
        "filled": 2,
        "min_margin": MIN_MARGIN,
    }


def test_too_few_indexed_records_means_no_prediction() -> None:
    result = predict_designs(_training(MIN_TRAINING_RECORDS // 2 - 1), {"1": TRIAL_TEXT})

    assert result.predictions == {}
    assert result.abstained is not None and str(MIN_TRAINING_RECORDS) in result.abstained


def test_one_family_cannot_be_told_apart_from_nothing() -> None:
    result = predict_designs([(_text(TRIAL_WORDS, i), "trial") for i in range(120)], {"1": TRIAL_TEXT})

    assert result.predictions == {}
    assert result.abstained is not None


def test_the_same_population_gives_the_same_predictions() -> None:
    first = predict_designs(_training(60), {"1": TRIAL_TEXT, "2": CASE_TEXT})
    second = predict_designs(_training(60), {"1": TRIAL_TEXT, "2": CASE_TEXT})
    assert first == second


def test_a_learned_label_is_marked_and_never_overrides_indexing() -> None:
    unknown = classify_study_design([])
    indexed = classify_study_design(["Randomized Controlled Trial"])

    learned = with_learned_design(unknown, "trial", 0.42)

    assert learned.basis == BASIS_LEARNED
    assert learned.learned and not learned.model_derived and not learned.indexed
    assert learned.display_label == "Clinical Trial [learned]"
    assert learned.matched == ("margin=0.42",)
    assert learned.to_dict()["learned"] is True
    assert with_learned_design(indexed, "case_report", 0.9) is indexed
    assert with_learned_design(unknown, "astrology", 0.9) is unknown


# -- in a chronicle build ------------------------------------------------------


def _event(pmid: str, text: str, publication_types: list[str]) -> TimelineEvent:
    return TimelineEvent(
        pmid=pmid,
        year=2024,
        title=text,
        milestone_type=MilestoneType.OTHER,
        milestone_label="Publication",
        metadata={"publication_types": publication_types, "abstract": text},
    )


POPULATION = [str(1000 + index) for index in range(120)]


class PopulationRecords:
    """Indexed population records: even PMIDs are trials, odd ones case reports."""

    def __init__(self, *, fail: bool = False) -> None:
        self.asked: list[str] = []
        self.fail = fail

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        self.asked += id_list
        if self.fail:
            raise NetworkError("PubMed unavailable")
        rows = []
        for pmid in id_list:
            trial = int(pmid) % 2 == 0
            text = _text(TRIAL_WORDS if trial else CASE_WORDS, int(pmid))
            rows.append(
                {
                    "pmid": pmid,
                    "title": text,
                    "abstract": text,
                    "publication_types": ["Randomized Controlled Trial"] if trial else ["Case Reports"],
                }
            )
        return rows


def _timeline() -> ResearchTimeline:
    return ResearchTimeline(
        topic="zorvex",
        events=[
            _event("1", "Indexed trial", ["Randomized Controlled Trial"]),
            _event("2", TRIAL_TEXT, []),
            _event("3", MIXED_TEXT, []),
        ],
    )


class DesignModel:
    """A decision model that names every record it is asked about as a review."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def enabled_for(self, point: str) -> bool:
        return point == POINT_STUDY_DESIGN

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        self.asked += [str(state["title"]) for state in states]
        key = questions[0].key
        answer = DecisionAnswer(key=key, kind="choice", value="review", probability=0.95)
        return DecisionModelInfo(provider="test", model="design"), [{key: answer} for _ in states]


async def test_the_classifier_fills_before_the_model_and_is_recorded(tmp_path: Path) -> None:
    records, model = PopulationRecords(), DesignModel()
    log = SQLiteEventLog(tmp_path)
    appended_on: list[int] = []

    class OffLoopLog:
        def append(self, events: Any) -> Any:
            appended_on.append(threading.get_ident())
            return log.append(events)

        def read(self, **kwargs: Any) -> Any:
            return log.read(**kwargs)

    service = ChronicleService(
        evidence_provider=None,  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        events=OffLoopLog(),
        decision_model=model,
        design_records=records,
    )

    learned, summary = await service._with_learned_study_designs(_timeline(), POPULATION, "chronicle-1")
    assert appended_on and threading.get_ident() not in appended_on  # the policy event is written off the loop
    final, model_summary = await service._with_model_study_designs(learned, "chronicle-1")

    assert summary is not None
    assert {key: summary[key] for key in ("trained_on", "asked", "filled")} == {
        "trained_on": 121,
        "asked": 2,
        "filled": 1,
    }
    assert len(records.asked) == min(DESIGN_TRAINING_SAMPLE, len(POPULATION))
    assert learned.events[1].metadata[LEARNED_STUDY_DESIGN_KEY]["family"] == "trial"
    assert LEARNED_STUDY_DESIGN_KEY not in learned.events[2].metadata
    design = _study_design_for(final.events[1])
    assert design.display_label == "Clinical Trial [learned]"
    assert _entry_label(final.events[1], design) == ("Clinical Trial [learned]", "study_design:local_classifier")
    # The model is asked only about what the classifier left.
    assert model.asked == [MIXED_TEXT]
    assert model_summary is not None and model_summary["asked"] == 1
    assert MODEL_STUDY_DESIGN_KEY in final.events[2].metadata
    assert _study_design_for(final.events[2]).display_label == "Review [model]"
    (event,) = SQLiteEventLog(tmp_path).read(types=[DECISION_POLICY_APPLIED])
    assert event.event.subject == "chronicle:chronicle-1"
    assert event.event.data["point"] == POINT_STUDY_DESIGN
    assert event.event.data["predictions"] == {
        "2": {"family": "trial", "margin": event.event.data["predictions"]["2"]["margin"]}
    }


async def test_without_population_records_a_small_timeline_abstains(tmp_path: Path) -> None:
    service = ChronicleService(evidence_provider=None, store=None)  # type: ignore[arg-type]

    unchanged, summary = await service._with_learned_study_designs(_timeline(), POPULATION, "chronicle-1")

    assert summary is not None and summary["filled"] == 0 and "abstained" in summary
    assert all(LEARNED_STUDY_DESIGN_KEY not in event.metadata for event in unchanged.events)


async def test_a_failed_training_fetch_does_not_fail_the_build() -> None:
    service = ChronicleService(evidence_provider=None, store=None, design_records=PopulationRecords(fail=True))  # type: ignore[arg-type]

    _, summary = await service._with_learned_study_designs(_timeline(), POPULATION, "chronicle-1")

    assert summary is not None and summary["filled"] == 0


async def test_the_classifier_can_be_switched_off() -> None:
    service = ChronicleService(
        evidence_provider=None,  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        design_records=PopulationRecords(),
        design_classifier=False,
    )
    timeline = _timeline()

    assert await service._with_learned_study_designs(timeline, POPULATION, "chronicle-1") == (timeline, None)


def test_policies_name_the_cascade_and_what_this_configuration_runs() -> None:
    from pubmed_search.application.deciders.policies import STUDY_DESIGN_POLICY, effective_policies
    from pubmed_search.shared.settings import AppSettings

    assert [decider.name for decider in STUDY_DESIGN_POLICY.deciders] == [
        "pubmed_indexing",
        "text_heuristic",
        "learned",
        "model",
    ]
    settings = AppSettings.model_validate(
        {
            "PUBMED_DESIGN_CLASSIFIER": "false",
            "PUBMED_SCREENING_DECIDERS": "lexical",
            "PUBMED_DECISION_MODEL_URL": "http://127.0.0.1:8000",
            "PUBMED_DECISION_MODEL_POINTS": "screening_priority,study_design",
        }
    )
    screening, design = effective_policies(settings)
    assert screening["version"] != design["version"] == POLICY_VERSION
    assert {d["name"]: d["enabled"] for d in screening["deciders"]} == {
        "lexical": True,
        "model": True,
        "learned": False,
    }
    assert {d["name"]: d["enabled"] for d in design["deciders"]} == {
        "pubmed_indexing": True,
        "text_heuristic": True,
        "learned": False,
        "model": True,
    }
