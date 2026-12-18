"""Summarize Claude Code harness runs from one or more output directories.

Reads every ``<output>/<model>/<task>-<arm>-<repeat>/row.json`` written by
``benchmark_claude_code_harness.py`` (no model calls, no grading). For recall
tasks it also reads the transcripts and splits each gold record into: answered,
seen in a tool result but dropped from the answer (a screening/synthesis loss)
or never seen (a retrieval loss). Runs whose tool calls reached the source
review are reported, and recall is also given without them.

Usage::

    uv run python scripts/analyze_claude_code_harness.py --run baseline=/runs/a --run fix=/runs/b \\
        --output summary.json

A ``label=`` prefix renames the arms of that directory (``P`` -> ``P+label``),
so runs of a changed plugin version stay separate from the baseline.

``--regrade S8`` re-runs a task's grader on the stored answers (live E-utilities),
so runs graded under an earlier rule are scored under the current one; the
stored grade is kept as ``grade_at_run``.

Every run also gets a friction trace (``friction_trace``): each tool call is
classified from the transcript alone with fixed rules, never by asking a model.
The summary's ``friction`` section gives, per cell, the mean count per run of
each kind, which server tools the runs adopted, and the tools behind each kind.
It is where agent-facing problems (spilled or empty results, web fallbacks,
errors) show up as numbers that a fix must move.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmark_claude_code_harness import (
    MCP_SERVER_NAME,
    TASKS,
    aggregate_cells,
    clef_gold,
    leak_markers_found,
)

RECALL_TOPICS = {"S2a": "CD010023", "S2b": "CD009551"}
_PMID = re.compile(r"(?<!\d)(\d{7,8})(?!\d)")
_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228}


def _transcript_events(run_dir: Path) -> list[dict[str, Any]]:
    events = []
    for name in ("transcript.jsonl", "transcript-stage2.jsonl"):
        path = run_dir / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


SERVER_PREFIX = f"mcp__{MCP_SERVER_NAME}__"
FRICTION_KINDS = ("error", "spilled", "spill_read", "wasted_repeat", "empty", "web_fallback")
LARGE_RESULT_CHARS = 40_000
# Claude Code replaces an over-long tool result with a pointer to a saved file.
_SPILLED = re.compile(r"exceeds maximum allowed tokens|Output has been saved to")
_SAVED_PATH = re.compile(r"saved to (\S+?)\.?\s")
_EMPTY = re.compile(r'"(?:total|count|returned|total_count)":\s*0\b|No (?:results|articles) found', re.IGNORECASE)
_ERROR_PAYLOAD = re.compile(r'^\s*\{\s*"(?:success":\s*false|error")|^\s*(?:Error|\u274c)', re.IGNORECASE)
_WEB_COMMAND = re.compile(r"\bcurl\b|\bwget\b|https?://")


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(item.get("text", "")) if isinstance(item, dict) else str(item) for item in content)
    return json.dumps(content, ensure_ascii=False)


def _tool_family(name: str, tool_input: dict[str, Any]) -> str:
    if name.startswith(SERVER_PREFIX):
        return "server"
    if name in {"WebFetch", "WebSearch"} or (
        name == "Bash" and _WEB_COMMAND.search(str(tool_input.get("command", "")))
    ):
        return "web"
    if name in {"Read", "Grep", "Glob"}:
        return "file"
    return "other"


def friction_trace(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify every tool call of one run with fixed rules (no model judges).

    A call can have several kinds:

    - ``error``: the host marked the result an error, or the payload is one.
      A result the host saved to disk is ``spilled``, not an error.
    - ``spilled``: the host saved the result to a file instead of showing it.
    - ``spill_read``: a Read/Grep/Glob call on such a saved result.
    - ``wasted_repeat``: the same tool, input and result as an earlier call.
      Cursor-style calls (``next_batch``) repeat their input, not their result.
    - ``empty``: the result reports zero records.
    - ``web_fallback``: a web call (WebFetch, WebSearch, curl) in a run that
      also called this server, i.e. the agent went around the server.

    ``large_results`` counts shown results over ``LARGE_RESULT_CHARS``: a cost
    signal, not a failure.
    """
    uses: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    results: dict[str, dict[str, Any]] = {}
    for event in events:
        message = event.get("message")
        if event.get("type") not in {"assistant", "user"} or not isinstance(message, dict):
            continue
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("id"):
                if block["id"] not in uses:
                    order.append(block["id"])
                uses[block["id"]] = block
            elif block.get("type") == "tool_result" and block.get("tool_use_id"):
                results[block["tool_use_id"]] = block
    server_used = any(str(uses[call_id].get("name", "")).startswith(SERVER_PREFIX) for call_id in order)
    saved_paths: set[str] = set()
    seen: set[tuple[str, str, str]] = set()
    calls: list[dict[str, Any]] = []
    large = 0
    for call_id in order:
        use = uses[call_id]
        name = str(use.get("name", ""))
        raw_input = use.get("input")
        tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
        result = results.get(call_id, {})
        text = _result_text(result.get("content"))
        kinds: list[str] = []
        if _SPILLED.search(text[:500]):
            kinds.append("spilled")
            saved_paths.update(_SAVED_PATH.findall(text[:500]))
        elif result.get("is_error") or _ERROR_PAYLOAD.search(text[:200]):
            kinds.append("error")
        elif len(text) > LARGE_RESULT_CHARS:
            large += 1
        key = (name, json.dumps(tool_input, sort_keys=True, ensure_ascii=False), text)
        if key in seen:
            kinds.append("wasted_repeat")
        seen.add(key)
        family = _tool_family(name, tool_input)
        if family == "file" and any(path in json.dumps(tool_input) for path in saved_paths):
            kinds.append("spill_read")
        if not kinds and _EMPTY.search(text[:2000]):
            kinds.append("empty")
        if family == "web" and server_used:
            kinds.append("web_fallback")
        calls.append({"tool": name.removeprefix(SERVER_PREFIX), "family": family, "chars": len(text), "kinds": kinds})
    counts = Counter(kind for call in calls for kind in call["kinds"])
    return {
        "calls": len(calls),
        "by_family": dict(Counter(call["family"] for call in calls)),
        "server_tools": sorted({call["tool"] for call in calls if call["family"] == "server"}),
        "friction": {kind: counts.get(kind, 0) for kind in FRICTION_KINDS},
        "friction_tools": {
            kind: dict(Counter(call["tool"] for call in calls if kind in call["kinds"]))
            for kind in FRICTION_KINDS
            if counts.get(kind)
        },
        "large_results": large,
        "result_chars": sum(call["chars"] for call in calls),
    }


