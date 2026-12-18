"""Pipeline-mode structured output, security, and recovery regressions."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pubmed_search.domain.entities.pipeline import PipelineConfig, PipelineStep, StepResult
from pubmed_search.presentation.mcp_server.tools.unified_pipeline import (
    _execute_pipeline_mode_outcome,
    _persist_pipeline_run,
)

if TYPE_CHECKING:
    from pubmed_search.application.pipeline.executor import PipelineOutcomeStatus

PIPELINE_MARKDOWN = """
name: offline
steps:
  - id: search
    action: search
    params:
      query: remimazolam
output:
  format: markdown
"""

PIPELINE_JSON = PIPELINE_MARKDOWN.replace("format: markdown", "format: json")


@pytest.mark.asyncio
async def test_toon_request_returns_typed_json_pipeline_outcome() -> None:
    outcome = await _execute_pipeline_mode_outcome(
        PIPELINE_MARKDOWN,
        "toon",
        MagicMock(),
        pipeline_store=None,
        dry_run=True,
    )

    assert outcome.status == "completed"
    assert outcome.response_format == "json"
    payload = json.loads(outcome.response)
    assert payload["type"] == "pipeline_result"
    assert payload["pipeline"]["dry_run"] is True


@pytest.mark.asyncio
async def test_pipeline_json_config_stays_json_when_tool_default_is_markdown() -> None:
    outcome = await _execute_pipeline_mode_outcome(
        PIPELINE_JSON,
        "markdown",
        MagicMock(),
        pipeline_store=None,
        dry_run=True,
    )

    assert outcome.response_format == "json"
    payload = json.loads(outcome.response)
    assert payload["type"] == "pipeline_result"


@pytest.mark.asyncio
async def test_legacy_saved_pipeline_with_credential_is_rejected_without_echoing_secret() -> None:
    sentinel = "SAVED_PIPELINE_TOPSECRET"
    config = PipelineConfig(
        name="legacy-secret",
        steps=[PipelineStep(id="search", action="search", params={"query": f"cancer S2_API_KEY={sentinel}"})],
    )
    fake_store = SimpleNamespace(load=lambda _name: (config, SimpleNamespace(name="legacy-secret")))

    outcome = await _execute_pipeline_mode_outcome(
        "saved:legacy-secret",
        "json",
        MagicMock(),
        pipeline_store=fake_store,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert outcome.status == "failed"
    assert sentinel not in outcome.response
    assert "credential material" in outcome.response


@pytest.mark.asyncio
async def test_saved_pipeline_load_error_never_echoes_legacy_secret() -> None:
    sentinel = "LEGACY_SAVED_TOPSECRET"
    fake_store = SimpleNamespace(
        load=lambda _name: (_ for _ in ()).throw(ValueError(f"Unknown template S2_API_KEY={sentinel}"))
    )

    outcome = await _execute_pipeline_mode_outcome(
        "saved:legacy-invalid",
        "json",
        MagicMock(),
        pipeline_store=fake_store,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert outcome.status == "failed"
    assert sentinel not in outcome.response
    assert "invalid or unsafe" in outcome.response


@pytest.mark.asyncio
async def test_saved_pipeline_name_with_credential_is_rejected_before_lookup() -> None:
    sentinel = "SAVED_NAME_TOPSECRET"
    fake_store = SimpleNamespace(load=MagicMock(side_effect=AssertionError("must not load")))

    outcome = await _execute_pipeline_mode_outcome(
        f"saved:S2_API_KEY={sentinel}",
        "json",
        MagicMock(),
        pipeline_store=fake_store,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert outcome.status == "failed"
    assert sentinel not in outcome.response
    assert "credential material" in outcome.response
    fake_store.load.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "public_message"),
    [
        (ValueError, "Pipeline validation failed"),
        (RuntimeError, "Pipeline execution failed"),
    ],
)
async def test_pipeline_execution_exception_detail_is_not_returned(
    failure: type[Exception],
    public_message: str,
) -> None:
    sentinel = "PRIVATE_PIPELINE_EXCEPTION_DETAIL"

    with patch("pubmed_search.application.pipeline.executor.PipelineExecutor") as executor_cls:
        executor_cls.return_value.execute = AsyncMock(side_effect=failure(sentinel))
        outcome = await _execute_pipeline_mode_outcome(
            PIPELINE_JSON,
            "json",
            MagicMock(),
            pipeline_store=None,
        )

    assert outcome.status == "failed"
    assert public_message in outcome.response
    assert sentinel not in outcome.response


@pytest.mark.asyncio
async def test_pipeline_public_refusal_reaches_the_agent() -> None:
    from pubmed_search.shared.exceptions import PublicRequestError

    refusal = "stop_at step 'serch' not found in pipeline"
    with patch("pubmed_search.application.pipeline.executor.PipelineExecutor") as executor_cls:
        executor_cls.return_value.execute = AsyncMock(side_effect=PublicRequestError(refusal))
        outcome = await _execute_pipeline_mode_outcome(
            PIPELINE_JSON,
            "json",
            MagicMock(),
            pipeline_store=None,
            stop_at="serch",
        )

    assert outcome.status == "failed"
    assert refusal in json.loads(outcome.response)["error"]


@pytest.mark.asyncio
async def test_the_real_executor_names_a_mistyped_stop_at_step() -> None:
    """Review finding: the executor's own refusals reached the agent as a generic error."""
    outcome = await _execute_pipeline_mode_outcome(
        PIPELINE_JSON,
        "json",
        MagicMock(),
        pipeline_store=None,
        dry_run=True,
        stop_at="serch",
    )

    assert outcome.status == "failed"
    assert "stop_at step 'serch' not found in pipeline" in json.loads(outcome.response)["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_result", "expected_status"),
    [
        (
            StepResult(
                step_id="search",
                action="search",
                error="All selected search sources failed",
                metadata={"source_errors": [{"source": "openalex", "status": "error"}]},
            ),
            "failed",
        ),
        (
            StepResult(
                step_id="search",
                action="search",
                metadata={
                    "source_api_counts": {"pubmed": 0, "openalex": 0},
                    "source_errors": [{"source": "openalex", "status": "error"}],
                },
            ),
            "partial",
        ),
    ],
)
async def test_pipeline_outcome_distinguishes_all_failed_from_empty_plus_failed(
    step_result: StepResult,
    expected_status: str,
) -> None:
    with patch("pubmed_search.application.pipeline.executor.PipelineExecutor") as executor_cls:
        executor_cls.return_value.execute = AsyncMock(return_value=([], {"search": step_result}))
        outcome = await _execute_pipeline_mode_outcome(
            PIPELINE_JSON,
            "json",
            MagicMock(),
            pipeline_store=None,
        )

    assert outcome.status == expected_status


