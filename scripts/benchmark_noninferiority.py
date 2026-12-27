"""R8: run prepared literature tasks with and without the plugin, for an agent that has a shell.

A task file is JSON: ``id``, ``prompt``, ``schema`` (JSON Schema of the answer), ``key``, and ``grading``, a list of
``{path, kind, weight}`` with kind ``exact``, ``number`` (``tol``), ``set_f1`` or ``map_accuracy`` (``id_field``,
``fields``). Task files stay out of the repository: a published key can be found by the agent under test.

    uv run python scripts/benchmark_noninferiority.py --tasks-dir DIR --output DIR --model <model> --cap 10 \
        --plugin-dir DIR --hide DIR [--arms P-shell] [--survey]

Design: docs/design/SHELL_NONINFERIORITY_BENCHMARK.md
"""

from __future__ import annotations

import argparse
import functools
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import benchmark_claude_code_harness as harness


def _at(value: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return " ".join(str(value).split()).lower()


def _same(answer: Any, key: Any, tolerance: float) -> bool:
    if isinstance(key, list):  # a list in a cell is a set: no task asks for an order
        return isinstance(answer, list) and {_identifier(x) for x in answer} == {_identifier(x) for x in key}
    answer, key = _plain(answer), _plain(key)
    if isinstance(key, float) and not isinstance(answer, bool):
        try:
            return abs(float(answer) - key) <= tolerance
        except (TypeError, ValueError):
            return False
    return bool(answer == key)


def _identifier(value: Any) -> str:
    return str(_plain(value)).removesuffix(".0")


def grade_part(rule: dict[str, Any], answer: dict[str, Any], key: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """The share of one part of the answer that is right, and what is not."""
    got, want = _at(answer, rule["path"]), _at(key, rule["path"])
    tolerance = float(rule.get("tol") or 0)
    if rule["kind"] in {"exact", "number"}:
        return float(_same(got, want, tolerance)), {}
    if rule["kind"] == "set_f1":
        found, wanted = {_identifier(x) for x in got or []}, {_identifier(x) for x in want or []}
        share = 2 * len(found & wanted) / (len(found) + len(wanted)) if found or wanted else 1.0
        return share, {"missing": sorted(wanted - found), "extra": sorted(found - wanted)}
    if rule["kind"] == "map_accuracy":
        name = rule["id_field"]
        rows = {_identifier(row.get(name)): row for row in got or [] if isinstance(row, dict)}
        keys = {_identifier(row.get(name)): row for row in want or []}
        wrong = [
            item
            for item, row in keys.items()
            if item not in rows or not all(_same(rows[item].get(f), row.get(f), tolerance) for f in rule["fields"])
        ]
        extra = [item for item in rows if item not in keys]
        return (len(keys) - len(wrong)) / ((len(keys) + len(extra)) or 1), {"wrong": wrong, "extra": extra}
    raise ValueError(rule["kind"])


def grade(task: dict[str, Any], answer: dict[str, Any], _client: Any = None) -> dict[str, Any]:
    parts = [grade_part(rule, answer, task["key"]) for rule in task["grading"]]
    score = sum(share * rule["weight"] for (share, _), rule in zip(parts, task["grading"], strict=True))
    return {
        "score": round(score, 4),
        "perfect": score > 0.9999,
        "limitations": answer.get("limitations"),
        "parts": [
            {"path": rule["path"], "kind": rule["kind"], "score": round(share, 4), **detail}
            for (share, detail), rule in zip(parts, task["grading"], strict=True)
        ],
    }


def load_tasks(directory: Path) -> dict[str, harness.Task]:
    tasks = {}
    for path in sorted(directory.glob("*.json")):
        task = json.loads(path.read_text(encoding="utf-8"))
        if abs(sum(rule["weight"] for rule in task["grading"]) - 1) > 1e-6 or not grade(task, task["key"])["perfect"]:
            raise SystemExit(f"{path}: the weights must add up to 1 and the key must score 1")
        tasks[task["id"]] = harness.Task(
            task["id"],
            task["prompt"],
            task["schema"],
            functools.partial(grade, task),
            leak_markers=tuple(task.get("leak_markers") or ()),
        )
    return tasks


def plugin_server(plugin_dir: Path, _profile: str, state: Path, _command: str | None = None) -> dict[str, Any]:
    """The server as the plugin itself starts it, with a private state directory and a generic contact."""
    server = json.loads((plugin_dir / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pubmed-search"]
    server["env"] |= {"PUBMED_DATA_DIR": str(state), "NCBI_EMAIL": "benchmark@example.invalid"}
    return {"mcpServers": {harness.MCP_SERVER_NAME: server}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks-dir", type=Path, required=True)
    parser.add_argument("--tasks", help="comma-separated ids; default: all")
    parser.add_argument("--arms", default="A-shell,P-shell")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--cap", type=float, required=True, help="US dollars; no task starts beyond it")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--plugin-dir", type=Path, required=True)
    parser.add_argument("--hide", action="append", default=[], help="a path the agent must not see")
    parser.add_argument("--survey", action="store_true", help="the finished session rates the tools it had")
    parser.add_argument("--at-once", type=int, default=1, help="tasks running at the same time")
    args = parser.parse_args()
    harness.mcp_config = functools.partial(plugin_server, args.plugin_dir)
    tasks = load_tasks(args.tasks_dir)
    names, arms = args.tasks.split(",") if args.tasks else list(tasks), args.arms.split(",")
    spent = 0.0

    def one(name: str, arm: str) -> dict[str, Any]:
        output = args.output / f"{name}-{arm}"
        if (output / "row.json").exists():
            return json.loads((output / "row.json").read_text(encoding="utf-8"))
        # The agent without the plugin must not come across its files.
        hide = [*args.hide, str(args.plugin_dir)] if arm.startswith("A-") else args.hide
        return harness.run_one(
            tasks[name],
            arm,
            args.model,
            output,
            None,
            args.timeout,
            hide=hide,
            plugin_dir=args.plugin_dir,
            survey=args.survey,
        )

    for start in range(0, len(names), args.at_once):
        if spent >= args.cap:
            sys.exit(f"cost cap reached before {names[start]}")
        cells = [(name, arm) for name in names[start : start + args.at_once] for arm in arms]
        with ThreadPoolExecutor(len(cells)) as pool:
            rows = list(pool.map(lambda cell: one(*cell), cells))
        for row in rows:
            survey = row.get("survey") or {}
            spent += row["cost_usd"] + survey.get("cost_usd", 0.0)
            ratings = {tool["name"]: tool["satisfaction"] for tool in (survey.get("answer") or {}).get("tools", [])}
            print(
                f"{row['task']} {row['arm']} score={row['grade']['score']} cost=${row['cost_usd']:.2f} "
                f"wall={row['wall_s']}s leak={len(row['leak'])} {ratings or ''} spent=${spent:.2f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
