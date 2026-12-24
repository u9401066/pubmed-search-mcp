"""Plain questions lose their phrasing, never a word of their topic; written syntax is left alone."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from pubmed_search.application.search.question_wording import plain_question, reword_question
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
from pubmed_search.shared.source_contracts import SourceAdapterResult

from .test_hybrid_search import _article, _enhancer

DELIRIUM = "intraoperative dexmedetomidine placebo postoperative delirium non-cardiac surgery adults"


@pytest.mark.parametrize(
    ("question", "topic"),
    [
        ("birth control effect on weight", "birth control on weight"),
        ("do perioperative beta blockers reduce mortality", "perioperative beta blockers mortality"),
        ("infection control effectiveness in hospitals", "infection control in hospitals"),
        ("effect of exercise on postoperative pain", "exercise on postoperative pain"),
        ("suicide prevention in older adults", "suicide prevention in older"),
        ("harm reduction programs for patients", "harm reduction programs"),
        ("side effects of metformin in adults", "side effects of metformin"),
        ("vitamin A versus placebo for measles", "vitamin A for measles"),
        ("trial of labor in obese patients", "trial of labor in obese"),
        (DELIRIUM, "intraoperative dexmedetomidine postoperative delirium (non-cardiac OR noncardiac) surgery"),
    ],
)
def test_phrasing_goes_and_every_topic_word_stays(question: str, topic: str) -> None:
    wording = reword_question(question)
    assert wording is not None and wording.topic == topic


def test_surgical_timing_is_dropped_only_while_surgery_is_still_named() -> None:
    named = reword_question(DELIRIUM)
    assert named is not None and named.wider == "dexmedetomidine delirium (non-cardiac OR noncardiac) surgery"
    unnamed = reword_question("do perioperative beta blockers reduce mortality")
    assert unnamed is not None and unnamed.wider is None


@pytest.mark.parametrize(
    "query",
    [
        "dexmedetomidine[tiab] AND delirium[tiab]",
        '"postoperative delirium" placebo adults',
        "delirium AND placebo",
        "remimazolam sedation",
        "heart failure with reduced ejection fraction",
        "patient safety culture in hospitals",
        "placebo effect in chronic pain",
        "reporting quality of randomized controlled trials",
        "recruitment of older adults in clinical trials",
        "placebo versus adults",  # no topic left
    ],
)
def test_queries_without_question_phrasing_are_not_rewritten(query: str) -> None:
    assert reword_question(query) is None


async def _search(
    query: str, matches: int, limit: int = 10, **arguments: Any
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    """Run ``query`` against a PubMed holding ``matches`` records for it and 50 for any other query."""
    calls: list[tuple[str, dict[str, Any]]] = []

    async def pubmed(text: str, wanted: int, _min: Any, _max: Any, options: dict[str, Any]) -> SourceAdapterResult[Any]:
        calls.append((text, dict(options)))
        first, count = (1, matches) if text == plain_question(query) else (1_000 * len(calls), 50)
        items = [_article(str(first + index), "pubmed") for index in range(min(count, wanted))]
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=items,
            total_count=count,
            metadata={"total_available": count, "query_executed": True, "physical_query": text},
        )

    reply = await run_unified_search(
        searcher=AsyncMock(),
        query=query,
        sources="pubmed",
        limit=limit,
        output_format="json",
        enhancer_factory=_enhancer,
        search_functions={"pubmed": pubmed},
        **arguments,
    )
    return calls, json.loads(reply)


@pytest.mark.parametrize("query", ["birth control effect on weight", "do perioperative beta blockers reduce mortality"])
async def test_a_question_whose_own_query_fills_the_page_runs_as_written(query: str) -> None:
    calls, _reply = await _search(query, matches=227)
    assert [text for text, _options in calls] == [plain_question(query)]


async def test_rewordings_fill_open_slots_and_mark_their_records() -> None:
    query = "do perioperative beta blockers reduce mortality"
    calls, reply = await _search(query, matches=4)
    assert calls[1][0] == "perioperative beta blockers mortality AND randomized controlled trial[pt]"
    broadened = [bool(article["retrieval"]["broadened"]) for article in reply["articles"]]
    assert broadened == [False] * 4 + [True] * 6


async def test_a_question_that_names_trials_also_runs_among_trials() -> None:
    calls, _reply = await _search("remimazolam versus placebo for sedation", matches=40)
    assert [text for text, _options in calls] == [
        "remimazolam versus placebo for sedation",
        "remimazolam for sedation AND randomized controlled trial[pt]",
        "remimazolam for sedation",  # counted, because the whole question matched few records
    ]


async def test_the_shown_count_is_the_records_listed_not_every_record_fetched() -> None:
    calls, reply = await _search("remimazolam versus placebo for sedation", matches=40, limit=20)
    assert len(calls) > 1
    assert reply["completeness"]["total"] == 40
    assert reply["completeness"]["returned"] == len(reply["articles"]) == 20


@pytest.mark.parametrize(
    ("arguments", "counted"), [({"options": "no_relax"}, []), ({"ranking": "impact"}, ["remimazolam for sedation"])]
)
async def test_no_relax_and_citation_ranking_keep_the_page_to_the_query_itself(
    arguments: dict[str, Any], counted: list[str]
) -> None:
    query = "remimazolam versus placebo for sedation"
    calls, reply = await _search(query, matches=40, **arguments)
    assert [text for text, _options in calls] == [query, *counted]
    assert {article["retrieval"]["strategy"] for article in reply["articles"]} == {"original"}


async def test_a_question_that_matches_few_records_names_the_shorter_query_and_its_count() -> None:
    query = "remimazolam versus placebo for sedation"
    _calls, reply = await _search(query, matches=28)
    note = reply["narrow_query"]
    assert "left 28 records" in note and note.endswith("matches 50: remimazolam for sedation")
    _calls, filtered = await _search(query, matches=28, filters="year:2021-2025")
    assert "matches 50 with the same filters: " in filtered["narrow_query"]
    _calls, filled = await _search(query, matches=227)
    assert "narrow_query" not in filled


async def test_no_relax_leaves_open_slots_open() -> None:
    query = "remimazolam versus placebo for sedation"
    calls, reply = await _search(query, matches=4, options="no_relax")
    assert [text for text, _options in calls] == [query] and len(reply["articles"]) == 4


@pytest.mark.parametrize(
    ("question", "exact", "topic"),
    [
        (
            "What is the efficacy of acupuncture for chronic low back pain?",
            "efficacy of acupuncture for chronic low back pain",
            "acupuncture for chronic low back pain",
        ),
        ("What is the best treatment for plantar fasciitis?", "best treatment for plantar fasciitis", None),
        (
            "What is the effect of SGLT2 inhibitors on mortality in heart failure?",
            "effect of SGLT2 inhibitors on mortality in heart failure",
            "SGLT2 inhibitors on mortality in heart failure",
        ),
        ("Does metformin reduce cancer risk?", "metformin reduce cancer risk", "metformin cancer risk"),
        ("How is polycystic ovary syndrome diagnosed?", "polycystic ovary syndrome diagnosed", None),
        ("How common is delirium after cardiac surgery?", "delirium after cardiac surgery", "delirium cardiac surgery"),
        ("How long COVID affects cognition", "long COVID affects cognition", "long COVID cognition"),
        ("What is the quality of life after stroke?", "quality of life after stroke", "quality of life stroke"),
        (
            "Which patients benefit from cochlear implants?",
            "patients benefit from cochlear implants",
            "benefit from cochlear implants",
        ),
        (
            "What happens to bone density after bariatric surgery?",
            "happens to bone density after bariatric surgery",
            "bone density bariatric surgery",
        ),
        ("Why do some patients not respond to antidepressants?", "patients respond to antidepressants", None),
        ("What\u2019s the best treatment for tinnitus?", "best treatment for tinnitus", "treatment for tinnitus"),
        ("WHAT IS THE EFFECT OF STATINS ON DEMENTIA?", "effect of statins on dementia", "statins on dementia"),
        (
            "What does the evidence say about cupping therapy?",
            "evidence say about cupping therapy",
            "cupping therapy",
        ),
        (
            "What percentage of pregnant women get gestational diabetes?",
            "percentage of pregnant women get gestational diabetes",
            "pregnant women gestational diabetes",
        ),
        # No question: a "not" after an auxiliary is wording, any other excludes.
        ("asthma patients who do not respond to steroids", "asthma patients respond to steroids", None),
        ('patients who are not "lost to follow-up"', 'patients not "lost to follow-up"', None),
        ("asthma but not copd", "asthma but not copd", None),
        ("COVID-19 AND DIABETES", "COVID-19 AND DIABETES", None),
        # No question: a name or a topic that starts like one.
        ("Will Rogers phenomenon", "Will Rogers phenomenon", None),
        ("WHO surgical safety checklist", "WHO surgical safety checklist", None),
        ("quality of life", "quality of life", None),
    ],
)
def test_question_openings_leave_the_query_pubmed_runs(question: str, exact: str, topic: str | None) -> None:
    assert plain_question(question) == exact == plain_question(exact)
    if topic:
        wording = reword_question(question)
        assert wording is not None and wording.topic == topic
