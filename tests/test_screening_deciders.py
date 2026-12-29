"""Local screening deciders: BM25 until the ledger's own decisions can train a classifier.

The policy and its measurements are in
``docs/reports/decision_model_difference_2026-12-09.md`` (0.17.0 addendum). These
tests pin the observable contract: what orders the queue at each stage, that
nothing is ever removed, that the order is reproducible and recorded, and that
the decision model is no longer asked once the learner can rank.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from pubmed_search.application.deciders import screening
from pubmed_search.application.deciders.screening import (
    LEARNED,
    LEXICAL,
    MODEL,
    POLICY_VERSION,
    ScreeningDeciders,
    rank_screening,
)
from pubmed_search.application.deciders.text_models import (
    bm25_scores,
    fit_logistic,
    mean_rank,
    predict_logistic,
    tfidf_matrix,
    tokenize,
)
from pubmed_search.application.decision_model import (
    POINT_SCREENING_PRIORITY,
    DecisionAnswer,
    DecisionModelInfo,
    DecisionQuestion,
)
from pubmed_search.application.evidence_ledger import EvidenceLedgerService
from pubmed_search.application.evidence_ledger import service as ledger_service
from pubmed_search.domain.value_objects.domain_events import DECISION_POLICY_APPLIED
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from pubmed_search.shared.settings import AppSettings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

# -- text models ---------------------------------------------------------------


def test_tokens_drop_function_words_and_single_characters() -> None:
    assert tokenize("The effect of a Dexmedetomidine infusion on ICU delirium, 2 x") == [
        "effect",
        "dexmedetomidine",
        "infusion",
        "icu",
        "delirium",
    ]


def test_bm25_prefers_documents_with_rare_query_terms() -> None:
    documents = [tokenize(text) for text in ("delirium after surgery", "pain after surgery", "surgery outcomes")]
    scores = bm25_scores(documents, tokenize("postoperative delirium"))
    assert scores[0] > 0
    assert scores[1] == scores[2] == 0


def test_a_classifier_learns_which_words_mark_an_include() -> None:
    texts = [
        "dexmedetomidine delirium randomized trial",
        "dexmedetomidine delirium prevention trial",
        "hip fracture registry costs",
        "hip fracture registry outcomes",
        "dexmedetomidine delirium elderly trial",
        "hip fracture registry mortality",
    ]
    matrix = tfidf_matrix([tokenize(text) for text in texts])
    model = fit_logistic(matrix.take(range(4)), [1, 1, 0, 0])
    unseen = predict_logistic(matrix.take([4, 5]), model)
    assert unseen[0] > 0.5 > unseen[1]


def test_mean_rank_breaks_no_ties_it_cannot_see() -> None:
    # Lower is better: the first item is best on both lists.
    fused = mean_rank([3.0, 2.0, 1.0], [5.0, 1.0, 0.0])
    assert fused[0] < fused[1] < fused[2]


# -- policy --------------------------------------------------------------------

TEXTS = {
    "1": "hip fracture registry costs",
    "2": "dexmedetomidine for delirium after cardiac surgery: a randomized trial",
    "3": "anaesthesia workforce survey",
    "4": "dexmedetomidine sedation and delirium in ventilated adults",
    "5": "hip fracture registry outcomes",
}


def test_priors_rank_by_the_question_until_both_decisions_exist() -> None:
    ranking = rank_screening(TEXTS, ["1", "2", "3", "4", "5"], {}, "dexmedetomidine delirium", ScreeningDeciders())
    assert ranking is not None
    assert ranking.basis == "priors"
    assert ranking.deciders == [LEXICAL]
    assert set(ranking.order[:2]) == {"2", "4"}
    assert sorted(ranking.order) == ["1", "2", "3", "4", "5"]  # order only, nothing removed


def test_the_learner_takes_over_once_an_include_and_an_exclude_exist() -> None:
    texts = {**TEXTS, "6": "registry of hip fracture surgery", "7": "dexmedetomidine delirium meta-analysis"}
    ranking = rank_screening(texts, ["1", "3", "5", "4"], {"2": 1, "6": 0}, "unrelated words", ScreeningDeciders())
    assert ranking is not None
    assert ranking.basis == LEARNED
    assert ranking.deciders == [LEARNED]
    assert ranking.labels == {"include": 1, "exclude": 1}
    assert ranking.order[0] == "4"
    assert ranking.describe(open_count=4)["policy"] == POLICY_VERSION


def test_one_kind_of_decision_is_not_enough_to_learn() -> None:
    ranking = rank_screening(TEXTS, ["1", "3", "4"], {"2": 1}, "dexmedetomidine delirium", ScreeningDeciders())
    assert ranking is not None
    assert ranking.basis == "priors"


def test_model_scores_join_the_prior_and_unscored_records_follow() -> None:
    ranking = rank_screening(
        TEXTS,
        ["1", "3", "5"],
        {},
        "no overlap at all",
        ScreeningDeciders(lexical=False, learned=False),
        model_scores={"5": 0.9, "3": 0.2},
    )
    assert ranking is not None
    assert ranking.deciders == [MODEL]
    assert ranking.order == ["5", "3", "1"]


def test_nothing_applies_without_deciders_or_signal() -> None:
    assert rank_screening(TEXTS, ["1", "3"], {}, "zebra", ScreeningDeciders()) is None
    assert rank_screening(TEXTS, ["1", "2"], {}, "delirium", ScreeningDeciders.parse("off")) is None
    assert rank_screening(TEXTS, [], {}, "delirium", ScreeningDeciders()) is None


def test_the_same_state_gives_the_same_order() -> None:
    args = (TEXTS, ["1", "3", "5", "4"], {"2": 1, "1": 0}, "q", ScreeningDeciders())
    first, second = rank_screening(*args), rank_screening(*args)
    assert first is not None and second is not None
    assert first.order == second.order


@pytest.mark.parametrize(
    ("value", "expected"),
    [("lexical,learned", [LEXICAL, LEARNED]), ("learned", [LEARNED]), ("Lexical", [LEXICAL]), ("off", []), ("", [])],
)
def test_deciders_are_configurable(value: str, expected: list[str]) -> None:
    assert ScreeningDeciders.parse(value).names == expected


def test_unknown_deciders_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown screening deciders"):
        ScreeningDeciders.parse("lexical,oracle")
    with pytest.raises(ValueError, match="PUBMED_SCREENING_DECIDERS"):
        AppSettings.model_validate({"PUBMED_SCREENING_DECIDERS": "oracle"})
    assert AppSettings.model_validate({"PUBMED_SCREENING_DECIDERS": " OFF "}).screening_deciders == "off"
    assert AppSettings.model_validate({}).screening_deciders == "lexical,learned"


# -- in the evidence ledger ----------------------------------------------------

LEDGER_TEXTS = {
    "11": ("Registry of hip fracture costs", "Costs in a national registry."),
    "12": ("Workforce survey of anaesthetists", "A survey."),
    "13": ("Dexmedetomidine and delirium after cardiac surgery", "Randomized trial of dexmedetomidine; delirium."),
    "14": ("Hip fracture registry outcomes", "Registry outcomes."),
    "15": ("Dexmedetomidine sedation and delirium in ventilated adults", "Trial; delirium incidence."),
    "16": ("Hip fracture registry mortality", "Registry mortality in a cohort."),
    "17": ("Delirium prevention with dexmedetomidine in the elderly", "Dexmedetomidine reduced delirium."),
    "18": ("Hip fracture registry readmission", "Registry readmissions."),
}


class TextRecords:
    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        return [
            {"pmid": pmid, "title": LEDGER_TEXTS[pmid][0], "abstract": LEDGER_TEXTS[pmid][1]}
            for pmid in id_list
            if pmid in LEDGER_TEXTS
        ]


def _ledger(tmp_path: Path, *, deciders: str = "lexical,learned", model: Any = None) -> EvidenceLedgerService:
    service = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path),
        TextRecords(),
        events=SQLiteEventLog(tmp_path),
        decision_model=model,
        screening_deciders=ScreeningDeciders.parse(deciders),
    )
    service.create("dex", "Does dexmedetomidine prevent delirium?")
    service.seed_pmids("dex", list(LEDGER_TEXTS), agent="planner")
    return service


def _pmids(batch: dict[str, Any]) -> list[str]:
    return [item["pmid"] for item in batch["items"]]


async def test_the_question_orders_a_fresh_queue(tmp_path: Path) -> None:
    batch = await _ledger(tmp_path).next_batch("dex", agent="a", kind="screen", limit=3)

    assert set(_pmids(batch)) == {"13", "15", "17"}
    assert [item["priority_rank"] for item in batch["items"]] == [1, 2, 3]
    assert batch["prioritized_by"]["basis"] == "priors"
    assert batch["prioritized_by"]["deciders"] == [LEXICAL]
    assert batch["prioritized_by"]["open"] == 8
    assert "nothing was excluded" in batch["prioritized_by"]["note"]
    assert all("model_priority" not in item for item in batch["items"])


async def test_decisions_retrain_the_order(tmp_path: Path) -> None:
    service = _ledger(tmp_path)
    await service.record(
        "dex",
        agent="a",
        dispositions=[
            {"pmid": "13", "decision": "include", "reason": "trial"},
            {"pmid": "11", "decision": "exclude", "reason": "registry"},
        ],
    )
    batch = await service.next_batch("dex", agent="a", kind="screen", limit=2)

    assert batch["prioritized_by"]["basis"] == LEARNED
    assert batch["prioritized_by"]["labels"] == {"include": 1, "exclude": 1}
    assert set(_pmids(batch)) == {"15", "17"}
    events = SQLiteEventLog(tmp_path).read(types=[DECISION_POLICY_APPLIED])
    assert [event.event.data["basis"] for event in events] == [LEARNED]
    assert events[0].event.subject == "ledger:dex"
    assert events[0].event.data["point"] == POINT_SCREENING_PRIORITY
    assert events[0].event.data["head"][:2] == _pmids(batch)


async def test_batches_reuse_the_prepared_texts_while_the_queue_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two agents, so leases hide records in turn, and more open records than are ranked at once.
    topics = ("dexmedetomidine delirium trial", "hip fracture registry")
    texts = {str(pmid): (f"{topics[pmid % 2]} group{pmid % 7}", "") for pmid in range(100, 160)}
    monkeypatch.setattr(sys.modules[__name__], "LEDGER_TEXTS", texts)
    monkeypatch.setattr(ledger_service, "SCREENING_RANK_LIMIT", 20)
    monkeypatch.setattr(ledger_service, "SCREENING_TRAIN_LIMIT", 40)
    monkeypatch.setattr(ledger_service, "SCREENING_TEXT_BLOCK", 30)
    prepared: list[int] = []
    prepare = screening.tfidf_matrix

    def counted(documents: Sequence[Sequence[str]]) -> Any:
        prepared.append(len(documents))
        return prepare(documents)

    screening._text_matrix.cache_clear()
    monkeypatch.setattr(screening, "tfidf_matrix", counted)
    service = _ledger(tmp_path)

    def decisions(pmids: list[str]) -> list[dict[str, str]]:
        return [
            {"pmid": pmid, "decision": "exclude" if int(pmid) % 2 else "include", "reason": "topic"} for pmid in pmids
        ]

    await service.record("dex", agent="a", dispositions=decisions(["100", "101"]))
    held: dict[str, list[str]] = {}
    for _ in range(6):
        for agent in ("a", "b"):
            if held.get(agent):
                await service.record("dex", agent=agent, dispositions=decisions(held[agent]))
            batch = await service.next_batch("dex", agent=agent, kind="screen", limit=2)
            assert batch["prioritized_by"]["basis"] == LEARNED
            assert batch["prioritized_by"]["ranked"] == 20
            held[agent] = _pmids(batch)
    assert prepared == [30, 60]


def test_the_learner_reads_whole_blocks_of_the_queue_unless_that_is_far_more_than_it_needs() -> None:
    state: Any = SimpleNamespace(records=[{"pmid": str(pmid)} for pmid in range(20_000)])
    assert len(ledger_service._learner_records(state, ["3", "998"])) == 1_000
    assert len(ledger_service._learner_records(state, ["3", "8999"])) == 9_000
    assert ledger_service._learner_records(state, ["9000", "3"]) == ["9000", "3"]


async def test_switching_the_deciders_off_keeps_insertion_order(tmp_path: Path) -> None:
    batch = await _ledger(tmp_path, deciders="off").next_batch("dex", agent="a", kind="screen", limit=3)

    assert _pmids(batch) == ["11", "12", "13"]
    assert "prioritized_by" not in batch
    assert SQLiteEventLog(tmp_path).read(types=[DECISION_POLICY_APPLIED]) == []


class CountingModel:
    """A decision model that scores every record 0.5 and counts what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def enabled_for(self, point: str) -> bool:
        return point == POINT_SCREENING_PRIORITY

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        self.asked += [str(state["title"]) for state in states]
        key = questions[0].key
        info = DecisionModelInfo(provider="test", model="counting", revision="1")
        return info, [{key: DecisionAnswer(key=key, kind="noul", probability=0.5)} for _ in states]


