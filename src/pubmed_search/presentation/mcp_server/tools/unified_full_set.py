"""``unified_search(options="all")``: PubMed's complete result set in one call.

Design:
    The ranked ``unified_search`` response is a sample of at most 100 records.
    In the R1 harness, agents asked for every eligible study read that sample
    as the whole result, and ignored a three-call recipe for the complete set.
    This mode makes the complete set one call: it saves the exhaustive pipeline
    for the query and year range (``application.pipeline.full_set``), runs it
    through the ordinary pipeline path (E-utilities History Server, PRISMA-S
    run record, screening-queue registration) and returns a summary of the whole
    set, then the first page of one-line records (or every PMID) with the calls
    for the next page and the screening queue.

Maintenance:
    No retrieval or persistence logic lives here: saving, running and paging
    are the pipeline store, ``_execute_pipeline_mode_outcome`` and
    ``run_records``, which also serves the paging calls of
    ``get_pipeline_history``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pubmed_search.application.pipeline.config_parser import parse_pipeline_config_text
from pubmed_search.application.pipeline.full_set import FULL_SET_PAGE_SIZE, exhaustive_pipeline
from pubmed_search.application.pipeline.mesh_suggestions import diagnostics_from_snapshot
from pubmed_search.application.pipeline.report_generator import mesh_correction_warnings
from pubmed_search.application.pipeline.validator import parse_and_validate_config
from pubmed_search.application.search.empty_result import EMPTY_RESULT_BUDGET_SECONDS, why_nothing
from pubmed_search.application.unified.search_notes import misreading_note
from pubmed_search.shared.markdown import escape_markdown_code, escape_markdown_text
from pubmed_search.shared.settings import load_settings

from .agent_output import fit_markdown_records_to_budget, serialize_structured_payload, tools_published
from .pipeline_tools import RecordView, fit_pmids, record_page_call, render_run_records, run_records_page
from .search_run_journal import SearchRunJournal, compact_search_run_handoff, search_run_markdown_note
from .tool_response import ResponseFormatter
from .unified_pipeline import PipelineModeOutcome, _execute_pipeline_mode_outcome

if TYPE_CHECKING:
    from pubmed_search.application.unified.request import UnifiedSearchRequest

    from .pipeline_tools import PipelineToolRuntime


logger = logging.getLogger(__name__)

# The calls this mode hands the agent; a tool profile without them cannot use it.
FOLLOW_UP_TOOLS = ("get_pipeline_history", "pipeline_screening")
_LISTED_TYPES = 12


def _queue_call(name: str, run_id: str) -> str:
    # 15 records with abstracts stay well inside the response budget.
    request = f'"action":"queue","pipeline":"{name}","run_id":"{run_id}","limit":15,"include_abstract":true'
    return f"pipeline_screening(request={{{request}}})"


def _counted(types: dict[str, int], includes: dict[str, list[str]]) -> str:
    return ", ".join(
        f"{name} {count}" + (f" (with {'; '.join(includes[name])})" if name in includes else "")
        for name, count in types.items()
    )


def _summary_lines(summary: dict[str, Any], total: int) -> list[str]:
    """The whole set in a few lines: types, flagged PMIDs and citations."""
    types = summary["publication_types"]
    shown = dict(list(types.items())[:_LISTED_TYPES])
    more = f", and {len(types) - len(shown)} more types" if len(types) > len(shown) else ""
    counted = escape_markdown_text(_counted(shown, summary.get("publication_types_include", {})))
    lines = [f"- Types, counted as PubMed [pt] does: {counted}{more}"] if types else []
    lines.append(f"- Retracted: {', '.join(summary['retracted']) or 'none flagged by PubMed'}")
    for status in ("partially_retracted", "expression_of_concern"):
        if summary.get(status):
            lines.append(f"- {status.replace('_', ' ').capitalize()}: {', '.join(summary[status])}")
    if summary.get("types_and_integrity_unknown"):
        lines.append(f"- Types and integrity unknown for {summary['types_and_integrity_unknown']} records")
    known = f"iCite counts known for {summary['citation_counts_known']} of {total}"
    if summary.get("most_cited"):
        cited = ", ".join(f"PMID {pmid} ({count})" for pmid, count in summary["most_cited"].items())
        known = f"{cited}; {known}"
    lines.append(f"- Most cited: {known}")
    return lines


def _record_line(index: int, row: dict[str, Any]) -> str:
    parts = [escape_markdown_text(row.get("title") or "(no title)")]
    if meta := ", ".join(str(row[key]) for key in ("journal", "year") if row.get(key)):
        parts[0] += f" — {escape_markdown_text(meta)}"
    if row.get("publication_types"):
        parts.append(escape_markdown_text(", ".join(row["publication_types"])))
    if "citation_count" in row:
        parts.append(f"citations: {row['citation_count']}")
    if row.get("integrity"):
        parts.append(f"⚠️ {row['integrity']}")
    return f"{index}. " + " · ".join([*parts, f"PMID {row['pmid']}"])


def _heading(payload: dict[str, Any]) -> list[str]:
    status = "complete set" if payload["complete"] else "INCOMPLETE set"
    lines = [f"## PubMed {status}: {payload['total']} records", ""]
    if payload.get("pubmed_query"):
        lines.append(f"PubMed query: `{escape_markdown_code(payload['pubmed_query'])}`")
    if payload.get("pubmed_reading"):
        lines.append(f"PubMed note: {escape_markdown_text(payload['pubmed_reading'])}")
    if payload.get("no_hits"):
        lines.append(f"Why nothing matched: {escape_markdown_text(payload['no_hits'])}")
    lines.extend(f"⚠️ {escape_markdown_text(warning)}" for warning in payload.get("warnings") or [])
    if payload.get("note"):
        lines.append(escape_markdown_text(payload["note"]))
    return lines


def _markdown(payload: dict[str, Any], budget_chars: int | None) -> str:
    """The set's summary, then its PMIDs or one line per record, as many as the budget holds."""
    heading = _heading(payload)
    if not payload["total"]:
        return "\n".join(heading)
    if payload.get("summary"):
        heading.extend(_summary_lines(payload["summary"], payload["total"]))
    heading.extend(["", f"Saved as pipeline `{payload['pipeline']}` (run `{payload['run_id']}`)."])
    tail = f"Screen with abstracts and record decisions: `{payload['screen']}`."
    if "pmids" in payload:
        room = budget_chars - len("\n".join([*heading, tail])) if budget_chars else None
        page = fit_pmids({**payload, "summary": None, "search_run": None}, room)
        shown = page["pmids"].count(",") + 1
        rest = [f"Next PMIDs: `{page['next_page']}`"] if page["next_page"] else []
        return "\n".join([*heading, f"PMIDs 1-{shown} of {payload['total']}:", "", page["pmids"], "", *rest, tail])
    records = payload["records"]
    lines = [_record_line(index, row) for index, row in enumerate(records, start=1)]

    def render(shown: int) -> str:
        left = shown < len(records) or payload["next_offset"] is not None
        rest = (
            [
                f"Next page: `{record_page_call(payload['pipeline'], payload['run_id'], shown)}`.",
                f"Every PMID in one call: `{record_page_call(payload['pipeline'], payload['run_id'], 0, view='pmids')}`.",
            ]
            if left
            else []
        )
        return "\n".join([*heading, f"Records 1-{shown} of {payload['total']}:", "", *lines[:shown], "", *rest, tail])

    return fit_markdown_records_to_budget(len(records), render, budget_chars=budget_chars)


