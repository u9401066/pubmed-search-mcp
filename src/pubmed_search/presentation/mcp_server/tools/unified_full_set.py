"""``unified_search(options="all")``: PubMed's complete result set in one call.

Design:
    The ranked ``unified_search`` response is a sample of at most 100 records.
    In the R1 harness, agents asked for every eligible study read that sample
    as the whole result, and ignored a three-call recipe for the complete set.
    This mode makes the complete set one call: it saves the exhaustive pipeline
    for the query and year range (``application.pipeline.full_set``), runs it
    through the ordinary pipeline path (E-utilities History Server, PRISMA-S
    run record, screening-queue registration) and returns the first page of
    one-line records with the calls for the next page and the screening queue.

Maintenance:
    No retrieval or persistence logic lives here: saving, running and paging
    are the pipeline store, ``_execute_pipeline_mode_outcome`` and the records
    view of ``get_pipeline_history``. Record pages stay within the response
    budget through ``fit_record_list_to_budget``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pubmed_search.application.pipeline.config_parser import parse_pipeline_config_text
from pubmed_search.application.pipeline.full_set import FULL_SET_PAGE_SIZE, exhaustive_pipeline
from pubmed_search.application.pipeline.validator import parse_and_validate_config
from pubmed_search.shared.settings import load_settings

from .agent_output import fit_record_list_to_budget, tools_published
from .pipeline_tools import _get_pipeline_history_impl
from .search_run_journal import SearchRunJournal, compact_search_run_handoff, search_run_markdown_note
from .tool_response import ResponseFormatter
from .unified_pipeline import _execute_pipeline_mode_outcome

if TYPE_CHECKING:
    from pubmed_search.application.unified.request import UnifiedSearchRequest

    from .pipeline_tools import PipelineToolRuntime


# The calls this mode hands the agent; a tool profile without them cannot use it.
FOLLOW_UP_TOOLS = ("get_pipeline_history", "pipeline_screening")


def _page_call(name: str, run_id: str, offset: int) -> str:
    # Pinned to this run: a later run of the same query must not change the set mid-paging.
    return (
        f'get_pipeline_history(name="{name}", run_id="{run_id}", view="records", '
        f"offset={offset}, limit={FULL_SET_PAGE_SIZE})"
    )


def _queue_call(name: str, run_id: str) -> str:
    return (
        # 15 records with abstracts stay well inside the response budget.
        f'pipeline_screening(request={{"action":"queue","pipeline":"{name}","run_id":"{run_id}",'
        '"limit":15,"include_abstract":true}})'
    )


def _markdown_lines(payload: dict[str, Any], shown: int) -> list[str]:
    status = "complete set" if payload["complete"] else "INCOMPLETE set"
    records = payload["records"][:shown]
    lines = [
        f"## PubMed {status}: {payload['total']} records",
        "",
        f"Saved as pipeline `{payload['pipeline']}` (run `{payload['run_id']}`). "
        f"Records {payload['offset'] + 1}-{payload['offset'] + len(records)} of {payload['total']}:",
        "",
    ]
    for index, row in enumerate(records, start=payload["offset"] + 1):
        meta = ", ".join(str(row[key]) for key in ("journal", "year") if row.get(key))
        lines.append(
            f"{index}. {row.get('title') or '(no title)'}" + (f" — {meta}" if meta else "") + f" · PMID {row['pmid']}"
        )
    lines.append("")
    next_offset = shown if shown < len(payload["records"]) else payload.get("next_offset")
    if next_offset is not None:
        next_page = _page_call(payload["pipeline"], payload["run_id"], next_offset)
        lines.append(f"Next page: `{next_page}` (repeat until `next_offset` is null).")
    lines.append(f"Screen with abstracts and record decisions: `{payload['screen']}`.")
    return lines


def _markdown(payload: dict[str, Any], budget_chars: int | None) -> str:
    """One line per record, as many as the response budget holds; the next page starts after them."""
    shown = len(payload["records"])
    text = "\n".join(_markdown_lines(payload, shown))
    while budget_chars and len(text) > budget_chars and shown > 1:
        shown = max(1, shown - max(1, (len(text) - budget_chars) // 120))
        text = "\n".join(_markdown_lines(payload, shown))
    return text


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
    name, config_text = exhaustive_pipeline(request.query, min_year=request.min_year, max_year=request.max_year)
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
        # Cap exceeded (more than 10,000 records) or retrieval failed: the
        # pipeline response already explains it and names the next step.
        from .unified_runner import _attach_search_run_to_error

        return _attach_search_run_to_error(outcome.response, output_format=response_format, run=completed_run)
    if outcome.run_id is None:
        # The records were retrieved but their run was not saved: there is nothing to page.
        from .unified_runner import _attach_search_run_to_error

        return _attach_search_run_to_error(
            ResponseFormatter.error(
                "The complete set was retrieved but its run could not be saved, so it cannot be paged",
                suggestion="Retry the same call; check that the server's data directory is writable.",
                tool_name="unified_search",
                output_format=output_format,
            ),
            output_format=response_format,
            run=completed_run,
        )
    run_id = outcome.run_id

    page = json.loads(
        _get_pipeline_history_impl(
            runtime=pipeline_runtime,
            tool_name="unified_search",
            name=name,
            limit=FULL_SET_PAGE_SIZE,
            run_id=run_id,
            view="records",
            offset=0,
        )
    )
    next_offset = page.get("next_offset")
    retrieval = page.get("retrieval") or {}
    payload: dict[str, Any] = {
        "tool": "unified_search",
        "mode": "all",
        "complete": bool(retrieval.get("exhaustive")),
        "total": page.get("total", 0),
        "pipeline": name,
        "run_id": run_id,
        "offset": 0,
        "records": page.get("records") or [],
        "next_offset": next_offset,
        "next_page": _page_call(name, run_id, next_offset) if next_offset is not None else None,
        "screen": _queue_call(name, run_id),
        "search_run": compact_search_run_handoff(completed_run),
        "search_status": {"state": outcome.status, "bounded": False, "exhaustive": outcome.exhaustive, "mode": "all"},
    }
    budget = load_settings().response_budget_chars or None
    if output_format in {"json", "toon"}:

        def paged(candidate: dict[str, Any], shown: int) -> dict[str, Any]:
            # Budget trimming shows fewer records: the next page starts after them.
            if shown < len(payload["records"]):
                candidate["next_offset"] = shown
                candidate["next_page"] = _page_call(name, run_id, shown)
            return candidate

        return fit_record_list_to_budget(
            payload,
            key="records",
            output_format=output_format,
            budget_chars=budget,
            remainder_call=lambda rest: _page_call(name, run_id, len(payload["records"]) - len(rest)),
            adjust=paged,
        )
    note = search_run_markdown_note(completed_run)
    return _markdown(payload, budget - len(note) if budget else None) + note


__all__ = ["run_full_set"]