async def test_the_model_is_not_asked_once_the_learner_can_rank(tmp_path: Path) -> None:
    model = CountingModel()
    service = _ledger(tmp_path, model=model)
    first = await service.next_batch("dex", agent="a", kind="screen", limit=2)
    assert first["prioritized_by"]["deciders"] == [LEXICAL, MODEL]
    assert model.asked
    asked = len(model.asked)

    await service.record(
        "dex",
        agent="a",
        dispositions=[
            {"pmid": _pmids(first)[0], "decision": "include", "reason": "trial"},
            {"pmid": _pmids(first)[1], "decision": "exclude", "reason": "not relevant"},
        ],
    )
    second = await service.next_batch("dex", agent="a", kind="screen", limit=2)

    assert second["prioritized_by"]["basis"] == LEARNED
    assert len(model.asked) == asked
    assert all("model_priority" not in item for item in second["items"])


ONE_WORD_TITLES = {"21": "alpha", "22": "bravo", "23": "charlie", "24": "delta", "25": "echo"}


class OneWordRecords:
    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        return [{"pmid": pmid, "title": ONE_WORD_TITLES[pmid]} for pmid in id_list if pmid in ONE_WORD_TITLES]


class TitleModel(CountingModel):
    """Scores echo highest and charlie lowest."""

    SCORES: ClassVar[dict[str, float]] = {"charlie": 0.1, "delta": 0.5, "echo": 0.9}

    async def decide(
        self, states: Sequence[Mapping[str, Any]], questions: Sequence[DecisionQuestion]
    ) -> tuple[DecisionModelInfo, list[dict[str, DecisionAnswer]]]:
        self.asked += [str(state["title"]) for state in states]
        key = questions[0].key
        info = DecisionModelInfo(provider="test", model="titles", revision="1")
        return info, [
            {key: DecisionAnswer(key=key, kind="noul", probability=self.SCORES.get(str(state["title"]), 0.3))}
            for state in states
        ]