def _failure(
    outcome: PipelineModeOutcome, *, output_format: str, run: dict[str, Any] | None, reason: str | None = None
) -> str:
    """Name the step that failed and keep the PMIDs it had obtained."""
    from .unified_runner import _attach_search_run_to_error

    failed = next((step for step in outcome.step_results.values() if step.error), None)
    if failed is None and reason is None:
        return _attach_search_run_to_error(outcome.response, output_format=output_format, run=run)
    metadata = failed.metadata if failed is not None else {}
    pmids = [str(pmid) for pmid in metadata.get("obtained_pmids") or outcome.record_pmids]
    capped = (metadata.get("retrieval") or {}).get("terminal_reason") == "cap_exceeded"
    retryable = reason is not None or metadata.get("retryable") is True
    if reason is not None:
        suggestion = "Retry the same call; check that the server's data directory is writable."
    elif capped:
        suggestion = "Narrow the query or split it by year with filters='year:...'."
    elif retryable:
        suggestion = "Retryable: repeat the same call; or split the query by year with filters='year:...'."
    elif metadata.get("error_kind") == "validation":
        suggestion = "Correct the query; the same call fails again."
    else:
        suggestion = "Not a transient failure: change the query or split it by year with filters='year:...'."
    message = reason or str(failed.error if failed is not None else "")
    history = metadata.get("pubmed_history") or {}
    asked = str(history.get("logical_query") or history.get("physical_query") or "")
    if ignored := misreading_note(diagnostics_from_snapshot(history), zero_hits=False, query=asked):
        message += f". {ignored}"
    if output_format in {"json", "toon"}:
        payload = {
            "success": False,
            "tool": "unified_search",
            "error": message,
            "suggestion": suggestion,
            "retryable": retryable,
            "obtained": len(pmids),
            "obtained_pmids": ",".join(pmids),
            "search_run": compact_search_run_handoff(run),
        }
        return serialize_structured_payload(payload, output_format)
    response = ResponseFormatter.error(message, suggestion=suggestion, tool_name="unified_search")
    if pmids:
        response += f"\n\nPMIDs obtained before the failure ({len(pmids)}): {','.join(pmids)}"
    return response + search_run_markdown_note(run)


