"""Strict ClinicalTrials.gov adjunct provenance regressions for unified_search."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.query_analyzer import QueryAnalyzer
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.application.unified.clinical_trials import clinical_trials_limit, clinical_trials_search_text
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
from pubmed_search.shared.source_contracts import SourceAdapterResult


async def _empty_pubmed(*_args: Any, **_kwargs: Any) -> SourceAdapterResult[Any]:
    return SourceAdapterResult.empty(source="pubmed", operation="search")


async def _run(*, output_format: str, options: str, query: str = "remimazolam sedation") -> str:
    return await run_unified_search(
        searcher=AsyncMock(),
        query=query,
        sources="pubmed",
        output_format=output_format,
        options=options,
        analyzer_factory=QueryAnalyzer,
        search_functions={"pubmed": _empty_pubmed},
    )


def _page(*trials: dict[str, Any], total: int | None = None) -> SourceSearchPage[dict[str, Any]]:
    return SourceSearchPage(
        source="clinical_trials", items=list(trials), total=len(trials) if total is None else total, query="q"
    )


def _trial() -> dict[str, Any]:
    return {
        "nct_id": "NCT00000001",
        "title": "Remimazolam sedation trial",
        "status": "RECRUITING",
        "phase": "PHASE2",
        "conditions": ["Sedation"],
        "interventions": [{"type": "DRUG", "name": "Remimazolam"}],
        "enrollment": 40,
    }


@pytest.mark.asyncio
async def test_unrequested_and_confirmed_empty_adjunct_are_distinct_in_markdown() -> None:
    trials = AsyncMock(return_value=_page())
    with patch("pubmed_search.infrastructure.sources.clinical_trials.search_related_trials", trials):
        unrequested = await _run(
            output_format="markdown",
            options="shallow,no_relax,no_analysis,no_scores",
        )
        requested_empty = await _run(
            output_format="markdown",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
        )

    assert "ClinicalTrials.gov adjunct" not in unrequested
    assert "**ClinicalTrials.gov adjunct**: no registered trial matches the query" in requested_empty
    trials.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "sent"),
    [
        # Cut to five words these are invalid expressions and return HTTP 400.
        (
            "(remimazolam OR propofol) AND (sedation OR anesthesia)",
            "(remimazolam OR propofol) AND (sedation OR anesthesia)",
        ),
        (
            '"septic shock" AND (vasopressin OR norepinephrine)',
            '"septic shock" AND (vasopressin OR norepinephrine)',
        ),
        # Whole, this plain query matches no trial.
        (
            "remimazolam sedation in elderly patients undergoing colonoscopy versus propofol",
            "remimazolam sedation elderly colonoscopy propofol",
        ),
        # Brackets or quotes without an operator do not make a query Boolean.
        (
            "high-flow nasal oxygen versus noninvasive ventilation for respiratory failure (AHRF) in adults",
            "high-flow nasal oxygen noninvasive ventilation",
        ),
        (
            "acute respiratory failure (ARF) oxygen therapy in adults with pneumonia",
            "acute respiratory failure oxygen therapy",
        ),
        (
            "time in operating room (OR) and postoperative infection risk",
            "time operating room postoperative infection",
        ),
        (
            "effect of semaglutide (GLP-1 agonist) on cardiovascular outcomes in obesity",
            "semaglutide GLP-1 agonist cardiovascular outcomes",
        ),
        ("(heart failure) empagliflozin mortality", "heart failure empagliflozin mortality"),
        (
            '"atrial fibrillation" apixaban versus warfarin stroke prevention in elderly',
            '"atrial fibrillation" apixaban versus warfarin',
        ),
        # The five-word cut falls inside this phrase; half of it is HTTP 400.
        (
            'aspirin for the "primary prevention of cardiovascular disease" in older adults',
            'aspirin "primary prevention of cardiovascular disease"',
        ),
        ('5" incision wound healing', "5 incision wound healing"),
        # Brackets inside a word are part of the term.
        ("25(OH)D and falls", "25 OH D falls"),
        ("NAD(P)H oxidase inhibitor", "NAD P H oxidase inhibitor"),
        ("HER2((+)) AND trastuzumab", "HER2  AND trastuzumab"),
        ("low 25(OH)D and preeclampsia risk", "low 25 OH D preeclampsia risk"),
        ("serum 25(OH)D level and mortality", "serum 25 OH D level mortality"),
        ("1,25(OH)2D3 psoriasis", "1,25 OH 2D3 psoriasis"),
        ("Mg(OH)2 constipation", "Mg OH 2 constipation"),
        ("PD-(L)1 inhibitors in lung cancer", "PD- L 1 inhibitors lung cancer"),
        ("(25(OH)D level) falls", "25 OH D level falls"),
        ("vitamin D (25(OH)D) and falls", "vitamin D 25 OH D falls"),
        ("breast cancer (HER2)-positive trastuzumab", "breast cancer HER2 -positive trastuzumab"),
        ("acute respiratory failure (ARF), oxygen therapy", "acute respiratory failure oxygen therapy"),
        # The registry matches no trial for a bracketed sign.
        ("HER2(+) breast cancer trastuzumab", "HER2 breast cancer trastuzumab"),
        ("HR(+)/HER2(-) breast cancer palbociclib", "HR /HER2 breast cancer palbociclib"),
        ("CD8(+) T cell melanoma", "CD8 T cell melanoma"),
        ("(-)-epicatechin blood pressure", "-epicatechin blood pressure"),
        ("S(+)-ketamine depression", "S -ketamine depression"),
        ("(\u00b1)-MDMA PTSD", "-MDMA PTSD"),
        ("HER2(+) AND trastuzumab", "HER2  AND trastuzumab"),
        # "(OR)" is an abbreviation wherever it stands; sent as it is, it is HTTP 400.
        ("operating room (OR)-based simulation training", "operating room -based simulation training"),
        ("operating room (OR)/ICU handoff", "operating room /ICU handoff"),
        ("(operating room (OR)) noise reduction", "operating room noise reduction"),
        ("operating room(OR) noise reduction", "operating room noise reduction"),
    ],
)
async def test_only_queries_without_an_operator_are_shortened(query: str, sent: str) -> None:
    trials = AsyncMock(return_value=_page())
    with patch("pubmed_search.infrastructure.sources.clinical_trials.search_related_trials", trials):
        await _run(
            output_format="json",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
            query=query,
        )

    assert trials.await_args is not None
    assert trials.await_args.args[0] == sent


@pytest.mark.asyncio
async def test_requested_structured_adjunct_returns_trials_and_complete_coverage() -> None:
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new=AsyncMock(return_value=_page(_trial())),
    ):
        payload = json.loads(
            await _run(
                output_format="json",
                options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
            )
        )

    adjunct = payload["clinical_trials"]
    assert adjunct["trials"][0]["nct_id"] == "NCT00000001"
    assert adjunct["coverage"]["status"] == "complete"
    assert adjunct["coverage"]["returned"] == 1
    assert adjunct["coverage"]["complete"] is True
    assert adjunct["coverage"]["error"] is None


@pytest.mark.asyncio
async def test_adjunct_outage_is_partial_and_never_exposes_raw_exception() -> None:
    secret = "token=private https://provider.invalid/?api_key=private /srv/private/key.json"
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new=AsyncMock(side_effect=RuntimeError(secret)),
    ):
        rendered = await _run(
            output_format="json",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
        )

    payload = json.loads(rendered)
    coverage = payload["clinical_trials"]["coverage"]
    assert coverage["status"] == "error"
    assert coverage["complete"] is False
    assert coverage["error"]["kind"] == "unexpected"
    assert coverage["error"]["exception_type"] == "RuntimeError"
    assert payload["source_errors"][0]["source"] == "clinical_trials"
    assert payload["search_status"]["state"] == "partial"
    assert secret not in rendered
    assert "provider.invalid" not in rendered
    assert "/srv/private" not in rendered


@pytest.mark.asyncio
async def test_adjunct_timeout_is_visible_in_markdown() -> None:
    async def _slow_trials(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        await asyncio.sleep(30)
        return []

    with (
        patch(
            "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
            side_effect=_slow_trials,
        ),
        patch(
            "pubmed_search.application.unified.execution.CLINICAL_TRIALS_PREFETCH_TIMEOUT_SECONDS",
            0.001,
        ),
    ):
        rendered = await _run(
            output_format="markdown",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
        )

    assert "**Source warnings**: clinical_trials timeout" in rendered
    assert "**ClinicalTrials.gov adjunct**: incomplete; request timed out" in rendered


@pytest.mark.asyncio
async def test_invalid_adjunct_shape_is_validation_failure_not_empty() -> None:
    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new=AsyncMock(return_value=_page({"title": "missing NCT identity"})),
    ):
        payload = json.loads(
            await _run(
                output_format="json",
                options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
            )
        )

    coverage = payload["clinical_trials"]["coverage"]
    assert coverage["status"] == "error"
    assert coverage["retrieval_status"] == "error"
    assert coverage["error"]["kind"] == "validation"
    assert payload["source_errors"][0]["kind"] == "validation"


@pytest.mark.asyncio
async def test_adjunct_format_failure_updates_markdown_and_artifact_handoff() -> None:
    secret = "format token=private https://private.invalid/clinical"
    captured: dict[str, Any] = {}

    async def _capture_artifact(**kwargs: Any) -> None:
        execution = kwargs["execution"]
        captured["coverage"] = execution.clinical_trials_coverage.to_dict()
        captured["source_errors"] = list(execution.source_errors)

    with (
        patch(
            "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
            new=AsyncMock(return_value=_page(_trial())),
        ),
        patch(
            "pubmed_search.infrastructure.sources.clinical_trials.format_trials_section",
            side_effect=RuntimeError(secret),
        ),
        patch(
            "pubmed_search.presentation.mcp_server.tools.unified_runner.persist_unified_search_artifact",
            side_effect=_capture_artifact,
        ),
    ):
        rendered = await _run(
            output_format="markdown",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
        )

    assert "**Source warnings**: clinical_trials error" in rendered
    assert "retrieved but rendering failed" in rendered
    assert captured["coverage"]["status"] == "format_error"
    assert captured["coverage"]["format_status"] == "error"
    assert captured["source_errors"][0]["operation"] == "format_markdown"
    assert secret not in rendered
    assert secret not in json.dumps(captured)


@pytest.mark.asyncio
async def test_adjunct_reports_the_registry_total_and_honours_a_larger_limit() -> None:
    rows = [{**_trial(), "nct_id": f"NCT{n:08d}"} for n in range(1, 16)]
    page = _page(*rows, total=602)
    trials = AsyncMock(return_value=page)
    with patch("pubmed_search.infrastructure.sources.clinical_trials.search_related_trials", trials):
        rendered = await run_unified_search(
            searcher=AsyncMock(),
            query="remimazolam sedation",
            limit=15,
            sources="pubmed",
            options="clinical_trials,shallow,no_relax,no_analysis,no_scores",
            analyzer_factory=QueryAnalyzer,
            search_functions={"pubmed": _empty_pubmed},
        )

    assert trials.await_args is not None and trials.await_args.kwargs["limit"] == 15
    assert "15 of 602 matches shown, most relevant first. Registry query: remimazolam sedation" in rendered
    assert "NCT00000015" in rendered
    assert (clinical_trials_limit(10), clinical_trials_limit(15), clinical_trials_limit(100)) == (3, 15, 50)


def test_field_tags_and_trial_wording_do_not_reach_the_registry() -> None:
    text = clinical_trials_search_text("psilocybin[tiab] AND depression[tiab] AND randomized controlled trial[pt]")
    assert "[" not in text and "psilocybin" in text and "depression" in text and "randomized" not in text


@pytest.mark.parametrize(
    ("question", "sent"),
    [
        ("exercise for knee pain in older adults", "exercise knee pain older"),
        ("effect of vitamin D on falls", "vitamin D falls"),
        ("What is the effect of hepatitis A vaccine in patients with cirrhosis?", "hepatitis A vaccine cirrhosis"),
        ('A trial of "care of the elderly" in the community', 'trial "care of the elderly"'),
        ("exercise AND pain NOT cancer", "exercise AND pain NOT cancer"),
        ("what to do", "what to do"),
    ],
)
def test_the_registry_gets_the_topic_words_of_a_question(question: str, sent: str) -> None:
    assert clinical_trials_search_text(question) == sent