@pytest.mark.parametrize(
    ("status", "expected_run_status"),
    [("completed", "success"), ("partial", "partial"), ("failed", "error")],
)
def test_pipeline_auto_save_persists_terminal_outcome(
    status: PipelineOutcomeStatus,
    expected_run_status: str,
) -> None:
    store = MagicMock()
    store.create_run_id.return_value = "run-status"
    store.save_report.return_value = "report.md"
    store.exists.return_value = True
    config = PipelineConfig(
        name="saved_status",
        steps=[PipelineStep(id="search", action="search", params={"query": "remimazolam"})],
    )

    _persist_pipeline_run(
        config,
        [],
        "report",
        pipeline_store=store,
        status=status,
    )

    persisted_run = store.save_run.call_args.args[1]
    assert persisted_run.status == expected_run_status
    if status == "completed":
        assert persisted_run.error_message is None
    else:
        assert persisted_run.error_message


@pytest.mark.asyncio
async def test_dry_run_is_planned_without_fabricated_execution_or_source_attempts() -> None:
    from pubmed_search.presentation.mcp_server.tools.search_run_journal import SearchRunJournal

    outcome = await _execute_pipeline_mode_outcome(
        PIPELINE_JSON, "json", MagicMock(), pipeline_store=None, dry_run=True
    )
    payload = json.loads(outcome.response)
    assert payload["summary"]["steps_executed"] == 0
    assert payload["steps"][0]["status"] == "planned"
    manager = MagicMock()
    journal = SearchRunJournal(manager=manager, run_id="offline")
    await journal.record_pipeline_outcome(outcome)
    manager.record_search_source_attempt.assert_not_called()


@pytest.mark.asyncio
async def test_pipeline_json_articles_stay_within_the_response_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pipeline-mode JSON used to send every article in full (about 370k characters for 100)."""
    from pubmed_search.domain.entities.article import UnifiedArticle

    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "45000")
    articles = [
        UnifiedArticle.from_pubmed(
            {
                "pmid": str(37_000_000 + index),
                "title": f"Remimazolam versus propofol for procedural sedation, trial {index}",
                "authors": ["Smith J", "Wang L", "Chen Y"],
                "journal": "British Journal of Anaesthesia",
                "year": "2023",
                "abstract": "Remimazolam is an ultra-short-acting benzodiazepine. " * 30,
            }
        )
        for index in range(100)
    ]
    step = StepResult(step_id="search", action="search", articles=articles)
    with patch("pubmed_search.application.pipeline.executor.PipelineExecutor") as executor_cls:
        executor_cls.return_value.execute = AsyncMock(return_value=(articles, {"search": step}))
        outcome = await _execute_pipeline_mode_outcome(PIPELINE_JSON, "json", MagicMock(), pipeline_store=None)

    payload = json.loads(outcome.response)
    shown = len(payload["articles"])
    assert len(outcome.response) <= 45_000
    assert 1 < shown < 100
    assert payload["summary"]["article_count"] == 100
    rest = payload["response_budget"]["rest"]
    assert rest.startswith('fetch_article_details(pmids="') and articles[-1].pmid in rest
    assert articles[shown - 1].pmid not in rest