async def _query_notes(outcome: PipelineModeOutcome, query: str, total: int, searcher: Any) -> dict[str, str]:
    """The executed query when it differs from the input, how PubMed read it, and what left it without hits."""
    history: dict[str, Any] = next(
        (
            step.metadata["pubmed_history"]
            for step in outcome.step_results.values()
            if "pubmed_history" in step.metadata
        ),
        {},
    )
    executed = str(history.get("physical_query") or query)
    logical = str(history.get("logical_query") or query)
    emptied = [] if total else await why_nothing(searcher, executed, budget_seconds=EMPTY_RESULT_BUDGET_SECONDS)
    notes = {
        "pubmed_query": executed if executed != query else "",
        "pubmed_reading": misreading_note(diagnostics_from_snapshot(history), zero_hits=not total, query=logical),
        "no_hits": "; ".join(emptied),
    }
    return {key: note for key, note in notes.items() if note}


async def run_full_set(
    request: UnifiedSearchRequest,
    *,
    searcher: Any,
    pipeline_runtime: PipelineToolRuntime | None,
    output_format: str,
) -> str:
    """Persist and page PubMed's complete result set for ``request.query``."""
    if not tools_published(*FOLLOW_UP_TOOLS):
        return ResponseFormatter.error(
            "option 'all' pages records through get_pipeline_history and pipeline_screening, "
            "which this server's tool profile does not publish",
            suggestion="Run the server with PUBMED_TOOL_PROFILE=full, or use unified_search without 'all'.",
            tool_name="unified_search",
            output_format=output_format,
        )
    store = pipeline_runtime.store_for_current_tenant() if pipeline_runtime is not None else None
    if pipeline_runtime is None or store is None:
        return ResponseFormatter.error(
            "option 'all' needs pipeline persistence, which this server has not enabled",
            suggestion="Use unified_search without 'all', or run the server with a writable data directory.",
            tool_name="unified_search",
            output_format=output_format,
        )
    name, config_text = exhaustive_pipeline(request.pubmed_query, min_year=request.min_year, max_year=request.max_year)
    validation = parse_and_validate_config(parse_pipeline_config_text(config_text))
    if not validation.valid or validation.config is None:
        return ResponseFormatter.error(
            "The complete-set pipeline for this query is not valid: " + "; ".join(validation.errors),
            tool_name="unified_search",
            output_format=output_format,
        )
    store.save(name, validation.config, tags=["full-set"], description='unified_search(options="all")')

    journal = await SearchRunJournal.start(
        query=request.query,
        request={"query": request.query, "options": "all", "pipeline": f"saved:{name}"},
    )
    await journal.plan_pipeline(f"saved:{name}", dry_run=False, stop_at="")
    response_format = output_format if output_format in {"json", "toon"} else "markdown"
    outcome = await _execute_pipeline_mode_outcome(f"saved:{name}", response_format, searcher, pipeline_store=store)
    await journal.record_pipeline_outcome(outcome)
    completed_run = await journal.complete_pipeline(outcome)
    if outcome.status not in {"completed", "partial"}:
        return _failure(outcome, output_format=output_format, run=completed_run)
    if outcome.run_id is None:
        return _failure(
            outcome,
            output_format=output_format,
            run=completed_run,
            reason="The complete set was retrieved, but saving its run failed, so it cannot be paged",
        )
    view: RecordView = "pmids" if request.pmids_only else "records"
    try:
        run = store.get_run(name, outcome.run_id)
        page = run_records_page(store, name, run, offset=0, limit=FULL_SET_PAGE_SIZE, view=view)
    except Exception as exc:
        logger.warning("Reading the complete set back failed (%s)", type(exc).__name__)
        return _failure(
            outcome,
            output_format=output_format,
            run=completed_run,
            reason=f"The complete set was retrieved, but reading its saved records failed ({type(exc).__name__})",
        )
    total = page["total"]
    payload: dict[str, Any] = {
        **page,
        "tool": "unified_search",
        "mode": "all",
        "complete": bool((run.retrieval or {}).get("exhaustive")),
    }
    warnings = [*((run.retrieval or {}).get("warnings") or []), *mesh_correction_warnings(outcome.step_results)]
    if warnings:
        payload["warnings"] = warnings
    payload.update(await _query_notes(outcome, request.query, total, searcher))
    if total:
        payload["screen"] = _queue_call(name, outcome.run_id)
    payload["search_run"] = compact_search_run_handoff(completed_run)
    payload["search_status"] = {
        "state": outcome.status,
        "bounded": False,
        "exhaustive": outcome.exhaustive,
        "mode": "all",
    }
    if output_format in {"json", "toon"}:
        return render_run_records(payload, output_format)
    budget = load_settings().response_budget_chars or None
    note = search_run_markdown_note(completed_run)
    return _markdown(payload, budget - len(note) if budget else None) + note


__all__ = ["run_full_set"]