def friction_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean friction per run for one cell, with server-tool adoption."""
    traces = [item["friction"] for item in items if item.get("friction")]
    if not traces:
        return {"runs": 0}
    runs = len(traces)
    adoption = Counter(tool for trace in traces for tool in trace["server_tools"])
    tools: dict[str, Counter[str]] = {}
    for trace in traces:
        for kind, by_tool in trace["friction_tools"].items():
            tools.setdefault(kind, Counter()).update(by_tool)
    return {
        "runs": runs,
        "calls_per_run": round(sum(trace["calls"] for trace in traces) / runs, 1),
        "per_run": {kind: round(sum(trace["friction"][kind] for trace in traces) / runs, 2) for kind in FRICTION_KINDS},
        "large_results_per_run": round(sum(trace["large_results"] for trace in traces) / runs, 2),
        "runs_using_server_tool": dict(adoption.most_common()),
        "tools_by_kind": {kind: dict(counter.most_common(5)) for kind, counter in tools.items()},
    }


def recall_trace(run_dir: Path, gold: set[str], answered: set[str]) -> dict[str, Any]:
    """Where each gold record was lost, and which complete-set tools the run used."""
    seen: set[str] = set()
    tools: list[str] = []
    for event in _transcript_events(run_dir):
        for block in event.get("message", {}).get("content", []) if isinstance(event.get("message"), dict) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                seen |= set(_PMID.findall(json.dumps(block.get("content"))))
            elif block.get("type") == "tool_use":
                tools.append(str(block.get("name", "")).replace("mcp__pubmed-search__", ""))
    return {
        "gold": len(gold),
        "answered": len(gold & answered),
        "seen_but_dropped": len((gold & seen) - answered),
        "never_seen": len(gold - seen - answered),
        "used_save_pipeline": "save_pipeline" in tools,
        "used_record_pages": "get_pipeline_history" in tools,
    }


def load_rows(runs: list[tuple[str | None, Path]], regrade: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    rows = []
    client = httpx.Client(timeout=60) if regrade else None
    for label, root in runs:
        for row_path in sorted(root.glob("*/*/row.json")):
            row = json.loads(row_path.read_text())
            row["answer"] = row.get("answer")
            if label:
                row["arm"] = f"{row['arm']}+{label}"
            task = row["task"]
            # Re-judge leaks from the transcript with the current rule, not the one the run used.
            lines = [
                line
                for name in ("transcript.jsonl", "transcript-stage2.jsonl")
                if (row_path.parent / name).exists()
                for line in (row_path.parent / name).read_text().splitlines()
            ]
            row["leak"] = leak_markers_found(lines, TASKS[task].leak_markers) if task in TASKS else []
            if client is not None and task in regrade and isinstance(row["answer"], dict) and row.get("grade"):
                row["grade_at_run"] = row["grade"]
                row["grade"] = TASKS[task].grade(row["answer"], client)
            if task in RECALL_TOPICS:
                answered = set(row["grade"].get("returned_pmids") or [])
                row["trace"] = recall_trace(row_path.parent, clef_gold(RECALL_TOPICS[task]), answered)
            events = _transcript_events(row_path.parent)
            row["friction"] = friction_trace(events) if events else None
            rows.append(row)
    return rows


def _welch(a: list[float], b: list[float]) -> dict[str, float] | None:
    """Mean difference b - a with an approximate 95% interval (Welch)."""
    if len(a) < 2 or len(b) < 2:
        return None
    va, vb = statistics.variance(a) / len(a), statistics.variance(b) / len(b)
    se = (va + vb) ** 0.5
    if se == 0:
        return {"diff": round(statistics.mean(b) - statistics.mean(a), 3), "ci95": 0.0}
    df = (va + vb) ** 2 / ((va**2) / (len(a) - 1) + (vb**2) / (len(b) - 1))
    t = _T95.get(round(df), 1.96) if df < 10.5 else 1.96 + 2.4 / df  # close to the t quantile above 10 df
    return {"diff": round(statistics.mean(b) - statistics.mean(a), 3), "ci95": round(t * se, 3)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cells = aggregate_cells(rows)
    comparisons: dict[str, Any] = {}
    traces: dict[str, Any] = {}
    friction: dict[str, Any] = {}
    for model, tasks in cells.items():
        for task, arms in tasks.items():
            for arm in arms:
                items = [r for r in rows if (r["model"], r["task"], r["arm"]) == (model, task, arm)]
                friction.setdefault(model, {}).setdefault(task, {})[arm] = friction_summary(items)
            scores = {
                arm: [
                    float(r["grade"]["score"]) for r in rows if (r["model"], r["task"], r["arm"]) == (model, task, arm)
                ]
                for arm in arms
            }
            if "A" in scores:
                for arm, arm_scores in scores.items():
                    if arm != "A":
                        comparisons.setdefault(model, {}).setdefault(task, {})[f"{arm}-A"] = _welch(
                            scores["A"], arm_scores
                        )
            if task in RECALL_TOPICS:
                for arm in arms:
                    items = [r for r in rows if (r["model"], r["task"], r["arm"]) == (model, task, arm)]
                    # A run without a structured answer has no recall field: it recalled nothing.
                    clean = [float(r["grade"].get("recall", 0.0)) for r in items if not r.get("leak")]
                    traces.setdefault(model, {}).setdefault(task, {})[arm] = {
                        "runs": len(items),
                        "leaked_runs": sum(bool(r.get("leak")) for r in items),
                        "recall_without_leaks": round(statistics.mean(clean), 3) if clean else None,
                        **{
                            key: round(statistics.mean(r["trace"][key] for r in items), 2)
                            for key in ("answered", "seen_but_dropped", "never_seen")
                        },
                        "runs_saving_full_set": sum(r["trace"]["used_save_pipeline"] for r in items),
                        "runs_paging_full_set": sum(r["trace"]["used_record_pages"] for r in items),
                    }
    total_cost = round(sum(r["cost_usd"] for r in rows), 2)
    return {
        "runs": len(rows),
        "cost_usd": total_cost,
        "cells": cells,
        "differences": comparisons,
        "recall": traces,
        "friction": friction,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="append", required=True, help="[label=]output directory; repeatable")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--regrade", default="", help="comma-separated tasks to re-grade with the current grader")
    args = parser.parse_args()
    runs: list[tuple[str | None, Path]] = []
    for value in args.run:
        label, _, path = value.rpartition("=")
        runs.append((label or None, Path(path)))
    rows = load_rows(runs, frozenset(filter(None, args.regrade.split(","))))
    unknown = sorted({row["task"] for row in rows} - set(TASKS))
    if unknown:
        parser.error(f"unknown tasks: {unknown}")
    summary = summarize(rows)
    text = json.dumps(summary, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n")
    sys.stdout.write(text + "\n")


if __name__ == "__main__":
    main()