async def test_the_model_ranks_when_the_learner_has_no_shared_terms(tmp_path: Path) -> None:
    """PR #38 review: an include and an exclude with no repeated term made the
    learner abstain after the model had been skipped, so the queue fell back to
    insertion order."""
    model = TitleModel()
    service = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path),
        OneWordRecords(),
        events=SQLiteEventLog(tmp_path),
        decision_model=model,
        screening_deciders=ScreeningDeciders.parse("lexical,learned"),
    )
    service.create("words", "Does zulu work?")
    service.seed_pmids("words", list(ONE_WORD_TITLES), agent="planner")
    await service.record(
        "words",
        agent="a",
        dispositions=[
            {"pmid": "21", "decision": "include", "reason": "x"},
            {"pmid": "22", "decision": "exclude", "reason": "y"},
        ],
    )

    batch = await service.next_batch("words", agent="a", kind="screen", limit=1)

    assert sorted(model.asked) == ["charlie", "delta", "echo"]
    assert _pmids(batch) == ["25"]
    assert batch["prioritized_by"]["basis"] == "priors"
    assert batch["prioritized_by"]["deciders"] == [MODEL]
    assert batch["items"][0]["model_priority"] == {"score": 0.9}


async def test_prioritized_batches_report_the_stopping_rules_in_decision_order(tmp_path: Path) -> None:
    service = _ledger(tmp_path)
    first = await service.next_batch("dex", agent="a", kind="screen", limit=3)
    assert first["stopping"]["met"] == []
    assert first["stopping"]["screened"] == 0
    assert first["stopping"]["candidates"] == 8
    await service.record(
        "dex",
        agent="a",
        dispositions=[
            {"pmid": "13", "decision": "include", "reason": "trial"},
            {"pmid": "15", "decision": "include", "reason": "trial"},
            {"pmid": "11", "decision": "exclude", "reason": "registry"},
        ],
    )
    second = await service.next_batch("dex", agent="a", kind="screen", limit=3)
    assert second["stopping"]["screened"] == 3
    assert second["stopping"]["includes"] == 2
    assert second["stopping"]["since_last_include"] == 1
    assert second["stopping"]["unscreened"] == 5


