"""Research artifact envelopes and completeness audits.

The application layer owns the durable artifact contract. Presentation tools
can keep MCP responses compact while this module prepares complete files,
summary metadata, and local/source-count audits for later retrieval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, cast

from pubmed_search.application.unified.clinical_trials import (
    MAX_TRIALS,
    ClinicalTrialsCoverage,
    ClinicalTrialsResponseError,
    validate_clinical_trials_rows,
)
from pubmed_search.application.unified.decisions import decisions_payload
from pubmed_search.application.unified.mesh_correction import compact_mesh_correction, correction_summary
from pubmed_search.application.unified.tiering import (
    MECHANISM_MESH_CORRECTION,
    POLICY_SKIP_REASONS,
    compact_broadening,
)
from pubmed_search.shared.credential_sanitizer import (
    extract_credential_values,
    redact_known_credential_values,
)
from pubmed_search.shared.markdown import markdown_indented_code_block

ARTIFACT_SCHEMA_VERSION = "research-artifact/v1"
DEFAULT_AUDIT_MODE = "source-counts"


@dataclass(frozen=True)
class ResearchArtifactEnvelope:
    """Files plus manifest metadata ready for ArtifactStore persistence."""

    files: dict[str, Any]
    primary_file: str
    summary: dict[str, Any]
    metadata: dict[str, Any]


@dataclass(frozen=True)
class UnifiedSearchArtifactRequest:
    """Application-owned request snapshot for durable search artifacts."""

    query: str
    limit: int
    sources: Any
    ranking: Any
    output_format: str
    advanced_filters: dict[str, Any]
    deep_search: bool
    retrieval_mode: str = "auto"
    include_clinical_trials: bool = False
    fulltext: str = "off"


@dataclass(frozen=True)
class UnifiedSearchArtifactPlan:
    """Application-owned search plan snapshot for durable artifacts."""

    request: UnifiedSearchArtifactRequest
    query: str
    provider_neutral_query: str
    analysis: Any
    icd_matches: list[Any]
    enhanced_query: Any
    matched_entity_names: list[str]
    user_sources: list[str]
    dispatch_sources: list[str]
    effective_min_year: int | None
    effective_max_year: int | None
    deep_strategies: list[Any] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class UnifiedSearchArtifactExecution:
    """Application-owned execution snapshot for durable artifacts."""

    ranked: list[Any]
    stats: Any
    source_api_counts: dict[str, tuple[int, int | None]] | None
    source_errors: list[dict[str, Any]]
    deep_search_metrics: Any
    relaxation_result: Any
    source_disagreement: Any = None
    reproducibility_score: Any = None
    source_metadata: dict[str, dict[str, Any]] | None = None
    source_statuses: dict[str, str] | None = None
    clinical_trials_query: str | None = None
    clinical_trials_coverage: ClinicalTrialsCoverage = field(default_factory=ClinicalTrialsCoverage)
    clinical_trials: list[dict[str, Any]] = field(default_factory=list)
    result_filter_counts: dict[str, int] | None = None
    enrichment_metadata: dict[str, Any] | None = None
    broadening: dict[str, Any] | None = None
    mesh_correction: dict[str, Any] | None = None


@dataclass(frozen=True)
class UnifiedSearchArtifactInput:
    """Normalized input boundary for research artifact generation."""

    request: UnifiedSearchArtifactRequest
    plan: UnifiedSearchArtifactPlan
    execution: UnifiedSearchArtifactExecution


def normalize_unified_search_artifact_input(
    *,
    request: Any,
    plan: Any,
    execution: Any,
) -> UnifiedSearchArtifactInput:
    """Map tool/presentation DTOs into an application-owned artifact input."""
    if isinstance(request, UnifiedSearchArtifactRequest):
        normalized_request = request
    else:
        normalized_request = UnifiedSearchArtifactRequest(
            query=str(getattr(request, "query", "") or ""),
            limit=int(getattr(request, "limit", 0) or 0),
            sources=getattr(request, "sources", None),
            ranking=getattr(request, "ranking", ""),
            output_format=str(getattr(request, "output_format", "json") or "json"),
            advanced_filters=dict(getattr(request, "advanced_filters", {}) or {}),
            deep_search=bool(getattr(request, "deep_search", False)),
            retrieval_mode=str(getattr(request, "retrieval_mode", "auto") or "auto"),
            include_clinical_trials=bool(getattr(request, "include_clinical_trials", False)),
            fulltext=str(getattr(request, "fulltext", "off")),
        )

    if isinstance(plan, UnifiedSearchArtifactPlan):
        normalized_plan = plan
    else:
        normalized_plan = UnifiedSearchArtifactPlan(
            request=normalized_request,
            query=str(getattr(plan, "query", "") or normalized_request.query),
            provider_neutral_query=str(
                getattr(plan, "provider_neutral_query", "") or getattr(plan, "query", "") or normalized_request.query
            ),
            analysis=getattr(plan, "analysis", None),
            icd_matches=list(getattr(plan, "icd_matches", []) or []),
            enhanced_query=getattr(plan, "enhanced_query", None),
            matched_entity_names=[str(item) for item in (getattr(plan, "matched_entity_names", []) or [])],
            user_sources=[str(item) for item in (getattr(plan, "user_sources", []) or [])],
            dispatch_sources=[str(item) for item in (getattr(plan, "dispatch_sources", []) or [])],
            effective_min_year=getattr(plan, "effective_min_year", None),
            effective_max_year=getattr(plan, "effective_max_year", None),
            deep_strategies=_list_attr(plan, "deep_strategies"),
            decisions=decisions_payload(getattr(plan, "decisions", ())),
        )

    if isinstance(execution, UnifiedSearchArtifactExecution):
        normalized_execution = execution
    else:
        raw_clinical_trials_coverage = getattr(execution, "clinical_trials_coverage", None)
        if isinstance(raw_clinical_trials_coverage, ClinicalTrialsCoverage):
            clinical_trials_coverage = raw_clinical_trials_coverage
        elif normalized_request.include_clinical_trials:
            clinical_trials_coverage = ClinicalTrialsCoverage.requested_search(markdown_output=False)
            clinical_trials_coverage.record_validation_failure(ClinicalTrialsResponseError())
        else:
            clinical_trials_coverage = ClinicalTrialsCoverage()
        raw_clinical_trials = getattr(execution, "prefetched_trials", [])
        clinical_trials = validate_clinical_trials_rows(raw_clinical_trials, limit=MAX_TRIALS)
        normalized_execution = UnifiedSearchArtifactExecution(
            ranked=list(getattr(execution, "ranked", []) or []),
            stats=getattr(execution, "stats", None),
            source_api_counts=getattr(execution, "source_api_counts", None),
            source_errors=list(getattr(execution, "source_errors", []) or []),
            deep_search_metrics=getattr(execution, "deep_search_metrics", None),
            relaxation_result=getattr(execution, "relaxation_result", None),
            source_disagreement=getattr(execution, "source_disagreement", None),
            reproducibility_score=getattr(execution, "reproducibility_score", None),
            source_metadata=dict(getattr(execution, "source_metadata", {}) or {}),
            source_statuses=dict(getattr(execution, "source_statuses", {}) or {}),
            clinical_trials_query=getattr(execution, "clinical_trials_query", None),
            clinical_trials_coverage=clinical_trials_coverage,
            clinical_trials=clinical_trials,
            result_filter_counts=dict(getattr(execution, "result_filter_counts", {}) or {}),
            enrichment_metadata=dict(getattr(execution, "enrichment_metadata", {}) or {}),
            broadening=_broadening_attr(execution),
            mesh_correction=_mesh_correction_attr(execution),
        )

    return UnifiedSearchArtifactInput(
        request=normalized_request,
        plan=normalized_plan,
        execution=normalized_execution,
    )


def _value(value: Any) -> Any:
    """Return a JSON-friendly scalar for enums and simple objects."""
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, str | int | float | bool):
        return enum_value
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _to_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            result = to_dict()
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}
    if isinstance(value, dict):
        return dict(value)
    return {}


def _list_attr(value: Any, attr: str) -> list[Any]:
    raw = getattr(value, attr, [])
    return list(raw) if isinstance(raw, list | tuple) else []


def _broadening_attr(execution: Any) -> dict[str, Any] | None:
    raw = getattr(execution, "broadening", None)
    return dict(raw) if isinstance(raw, dict) else None


def _mesh_correction_attr(execution: Any) -> dict[str, Any] | None:
    raw = getattr(execution, "mesh_correction", None)
    return dict(raw) if isinstance(raw, dict) else None


def _article_identifier(article: Any, name: str) -> str:
    raw = getattr(article, name, "")
    return str(raw or "").strip()


def _article_title(article: Any) -> str:
    return str(getattr(article, "title", "") or "").strip()


def _article_tier_rank(article: Any) -> int:
    raw = getattr(article, "retrieval_tier_rank", 0)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _article_year(article: Any) -> int | str | None:
    year = getattr(article, "year", None)
    if year in ("", 0):
        return None
    return year


def _source_counts_payload(source_api_counts: dict[str, tuple[int, int | None]] | None) -> dict[str, dict[str, Any]]:
    payload: dict[str, dict[str, Any]] = {}
    for source, counts in (source_api_counts or {}).items():
        returned, total = counts
        payload[str(source)] = {
            "returned": int(returned or 0),
            "available": int(total) if isinstance(total, int) else None,
            "has_more": total > int(returned or 0) if isinstance(total, int) else None,
        }
    return payload


def _strategy_result_payload(strategy_result: Any) -> dict[str, Any]:
    return {
        "name": str(getattr(strategy_result, "strategy_name", getattr(strategy_result, "name", "")) or ""),
        "query": str(getattr(strategy_result, "query", "") or ""),
        "source": str(getattr(strategy_result, "source", "") or ""),
        "articles_found": int(getattr(strategy_result, "articles_count", 0) or 0),
        "execution_time_ms": float(getattr(strategy_result, "execution_time_ms", 0.0) or 0.0),
        "status": str(getattr(strategy_result, "status", "unknown")),
        "allocated_limit": int(getattr(strategy_result, "allocated_limit", 0) or 0),
        "total_available": getattr(strategy_result, "total_available", None),
        "physical_query": getattr(strategy_result, "physical_query", None),
        "query_executed": bool(getattr(strategy_result, "query_executed", False)),
        "tier": str(getattr(strategy_result, "tier", "exact") or "exact"),
        "tier_rank": int(getattr(strategy_result, "tier_rank", 0) or 0),
        "phase": str(getattr(strategy_result, "phase", "exact") or "exact"),
        "new_unique": int(getattr(strategy_result, "new_unique", 0) or 0),
        "contributed": int(getattr(strategy_result, "contributed", 0) or 0),
        "duplicates": int(getattr(strategy_result, "duplicates", 0) or 0),
        "ineligible": int(getattr(strategy_result, "ineligible", 0) or 0),
        "surplus_discarded": int(getattr(strategy_result, "surplus_discarded", 0) or 0),
        "skip_reason": getattr(strategy_result, "skip_reason", None),
    }


def _search_plan_payload(strategy: Any) -> dict[str, Any]:
    payload = {
        "name": str(getattr(strategy, "name", "") or ""),
        "query": str(getattr(strategy, "query", "") or ""),
        "source": str(getattr(strategy, "source", "") or ""),
        "priority": int(getattr(strategy, "priority", 0) or 0),
        "tier": str(getattr(strategy, "tier", "exact") or "exact"),
    }
    precision = getattr(strategy, "expected_precision", None)
    recall = getattr(strategy, "expected_recall", None)
    if precision is not None:
        payload["expected_precision"] = float(precision)
    if recall is not None:
        payload["expected_recall"] = float(recall)
    return payload


def _deep_search_payload(plan: Any, execution: Any) -> dict[str, Any]:
    enhanced_query = getattr(plan, "enhanced_query", None)
    metrics = getattr(execution, "deep_search_metrics", None)
    # Prefer the finalized plan (after source filtering and precision-first
    # pruning) over raw enhancer candidates, so "generated" means "planned".
    planned = _list_attr(plan, "deep_strategies") or _list_attr(enhanced_query, "strategies")
    generated_strategies = [_search_plan_payload(strategy) for strategy in planned]
    strategy_rows = _list_attr(metrics, "strategy_results")
    executed_strategy_results = [_strategy_result_payload(result) for result in strategy_rows]
    policy_skipped = {
        (str(getattr(row, "strategy_name", "")), str(getattr(row, "source", "")))
        for row in strategy_rows
        if getattr(row, "status", None) == "skipped" and getattr(row, "skip_reason", None) in POLICY_SKIP_REASONS
    }
    tier_outcome = getattr(metrics, "tier_outcome", None)
    return {
        "enabled": bool(getattr(getattr(plan, "request", None), "deep_search", False)),
        "policy": "precision_first",
        "entities": _to_dict(enhanced_query).get("entities", []),
        "expanded_terms": _to_dict(enhanced_query).get("expanded_terms", []),
        "strategies_generated": int(getattr(metrics, "strategies_generated", len(generated_strategies)) or 0),
        "strategies_executed": int(getattr(metrics, "strategies_executed", len(executed_strategy_results)) or 0),
        "strategies_skipped_by_policy": len(policy_skipped),
        "strategies_with_results": int(getattr(metrics, "strategies_with_results", 0) or 0),
        "depth_score": float(getattr(metrics, "depth_score", 0.0) or 0.0),
        "generated_strategies": generated_strategies,
        "strategy_results": executed_strategy_results,
        "tier_outcome": _to_dict(tier_outcome) or None,
    }


def _relaxation_payload(execution: Any) -> dict[str, Any] | None:
    relaxation = getattr(execution, "relaxation_result", None)
    if relaxation is None:
        return None
    successful = getattr(relaxation, "successful_step", None)
    return {
        "original_query": str(getattr(relaxation, "original_query", "") or ""),
        "relaxed_query": str(getattr(relaxation, "relaxed_query", "") or ""),
        "total_results": int(getattr(relaxation, "total_results", 0) or 0),
        "successful_level": getattr(successful, "level", None) if successful else None,
        "successful_action": getattr(successful, "action", None) if successful else None,
        "steps_tried": [
            {
                "level": getattr(step, "level", None),
                "action": getattr(step, "action", None),
                "description": str(getattr(step, "description", "") or ""),
                "query": str(getattr(step, "query", "") or ""),
                "result_count": int(getattr(step, "result_count", 0) or 0),
            }
            for step in _list_attr(relaxation, "steps_tried")
        ],
    }


def build_unified_search_query_strategy(*, request: Any, plan: Any, execution: Any) -> dict[str, Any]:
    """Serialize the reproducible search strategy for one unified_search run."""
    artifact_input = normalize_unified_search_artifact_input(request=request, plan=plan, execution=execution)
    request = artifact_input.request
    plan = artifact_input.plan
    execution = artifact_input.execution
    analysis = getattr(plan, "analysis", None)
    filters = {
        "min_year": getattr(plan, "effective_min_year", None),
        "max_year": getattr(plan, "effective_max_year", None),
        "advanced_filters": getattr(request, "advanced_filters", {}),
    }
    source_metadata = dict(getattr(execution, "source_metadata", {}) or {})
    pubmed_query = str(getattr(plan, "query", "") or getattr(request, "query", ""))
    provider_query = str(getattr(plan, "provider_neutral_query", "") or pubmed_query)
    deep_strategy_queries: dict[str, list[str]] = {}
    deep_strategy_sources: set[str] = set()
    deep_metrics = getattr(execution, "deep_search_metrics", None)
    for strategy in _list_attr(deep_metrics, "strategy_results"):
        source = str(getattr(strategy, "source", "") or "")
        query = str(getattr(strategy, "query", "") or "")
        if source:
            deep_strategy_sources.add(source)
        if source and query and getattr(strategy, "query_executed", False):
            physical = str(getattr(strategy, "physical_query", None) or query)
            source_physical_queries = deep_strategy_queries.setdefault(source, [])
            if physical not in source_physical_queries:
                source_physical_queries.append(physical)
    source_counts = dict(getattr(execution, "source_api_counts", {}) or {})
    source_statuses = dict(getattr(execution, "source_statuses", {}) or {})
    attempted_sources = list(source_counts)
    for source in source_statuses:
        if source not in attempted_sources:
            attempted_sources.append(source)
    for error in list(getattr(execution, "source_errors", []) or []):
        source = str(error.get("source", "")) if isinstance(error, dict) else ""
        if source and source not in attempted_sources:
            attempted_sources.append(source)
    if not attempted_sources:
        attempted_sources = [
            str(source) for source in list(getattr(plan, "dispatch_sources", []) or []) if source != "crossref"
        ]

    source_queries: dict[str, dict[str, Any]] = {}
    for source in attempted_sources:
        logical_query = pubmed_query if source == "pubmed" else provider_query
        metadata = source_metadata.get(source, {})
        physical_queries = list(metadata.get("physical_queries", []) or deep_strategy_queries.get(source, []))
        if physical_queries:
            physical_query = None
        elif "physical_query" in metadata:
            physical_query = metadata["physical_query"]
        elif source in deep_strategy_sources:
            physical_query = None
        else:
            physical_query = metadata.get("canonical_query") or logical_query
        source_query: dict[str, Any] = {
            "logical_query": logical_query,
            "physical_query": physical_query,
            "provider_mode": metadata.get("provider_mode", "default"),
            "executed": bool(metadata.get("query_executed", bool(physical_queries) or physical_query is not None)),
        }
        if physical_queries:
            source_query["physical_queries"] = physical_queries
        if "local_filter" in metadata:
            source_query["local_filter"] = metadata["local_filter"]
        source_queries[str(source)] = source_query
    executed_query = (
        None if deep_metrics is not None else pubmed_query if "pubmed" in attempted_sources else provider_query
    )
    adjunct_queries: dict[str, dict[str, Any]] = {}
    if request.include_clinical_trials:
        adjunct_queries["clinical_trials"] = {
            "logical_query": provider_query,
            "physical_query": getattr(execution, "clinical_trials_query", None),
            "coverage": execution.clinical_trials_coverage.to_dict(),
        }
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "tool": "unified_search",
        "original_query": str(getattr(analysis, "original_query", "") or getattr(request, "query", "")),
        "normalized_query": str(getattr(analysis, "normalized_query", "") or ""),
        "executed_query": executed_query,
        "pubmed_query": pubmed_query,
        "provider_neutral_query": provider_query,
        "source_queries": source_queries,
        "adjunct_queries": adjunct_queries,
        "analysis": _to_dict(analysis),
        "filters": filters,
        "requested_sources": getattr(request, "sources", None),
        "user_sources": list(getattr(plan, "user_sources", []) or []),
        "dispatch_sources": list(getattr(plan, "dispatch_sources", []) or []),
        "ranking": _value(getattr(request, "ranking", "")),
        "limit": int(getattr(request, "limit", 0) or 0),
        "retrieval_mode": str(getattr(request, "retrieval_mode", "auto") or "auto"),
        "clinical_trials_requested": bool(getattr(request, "include_clinical_trials", False)),
        **({"fulltext": request.fulltext} if request.fulltext != "off" else {}),
        "icd_matches": list(getattr(plan, "icd_matches", []) or []),
        "matched_entity_names": list(getattr(plan, "matched_entity_names", []) or []),
        "source_counts": _source_counts_payload(getattr(execution, "source_api_counts", None)),
        "source_metadata": source_metadata,
        "result_filter_counts": dict(getattr(execution, "result_filter_counts", {}) or {}),
        "enrichment": dict(getattr(execution, "enrichment_metadata", {}) or {}),
        "deep_search": _deep_search_payload(plan, execution),
        "relaxation": _relaxation_payload(execution),
        "broadening": execution.broadening,
        "mesh_correction": execution.mesh_correction,
        **({"decisions": list(plan.decisions)} if plan.decisions else {}),
    }


def _add_check(
    checks: list[dict[str, Any]],
    *,
    check: str,
    severity: Literal["pass", "info", "warn", "fail"],
    message: str,
    details: dict[str, Any] | None = None,
) -> None:
    checks.append(
        {
            "check": check,
            "severity": severity,
            "message": message,
            "details": details or {},
        }
    )


def audit_unified_search_artifact(*, request: Any, plan: Any, execution: Any) -> dict[str, Any]:
    """Build a local/source-count completeness audit for a unified_search run."""
    artifact_input = normalize_unified_search_artifact_input(request=request, plan=plan, execution=execution)
    request = artifact_input.request
    plan = artifact_input.plan
    execution = artifact_input.execution
    ranked = list(getattr(execution, "ranked", []) or [])
    stats = getattr(execution, "stats", None)
    source_counts = _source_counts_payload(getattr(execution, "source_api_counts", None))
    source_errors = list(getattr(execution, "source_errors", []) or [])
    enrichment = dict(getattr(execution, "enrichment_metadata", {}) or {})
    clinical_trials_coverage = execution.clinical_trials_coverage.to_dict()
    checks: list[dict[str, Any]] = []

    expected_unique = getattr(stats, "unique_articles", None)
    result_filter_counts = dict(getattr(execution, "result_filter_counts", {}) or {})
    requested_limit = int(getattr(request, "limit", 0) or 0)
    expected_unique_count = int(expected_unique or 0) if expected_unique is not None else None
    eligible_unique_count = result_filter_counts.get("eligible_unique", expected_unique_count)
    expected_returned_count = (
        min(eligible_unique_count, requested_limit)
        if eligible_unique_count is not None and requested_limit > 0
        else eligible_unique_count
    )
    if expected_returned_count is not None and expected_returned_count != len(ranked):
        _add_check(
            checks,
            check="result_count_consistency",
            severity="warn",
            message="Ranked article count differs from expected returned count.",
            details={
                "ranked_count": len(ranked),
                "stats_unique_articles": expected_unique_count,
                "eligible_unique_articles": eligible_unique_count,
                "requested_limit": requested_limit,
                "expected_returned_count": expected_returned_count,
            },
        )
    elif expected_returned_count is None:
        _add_check(
            checks,
            check="result_count_consistency",
            severity="info",
            message="Expected returned count is unavailable; consistency was not assessed.",
            details={"ranked_count": len(ranked)},
        )
    else:
        _add_check(
            checks,
            check="result_count_consistency",
            severity="pass",
            message="Ranked article count matches expected returned count.",
            details={
                "ranked_count": len(ranked),
                "stats_unique_articles": expected_unique_count,
                "eligible_unique_articles": eligible_unique_count,
                "requested_limit": requested_limit,
            },
        )
        if eligible_unique_count is not None and requested_limit > 0 and eligible_unique_count > requested_limit:
            _add_check(
                checks,
                check="result_limit_applied",
                severity="info",
                message="The result set was intentionally capped by the requested limit.",
                details={
                    "returned": len(ranked),
                    "available_unique_articles": eligible_unique_count,
                    "requested_limit": requested_limit,
                },
            )

    if source_counts:
        zero_sources = [source for source, counts in source_counts.items() if counts["returned"] == 0]
        _add_check(
            checks,
            check="source_counts_present",
            severity="pass",
            message="Per-source returned counts are present.",
            details={"sources": source_counts, "zero_return_sources": zero_sources},
        )
    else:
        _add_check(
            checks,
            check="source_counts_present",
            severity="warn",
            message="No per-source returned counts were captured for this artifact.",
        )

    if source_errors:
        _add_check(
            checks,
            check="source_errors",
            severity="warn",
            message="One or more upstream sources returned an error or partial failure.",
            details={"source_errors": source_errors},
        )
    else:
        _add_check(
            checks,
            check="source_errors",
            severity="pass",
            message="No source errors were reported.",
        )

    clinical_trials_requested = bool(request.include_clinical_trials)
    clinical_trials_returned = len(execution.clinical_trials)
    if int(clinical_trials_coverage["returned"]) != clinical_trials_returned:
        _add_check(
            checks,
            check="clinical_trials_adjunct",
            severity="fail",
            message="ClinicalTrials.gov coverage count disagrees with the persisted result set.",
            details={"coverage": clinical_trials_coverage, "persisted_trials": clinical_trials_returned},
        )
    elif bool(clinical_trials_coverage["requested"]) != clinical_trials_requested:
        _add_check(
            checks,
            check="clinical_trials_adjunct",
            severity="fail",
            message="ClinicalTrials.gov request and coverage provenance disagree.",
            details={"coverage": clinical_trials_coverage, "requested": clinical_trials_requested},
        )
    elif clinical_trials_coverage["requested"]:
        if clinical_trials_coverage["complete"]:
            _add_check(
                checks,
                check="clinical_trials_adjunct",
                severity="pass",
                message="The requested ClinicalTrials.gov adjunct completed.",
                details={"coverage": clinical_trials_coverage},
            )
        else:
            _add_check(
                checks,
                check="clinical_trials_adjunct",
                severity="warn",
                message="The requested ClinicalTrials.gov adjunct did not complete.",
                details={"coverage": clinical_trials_coverage},
            )
    else:
        _add_check(
            checks,
            check="clinical_trials_adjunct",
            severity="pass",
            message="The ClinicalTrials.gov adjunct was not requested.",
            details={"coverage": clinical_trials_coverage},
        )

    enrichment_failures = int(enrichment.get("failed", 0) or 0)
    if enrichment_failures:
        _add_check(
            checks,
            check="enrichment_coverage",
            severity="warn",
            message="Optional metadata enrichment completed with partial coverage.",
            details={"enrichment": enrichment},
        )
    elif enrichment:
        _add_check(
            checks,
            check="enrichment_coverage",
            severity="pass",
            message="Optional metadata enrichment reported no failures.",
            details={"enrichment": enrichment},
        )

    pmids = [_article_identifier(article, "pmid") for article in ranked if _article_identifier(article, "pmid")]
    duplicate_pmids = sorted({pmid for pmid in pmids if pmids.count(pmid) > 1})
    if duplicate_pmids:
        _add_check(
            checks,
            check="pmid_uniqueness",
            severity="warn",
            message="Duplicate PMIDs were found in the ranked result set.",
            details={"duplicate_pmids": duplicate_pmids},
        )
    else:
        _add_check(
            checks,
            check="pmid_uniqueness",
            severity="pass",
            message="No duplicate PMIDs were found in the ranked result set.",
            details={"pmid_count": len(pmids)},
        )

    missing_identifiers = [
        index
        for index, article in enumerate(ranked)
        if not (
            _article_identifier(article, "pmid")
            or _article_identifier(article, "doi")
            or _article_identifier(article, "pmc")
        )
    ]
    if missing_identifiers:
        _add_check(
            checks,
            check="missing_identifiers",
            severity="warn",
            message="Some ranked articles lack PMID, DOI, and PMC identifiers.",
            details={"article_indexes": missing_identifiers, "missing_count": len(missing_identifiers)},
        )
    else:
        _add_check(
            checks,
            check="missing_identifiers",
            severity="pass",
            message="Every ranked article has at least one stable identifier.",
        )

    missing_core_metadata = [
        index for index, article in enumerate(ranked) if not _article_title(article) or _article_year(article) is None
    ]
    if missing_core_metadata:
        _add_check(
            checks,
            check="core_metadata_presence",
            severity="info",
            message="Some ranked articles are missing title or year metadata.",
            details={"article_indexes": missing_core_metadata, "missing_count": len(missing_core_metadata)},
        )
    else:
        _add_check(
            checks,
            check="core_metadata_presence",
            severity="pass",
            message="Ranked articles have title and year metadata.",
        )

    deep = _deep_search_payload(plan, execution)
    deep_details = {
        "strategies_generated": deep["strategies_generated"],
        "strategies_executed": deep["strategies_executed"],
        "strategies_skipped_by_policy": deep["strategies_skipped_by_policy"],
    }
    if deep["enabled"] and (
        deep["strategies_generated"] > deep["strategies_executed"] + deep["strategies_skipped_by_policy"]
    ):
        _add_check(
            checks,
            check="deep_search_strategy_execution",
            severity="warn",
            message="Some planned deep-search strategies were neither executed nor skipped by the precision-first policy.",
            details=deep_details,
        )
    elif deep["enabled"]:
        _add_check(
            checks,
            check="deep_search_strategy_execution",
            severity="pass",
            message=(
                "Planned deep-search strategies were executed or intentionally skipped "
                "by the precision-first policy (not needed or disabled)."
            ),
            details=deep_details,
        )

    broadening = execution.broadening
    if broadening:
        failed_attempts = int(broadening.get("failed_attempts") or 0)
        if failed_attempts:
            _add_check(
                checks,
                check="search_broadening",
                severity="warn",
                message=(
                    f"{failed_attempts} automatic deepening/broadening/relaxation request(s) failed or timed out; "
                    "the coverage they were meant to add is unknown, not empty."
                ),
                details=compact_broadening(broadening),
            )
        elif (
            broadening.get("applied")
            and not int(broadening.get("broadened_records") or 0)
            and list(broadening.get("mechanisms") or []) == [MECHANISM_MESH_CORRECTION]
        ):
            _add_check(
                checks,
                check="search_broadening",
                severity="info",
                message=(
                    "The PubMed query was corrected automatically (see mesh_correction); "
                    "no lower-precision records were added."
                ),
                details=compact_broadening(broadening),
            )
        elif broadening.get("applied"):
            _add_check(
                checks,
                check="search_broadening",
                severity="info",
                message="Automatic broadening ran; broadened records are lower precision than the original query.",
                details=compact_broadening(broadening),
            )
        elif broadening.get("needed"):
            _add_check(
                checks,
                check="search_broadening",
                severity="info",
                message="The original query under-filled the requested limit and no broadening ran.",
                details=compact_broadening(broadening),
            )
        else:
            _add_check(
                checks,
                check="search_broadening",
                severity="pass",
                message="No broadening was needed; every record came from the original query tier.",
                details=compact_broadening(broadening),
            )

    mesh_correction = execution.mesh_correction
    if mesh_correction:
        _add_check(
            checks,
            check="mesh_correction",
            severity="info" if mesh_correction.get("applied") else "warn",
            message=correction_summary(mesh_correction) or "PubMed could not resolve a MeSH clause.",
            details=compact_mesh_correction(mesh_correction),
        )

    tier_ranks = [_article_tier_rank(article) for article in ranked]
    if tier_ranks != sorted(tier_ranks):
        _add_check(
            checks,
            check="retrieval_tier_order",
            severity="fail",
            message="A broadened record is ranked above a record from a more precise query tier.",
            details={"tier_ranks": tier_ranks},
        )
    elif any(tier_ranks):
        _add_check(
            checks,
            check="retrieval_tier_order",
            severity="pass",
            message="Broadened records are ranked after every record from more precise query tiers.",
            details={"broadened_records": sum(1 for rank in tier_ranks if rank > 0)},
        )

    failures = sum(1 for item in checks if item["severity"] == "fail")
    warnings = sum(1 for item in checks if item["severity"] == "warn")
    status: Literal["pass", "warn", "fail"] = "fail" if failures else ("warn" if warnings else "pass")

    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "tool": "unified_search",
        "mode": DEFAULT_AUDIT_MODE,
        "status": status,
        "summary": {
            "status": status,
            "checks": len(checks),
            "warnings": warnings,
            "failures": failures,
        },
        "counts": {
            "requested_limit": int(getattr(request, "limit", 0) or 0),
            "ranked_articles": len(ranked),
            "pmid_count": len(pmids),
            "source_counts": source_counts,
            "total_input": int(getattr(stats, "total_input", 0) or 0),
            "unique_articles": int(getattr(stats, "unique_articles", len(ranked)) or 0),
            "duplicates_removed": int(getattr(stats, "duplicates_removed", 0) or 0),
            "result_filter_counts": result_filter_counts,
        },
        "checks": checks,
    }


def build_unified_search_artifact_envelope(
    *,
    request: Any,
    plan: Any,
    execution: Any,
    structured_payload: str,
    markdown_response: str | None = None,
    primary_format: Literal["json", "toon"] = "json",
) -> ResearchArtifactEnvelope:
    """Build complete persisted files plus compact manifest fields."""
    artifact_input = normalize_unified_search_artifact_input(request=request, plan=plan, execution=execution)
    request = artifact_input.request
    plan = artifact_input.plan
    execution = artifact_input.execution
    primary_file = f"results.{primary_format}"
    query = str(getattr(getattr(plan, "analysis", None), "original_query", "") or getattr(request, "query", ""))
    source_summary = _source_counts_payload(getattr(execution, "source_api_counts", None))
    audit = audit_unified_search_artifact(request=request, plan=plan, execution=execution)
    strategy = build_unified_search_query_strategy(request=request, plan=plan, execution=execution)

    files: dict[str, Any] = {
        primary_file: structured_payload,
        "query_strategy.json": strategy,
        "audit.json": audit,
        "query.md": f"# Query\n\n{markdown_indented_code_block(query)}\n",
    }
    if markdown_response:
        files["response.md"] = markdown_response

    read_order = ["audit.json", "query_strategy.json", primary_file]
    if "response.md" in files:
        read_order.append("response.md")
    read_order.append("query.md")

    summary = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "query": query,
        "returned": len(list(getattr(execution, "ranked", []) or [])),
        "sources": source_summary,
        "source_errors": list(getattr(execution, "source_errors", []) or []),
        "source_metadata": dict(getattr(execution, "source_metadata", {}) or {}),
        "result_filter_counts": dict(getattr(execution, "result_filter_counts", {}) or {}),
        "enrichment": dict(getattr(execution, "enrichment_metadata", {}) or {}),
        "clinical_trials": {
            "coverage": execution.clinical_trials_coverage.to_dict(),
            "returned": len(execution.clinical_trials),
        },
        "audit": audit["summary"],
        "audit_status": audit["status"],
        "read_order": read_order,
        "token_offload": True,
        "agent_note": (
            "MCP response is a compact summary. Read artifact files for complete results, "
            "query strategy, and audit evidence."
        ),
    }
    if execution.broadening:
        summary["broadening"] = compact_broadening(execution.broadening)
    if execution.mesh_correction:
        summary["mesh_correction"] = compact_mesh_correction(execution.mesh_correction)
    metadata = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "artifact_role": "research_output",
        "audit_mode": DEFAULT_AUDIT_MODE,
        "output_format": getattr(request, "output_format", primary_format),
        "primary_format": primary_format,
        "ranking": _value(getattr(request, "ranking", "")),
        "retrieval_mode": str(getattr(request, "retrieval_mode", "auto") or "auto"),
        "limit": int(getattr(request, "limit", 0) or 0),
        "enrichment": dict(getattr(execution, "enrichment_metadata", {}) or {}),
        "clinical_trials": {
            "coverage": execution.clinical_trials_coverage.to_dict(),
            "returned": len(execution.clinical_trials),
        },
        "retrieval_contract": {
            "transport": "session-artifact",
            "addressing": "artifact_uri + artifact_file + offset + max_chars",
            "supports_paging": True,
        },
    }
    credential_values = extract_credential_values(str(getattr(request, "query", "") or ""))
    return ResearchArtifactEnvelope(
        files=cast("dict[str, Any]", redact_known_credential_values(files, credential_values)),
        primary_file=primary_file,
        summary=cast("dict[str, Any]", redact_known_credential_values(summary, credential_values)),
        metadata=cast("dict[str, Any]", redact_known_credential_values(metadata, credential_values)),
    )


__all__ = [
    "ARTIFACT_SCHEMA_VERSION",
    "DEFAULT_AUDIT_MODE",
    "ResearchArtifactEnvelope",
    "UnifiedSearchArtifactExecution",
    "UnifiedSearchArtifactInput",
    "UnifiedSearchArtifactPlan",
    "UnifiedSearchArtifactRequest",
    "audit_unified_search_artifact",
    "build_unified_search_artifact_envelope",
    "build_unified_search_query_strategy",
    "normalize_unified_search_artifact_input",
]
