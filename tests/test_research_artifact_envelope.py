"""Tests for research artifact envelope and completeness audit."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from pubmed_search.application.session.artifact_envelope import (
    ARTIFACT_SCHEMA_VERSION,
    audit_unified_search_artifact,
    build_unified_search_artifact_envelope,
)
from pubmed_search.application.session.manager import SessionManager
from pubmed_search.application.unified.clinical_trials import ClinicalTrialsCoverage
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.presentation.mcp_server.tools.artifact_memory import artifact_locator, artifact_markdown_note

if TYPE_CHECKING:
    from pathlib import Path


def _article(title: str, pmid: str = "", doi: str = "") -> UnifiedArticle:
    return UnifiedArticle(title=title, primary_source="pubmed", pmid=pmid, doi=doi, journal="J Test", year=2026)


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        query="remimazolam ICU sedation",
        limit=10,
        sources="pubmed,openalex",
        ranking="balanced",
        output_format="json",
        min_year=2020,
        max_year=2026,
        include_preprints=False,
        counts_first=False,
        compact_output=False,
        show_analysis=True,
        include_rank_scores=True,
        include_next_tools=True,
        include_section_provenance=True,
        exclude_detected_preprints=True,
        auto_relax=True,
        deep_search=True,
        include_clinical_trials=False,
        advanced_filters={"language": "english"},
    )


def _plan(request: SimpleNamespace) -> SimpleNamespace:
    strategy = SimpleNamespace(
        name="mesh_expanded",
        query='"Remimazolam"[MeSH Terms] AND ICU',
        source="pubmed",
        priority=5,
        expected_precision=0.8,
        expected_recall=0.7,
    )
    enhanced_query = SimpleNamespace(
        to_dict=lambda: {
            "original_query": request.query,
            "strategies": [{"name": strategy.name, "query": strategy.query, "source": strategy.source}],
        },
        strategies=[strategy],
    )
    analysis = SimpleNamespace(
        original_query=request.query,
        normalized_query="remimazolam icu sedation",
        complexity=SimpleNamespace(value="complex"),
        intent=SimpleNamespace(value="systematic"),
        to_dict=lambda: {"query": request.query, "intent": "systematic"},
    )
    return SimpleNamespace(
        request=request,
        query='"Remimazolam"[MeSH Terms] ICU sedation',
        provider_neutral_query="remimazolam ICU sedation",
        analysis=analysis,
        icd_matches=[],
        enhanced_query=enhanced_query,
        matched_entity_names=["Remimazolam"],
        user_sources=["pubmed", "openalex"],
        dispatch_sources=["pubmed", "openalex"],
        effective_min_year=2020,
        effective_max_year=2026,
    )


def _execution() -> SimpleNamespace:
    deep_strategy = SimpleNamespace(
        strategy_name="mesh_expanded",
        query='"Remimazolam"[MeSH Terms] AND ICU',
        source="pubmed",
        articles_count=1,
        execution_time_ms=12.5,
        query_executed=True,
    )
    deep_metrics = SimpleNamespace(
        strategies_generated=2,
        strategies_executed=1,
        strategies_with_results=1,
        strategy_results=[deep_strategy],
        depth_score=70.0,
    )
    stats = SimpleNamespace(
        total_input=3,
        unique_articles=2,
        duplicates_removed=1,
        by_source={"pubmed": 1, "openalex": 1},
        to_dict=lambda: {
            "total_input": 3,
            "unique_articles": 2,
            "duplicates_removed": 1,
            "by_source": {"pubmed": 1, "openalex": 1},
        },
    )
    return SimpleNamespace(
        ranked=[_article("A", pmid="111"), _article("B")],
        stats=stats,
        source_api_counts={"pubmed": (1, 25), "openalex": (0, None)},
        source_errors=[
            {
                "source": "openalex",
                "status": "error",
                "message": "temporary upstream failure",
                "retryable": True,
            }
        ],
        deep_search_metrics=deep_metrics,
        relaxation_result=None,
        pubmed_total_count=25,
        source_metadata={
            "pubmed": {"provider_mode": "default"},
            "openalex": {
                "provider_mode": "keyword",
                "canonical_query": "title_and_abstract.search:remimazolam",
            },
        },
    )


def test_unified_search_envelope_writes_complete_artifact_files():
    request = _request()
    plan = _plan(request)
    execution = _execution()

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        markdown_response="## Unified Search Results",
        primary_format="json",
    )

    assert envelope.primary_file == "results.json"
    assert set(envelope.files) >= {"results.json", "query_strategy.json", "audit.json", "query.md", "response.md"}
    assert envelope.summary["schema_version"] == ARTIFACT_SCHEMA_VERSION
    assert envelope.summary["token_offload"] is True
    assert envelope.summary["read_order"][:3] == ["audit.json", "query_strategy.json", "results.json"]

    strategy = envelope.files["query_strategy.json"]
    assert strategy["original_query"] == "remimazolam ICU sedation"
    assert strategy["executed_query"] is None
    assert strategy["pubmed_query"] == '"Remimazolam"[MeSH Terms] ICU sedation'
    assert strategy["provider_neutral_query"] == "remimazolam ICU sedation"
    assert strategy["source_queries"]["pubmed"]["logical_query"] == strategy["pubmed_query"]
    assert strategy["source_queries"]["pubmed"]["physical_query"] is None
    assert strategy["source_queries"]["pubmed"]["physical_queries"] == ['"Remimazolam"[MeSH Terms] AND ICU']
    assert strategy["source_queries"]["openalex"]["physical_query"] == "title_and_abstract.search:remimazolam"
    assert strategy["source_queries"]["openalex"]["executed"] is True
    assert strategy["dispatch_sources"] == ["pubmed", "openalex"]
    assert strategy["deep_search"]["strategies_generated"] == 2
    assert strategy["deep_search"]["strategy_results"][0]["query"] == '"Remimazolam"[MeSH Terms] AND ICU'

    audit = envelope.files["audit.json"]
    assert audit["schema_version"] == ARTIFACT_SCHEMA_VERSION
    assert audit["mode"] == "source-counts"
    assert audit["status"] == "warn"
    assert any(check["check"] == "source_errors" and check["severity"] == "warn" for check in audit["checks"])
    assert any(check["check"] == "missing_identifiers" and check["severity"] == "warn" for check in audit["checks"])
    assert envelope.summary["audit"]["status"] == "warn"
    assert envelope.summary["audit"]["warnings"] >= 1


def test_query_strategy_records_only_attempted_primary_legs() -> None:
    request = _request()
    plan = _plan(request)
    plan.dispatch_sources.append("crossref")
    execution = _execution()

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    strategy = envelope.files["query_strategy.json"]
    assert set(strategy["source_queries"]) == {"pubmed", "openalex"}
    assert "crossref" not in strategy["source_queries"]


def test_non_pubmed_only_strategy_uses_provider_neutral_executed_query() -> None:
    request = _request()
    request.sources = "openalex"
    plan = _plan(request)
    plan.query = '("Essential Hypertension"[MeSH] OR I10) treatment'
    plan.provider_neutral_query = '("Essential Hypertension" OR I10) treatment'
    plan.dispatch_sources = ["openalex"]
    execution = _execution()
    execution.deep_search_metrics = None
    execution.source_api_counts = {"openalex": (0, None)}
    execution.source_metadata = {
        "openalex": {
            "provider_mode": "keyword",
            "physical_query": "title_and_abstract.search:Essential Hypertension",
        }
    }

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    strategy = envelope.files["query_strategy.json"]
    assert strategy["executed_query"] == plan.provider_neutral_query
    assert strategy["pubmed_query"] == plan.query


def test_not_executed_query_is_not_misreported_as_physical_query() -> None:
    request = _request()
    request.sources = "semantic_scholar"
    request.include_clinical_trials = True
    plan = _plan(request)
    plan.dispatch_sources = ["semantic_scholar"]
    execution = _execution()
    execution.source_api_counts = {"semantic_scholar": (0, None)}
    execution.source_metadata = {
        "semantic_scholar": {
            "provider_mode": "bulk",
            "physical_query": None,
            "query_executed": False,
            "query_compilation_error": "unsupported field tag",
        }
    }
    execution.clinical_trials_query = "remimazolam ICU sedation"
    execution.clinical_trials_coverage = ClinicalTrialsCoverage.requested_search(markdown_output=False)
    execution.clinical_trials_coverage.record_retrieval(0)
    execution.prefetched_trials = []

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    strategy = envelope.files["query_strategy.json"]
    source_query = strategy["source_queries"]["semantic_scholar"]
    assert source_query["physical_query"] is None
    assert source_query["executed"] is False
    assert strategy["adjunct_queries"]["clinical_trials"] == {
        "logical_query": plan.provider_neutral_query,
        "physical_query": "remimazolam ICU sedation",
        "coverage": execution.clinical_trials_coverage.to_dict(),
    }


def test_clinical_trials_coverage_is_consistent_across_artifact_surfaces() -> None:
    request = _request()
    request.include_clinical_trials = True
    plan = _plan(request)
    execution = _execution()
    coverage = ClinicalTrialsCoverage.requested_search(markdown_output=False)
    coverage.record_retrieval(1)
    execution.clinical_trials_query = "remimazolam ICU sedation"
    execution.clinical_trials_coverage = coverage
    execution.prefetched_trials = [{"nct_id": "NCT00000001"}]

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload=json.dumps(
            {
                "tool": "unified_search",
                "clinical_trials": {
                    "coverage": coverage.to_dict(),
                    "trials": execution.prefetched_trials,
                },
            }
        ),
        primary_format="json",
    )

    expected = coverage.to_dict()
    assert json.loads(envelope.files["results.json"])["clinical_trials"]["coverage"] == expected
    assert envelope.files["query_strategy.json"]["adjunct_queries"]["clinical_trials"]["coverage"] == expected
    adjunct_check = next(
        check for check in envelope.files["audit.json"]["checks"] if check["check"] == "clinical_trials_adjunct"
    )
    assert adjunct_check["severity"] == "pass"
    assert adjunct_check["details"]["coverage"] == expected
    assert envelope.summary["clinical_trials"]["coverage"] == expected
    assert envelope.metadata["clinical_trials"]["coverage"] == expected


def test_query_strategy_preserves_exact_pubmed_query_and_preprint_local_filter() -> None:
    request = _request()
    request.deep_search = False
    plan = _plan(request)
    plan.dispatch_sources = ["pubmed", "medrxiv"]
    execution = _execution()
    execution.deep_search_metrics = None
    execution.source_api_counts = {"pubmed": (0, 0), "medrxiv": (0, None)}
    execution.source_metadata = {
        "pubmed": {
            "provider_mode": "keyword",
            "physical_query": 'remimazolam AND 2020/01/01:3000/12/31[dp] AND "Female"[MeSH]',
            "query_executed": True,
        },
        "medrxiv": {
            "provider_mode": "date_feed_with_local_keyword_filter",
            "physical_query": "details/medrxiv/2025-01-01/2025-04-01/0",
            "query_executed": True,
            "local_filter": {
                "query_mode": "all_terms_case_insensitive",
                "year_range": {"min": 2020, "max": None},
            },
        },
    }

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    source_queries = envelope.files["query_strategy.json"]["source_queries"]
    assert source_queries["pubmed"]["physical_query"].endswith('AND "Female"[MeSH]')
    assert source_queries["pubmed"]["executed"] is True
    assert source_queries["medrxiv"]["physical_query"] == "details/medrxiv/2025-01-01/2025-04-01/0"
    assert source_queries["medrxiv"]["local_filter"] == execution.source_metadata["medrxiv"]["local_filter"]


def test_limited_search_does_not_warn_when_unique_articles_exceed_returned_limit():
    request = _request()
    request.deep_search = False
    request.limit = 10
    plan = _plan(request)
    ranked = [_article(f"Article {index}", pmid=str(index), doi=f"10.1/{index}") for index in range(10)]
    stats = SimpleNamespace(
        total_input=25,
        unique_articles=25,
        duplicates_removed=0,
    )
    execution = SimpleNamespace(
        ranked=ranked,
        stats=stats,
        source_api_counts={"pubmed": (10, 25)},
        source_errors=[],
        deep_search_metrics=None,
        relaxation_result=None,
    )

    audit = audit_unified_search_artifact(request=request, plan=plan, execution=execution)

    assert audit["status"] == "pass"
    assert any(
        check["check"] == "result_count_consistency" and check["severity"] == "pass" for check in audit["checks"]
    )
    assert any(check["check"] == "result_limit_applied" and check["severity"] == "info" for check in audit["checks"])


def test_detected_preprint_filter_counts_do_not_create_a_false_artifact_warning() -> None:
    request = _request()
    plan = _plan(request)
    execution = SimpleNamespace(
        ranked=[_article("Published", pmid="1")],
        stats=SimpleNamespace(total_input=2, unique_articles=2, duplicates_removed=0),
        source_api_counts={"pubmed": (2, 2)},
        source_errors=[],
        deep_search_metrics=None,
        relaxation_result=None,
        result_filter_counts={
            "retrieved_unique": 2,
            "excluded_detected_preprints": 1,
            "eligible_unique": 1,
            "returned": 1,
        },
    )

    audit = audit_unified_search_artifact(request=request, plan=plan, execution=execution)

    consistency = next(check for check in audit["checks"] if check["check"] == "result_count_consistency")
    assert consistency["severity"] == "pass"
    assert audit["counts"]["result_filter_counts"]["excluded_detected_preprints"] == 1


def test_query_artifact_renders_untrusted_query_as_inert_markdown() -> None:
    request = _request()
    request.query = "safe\n# injected\n![tracker](https://example.invalid/pixel)"
    plan = _plan(request)
    plan.analysis.original_query = request.query

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=_execution(),
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    query_markdown = envelope.files["query.md"]
    assert "\n# injected" not in query_markdown
    assert "\n![tracker]" not in query_markdown
    assert "    # injected" in query_markdown


def test_unknown_provider_total_keeps_has_more_unknown() -> None:
    request = _request()
    plan = _plan(request)
    execution = _execution()
    execution.source_api_counts = {"openalex": (10, None)}
    execution.source_metadata = {"openalex": {"provider_mode": "keyword"}}

    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )

    assert envelope.files["query_strategy.json"]["source_counts"]["openalex"]["has_more"] is None


def test_artifact_locator_exposes_remote_safe_read_hints(tmp_path: Path):
    request = _request()
    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=_plan(request),
        execution=_execution(),
        structured_payload='{"tool":"unified_search","articles":[]}',
        primary_format="json",
    )
    manager = SessionManager(data_dir=str(tmp_path))
    manifest = manager.save_artifact(
        tool="unified_search",
        kind="search_results",
        files=envelope.files,
        primary_file=envelope.primary_file,
        summary=envelope.summary,
        metadata=envelope.metadata,
    )

    locator = artifact_locator(manifest)

    assert locator is not None
    assert locator["schema_version"] == ARTIFACT_SCHEMA_VERSION
    assert locator["audit_status"] == "warn"
    assert locator["read_order"][:3] == ["audit.json", "query_strategy.json", "results.json"]
    assert locator["read_files"]["audit.json"].startswith(
        'read_session(request={"action":"artifact","locator":{"kind":"artifact_id"'
    )
    assert "artifact_uri" in locator["remote_retrieval"]
    assert '"kind":"artifact_uri"' in locator["read_files_by_uri"]["audit.json"]
    assert '"kind":"artifact_uri"' in locator["remote_retrieval"]["read_via"]
    assert '"kind":"artifact_uri"' in locator["read_via_uri"]
    assert locator["remote_retrieval"]["supports_paging"] is True

    note = artifact_markdown_note(locator)
    assert locator["read_files_by_uri"]["audit.json"] in note
    assert '"kind":"artifact_uri"' in note

    page = manager.read_artifact(manifest["artifact_id"], file_name="audit.json", max_chars=120)
    assert page["success"] is True
    assert page["file"]["name"] == "audit.json"
    assert page["available_files"]
    assert page["retrieval"]["supports_paging"] is True
    assert page["content"].startswith("{")
    assert page["truncated"] is True

    full_page = manager.read_artifact(manifest["artifact_id"], file_name="audit.json")
    assert json.loads(full_page["content"])["status"] == "warn"


@pytest.mark.parametrize(("budget", "expected"), [("8000", 6000), ("0", None)])
def test_emitted_artifact_reads_fit_the_response_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: str, expected: int | None
) -> None:
    """read_session reads 200,000 characters by default; emitted commands name a budget-sized page."""
    from pydantic import TypeAdapter

    from pubmed_search.presentation.mcp_server.session_tools import SessionReadRequest

    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", budget)
    manager = SessionManager(data_dir=str(tmp_path))
    manifest = manager.save_artifact(
        tool="get_fulltext",
        kind="fulltext",
        files={"fulltext.json": {"content": "x" * 50_000}},
        primary_file="fulltext.json",
    )

    locator = artifact_locator(manifest)

    assert locator is not None
    commands = [
        locator["read_via"],
        locator["read_via_uri"],
        *locator["read_files"].values(),
        *locator["read_files_by_uri"].values(),
    ]
    adapter = TypeAdapter(SessionReadRequest)
    for command in commands:
        request = adapter.validate_json(command.removeprefix("read_session(request=").removesuffix(")"))
        assert request.max_chars == (expected or 200_000)
        assert ('"max_chars"' in command) is (expected is not None)


@pytest.mark.parametrize(
    "manifest",
    [
        {"primary_file": "snapshot.json", "files": {}},
        {"artifact_id": "artifact-1", "primary_file": "snapshot.json", "files": {}},
        {
            "artifact_id": "artifact-1",
            "primary_file": "snapshot.json",
            "files": {"snapshot.json": {"sha256": "not-a-checksum"}},
            "sha256": "not-a-checksum",
        },
    ],
)
def test_artifact_locator_rejects_unverifiable_manifests(manifest: dict[str, object]) -> None:
    assert artifact_locator(manifest) is None


def test_deep_artifact_does_not_report_skipped_strategy_as_executed():
    from pubmed_search.application.session.artifact_envelope import build_unified_search_query_strategy
    from pubmed_search.application.unified.helpers import StrategyResult

    request = _request()
    execution = _execution()
    execution.deep_search_metrics.strategy_results = [
        StrategyResult(
            strategy_name="skipped",
            query="sepsis",
            source="pubmed",
            articles_count=0,
            expected_precision=0.5,
            expected_recall=0.5,
            status="skipped",
            allocated_limit=0,
            query_executed=False,
        )
    ]
    strategy = build_unified_search_query_strategy(request=request, plan=_plan(request), execution=execution)
    assert strategy["source_queries"]["pubmed"]["executed"] is False
    assert strategy["source_queries"]["pubmed"]["physical_query"] is None
    assert strategy["deep_search"]["strategy_results"][0]["status"] == "skipped"