async def test_the_last_batch_keeps_the_stopping_signal(tmp_path: Path) -> None:
    service = _ledger(tmp_path)
    for _ in range(2):
        batch = await service.next_batch("dex", agent="a", kind="screen", limit=3)
        dispositions = [{"pmid": item["pmid"], "decision": "exclude", "reason": "off topic"} for item in batch["items"]]
        dispositions[0]["decision"] = "include"
        await service.record("dex", agent="a", dispositions=dispositions)
    # Two records are left: they fit in one batch and need no sorting.
    last = await service.next_batch("dex", agent="a", kind="screen", limit=3)
    assert len(last["items"]) == 2
    assert "prioritized_by" not in last
    assert last["stopping"]["screened"] == 6
    assert "budget" in last["stopping"]["met"]


async def test_insertion_order_gets_no_stopping_signal(tmp_path: Path) -> None:
    batch = await _ledger(tmp_path, deciders="off").next_batch("dex", agent="a", kind="screen", limit=3)
    assert "prioritized_by" not in batch
    assert "stopping" not in batch


async def test_a_ledger_ranked_under_an_older_policy_opens_and_records_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decided = [
        {"pmid": "13", "decision": "include", "reason": "trial"},
        {"pmid": "11", "decision": "exclude", "reason": "registry"},
    ]
    service = _ledger(tmp_path)
    await service.record("dex", agent="a", dispositions=decided)
    with monkeypatch.context() as patch:
        patch.setattr("pubmed_search.application.evidence_ledger.service.POLICY_VERSION", "screening-priority/1")
        await service.next_batch("dex", agent="a", kind="screen", limit=2)

    events = SQLiteEventLog(tmp_path)
    reopened = EvidenceLedgerService(
        SQLiteEvidenceLedgerStore(tmp_path), TextRecords(), events=events, screening_deciders=ScreeningDeciders()
    )
    await reopened.record("dex", agent="a", dispositions=[{"pmid": "12", "decision": "exclude", "reason": "off topic"}])
    batch = await reopened.next_batch("dex", agent="a", kind="screen", limit=2)

    assert batch["prioritized_by"]["labels"] == {"include": 1, "exclude": 2}
    recorded = [event.event.data["policy"] for event in events.read(types=[DECISION_POLICY_APPLIED])]
    assert recorded == ["screening-priority/1", POLICY_VERSION]
    assert POLICY_VERSION != "screening-priority/1"
