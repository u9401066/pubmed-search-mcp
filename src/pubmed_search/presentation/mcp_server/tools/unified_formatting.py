"""
Unified Search — Result Formatting Module.

Contains functions that format UnifiedArticle results into human-readable
Markdown or machine-readable JSON output.

Shared by the structured and Markdown result renderers.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, cast

from pubmed_search.application.search.citation_counts import ICITE_SOURCE
from pubmed_search.application.unified.clinical_trials import (
    MAX_TRIALS,
    ClinicalTrialsCoverage,
    ClinicalTrialsFormatError,
    clinical_trials_error_payload,
)
from pubmed_search.application.unified.mesh_correction import (
    compact_mesh_correction,
    correction_summary,
)
from pubmed_search.application.unified.search_notes import unsaid_warnings
from pubmed_search.application.unified.tiering import compact_broadening, source_label
from pubmed_search.domain.entities.article import CitationMetrics
from pubmed_search.infrastructure.sources.openurl import (
    get_openurl_config,
    get_openurl_link,
)
from pubmed_search.shared.markdown import escape_markdown_code as _escape_markdown_code
from pubmed_search.shared.markdown import escape_markdown_text as _escape_markdown_text
from pubmed_search.shared.markdown import safe_markdown_url as _safe_markdown_url

from .agent_output import (
    OutputFormat,
    SourceCountRow,
    finalize_next_tools,
    make_next_tool,
    make_section_provenance,
    make_source_count_row,
    preferred_structured_output_format,
    serialize_structured_payload,
    sort_source_count_rows,
    tools_published,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pubmed_search.application.search.query_analyzer import AnalyzedQuery
    from pubmed_search.application.search.ranking_algorithms import SourceDisagreement
    from pubmed_search.application.search.reproducibility import ReproducibilityScore
    from pubmed_search.application.search.result_aggregator import AggregationStats
    from pubmed_search.application.unified.helpers import RelaxationResult, SearchDepthMetrics
    from pubmed_search.application.unified.request import RecordDetail
    from pubmed_search.domain.entities.article import UnifiedArticle

logger = logging.getLogger(__name__)
DEFAULT_STRUCTURED_RESPONSE_MAX_CHARS = 500_000
# Abstract prefix kept in default summary records (about 1.2 KB per PubMed record).
ABSTRACT_SNIPPET_CHARS = 400
TINY_STRUCTURED_RESPONSE_CAP_CHARS = 100
PRETRUNCATE_STRUCTURED_RESPONSE_CAP_CHARS = 1_000
_TOOL_ARGUMENT_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sources_line(
    source_rows: Sequence[Mapping[str, Any]],
    source_statuses: Mapping[str, str] | None,
    source_errors: Sequence[Mapping[str, Any]],
    metadata_only: Sequence[str],
) -> str:
    """Account for every source of the search: returned, no hits, failed or metadata only."""
    statuses = source_statuses or {}
    codes = {error.get("source"): error.get("status_code") for error in source_errors}
    parts = []
    for row in source_rows:
        source, returned, total = str(row["source"]), int(row["returned"] or 0), row["total_available"]
        count = f"{returned}/{total}" if total is not None and total > returned else str(returned)
        if statuses.get(source) == "error":
            code = codes.get(source)
            parts.append(f"{source} (failed{f', HTTP {code}' if code else ''})")
        elif statuses.get(source) == "partial":
            parts.append(f"{source} ({count}, incomplete)")
        elif statuses.get(source) == "empty":
            parts.append(f"{source} (no hits)")
        else:
            parts.append(f"{source} ({count})")
    parts += [f"{source} (not searched: only adds metadata)" for source in metadata_only]
    return f"**Sources**: {', '.join(parts)}"


def _serialize_source_counts(
    source_api_counts: dict[str, tuple[int, int | None]] | None,
    stats: AggregationStats,
) -> list[SourceCountRow]:
    """Normalize source counts into a common structure for markdown and JSON output."""
    by_source = getattr(stats, "by_source", {}) or {}

    if source_api_counts:
        rows: list[SourceCountRow] = [
            make_source_count_row(source, returned, total) for source, (returned, total) in source_api_counts.items()
        ]
    else:
        rows = [make_source_count_row(source, count) for source, count in by_source.items()]

    return sort_source_count_rows(rows)


def _format_source_warnings(source_errors: list[dict[str, Any]] | None) -> str | None:
    """Render source-level partial failure diagnostics for markdown responses."""
    if not source_errors:
        return None

    warning_parts = []
    for error in source_errors:
        source = _escape_markdown_text(error.get("source", "unknown"))
        status = _escape_markdown_text(error.get("status") or error.get("kind") or "error")
        status_code = error.get("status_code")
        suggestion = error.get("suggestion")
        message = f"{source} {status}"
        if status_code:
            message += f" (HTTP {status_code})"
        if error.get("kind") == "validation":
            message += f": {_escape_markdown_text(error.get('message') or '')}"
        if suggestion:
            message += f": {_escape_markdown_text(suggestion)}"
        warning_parts.append(message)
    return f"**Source warnings**: {'; '.join(warning_parts)}"


def _format_clinical_trials_coverage(coverage: ClinicalTrialsCoverage | None) -> str | None:
    """Render a concise adjunct outcome that distinguishes empty from failure."""
    if coverage is None or not coverage.requested:
        return None
    status = coverage.status
    if status == "complete":
        total = coverage.registry_total
        outcome = f"{coverage.returned} of {total if total is not None else 'an unknown number of'} matches shown"
        outcome += ", most relevant first"
    elif status == "empty":
        outcome = "no registered trial matches the query"
    elif status == "timeout":
        outcome = "incomplete; request timed out"
    elif status == "format_error":
        outcome = f"incomplete; {coverage.returned} trial(s) retrieved but rendering failed"
    elif status == "pending":
        outcome = "incomplete; request did not finish"
    else:
        outcome = "incomplete; request failed"
    if coverage.registry_query:
        outcome += f". Registry query: {_escape_markdown_text(coverage.registry_query)}"
    return f"**ClinicalTrials.gov adjunct**: {outcome}"


def _prepare_clinical_trials_section(
    *,
    include_trials: bool,
    prefetched_trials: list[dict[str, Any]] | None,
    coverage: ClinicalTrialsCoverage | None,
    source_errors: list[dict[str, Any]],
) -> str:
    """Render prevalidated trials and surface any formatting failure."""
    if not include_trials or coverage is None or coverage.retrieval_status != "complete":
        return ""

    def _validated_section(value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ClinicalTrialsFormatError
        return value

    try:
        from pubmed_search.infrastructure.sources.clinical_trials import format_trials_section

        section = _validated_section(format_trials_section(list(prefetched_trials or []), max_display=MAX_TRIALS))
        coverage.record_format_success()
        return section
    except Exception as exc:
        coverage.record_format_failure(exc)
        error_payload = clinical_trials_error_payload(coverage)
        if error_payload is not None and error_payload not in source_errors:
            source_errors.append(error_payload)
        logger.debug("Clinical trials rendering failed (%s)", type(exc).__name__)
        return ""


def _escape_tool_argument(value: str) -> str:
    """Escape a value for display inside example MCP tool calls."""
    normalized = _TOOL_ARGUMENT_CONTROL_RE.sub(" ", value).replace("\r\n", "\n").replace("\r", "\n")
    escaped = normalized.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\u0060")
    return escaped.replace("\n", "\\n")


_UNIFIED_SEARCH_RETRY_ARGUMENT_DEFAULTS: dict[str, Any] = {
    "query": None,
    "limit": 10,
    "sources": None,
    "ranking": "balanced",
    "filters": None,
    "options": None,
    "fulltext": "off",
    "output_format": "markdown",
}


def _unified_search_retry_command(arguments: Mapping[str, Any] | None) -> str | None:
    """Render the caller's exact unified_search call (non-default arguments only)."""
    if not arguments or not isinstance(arguments.get("query"), str) or not arguments["query"].strip():
        return None
    rendered: list[str] = []
    for name, default in _UNIFIED_SEARCH_RETRY_ARGUMENT_DEFAULTS.items():
        value = arguments.get(name)
        if value is None or (name != "query" and value == default):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        rendered.append(f"{name}={value}" if isinstance(value, int) else f'{name}="{_escape_tool_argument(value)}"')
    return f"unified_search({', '.join(rendered)})"


def _transient_failure_sources(source_errors: Sequence[Mapping[str, Any]] | None) -> list[str]:
    return sorted(
        {
            str(error.get("source"))
            for error in source_errors or ()
            if isinstance(error, Mapping) and error.get("source") and error.get("retryable") is True
        }
    )


def _build_next_actions(
    articles: list[UnifiedArticle],
    analysis: AnalyzedQuery,
    source_rows: list[SourceCountRow],
    structured_output_format: Literal["json", "toon"] = "json",
    *,
    source_errors: Sequence[Mapping[str, Any]] | None = None,
    retry_arguments: Mapping[str, Any] | None = None,
    full_set: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Infer pragmatic next-tool suggestions from current result shape.

    ``full_set`` (see ``application.pipeline.full_set``) means PubMed holds
    more matches than were returned and the caller asked for many: persisting
    the complete set comes first, instead of a larger ranked sample.

    A transient (retryable) source failure that left the result under-filled
    is not evidence of a narrow query: the first suggestion is then the same
    ``unified_search`` call, unchanged. Query rewriting is withheld while a
    transient failure is the only reason nothing was returned.
    """
    escaped_query = _escape_tool_argument(analysis.original_query)
    next_actions: list[dict[str, str]] = []
    seen_tools: set[str] = set()

    def add_action(tool: str, reason: str, example: str) -> None:
        if tool in seen_tools or len(next_actions) >= 4:
            return
        next_actions.append(cast("dict[str, str]", dict(make_next_tool(tool, reason, example))))
        seen_tools.add(tool)

    errors = [error for error in source_errors or () if isinstance(error, Mapping)]
    main_errors = [error for error in errors if not error.get("retry_sources")]
    transient_sources = _transient_failure_sources(main_errors)
    raw_limit = (retry_arguments or {}).get("limit", _UNIFIED_SEARCH_RETRY_ARGUMENT_DEFAULTS["limit"])
    requested_limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else None
    under_filled = requested_limit is None or len(articles) < requested_limit
    retry_command = _unified_search_retry_command(retry_arguments)
    transient_only_failure = (
        bool(transient_sources) and not articles and all(e.get("retryable") is True for e in errors)
    )
    if transient_sources and under_filled and retry_command:
        kinds = sorted({str(e.get("kind")) for e in errors if e.get("retryable") is True and e.get("kind")})
        add_action(
            "unified_search",
            (
                f"{', '.join(transient_sources)} failed with a transient, retryable "
                f"{'/'.join(kinds) or 'upstream'} error. That says nothing about the query: "
                "repeat this exact call unchanged before rewriting or broadening it."
            ),
            retry_command,
        )
    named_sources = str((retry_arguments or {}).get("sources") or "").split(",")
    alone = [str(error["retry_sources"]) for error in errors if error.get("retry_sources") in named_sources]
    if alone and (command := _unified_search_retry_command({**(retry_arguments or {}), "sources": ",".join(alone)})):
        add_action(
            "unified_search",
            f"{', '.join(alone)} failed with a transient error and the other sources answered: repeat it alone.",
            command,
        )

    handoff: Mapping[str, Any] = full_set or {}
    full_set_calls = handoff.get("full_set", {}).get("calls")
    if full_set_calls:
        add_action(
            "unified_search",
            (
                f"PubMed matched {handoff['total']} records and only {handoff['returned']} are here. This call "
                "retrieves every record and returns them in pages with a screening queue."
            ),
            str(full_set_calls[0]),
        )

    if source_rows:
        high_yield = next(
            (
                row
                for row in source_rows
                if row["total_available"] is not None
                and row["total_available"] > row["returned"]
                and not (full_set_calls and row["source"] == "pubmed")
            ),
            None,
        )
        if high_yield:
            source_name = str(high_yield["source"])
            current_returned = int(high_yield["returned"] or 0)
            expanded_limit = max(min(current_returned * 2, 50), 20)
            add_action(
                "unified_search",
                f"{source_name} reports more matches than were sampled here. This is a new search example; "
                "restore any original filters and options from the search-run replay before expanding it.",
                (
                    f'unified_search(query="{escaped_query}", sources="{source_name}", '
                    f'limit={expanded_limit}, options="counts_first", output_format="{structured_output_format}")'
                ),
            )

    intent_value = getattr(analysis.intent, "value", "")
    if intent_value in {"comparison", "systematic"} and not transient_only_failure:
        add_action(
            "generate_search_queries",
            "This query looks like a comparison or review question; generate controlled-vocabulary variants before broadening the search.",
            f'generate_search_queries(topic="{escaped_query}")',
        )

    lead_article = next(
        (article for article in articles if getattr(article, "pmid", None) or getattr(article, "pmc", None)), None
    )
    if lead_article and getattr(lead_article, "pmid", None):
        lead_pmid = str(lead_article.pmid)
        add_action(
            "fetch_article_details",
            "Inspect the lead PubMed record in detail before deciding whether to branch, export, or fetch fulltext.",
            f'fetch_article_details(pmids="{lead_pmid}", output_format="{structured_output_format}")',
        )
        add_action(
            "save_literature_notes",
            "Persist the current PMID-backed result set as local LLM wiki notes with stable Foam-compatible links.",
            'save_literature_notes(pmids="last", note_format="wiki")',
        )

    if lead_article and getattr(lead_article, "pmc", None):
        lead_pmc = str(lead_article.pmc)
        add_action(
            "get_article_figures",
            "A PMC-backed result is available; extract figures first when the next decision depends on evidence visuals.",
            (
                f'get_article_figures(source={{"kind":"pmcid","value":"{lead_pmc}"}}, '
                f'output_format="{structured_output_format}")'
            ),
        )
        add_action(
            "get_fulltext",
            "Retrieve structured fulltext with inline figures from the PMC-backed lead article.",
            (
                f'get_fulltext(source={{"kind":"pmcid","value":"{lead_pmc}"}}, include_figures=True, '
                f'output_format="{structured_output_format}")'
            ),
        )

    if lead_article and getattr(lead_article, "pmid", None):
        lead_pmid = str(lead_article.pmid)
        add_action(
            "find_related_articles",
            "Follow the strongest seed article into its related-paper neighborhood.",
            f'find_related_articles(pmid="{lead_pmid}", limit=10)',
        )

    if articles and any(getattr(article, "pmid", None) for article in articles):
        add_action(
            "build_research_chronicle",
            "You have PMID-backed results; build a persistent chronicle before moving to export or citation chasing.",
            f'build_research_chronicle(pmids="last", topic="{escaped_query}")',
        )

    if len(articles) >= 5:
        add_action(
            "prepare_export",
            "Export the current result set once you have enough candidates to shortlist offline.",
            'prepare_export(pmids="last", format="ris")',
        )

    if not next_actions and not transient_only_failure:
        add_action(
            "generate_search_queries",
            "No obvious downstream pivot was detected; start by expanding controlled vocabulary and synonyms.",
            f'generate_search_queries(topic="{escaped_query}")',
        )

    return next_actions


def _build_unified_section_provenance(
    source_rows: list[SourceCountRow],
    *,
    include_deep_search: bool,
    include_relaxation: bool,
    include_source_disagreement: bool,
    include_reproducibility: bool,
    include_broadening: bool = False,
    include_mesh_correction: bool = False,
) -> dict[str, dict[str, object]]:
    """Describe where each JSON section came from for agent chaining."""
    upstream_sources = [str(row["source"]) for row in source_rows]
    provenance = {
        "analysis": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Query analysis is computed locally from the incoming request.",
        ),
        "statistics": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Aggregate statistics are computed after cross-source deduplication and ranking.",
            upstream_sources=upstream_sources,
        ),
        "source_counts": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host=None,
            provenance="derived",
            note="Counts are normalized from upstream API responses; see upstream_sources for contributing corpora.",
            upstream_sources=upstream_sources,
        ),
        "articles": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host=None,
            provenance="mixed",
            note="Ranked articles are aggregated across multiple sources; inspect each article.sources entry for record-level provenance.",
            upstream_sources=upstream_sources,
        ),
        "next_tools": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Next-tool suggestions are inferred locally from the result shape and available identifiers.",
        ),
    }

    if include_deep_search:
        provenance["deep_search"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Deep-search metrics summarize locally executed semantic expansion strategies.",
            upstream_sources=upstream_sources,
        )
    if include_broadening:
        provenance["broadening"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note=(
                "Precision-first broadening disclosure: whether lower-precision strategies or zero-result "
                "relaxation added records, why, and each attempt's query, totals, and contribution."
            ),
            upstream_sources=upstream_sources,
        )
    if include_mesh_correction:
        provenance["mesh_correction"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed",
            provenance="derived",
            note=(
                "Automatic MeSH correction: PubMed's WarningList/ErrorList named a MeSH clause that matched "
                "nothing; the rewrite, its tier, evidence (exact MeSH record or MEDLINE co-occurrence sample) "
                'and before/after PubMed totals. Opt out with options="no_mesh_correction".'
            ),
            upstream_sources=["pubmed"],
        )
    if include_relaxation:
        provenance["relaxation"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Relaxation history is generated locally from automatic fallback steps.",
        )
    if include_source_disagreement:
        provenance["source_disagreement"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Agreement metrics are computed from the cross-source overlap of the ranked result set.",
            upstream_sources=upstream_sources,
        )
    if include_reproducibility:
        provenance["reproducibility"] = make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Reproducibility grades are computed locally from query formality, coverage, and failure signals.",
            upstream_sources=upstream_sources,
        )
    return provenance


def _format_full_set_notice(full_set: Mapping[str, Any]) -> str:
    """Leading Markdown block: the shown records are not the complete PubMed set."""
    calls = list(full_set.get("full_set", {}).get("calls") or [])
    lines = [
        f"> **Not the complete set.** PubMed matched {full_set['total']} records; {full_set['returned']} are shown. "
        "For every record, in pages with a screening queue:",
    ]
    lines += [f"> `{call}`" for call in calls]
    return "\n".join(lines) + "\n"


def _format_counts_first_section(
    source_rows: list[SourceCountRow],
    stats: AggregationStats,
    next_actions: list[dict[str, str]],
) -> list[str]:
    """Render the counts-first orientation block for markdown output."""
    output_parts = ["### 📊 Count-First Orientation\n"]
    output_parts.append("| Source | Returned | Total Known | Signal |")
    output_parts.append("| --- | ---: | ---: | --- |")

    for row in source_rows:
        total = row["total_available"] if row["total_available"] is not None else "?"
        signal = "unknown" if row["has_more"] is None else "backlog" if row["has_more"] else "sampled"
        output_parts.append(f"| {row['source']} | {row['returned']} | {total} | {signal} |")

    responded = sum(1 for row in source_rows if int(row["returned"] or 0) > 0)
    output_parts.append("")
    output_parts.append(
        f"**Coverage**: {responded}/{len(source_rows)} sources returned results | "
        f"{stats.unique_articles} unique articles | {stats.duplicates_removed} duplicates removed"
    )

    if next_actions:
        output_parts.append("")
        output_parts.append("### ⏭️ Next Tools\n")
        for action in next_actions:
            output_parts.append(f"- **{action['tool']}**: {action['reason']} Example: `{action['example']}`")
        output_parts.append("")

    return output_parts


def _relaxation_step_status_text(step: Any) -> str:
    """Render an attempt without treating provider failure as zero results."""
    if step.status == "ok":
        return f"✅ {step.result_count} results"
    if step.status == "empty":
        return "❌ 0 results"
    if step.status == "error":
        kind = getattr(step.error, "kind", "unexpected")
        return f"⚠️ request failed ({_escape_markdown_text(kind)})"
    return "⚠️ not completed"


def _relaxation_step_payload(step: Any) -> dict[str, Any]:
    """Serialize one relaxation attempt with bounded failure provenance."""
    payload: dict[str, Any] = {
        "level": step.level,
        "action": step.action,
        "description": step.description,
        "query": step.query,
        "result_count": step.result_count,
        "status": step.status,
    }
    if step.error is not None:
        payload["error"] = {
            "kind": step.error.kind,
            "message": step.error.message,
            "retryable": step.error.retryable,
            "status_code": step.error.status_code,
        }
    return payload


_CHANNEL_LABELS = {"pubmed": "PubMed", "europe_pmc": "full text", "openalex": "semantic"}


def _channel_label(channel: str) -> str:
    return _CHANNEL_LABELS.get(channel, channel)


def _format_hybrid_section(hybrid: Mapping[str, Any] | None) -> list[str]:
    """Render which hybrid-search channels ran and what each was asked."""
    if not hybrid:
        return []
    raw_channels = hybrid.get("channels")
    channels: Mapping[str, Any] = raw_channels if isinstance(raw_channels, Mapping) else {}
    counts = ", ".join(f"{_channel_label(str(name))} {count}" for name, count in channels.items())
    order = "citations" if hybrid.get("policy") == "citations" else "provider order"
    lines = [
        f"### 🔀 Hybrid search (ranked by {order} across channels)\n",
        f"- Channels: {_escape_markdown_text(counts)}",
        f"- Returned: {int(hybrid.get('multi_channel_records') or 0)} found by 2+ channels, "
        f"{int(hybrid.get('breadth_only_records') or 0)} not returned by PubMed "
        "(marked 🧭; check relevance before citing)",
    ]
    raw_queries = hybrid.get("queries")
    queries: Mapping[str, Any] = raw_queries if isinstance(raw_queries, Mapping) else {}
    for name, query in queries.items():
        if name != "pubmed" and query:
            lines.append(f"- {_channel_label(str(name))} query: `{_escape_markdown_text(str(query))}`")
    dropped = [str(item) for item in hybrid.get("dropped_clauses") or ()]
    if dropped:
        lines.append(f"- Applied on PubMed only: {_escape_markdown_text(', '.join(dropped))}")
    failed = [str(item) for item in hybrid.get("failed_channels") or ()]
    if failed:
        lines.append(f"- ⚠️ Channel failed (repeat the call to retry): {_escape_markdown_text(', '.join(failed))}")
    return lines


def _found_by_text(article: UnifiedArticle) -> str | None:
    """Return a compact per-record channel line for hybrid results."""
    if not article.channels:
        return None
    hits = ", ".join(f"{_channel_label(hit.channel)} #{hit.rank}" for hit in article.channels)
    marker = "" if article.found_by("pubmed") else "🧭 "
    return f"**Found by**: {marker}{hits}"


def _format_broadening_section(broadening: Mapping[str, Any] | None) -> list[str]:
    """Render the precision-first broadening disclosure for markdown readers."""
    attention = ("needed", "applied", "failed_attempts", "broadened_records", "deepened_records")
    if not broadening or not any(broadening.get(key) for key in attention):
        return []  # The query ran as written: nothing to disclose.
    summary = _escape_markdown_text(str(broadening.get("summary") or ""))
    broadened_records = int(broadening.get("broadened_records") or 0)
    failed_attempts = int(broadening.get("failed_attempts") or 0)
    icon = "⚠️" if broadening.get("applied") or failed_attempts else "ℹ️"
    line = f"**Broadening**: {icon} {summary}"
    if broadened_records:
        line += ". Broadened records are marked 🔻 and ranked after records that match the original query."
    lines = [line]

    attempts = [row for row in broadening.get("attempts", []) if isinstance(row, dict)]
    executed = [row for row in attempts if row.get("executed")]
    if broadening.get("applied") or failed_attempts or int(broadening.get("deepened_records") or 0):
        lines.append("")
        lines.append("| Tier | Source | Strategy | Phase | Status | Total | Returned | Added |")
        lines.append("| --- | --- | --- | --- | --- | ---: | ---: | ---: |")
        for row in executed:
            total = row.get("total_available")
            lines.append(
                "| "
                + " | ".join(
                    [
                        _escape_markdown_text(str(row.get("tier", ""))),
                        _escape_markdown_text(source_label(str(row.get("source", "")))),
                        _escape_markdown_text(str(row.get("strategy", ""))),
                        _escape_markdown_text(str(row.get("phase", ""))),
                        _escape_markdown_text(str(row.get("status", ""))),
                        str(total) if total is not None else "?",
                        str(int(row.get("returned") or 0)),
                        str(int(row.get("contributed") or 0)),
                    ]
                )
                + " |"
            )
    skipped = list(
        dict.fromkeys(
            f"{row.get('strategy')} ({row.get('skip_reason')})"
            for row in attempts
            if not row.get("executed")
            and row.get("skip_reason") not in {None, "narrows_exact_query", "broadening_disabled"}
        )
    )
    if skipped and broadening.get("needed"):
        lines.append("")
        lines.append(f"Skipped strategies: {_escape_markdown_text(', '.join(skipped))}")
    return lines


def _format_mesh_correction_section(mesh_correction: Mapping[str, Any] | None) -> list[str]:
    """One Markdown line per MeSH correction attempt (applied or not)."""
    summary = correction_summary(mesh_correction)
    if not summary or mesh_correction is None:
        return []
    icon = "🔧" if mesh_correction.get("applied") else "⚠️"
    line = f"**MeSH correction**: {icon} {_escape_markdown_text(summary)}"
    corrected = mesh_correction.get("corrected_query")
    if mesh_correction.get("applied") and isinstance(corrected, str):
        line += f". Corrected PubMed query: `{_escape_markdown_code(corrected)}`"
    opt_out = mesh_correction.get("opt_out")
    if opt_out:
        line += f". Opt out with `{_escape_markdown_code(str(opt_out))}`"
    return [line + "."]


def _retrieval_badge(article: UnifiedArticle) -> str | None:
    """Return a visible badge for a record found only by automatic broadening."""
    best = article.best_retrieval
    if best is None or not best.broadened:
        return None
    return (
        f"**Retrieval**: 🔻 broadened — found only by {_escape_markdown_text(source_label(best.source))} "
        f"{_escape_markdown_text(best.strategy)} ({_escape_markdown_text(best.tier)} tier), "
        "a lower-precision query than the original"
    )


# ============================================================================
# Result Formatting
# ============================================================================


async def _format_unified_results(
    articles: list[UnifiedArticle],
    analysis: AnalyzedQuery,
    stats: AggregationStats,
    include_analysis: bool = True,
    pubmed_total_count: int | None = None,
    icd_matches: list | None = None,
    include_trials: bool = True,
    relaxation_result: RelaxationResult | None = None,
    prefetched_trials: list[dict[str, Any]] | None = None,
    clinical_trials_coverage: ClinicalTrialsCoverage | None = None,
    source_api_counts: dict[str, tuple[int, int | None]] | None = None,
    source_errors: list[dict[str, Any]] | None = None,
    source_metadata: dict[str, dict[str, Any]] | None = None,
    enrichment_metadata: dict[str, Any] | None = None,
    counts_first: bool = False,
    result_filter_counts: Mapping[str, int] | None = None,
    exclude_seen_message: str | None = None,
    broadening: Mapping[str, Any] | None = None,
    mesh_correction: Mapping[str, Any] | None = None,
    hybrid: Mapping[str, Any] | None = None,
    full_set: Mapping[str, Any] | None = None,
    response_budget_chars: int | None = None,
    record_detail: str = "summary",
    notes: Mapping[str, str] | None = None,
    source_statuses: Mapping[str, str] | None = None,
    metadata_only_sources: Sequence[str] = (),
) -> str:
    """Format unified search results for MCP response.

    Args:
        source_api_counts: Per-source raw API counts {source: (returned, total_available)}.
            - returned: how many articles the API actually returned to us
            - total_available: how many total matches the API reports (None if unknown)
    """
    output_parts: list[str] = []
    if full_set:
        # First, so it survives hosts that save long results to a file.
        output_parts.append(_format_full_set_notice(full_set))
    if exclude_seen_message is not None:
        output_parts.append(exclude_seen_message + "\n")
    mutable_source_errors = source_errors if source_errors is not None else []
    clinical_trials_section = _prepare_clinical_trials_section(
        include_trials=include_trials,
        prefetched_trials=prefetched_trials,
        coverage=clinical_trials_coverage,
        source_errors=mutable_source_errors,
    )
    source_rows = _serialize_source_counts(source_api_counts, stats)
    next_actions = _build_next_actions(articles, analysis, source_rows, full_set=full_set)

    prefetch = (enrichment_metadata or {}).get("fulltext_prefetch")
    if isinstance(prefetch, dict):
        rows = prefetch.get("articles", [])
        status_text = ", ".join(
            f"{_escape_markdown_text(row['source']['value'])}: {_escape_markdown_text(row['status'])}" for row in rows
        )
        output_parts.append(
            "**Background fulltext**: "
            + (status_text or str(prefetch.get("reason") or prefetch.get("status") or "no eligible top results"))
            + ". Read with get_fulltext when needed; ready/in-flight XML is reused. No polling required.\n"
        )

    # Header with analysis summary
    if include_analysis:
        output_parts.append("## 🔍 Unified Search Results\n")
        output_parts.append(f"**Query**: {_escape_markdown_text(analysis.original_query)}")
        # ICD code expansion info
        if icd_matches:
            icd_info = ", ".join(
                f"{_escape_markdown_text(m['code'])}→{_escape_markdown_text(m['mesh'])}" for m in icd_matches
            )
            output_parts.append(f"**ICD Expansion**: {icd_info}")

        # Per-source result counts (critical for agent decision-making)
        if not counts_first and source_api_counts:
            output_parts.append(
                _sources_line(source_rows, source_statuses, mutable_source_errors, metadata_only_sources)
            )
        elif not counts_first and stats.by_source:
            # Fallback: use aggregation stats (pre-dedup per-source counts)
            source_parts = [f"{row['source']} ({row['returned']})" for row in source_rows]
            output_parts.append(f"**Sources**: {', '.join(source_parts)}")

        enrichment_failed = int((enrichment_metadata or {}).get("failed", 0) or 0)
        if enrichment_failed:
            output_parts.append(f"**Enrichment**: incomplete, {enrichment_failed} lookups failed")
        if enrichment_metadata:
            output_parts.extend(
                f"**{provider.get('source')} needs configuration**: {provider['action_required']}"
                for provider in enrichment_metadata.get("providers") or []
                if provider.get("action_required")
            )

        # Show total count info with PubMed total
        returned_count = int((result_filter_counts or {}).get("returned", len(articles)))
        eligible_count = int((result_filter_counts or {}).get("eligible_unique", stats.unique_articles))
        excluded_count = int((result_filter_counts or {}).get("excluded_detected_preprints", 0))
        results_str = (
            f"{returned_count} returned from {eligible_count} eligible unique "
            f"({stats.duplicates_removed} duplicates removed)"
        )
        if pubmed_total_count is not None and pubmed_total_count > eligible_count:
            results_str += f"; PubMed reports {pubmed_total_count} total matches"
        if excluded_count:
            results_str += (
                f"; {excluded_count} detected preprints excluded by heuristic "
                "(remaining records are not thereby proven peer reviewed)"
            )
        output_parts.append(f"**Results**: {results_str}")
        output_parts.append("")

    if notes:
        if query_note := notes.get("pubmed_query"):
            output_parts.append(f"**PubMed query**: `{_escape_markdown_code(query_note)}`")
        if reading := notes.get("pubmed_reading"):
            output_parts.append(f"**PubMed note**: {_escape_markdown_text(reading)}")
        if no_hits := notes.get("no_hits"):
            output_parts.append(f"**Why nothing matched**: {_escape_markdown_text(no_hits)}")
        if narrow_note := notes.get("narrow_query"):
            output_parts.append(f"**Few matches**: {_escape_markdown_text(narrow_note)}")
        if ranking_note := notes.get("ranking"):
            output_parts.append(f"**Ranking**: {ranking_note}")
        output_parts.append("")

    mesh_correction_lines = _format_mesh_correction_section(mesh_correction)
    if mesh_correction_lines:
        output_parts.extend(mesh_correction_lines)
        output_parts.append("")

    hybrid_lines = _format_hybrid_section(hybrid)
    if hybrid_lines:
        output_parts.extend(hybrid_lines)
        output_parts.append("")

    broadening_lines = _format_broadening_section(broadening)
    if broadening_lines:
        output_parts.extend(broadening_lines)
        output_parts.append("")

    source_warning_text = _format_source_warnings(mutable_source_errors)
    if source_warning_text:
        output_parts.append(source_warning_text)
        output_parts.append("")

    capability_warnings = [
        f"- **{_escape_markdown_text(source)}**: {_escape_markdown_text(warning)}"
        for source, metadata in (source_metadata or {}).items()
        for warning in unsaid_warnings(metadata.get("warnings", []), (notes or {}).get("pubmed_reading"))
    ]
    if capability_warnings:
        output_parts.append("### ⚠️ Retrieval capability notes\n")
        output_parts.extend(capability_warnings)
        output_parts.append("")

    clinical_trials_coverage_text = _format_clinical_trials_coverage(clinical_trials_coverage)
    if clinical_trials_coverage_text:
        output_parts.append(clinical_trials_coverage_text)
        output_parts.append("")

    if counts_first and source_rows:
        output_parts.extend(_format_counts_first_section(source_rows, stats, next_actions))

    # Relaxation info (if auto-relaxation was triggered)
    if relaxation_result:
        if relaxation_result.successful_step:
            step = relaxation_result.successful_step
            output_parts.append("### ⚠️ 搜尋自動放寬 (Auto-Relaxed)\n")
            output_parts.append(
                f"原始查詢：{_escape_markdown_text(relaxation_result.original_query)}；返回 **0** 筆結果。"
            )
            output_parts.append(f"已自動放寬至 **Level {step.level}**: {_escape_markdown_text(step.description)}")
            output_parts.append(f"放寬後查詢：{_escape_markdown_text(relaxation_result.relaxed_query)}")

            # Show all attempted steps for transparency
            if len(relaxation_result.steps_tried) > 1:
                output_parts.append("\n**放寬嘗試過程** (由窄到寬):")
                for s in relaxation_result.steps_tried:
                    status = _relaxation_step_status_text(s)
                    output_parts.append(
                        f"  - Level {s.level} ({_escape_markdown_text(s.action)}): "
                        f"{_escape_markdown_text(s.description)} → {status}"
                    )
            output_parts.append("")
        else:
            output_parts.append("### ⚠️ 搜尋自動放寬未取得結果\n")
            output_parts.append(
                f"原始查詢：{_escape_markdown_text(relaxation_result.original_query)}；返回 **0** 筆結果。"
            )
            if relaxation_result.incomplete:
                output_parts.append("部分放寬請求失敗，因此無法宣稱所有較寬查詢皆為零結果；目前涵蓋範圍不完整。")
            else:
                output_parts.append("所有已規劃的放寬查詢均成功執行，且皆為零結果。")
            if relaxation_result.steps_tried:
                output_parts.append("\n**已嘗試:**")
                for s in relaxation_result.steps_tried:
                    output_parts.append(
                        f"  - Level {s.level}: {_escape_markdown_text(s.description)} → "
                        f"{_relaxation_step_status_text(s)}"
                    )
            output_parts.append("\n**建議:** 嘗試不同的搜尋詞，或使用 `generate_search_queries()` 取得 MeSH 同義詞。")
            output_parts.append("")

    # Articles
    if not articles:
        output_parts.append("No results found.")
        if clinical_trials_section:
            output_parts.append(clinical_trials_section)
        return "\n".join(output_parts)

    output_parts.append("---\n")

    article_start = len(output_parts)
    any_counts = any(_citation_text(article) for article in articles)
    broadened_divider_shown = False
    for i, article in enumerate(articles, 1):
        retrieval_badge = _retrieval_badge(article)
        if retrieval_badge and not broadened_divider_shown:
            output_parts.append(
                "#### 🔻 Broadened results — lower precision than the original query; verify relevance\n"
            )
            broadened_divider_shown = True
        output_parts.append(f"### {i}. {_escape_markdown_text(article.title)}")
        if retrieval_badge:
            output_parts.append(retrieval_badge)

        # Identifiers
        ids = []
        if article.pmid:
            ids.append(f"PMID: {_escape_markdown_text(article.pmid)}")
        if article.doi:
            ids.append(f"DOI: {_escape_markdown_text(article.doi)}")
        if article.pmc:
            ids.append(f"PMC: {_escape_markdown_text(article.pmc)}")
        # Several sources agreeing is information; a single one is in **Sources** above.
        if len(article.sources) > 1:
            ids.append(f"in {', '.join(_escape_markdown_text(s.source) for s in article.sources)}")
        if ids:
            output_parts.append(" | ".join(ids))

        found_by = _found_by_text(article)
        if found_by:
            output_parts.append(found_by)
        registered = article.registered_fulltext
        if registered is not None:
            output_parts.append(
                f"**Registered full text**: `{_escape_markdown_code(registered.record_id)}` "
                f"({_escape_markdown_text(registered.origin)}, not provider-verified)"
            )

        # Retraction / concern / erratum notices (only when one exists)
        integrity_badge = article.integrity.badge
        if integrity_badge:
            marker = "⛔" if article.integrity.caution else "ℹ️"
            output_parts.append(f"**Integrity**: {marker} {_escape_markdown_text(integrity_badge)}")

        if article.published_as:
            output_parts.append(
                f"**Preprint** of {_escape_markdown_text(article.published_as)} in this list; count one study"
            )

        # Study type badge (from PubMed publication_types, not hard-coded inference)
        from pubmed_search.domain.entities.article import ArticleType

        facts: list[str] = []
        if article.article_type and article.article_type != ArticleType.UNKNOWN:
            # Publication type does not establish evidence quality or a clinical grade.
            type_badges = {
                ArticleType.META_ANALYSIS: "🟢 Meta-Analysis",
                ArticleType.SYSTEMATIC_REVIEW: "🟢 Systematic Review",
                ArticleType.RANDOMIZED_CONTROLLED_TRIAL: "🟢 RCT",
                ArticleType.CLINICAL_TRIAL: "🟡 Clinical Trial",
                ArticleType.REVIEW: "⚪ Review",
                ArticleType.CASE_REPORT: "🟠 Case Report",
            }
            facts.append(type_badges.get(article.article_type, article.article_type.value))
        facts.append(_escape_markdown_text(article.author_string))
        if article.container:
            journal_str = article.container
            if article.year:
                journal_str += f" ({article.year})"
            if article.volume:
                journal_str += f"; {article.volume}"
                if article.issue:
                    journal_str += f"({article.issue})"
            if article.pages:
                journal_str += f": {article.pages}"
            facts.append(_escape_markdown_text(journal_str))
        output_parts.append(" | ".join(facts))

        # Open Access status
        if article.has_open_access:
            oa_link = article.best_oa_link
            safe_oa_url = _safe_markdown_url(oa_link.url) if oa_link else None
            if article.pmc and (safe_oa_url is None or "/pmc" in safe_oa_url or "pmc.ncbi" in safe_oa_url):
                pass  # The PMCID above is the open-access copy.
            elif safe_oa_url:
                output_parts.append(f"**OA**: ✅ [{_escape_markdown_text(article.oa_status.value)}]({safe_oa_url})")
            else:
                output_parts.append(f"**OA**: ✅ {_escape_markdown_text(article.oa_status.value)}")

        # Institutional access link (OpenURL)
        openurl_config = get_openurl_config()
        if openurl_config.enabled and (openurl_config.resolver_base or openurl_config.preset):
            openurl = get_openurl_link(
                {
                    "pmid": article.pmid,
                    "doi": article.doi,
                    "title": article.title,
                    "journal": article.journal,
                    "year": article.year,
                    "volume": article.volume,
                    "issue": article.issue,
                    "pages": article.pages,
                }
            )
            safe_openurl = _safe_markdown_url(openurl)
            if safe_openurl:
                output_parts.append(f"**Library**: 🏛️ [Find via Library]({safe_openurl})")

        # Citation metrics
        citations = _citation_text(article, unknown=any_counts)
        if citations:
            metrics = article.citation_metrics or CitationMetrics()
            metric_parts = [citations]
            if metrics.nih_percentile is not None:
                metric_parts.append(f"Percentile: {metrics.nih_percentile:.0f}%")
            if metrics.relative_citation_ratio is not None:
                metric_parts.append(f"RCR: {metrics.relative_citation_ratio:.2f}")
            if metric_parts:
                output_parts.append(f"**Impact**: {', '.join(metric_parts)}")

        # Journal metrics
        if article.journal_metrics:
            jm = article.journal_metrics
            jm_parts = []
            if jm.two_year_mean_citedness is not None:
                jm_parts.append(f"2-year mean citedness: {jm.two_year_mean_citedness:.2f}")
            if jm.h_index is not None:
                jm_parts.append(f"h-index: {jm.h_index}")
            if jm.impact_tier and jm.impact_tier != "unknown":
                tier_icons = {
                    "top": "🏆",
                    "high": "⭐",
                    "medium": "📊",
                    "low": "📄",
                    "minimal": "📄",
                }
                icon = tier_icons.get(jm.impact_tier, "")
                jm_parts.append(f"{icon} {jm.impact_tier.capitalize()}-tier")
            if jm.is_in_doaj:
                jm_parts.append("DOAJ ✓")
            if jm_parts:
                output_parts.append(f"**Journal**: {', '.join(jm_parts)}")

        # Abstract (truncated)
        if article.abstract:
            abstract = article.abstract
            if len(abstract) > 300:
                abstract = abstract[:300] + "..."
            output_parts.append(f"\n{_escape_markdown_text(abstract)}")

        output_parts.append("")
    article_end = len(output_parts)

    # === Related Clinical Trials (use pre-fetched results) ===
    # Preprints are now first-class UnifiedArticle entries in the main results
    # list (article_type=PREPRINT); no separate section needed.

    if clinical_trials_section:
        output_parts.append(clinical_trials_section)

    if record_detail == "list" and articles:
        # A scan: one line per record, like a PubMed summary page.
        note = (
            f"> {len(articles)} records, one per line (more than 20 requested, or options='list'). "
            '`fetch_article_details(pmids="...", fields="abstract")` reads the ones you choose.'
        )
        output_parts[article_start:article_end] = [note, "", *_markdown_list_lines(articles), ""]
        article_end = article_start + len(_markdown_list_lines(articles)) + 3
    return _fit_markdown_to_budget(
        output_parts,
        article_span=(article_start, article_end),
        articles=articles,
        budget_chars=response_budget_chars,
    )


def _citation_text(article: UnifiedArticle, *, unknown: bool = False) -> str | None:
    """The citation count with its provider, unless iCite; ``unknown`` names a missing count."""
    fields = _citation_fields(article)
    if not fields:
        return "Citations: unknown" if unknown else None
    source = fields.get("citation_source")
    return f"Citations: {fields['citation_count']}" + (f" ({source})" if source else "")


def _citation_fields(article: UnifiedArticle) -> dict[str, Any]:
    """Citation count for a structured record; the provider is named when it is not iCite."""
    metrics = article.citation_metrics
    if metrics is None or metrics.citation_count is None:
        return {}
    source = metrics.count_source
    return {
        "citation_count": metrics.citation_count,
        **({"citation_source": source} if source and source != ICITE_SOURCE else {}),
    }


def _compact_article_payload(article: UnifiedArticle, *, include_rank_scores: bool = True) -> dict[str, Any]:
    """Build a small article preview for agent-facing structured output."""
    best_oa_link = article.best_oa_link
    publication_date = article.publication_date.isoformat() if article.publication_date else None
    payload: dict[str, Any] = {
        "title": article.title,
        "pmid": article.pmid,
        "doi": article.doi,
        "pmc": article.pmc,
        "journal": article.container,
        "year": article.year,
        "publication_date": publication_date,
        "article_type": article.article_type.value,
        "open_access": article.has_open_access,
        "oa_status": article.oa_status.value,
        "pdf_available": bool(best_oa_link and best_oa_link.is_pdf),
        "pdf_url": best_oa_link.url if best_oa_link and best_oa_link.is_pdf else None,
    }
    if include_rank_scores:
        if article.ranking_score is not None:
            payload["ranking_score"] = round(article.ranking_score, 4)
        if article.rank_percentile is not None:
            payload["rank_percentile"] = round(article.rank_percentile, 4)
    retrieval = article.retrieval_payload()
    if retrieval is not None:
        payload["retrieval"] = retrieval
    _add_integrity_flag(payload, article)
    return payload


def _list_article_payload(article: UnifiedArticle, *, rank: int) -> dict[str, Any]:
    """One-line record for screening: identity, year, title, type and integrity only."""
    authors = list(getattr(article, "authors", None) or [])
    first = authors[0] if authors else None
    first_author = (getattr(first, "citation_name", None) or None) if first is not None else None
    article_type = article.article_type.value
    payload: dict[str, Any] = {
        "rank": rank,
        "pmid": article.pmid,
        # A PMID identifies a PubMed record; DOI only for records without one.
        "doi": None if article.pmid else article.doi,
        "year": article.year,
        "title": (article.title or "")[:200],
        "first_author": first_author,
        "journal": article.container,
        "article_type": None if article_type in {"journal-article", "unknown", "other"} else article_type,
        **_citation_fields(article),
    }
    retrieval = article.retrieval_payload()
    if retrieval is not None and retrieval.get("broadened"):
        payload["broadened"] = True
    if article.published_as:
        payload["published_as"] = article.published_as
    if article.integrity.flagged:
        payload["integrity"] = article.integrity.label
    if article.registered_fulltext is not None:
        payload["registered_fulltext"] = article.registered_fulltext.record_id
    return {key: value for key, value in payload.items() if value not in (None, "")}


# Detail levels a budgeted response steps through, most detailed first.
_BUDGET_DETAIL_LADDER: tuple[str, ...] = ("full", "summary", "compact", "list")


def _trim_overhead_for_budget(result: dict[str, Any]) -> list[str]:
    """Shrink sections the artifact also keeps, before touching records; return what was trimmed."""
    trimmed: list[str] = []
    artifact = result.get("artifact")
    if isinstance(artifact, dict):
        locator = {
            key: artifact.get(key)
            for key in ("artifact_id", "artifact_uri", "primary_file", "read_via")
            if artifact.get(key) not in (None, "", [])
        }
        if locator != artifact:
            result["artifact"] = locator
            trimmed.append("artifact")
    for key in ("artifact_summary", "section_provenance"):
        if result.pop(key, None) is not None:
            trimmed.append(key)
    if isinstance(result.get("broadening"), dict):
        result["broadening"] = compact_broadening(result["broadening"])
        trimmed.append("broadening")
    if isinstance(result.get("mesh_correction"), dict):
        result["mesh_correction"] = compact_mesh_correction(result["mesh_correction"])
        trimmed.append("mesh_correction")
    metadata = result.get("source_metadata")
    if isinstance(metadata, dict) and metadata:
        result["source_metadata"] = {
            source: {"warnings": values.get("warnings")}
            for source, values in metadata.items()
            if isinstance(values, dict) and values.get("warnings")
        }
        trimmed.append("source_metadata")
    return trimmed


def _name_full_sections(note: dict[str, Any], result: dict[str, Any]) -> None:
    """Say where trimmed sections remain, when the reply carries an artifact the caller can open."""
    if result.get("artifact"):
        note["full_sections"] = "the search artifact keeps every trimmed section"


def _budget_article_payloads(
    articles: list[UnifiedArticle], *, level: str, include_rank_scores: bool
) -> list[dict[str, Any]]:
    if level == "list":
        return [_list_article_payload(article, rank=index) for index, article in enumerate(articles, start=1)]
    return [
        _article_payload(
            article,
            compact_output=False,
            include_rank_scores=include_rank_scores,
            record_detail=cast("RecordDetail", level),
            rank=index,
        )
        for index, article in enumerate(articles, start=1)
    ]


def _lean_scan_response(result: dict[str, Any]) -> None:
    """A scan of many records carries the records and what decides the next step, compactly.

    In the R1 harness a strong model paid more with the plugin than natively
    because every response stayed in its context: about 13,000 characters of
    provider metadata, provenance and broadening detail per call, plus a fifth
    for JSON indentation. The search artifact keeps every trimmed section.
    """
    trimmed = _trim_overhead_for_budget(result)
    # next_tools stay: after a source failure they lead with the retry.
    for key in ("deep_search", "reproducibility", "statistics"):
        if result.pop(key, None) is not None:
            trimmed.append(key)
    if result.get("source_metadata") == {}:
        result.pop("source_metadata")
    note = result.get("record_detail")
    if isinstance(note, dict):
        note["compact_json"] = True
        if trimmed:
            note["trimmed"] = trimmed
            _name_full_sections(note, result)


def _fit_structured_to_budget(
    result: dict[str, Any],
    *,
    articles: list[UnifiedArticle],
    record_detail: str,
    include_rank_scores: bool,
    output_format: OutputFormat,
    budget_chars: int | None,
) -> dict[str, Any]:
    """Step record detail down, then omit the lowest-ranked records, until the response fits.

    A host that cannot show a result inline saves it to a file the agent may
    never read (R1 harness, 2026-12-01: 147-490 KB responses), so a smaller
    response that is read beats a complete one that is not. Every step is
    disclosed in ``response_budget``; the first step, dropping JSON
    indentation (about a fifth of the size), loses nothing.
    """
    if not budget_chars or len(serialize_structured_payload(result, output_format)) <= budget_chars:
        return result
    compact_json = preferred_structured_output_format(output_format) == "json"

    def size() -> int:
        return len(serialize_structured_payload(result, output_format, compact=compact_json))

    start = _BUDGET_DETAIL_LADDER.index(record_detail) if record_detail in _BUDGET_DETAIL_LADDER else 0
    budget: dict[str, Any] = {
        "budget_chars": budget_chars,
        "requested_detail": record_detail,
        "detail": record_detail,
        "shown": len(articles),
        "omitted": 0,
        "more_detail": 'fetch_article_details(pmids="<pmids>") returns the records you need in full',
    }
    if compact_json:
        budget["compact_json"] = True
    result["response_budget"] = budget
    if compact_json and size() <= budget_chars:
        return result
    trimmed = _trim_overhead_for_budget(result)
    if trimmed:
        budget["trimmed"] = trimmed
        _name_full_sections(budget, result)
        if size() <= budget_chars:
            return result
    # An explicit options="full_records" keeps full records: only the tail is omitted.
    ladder = () if record_detail == "full" else _BUDGET_DETAIL_LADDER[start + 1 :]
    for level in ladder:
        result["articles"] = _budget_article_payloads(articles, level=level, include_rank_scores=include_rank_scores)
        budget["detail"] = level
        if isinstance(result.get("record_detail"), dict):
            result["record_detail"]["level"] = level
        if size() <= budget_chars:
            return result
    rows = list(result["articles"])
    low, high = 0, len(rows)
    while low < high:  # the largest prefix that fits
        middle = (low + high + 1) // 2
        result["articles"] = rows[:middle]
        budget["shown"], budget["omitted"] = middle, len(rows) - middle
        if size() <= budget_chars:
            low = middle
        else:
            high = middle - 1
    result["articles"] = rows[:low]
    budget["shown"], budget["omitted"] = low, len(rows) - low
    return result


def _markdown_list_lines(articles: list[UnifiedArticle]) -> list[str]:
    """One Markdown line per record, used when full blocks would exceed the response budget."""
    lines = []
    any_counts = any(_citation_text(article) for article in articles)
    for index, article in enumerate(articles, start=1):
        row = _list_article_payload(article, rank=index)
        parts = [f"{index}. {_escape_markdown_text(str(row.get('title') or '(no title)'))}"]
        meta = ", ".join(str(row[key]) for key in ("first_author", "journal", "year") if row.get(key) not in (None, ""))
        if meta:
            parts.append(f"— {_escape_markdown_text(meta)}")
        identifiers = [f"PMID {row['pmid']}" if row.get("pmid") else "", f"DOI {row['doi']}" if row.get("doi") else ""]
        if any(identifiers):
            parts.append("· " + " · ".join(item for item in identifiers if item))
        if citations := _citation_text(article, unknown=any_counts):
            parts.append(f"· {citations.lower()}")
        if row.get("registered_fulltext"):
            parts.append(f"· registered full text {_escape_markdown_text(str(row['registered_fulltext']))}")
        if row.get("published_as"):
            parts.append(f"· preprint of {row['published_as']}")
        if row.get("integrity"):
            parts.append(f"· ⚠️ {row['integrity']}")
        if row.get("broadened"):
            parts.append("🔻")
        lines.append(" ".join(parts))
    return lines


def _fit_markdown_to_budget(
    output_parts: list[str],
    *,
    article_span: tuple[int, int],
    articles: list[UnifiedArticle],
    budget_chars: int | None,
) -> str:
    """Replace full article blocks with one line per record, then omit the tail, to fit the budget."""
    text = "\n".join(output_parts)
    if not budget_chars or len(text) <= budget_chars:
        return text
    start, end = article_span
    head, tail = output_parts[:start], output_parts[end:]
    lines = _markdown_list_lines(articles)

    def compose(count: int) -> str:
        omitted = len(lines) - count
        note = (
            f"> **Response budget:** {count} of {len(articles)} records listed one per line to stay within "
            f"{budget_chars:,} characters"
            + (f"; the {omitted} lowest-ranked records are omitted" if omitted else "")
            + '. `fetch_article_details(pmids="...")` returns full records.'
        )
        return "\n".join([*head, note, "", *lines[:count], "", *tail])

    shown = len(lines)
    text = compose(shown)
    while len(text) > budget_chars and shown > 1:
        shown = max(1, shown - max(1, (len(text) - budget_chars) // 150))
        text = compose(shown)
    return text


def _add_integrity_flag(payload: dict[str, Any], article: UnifiedArticle) -> None:
    """Attach citations, integrity notices, hybrid channels and registered full text only when present."""
    payload.update(_citation_fields(article))
    if article.published_as:
        payload["published_as"] = article.published_as
    if article.channels:
        payload["found_by"] = [hit.to_dict() for hit in article.channels]
    if article.registered_fulltext is not None:
        payload["registered_fulltext"] = article.registered_fulltext.to_dict()
    integrity = article.integrity
    if integrity.flagged:
        payload["integrity"] = integrity.to_dict()


def _abstract_snippet(abstract: str | None, *, limit: int = ABSTRACT_SNIPPET_CHARS) -> tuple[str | None, bool]:
    """Return a whitespace-normalized abstract prefix and whether it was cut."""
    if not abstract:
        return None, False
    text = " ".join(abstract.split())
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    boundary = cut.rfind(" ")
    if boundary >= limit * 0.6:
        cut = cut[:boundary]
    return cut.rstrip(" ,;:.") + "…", True


def _summary_article_payload(article: UnifiedArticle, *, rank: int, include_rank_scores: bool) -> dict[str, Any]:
    """Build the agent-sized default record for structured unified_search output.

    Keeps identifiers, bibliographic anchors, the first author plus author
    count, provider publication types, an abstract snippet, rank, source and
    open-access flags. Full author lists, abstracts, MeSH terms, keywords, link
    lists and rank internals stay in ``options="full_records"`` and in the
    artifact ``results.json``. Distinct key names (``abstract_snippet``,
    ``first_author``) keep a summary record from being mistaken for a full one.
    """
    best_oa_link = article.best_oa_link
    snippet, truncated = _abstract_snippet(article.abstract)
    payload: dict[str, Any] = {
        "rank": rank,
        "pmid": article.pmid,
        "doi": article.doi,
        "pmc": article.pmc,
    }
    for key in ("openalex_id", "s2_id", "core_id", "arxiv_id"):
        value = getattr(article, key)
        if value:
            payload[key] = value
    payload.update(
        {
            "title": article.title,
            "year": article.year,
            "journal": article.container,
            "first_author": article.authors[0].citation_name if article.authors else None,
            "author_count": len(article.authors),
            "publication_types": article.publication_types,
            "article_type": article.article_type.value,
            "abstract_snippet": snippet,
            "abstract_truncated": truncated,
            "source": article.primary_source,
            "sources": [source.source for source in article.sources],
            "open_access": article.has_open_access,
            "oa_status": article.oa_status.value,
            "pdf_available": bool(best_oa_link and best_oa_link.is_pdf),
        }
    )
    if include_rank_scores:
        if article.ranking_score is not None:
            payload["ranking_score"] = round(article.ranking_score, 4)
        if article.rank_percentile is not None:
            payload["rank_percentile"] = round(article.rank_percentile, 4)
    best_retrieval = article.best_retrieval
    if best_retrieval is not None:
        # Always present when tiered: exact matches vs. broadened fill.
        payload["retrieval"] = {
            "tier": best_retrieval.tier,
            "broadened": best_retrieval.broadened,
            "strategy": best_retrieval.strategy,
        }
    _add_integrity_flag(payload, article)
    return payload


def _article_payload(
    article: UnifiedArticle,
    *,
    compact_output: bool,
    include_rank_scores: bool,
    record_detail: RecordDetail = "full",
    rank: int = 0,
) -> dict[str, Any]:
    if compact_output or record_detail == "compact":
        return _compact_article_payload(article, include_rank_scores=include_rank_scores)
    if record_detail == "list":
        return _list_article_payload(article, rank=rank)
    if record_detail == "summary":
        return _summary_article_payload(article, rank=rank, include_rank_scores=include_rank_scores)

    payload = article.to_dict()
    if not include_rank_scores:
        payload.pop("_ranking_score", None)
        payload.pop("rank_percentile", None)
        payload.pop("rank_percentile_source", None)
        payload.pop("rank_percentile_details", None)
    return payload


def _should_pretruncate_structured_response(
    articles: list[UnifiedArticle],
    *,
    max_response_chars: int | None,
    compact_output: bool,
) -> bool:
    if max_response_chars is None:
        return False
    if max_response_chars <= TINY_STRUCTURED_RESPONSE_CAP_CHARS:
        return True
    return not compact_output and len(articles) > 3 and max_response_chars <= PRETRUNCATE_STRUCTURED_RESPONSE_CAP_CHARS


def _serialize_truncated_response_payload(
    payload: dict[str, Any],
    *,
    articles: list[UnifiedArticle],
    stats: AggregationStats,
    output_format: OutputFormat,
    max_response_chars: int | None,
    include_next_tools: bool,
) -> str:
    total_available = max(len(articles), int(getattr(stats, "unique_articles", 0) or 0))
    preview_count = min(len(articles), 3)
    truncated_payload: dict[str, Any] = {
        "tool": "unified_search",
        "status": "truncated",
        "reason": "response_size_exceeded",
        "result_id": "last",
        "returned_articles": preview_count,
        "total_available": total_available,
        "articles": [
            _compact_article_payload(article, include_rank_scores=False) for article in articles[:preview_count]
        ],
        "source_counts": payload.get("source_counts", []),
    }
    if include_next_tools:
        truncated_payload["next"] = (
            'Use read_session(request={"action":"pmids","search_index":-1}) or '
            'read_session(request={"action":"article","pmid":"..."}) to retrieve cached details.'
            if tools_published("read_session")
            else "Repeat the search with a smaller limit."
        )
    if payload.get("artifact"):
        truncated_payload["artifact"] = payload["artifact"]
        if include_next_tools:
            truncated_payload["next"] += " Full output is also available through the artifact locator."
    if payload.get("artifact_summary"):
        truncated_payload["artifact_summary"] = payload["artifact_summary"]
    if payload.get("source_errors"):
        truncated_payload["source_errors"] = payload["source_errors"]
    if payload.get("clinical_trials"):
        truncated_payload["clinical_trials"] = payload["clinical_trials"]
    if payload.get("enrichment"):
        truncated_payload["enrichment"] = payload["enrichment"]
    if payload.get("search_status"):
        truncated_payload["search_status"] = payload["search_status"]
    if payload.get("broadening"):
        truncated_payload["broadening"] = compact_broadening(payload["broadening"])
    if payload.get("mesh_correction"):
        truncated_payload["mesh_correction"] = compact_mesh_correction(payload["mesh_correction"])
    if payload.get("hybrid"):
        truncated_payload["hybrid"] = payload["hybrid"]
    if payload.get("search_run"):
        truncated_payload["search_run"] = payload["search_run"]

    capped = serialize_structured_payload(truncated_payload, output_format)
    while max_response_chars is not None and len(capped) > max_response_chars and preview_count > 0:
        preview_count -= 1
        truncated_payload["returned_articles"] = preview_count
        truncated_payload["articles"] = [
            _compact_article_payload(article, include_rank_scores=False) for article in articles[:preview_count]
        ]
        capped = serialize_structured_payload(truncated_payload, output_format)

    minimal_payload: dict[str, Any] | None = None
    if max_response_chars is not None and len(capped) > max_response_chars:
        minimal_payload = {"status": "truncated"}
        if payload.get("search_run"):
            search_run = payload["search_run"]
            minimal_payload["search_run"] = {
                key: search_run.get(key)
                for key in ("run_id", "status", "recoverable")
                if search_run.get(key) not in (None, "", [])
            }
        if payload.get("source_errors"):
            minimal_payload["source_errors"] = [
                {
                    key: error.get(key)
                    for key in ("source", "status", "status_code", "suggestion")
                    if error.get(key) not in (None, "", [])
                }
                for error in payload["source_errors"]
                if isinstance(error, dict)
            ]
        if payload.get("clinical_trials"):
            clinical_trials = payload["clinical_trials"]
            if isinstance(clinical_trials, dict):
                minimal_payload["clinical_trials"] = {
                    "coverage": clinical_trials.get("coverage"),
                }
        if payload.get("artifact"):
            artifact = payload["artifact"]
            candidate_artifacts = [
                {
                    "artifact_id": artifact.get("artifact_id"),
                    "artifact_uri": artifact.get("artifact_uri"),
                    "primary_file": artifact.get("primary_file"),
                    "read_via": artifact.get("read_via"),
                },
                {"artifact_id": artifact.get("artifact_id"), "artifact_uri": artifact.get("artifact_uri")},
                {"artifact_id": artifact.get("artifact_id")},
            ]
            for candidate_artifact in candidate_artifacts:
                minimal_payload["artifact"] = {
                    key: value for key, value in candidate_artifact.items() if value not in (None, "", [])
                }
                capped = serialize_structured_payload(minimal_payload, output_format)
                if max_response_chars is None or len(capped) <= max_response_chars:
                    break
            else:
                minimal_payload.pop("artifact", None)
                capped = serialize_structured_payload(minimal_payload, output_format)
        else:
            capped = serialize_structured_payload(minimal_payload, output_format)

    if (
        max_response_chars is not None
        and len(capped) > max_response_chars
        and payload.get("source_errors")
        and minimal_payload is not None
    ):
        minimal_payload.pop("source_errors", None)
        capped = serialize_structured_payload(minimal_payload, output_format)

    if max_response_chars is not None and len(capped) > max_response_chars:
        capped = serialize_structured_payload({"status": "truncated"}, output_format)

    return capped


def _serialize_with_response_cap(
    payload: dict[str, Any],
    *,
    articles: list[UnifiedArticle],
    stats: AggregationStats,
    output_format: OutputFormat,
    max_response_chars: int | None,
    include_next_tools: bool,
) -> str:
    budget = payload.get("response_budget")
    detail = payload.get("record_detail")
    compact = any(isinstance(section, dict) and bool(section.get("compact_json")) for section in (budget, detail))
    serialized = serialize_structured_payload(payload, output_format, compact=compact)
    if max_response_chars is None or len(serialized) <= max_response_chars:
        return serialized

    return _serialize_truncated_response_payload(
        payload,
        articles=articles,
        stats=stats,
        output_format=output_format,
        max_response_chars=max_response_chars,
        include_next_tools=include_next_tools,
    )


def _artifact_response_summary(artifact_manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    """Build a compact token-offload note for structured responses."""
    if not artifact_manifest:
        return None

    files = list(artifact_manifest.get("files") or [])
    read_order = list(artifact_manifest.get("read_order") or files)
    read_files = cast(
        "dict[str, Any]",
        artifact_manifest.get("read_files") if isinstance(artifact_manifest.get("read_files"), dict) else {},
    )
    read_files_by_uri = cast(
        "dict[str, Any]",
        artifact_manifest.get("read_files_by_uri")
        if isinstance(artifact_manifest.get("read_files_by_uri"), dict)
        else {},
    )
    first_file = str((read_order[0] if read_order else artifact_manifest.get("primary_file")) or "")
    remote_retrieval = cast(
        "dict[str, Any]",
        artifact_manifest.get("remote_retrieval")
        if isinstance(artifact_manifest.get("remote_retrieval"), dict)
        else {},
    )
    start_with_uri = read_files_by_uri.get(first_file) or remote_retrieval.get("read_via") or ""
    start_with = start_with_uri or read_files.get(first_file) or artifact_manifest.get("read_via") or ""
    return {
        "note": (
            "This MCP response is a compact summary. Use the artifact files for complete results, "
            "query strategy, and audit evidence."
        ),
        "artifact_id": artifact_manifest.get("artifact_id"),
        "artifact_uri": artifact_manifest.get("artifact_uri"),
        "primary_file": artifact_manifest.get("primary_file"),
        "audit_status": artifact_manifest.get("audit_status"),
        "available_files": files,
        "recommended_read_order": read_order,
        **(
            {
                "start_with": start_with,
                "start_with_uri": start_with_uri,
                "read_files_by_uri": read_files_by_uri,
                "supports_paging": bool(remote_retrieval.get("supports_paging", True)),
            }
            if start_with
            else {}
        ),
    }


def _build_search_status(
    *,
    articles: list[UnifiedArticle],
    source_rows: Sequence[Mapping[str, Any]],
    source_errors: list[dict[str, Any]] | None,
    source_metadata: dict[str, dict[str, Any]] | None,
    source_statuses: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build a truthful, machine-oriented bounded-search outcome summary."""
    errors = [error for error in list(source_errors or []) if isinstance(error, dict)]
    error_sources = {str(error.get("source")) for error in errors if error.get("source")}
    statuses = dict(source_statuses or {})
    responding_statuses = {"ok", "empty", "partial", "completed"}
    failed_sources = sorted(
        source for source in error_sources if statuses.get(source, "error") not in responding_statuses
    )
    retryable_sources = sorted(
        {str(error.get("source")) for error in errors if error.get("source") and error.get("retryable")}
    )
    attempted_sources = [str(row.get("source")) for row in source_rows if row.get("source")]
    for source in failed_sources:
        if source not in attempted_sources:
            attempted_sources.append(source)
    successful_sources = [
        source
        for source in attempted_sources
        if statuses.get(source) in responding_statuses or (source not in error_sources and source not in failed_sources)
    ]
    continuation_sources = sorted(
        source
        for source, metadata in dict(source_metadata or {}).items()
        if isinstance(metadata, dict) and metadata.get("continuation_available") is True
    )
    unknown_completeness_sources = sorted(
        str(row.get("source")) for row in source_rows if row.get("source") and row.get("has_more") is None
    )

    if errors and (articles or successful_sources):
        state = "partial"
    elif errors:
        state = "failed"
    elif articles:
        state = "completed"
    else:
        state = "empty"

    return {
        "state": state,
        "bounded": True,
        "exhaustive": False,
        "returned": len(articles),
        "attempted_sources": attempted_sources,
        "successful_sources": successful_sources,
        "failed_sources": failed_sources,
        "retryable_sources": retryable_sources,
        "continuation_available_sources": continuation_sources,
        "unknown_completeness_sources": unknown_completeness_sources,
    }


# The query analyzer suggests sources and strategies of its own; the planner
# decides what runs (the response's source counts and plan decisions say so),
# so the analyzer's suggestions are not reported as if they had run.
_ANALYZER_SUGGESTION_KEYS = frozenset({"recommended_sources", "recommended_strategies"})


def _analysis_payload(analysis: AnalyzedQuery) -> dict[str, Any]:
    """The query analysis without the analyzer's own source and strategy suggestions."""
    return {key: value for key, value in analysis.to_dict().items() if key not in _ANALYZER_SUGGESTION_KEYS}


def _format_as_json(
    articles: list[UnifiedArticle],
    analysis: AnalyzedQuery,
    stats: AggregationStats,
    relaxation_result: RelaxationResult | None = None,
    deep_search_metrics: SearchDepthMetrics | None = None,
    source_api_counts: dict[str, tuple[int, int | None]] | None = None,
    source_disagreement: SourceDisagreement | None = None,
    reproducibility_score: ReproducibilityScore | None = None,
    source_errors: list[dict[str, Any]] | None = None,
    source_metadata: dict[str, dict[str, Any]] | None = None,
    enrichment_metadata: dict[str, Any] | None = None,
    source_statuses: Mapping[str, str] | None = None,
    metadata_only_sources: Sequence[str] = (),
    counts_first: bool = False,
    compact_output: bool = False,
    include_analysis: bool = True,
    include_rank_scores: bool = True,
    include_next_tools: bool = True,
    include_section_provenance: bool = True,
    max_response_chars: int | None = DEFAULT_STRUCTURED_RESPONSE_MAX_CHARS,
    output_format: OutputFormat = "json",
    artifact_manifest: dict[str, Any] | None = None,
    search_run_handoff: dict[str, Any] | None = None,
    result_filter_counts: Mapping[str, int] | None = None,
    clinical_trials_coverage: ClinicalTrialsCoverage | None = None,
    prefetched_trials: list[dict[str, Any]] | None = None,
    exclude_seen_message: str | None = None,
    broadening: Mapping[str, Any] | None = None,
    mesh_correction: Mapping[str, Any] | None = None,
    hybrid: Mapping[str, Any] | None = None,
    record_detail: RecordDetail = "full",
    retry_arguments: Mapping[str, Any] | None = None,
    full_set: Mapping[str, Any] | None = None,
    response_budget_chars: int | None = None,
    notes: Mapping[str, str] | None = None,
) -> str:
    """Format results as JSON or TOON for programmatic access.

    ``record_detail`` selects the article shape: ``"full"`` (complete
    ``UnifiedArticle.to_dict()`` records; the artifact ``results.json``),
    ``"summary"`` (the agent-sized ``unified_search`` default) or ``"compact"``.
    ``retry_arguments`` are the caller's original tool arguments, used to
    suggest repeating the identical call after a transient source failure.
    """
    if compact_output:
        record_detail = "compact"
    source_rows = _serialize_source_counts(source_api_counts, stats)
    artifact_summary = _artifact_response_summary(artifact_manifest)
    search_status = _build_search_status(
        articles=articles,
        source_rows=source_rows,
        source_errors=source_errors,
        source_metadata=source_metadata,
        source_statuses=source_statuses,
    )
    if metadata_only_sources:
        search_status["metadata_only_sources"] = list(metadata_only_sources)
    clinical_trials_payload = (
        {
            "coverage": clinical_trials_coverage.to_dict(),
            "trials": list(prefetched_trials or []),
        }
        if clinical_trials_coverage is not None
        else None
    )
    if _should_pretruncate_structured_response(
        articles,
        max_response_chars=max_response_chars,
        compact_output=compact_output,
    ):
        cap_context: dict[str, Any] = {
            "tool": "unified_search",
            **({"completeness": dict(full_set)} if full_set else {}),
            **(notes or {}),
            "source_counts": source_rows,
            "search_status": search_status,
            "result_filter_counts": dict(result_filter_counts or {}),
        }
        if exclude_seen_message is not None:
            cap_context["exclude_seen_message"] = exclude_seen_message
        if source_errors:
            cap_context["source_errors"] = source_errors
        if clinical_trials_payload is not None:
            cap_context["clinical_trials"] = clinical_trials_payload
        if source_metadata:
            cap_context["source_metadata"] = source_metadata
        if broadening:
            cap_context["broadening"] = dict(broadening)
        if mesh_correction:
            cap_context["mesh_correction"] = dict(mesh_correction)
        if hybrid:
            cap_context["hybrid"] = dict(hybrid)
        if enrichment_metadata:
            cap_context["enrichment"] = enrichment_metadata
        if artifact_manifest:
            cap_context["artifact"] = artifact_manifest
        if artifact_summary:
            cap_context["artifact_summary"] = artifact_summary
        if search_run_handoff:
            cap_context["search_run"] = search_run_handoff
        return _serialize_truncated_response_payload(
            cap_context,
            articles=articles,
            stats=stats,
            output_format=output_format,
            max_response_chars=max_response_chars,
            include_next_tools=include_next_tools,
        )

    structured_output_format = preferred_structured_output_format(output_format)
    next_actions = _build_next_actions(
        articles,
        analysis,
        source_rows,
        structured_output_format,
        source_errors=source_errors,
        retry_arguments=retry_arguments,
        full_set=full_set,
    )
    next_tools, next_commands = finalize_next_tools(next_actions)
    result = {
        "tool": "unified_search",
        **({"completeness": dict(full_set)} if full_set else {}),
        **(notes or {}),
        "statistics": stats.to_dict(),
        "articles": [
            _article_payload(
                a,
                compact_output=compact_output,
                include_rank_scores=include_rank_scores,
                record_detail=record_detail,
                rank=index,
            )
            for index, a in enumerate(articles, start=1)
        ],
        "source_counts": source_rows,
        "search_status": search_status,
        "result_filter_counts": dict(result_filter_counts or {}),
    }
    if record_detail == "list":
        result["record_detail"] = {
            "level": "list",
            "why": "one line per record: more than 20 records were requested, or options='list'",
            "more": 'fetch_article_details(pmids="<chosen PMIDs>", fields="abstract") reads only what you choose',
        }
    if record_detail == "summary":
        result["record_detail"] = {
            "level": "summary",
            "abstract_snippet_chars": ABSTRACT_SNIPPET_CHARS,
            "full_records": (
                'Repeat this call with options="full_records"'
                + (", or read the artifact results.json, for " if artifact_manifest else " for ")
                + "complete records (all authors, full abstract, MeSH terms, keywords, links)."
            ),
        }
    if exclude_seen_message is not None:
        result["exclude_seen_message"] = exclude_seen_message
    if include_analysis:
        result["analysis"] = _analysis_payload(analysis)
    if include_next_tools:
        result["next_tools"] = next_tools
        result["next_commands"] = next_commands

    if source_errors:
        result["source_errors"] = source_errors
    if broadening:
        # Always present (independent of no_analysis): agents must be able to
        # tell exact-query matches from automatically broadened fill.
        result["broadening"] = dict(broadening)
    if mesh_correction:
        # Always present when PubMed flagged a MeSH clause: what was rewritten and why.
        result["mesh_correction"] = dict(mesh_correction)
    if hybrid:
        # Which channels ran, with what query, and how many records only a
        # non-PubMed channel found.
        result["hybrid"] = dict(hybrid)
    if source_metadata:
        result["source_metadata"] = source_metadata
    if enrichment_metadata:
        result["enrichment"] = enrichment_metadata
    if clinical_trials_payload is not None:
        result["clinical_trials"] = clinical_trials_payload

    if artifact_manifest:
        # The manifest's embedded summary repeats source_metadata, source_errors
        # and coverage blocks already at the top level; summary responses keep
        # only the locator. The artifact files themselves are unchanged.
        result["artifact"] = (
            {key: value for key, value in artifact_manifest.items() if key != "summary"}
            if record_detail == "summary"
            else artifact_manifest
        )
    if artifact_summary:
        result["artifact_summary"] = artifact_summary
    if search_run_handoff:
        result["search_run"] = search_run_handoff

    # Add deep search metrics if available
    if include_analysis and deep_search_metrics:
        deep_search_payload: dict[str, Any] = {
            "enabled": True,
            "depth_score": deep_search_metrics.depth_score,
            "entities_resolved": deep_search_metrics.entities_resolved,
            "mesh_terms_used": deep_search_metrics.mesh_terms_used,
            "synonyms_expanded": deep_search_metrics.synonyms_expanded,
            "strategies_generated": deep_search_metrics.strategies_generated,
            "strategies_executed": deep_search_metrics.strategies_executed,
            "strategies_with_results": deep_search_metrics.strategies_with_results,
            "heuristic_recall_proxy": deep_search_metrics.heuristic_recall_proxy,
            "heuristic_precision_proxy": deep_search_metrics.heuristic_precision_proxy,
            "proxy_note": "Heuristic proxies only; not validated recall or precision estimates.",
            "strategy_results": [
                {
                    "name": sr.strategy_name,
                    "query": sr.query,
                    "source": sr.source,
                    "tier": sr.tier,
                    "phase": sr.phase,
                    "status": sr.status,
                    "skip_reason": sr.skip_reason,
                    "articles_found": sr.articles_count,
                    "contributed": sr.contributed,
                    "total_available": sr.total_available,
                    "execution_time_ms": sr.execution_time_ms,
                }
                for sr in deep_search_metrics.strategy_results
            ],
        }
        if deep_search_metrics.tier_outcome is not None:
            deep_search_payload["tier_outcome"] = deep_search_metrics.tier_outcome.to_dict()
        result["deep_search"] = deep_search_payload

    if relaxation_result and relaxation_result.successful_step:
        step = relaxation_result.successful_step
        result["relaxation"] = {
            "was_relaxed": True,
            "outcome": "partial_success" if relaxation_result.incomplete else "success",
            "original_query": relaxation_result.original_query,
            "relaxed_query": relaxation_result.relaxed_query,
            "successful_level": step.level,
            "successful_action": step.action,
            "description": step.description,
            "steps_tried": [_relaxation_step_payload(s) for s in relaxation_result.steps_tried],
        }
    elif relaxation_result and not relaxation_result.successful_step:
        result["relaxation"] = {
            "was_relaxed": False,
            "original_query": relaxation_result.original_query,
            "outcome": "incomplete" if relaxation_result.incomplete else "empty",
            "note": (
                "Some relaxation requests failed; broader-query completeness is unknown"
                if relaxation_result.incomplete
                else "All planned relaxation queries completed with 0 results"
            ),
            "steps_tried": [_relaxation_step_payload(s) for s in relaxation_result.steps_tried],
        }

    # Source disagreement analysis
    if include_analysis and source_disagreement:
        result["source_disagreement"] = source_disagreement.to_dict()

    # Reproducibility score
    if include_analysis and reproducibility_score:
        result["reproducibility"] = reproducibility_score.to_dict()

    if counts_first:
        orientation: dict[str, Any] = {
            "mode": "counts_first",
            "source_counts": source_rows,
            "responded_sources": sum(1 for row in source_rows if int(row["returned"] or 0) > 0),
            "queried_sources": len(source_rows),
        }
        if include_next_tools:
            orientation["next_actions"] = next_actions
            orientation["next_tools"] = next_tools
            orientation["next_commands"] = next_commands
        result["orientation"] = orientation

    if include_section_provenance:
        result["section_provenance"] = _build_unified_section_provenance(
            source_rows,
            include_deep_search=include_analysis and deep_search_metrics is not None,
            include_relaxation=relaxation_result is not None,
            include_source_disagreement=include_analysis and source_disagreement is not None,
            include_reproducibility=include_analysis and reproducibility_score is not None,
            include_broadening=bool(broadening),
            include_mesh_correction=bool(mesh_correction),
        )

    if record_detail == "list" and not compact_output:
        _lean_scan_response(result)
    result = _fit_structured_to_budget(
        result,
        articles=articles,
        record_detail="compact" if compact_output else record_detail,
        include_rank_scores=include_rank_scores,
        output_format=output_format,
        budget_chars=response_budget_chars,
    )
    return _serialize_with_response_cap(
        result,
        articles=articles,
        stats=stats,
        output_format=output_format,
        max_response_chars=max_response_chars,
        include_next_tools=include_next_tools,
    )
