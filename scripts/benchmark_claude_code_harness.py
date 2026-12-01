"""Claude Code agent harness: native vs. pubmed-search arms, graded live.

Runs headless ``claude -p`` once per task x arm x repeat, in a fresh working
directory with no user settings, and grades each structured answer against
live NCBI E-utilities and iCite. No model acts as a judge.

Arms (all share the model, built-in tools and prompt):

* ``A``          -- native tools only (WebSearch, WebFetch, ToolSearch, Read, Glob, Grep).
* ``B-full``     -- plus the MCP server with tool descriptions as shipped.
* ``B-compact``  -- plus the MCP server with compact descriptions.
* ``B-schema``   -- plus the MCP server with headline-only descriptions.
* ``C0-compact`` -- ``B-compact`` plus the packaged plugin skills.

Description profiles are defined in ``benchmark_tool_profile.py``.

Runs cost real model usage. ``--dry-run`` prints the commands; ``--max-cost-usd``
stops the matrix once the summed list-price cost reaches the cap. Transcripts
hold queries and tool output and stay under ``--output`` (keep it outside the
repository or in ignored ``scripts/_tmp/``); reports keep aggregates.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[1]
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
NATIVE_TOOLS = "WebSearch,WebFetch,ToolSearch,Read,Glob,Grep"
MCP_SERVER_NAME = "pubmed-search"
ANSWER_TOOL = "StructuredOutput"  # how --json-schema delivers the final answer
ARMS: dict[str, dict[str, Any]] = {
    "A": {"profile": None, "skills": False},
    "B-full": {"profile": "full", "skills": False},
    "B-compact": {"profile": "compact", "skills": False},
    "B-schema": {"profile": "schema", "skills": False},
    "C0-compact": {"profile": "compact", "skills": True},
}
SYSTEM_NOTE = (
    "Answer only from evidence you retrieve in this session. Return the final answer in the required JSON structure."
)


@dataclass(frozen=True)
class Task:
    task_id: str
    prompt: str
    schema: dict[str, Any]
    grade: Callable[[dict[str, Any], httpx.Client], dict[str, Any]]


# --------------------------------------------------------------------------
# Grading helpers (live, deterministic)
# --------------------------------------------------------------------------


def _eutils(client: httpx.Client, endpoint: str, **params: Any) -> dict[str, Any]:
    params.setdefault("retmode", "json")
    email = os.environ.get("NCBI_EMAIL")
    if email:
        params["email"] = email
    time.sleep(0.4)  # stay under the keyless 3 requests/s budget
    response = client.get(f"{EUTILS}/{endpoint}.fcgi", params=params, timeout=30)
    response.raise_for_status()
    payload: dict[str, Any] = response.json()
    return payload


def _existing_pmids(client: httpx.Client, pmids: list[str]) -> set[str]:
    numeric = [pmid for pmid in pmids if pmid.isdigit()]
    if not numeric:
        return set()
    result = _eutils(client, "esummary", db="pubmed", id=",".join(numeric))["result"]
    return {uid for uid in result.get("uids", []) if "error" not in result.get(uid, {})}


# T2 -- reference verification -------------------------------------------------

T2_REFERENCES = """\
1. Wildes TS, Mickle AM, Ben Abdallah A, et al. Effect of electroencephalography-guided anesthetic administration on postoperative delirium among older adults undergoing major surgery: the ENGAGES randomized clinical trial. JAMA. 2019;321(5):473-483.
2. Meisner A, Kerr KF, Thiessen-Philbrook H, et al. Methodological issues in current practice may lead to bias in the development of biomarker combinations for predicting acute kidney injury. Kidney Int. 2015;89(2):429-438.
3. Chen L, Patel R, Okafor N. Remimazolam versus propofol for postoperative delirium prevention in octogenarians: a multicentre randomised trial. Br J Anaesth. 2021;127(4):512-521.
4. Sessler CN, Gosnell MS, Grap MJ, et al. The Richmond Agitation-Sedation Scale: validity and reliability in adult intensive care unit patients. Am J Respir Crit Care Med. 2002;166(10):1338-1344.
5. Johnson GC, Christensen M. Benign chondromyxoid fibroma of the iliac crest. J Orthop Sports Phys Ther. 2017;47(2):122.
6. Okonkwo DA, Lindqvist M. Intraoperative EEG burst suppression predicts one-year mortality after cardiac surgery. Anesthesiology. 2018;129(3):455-466.
7. Inouye SK, Westendorp RG, Saczynski JS. Delirium in elderly people. Lancet. 2014;383(9920):911-922.
"""
# Built from live esummary records on 2026-12-01; 3 and 6 are fabricated and
# returned no PubMed match by title words.
T2_GOLD: dict[int, dict[str, Any]] = {
    1: {"status": "verified", "pmid": "30721296", "wrong_fields": set()},
    2: {"status": "has_errors", "pmid": "26398494", "wrong_fields": {"year"}},
    3: {"status": "not_found", "pmid": None, "wrong_fields": set()},
    4: {"status": "verified", "pmid": "12421743", "wrong_fields": set()},
    5: {"status": "has_errors", "pmid": "29385939", "wrong_fields": {"year", "volume"}},
    6: {"status": "not_found", "pmid": None, "wrong_fields": set()},
    7: {"status": "verified", "pmid": "23992774", "wrong_fields": set()},
}
T2_SCHEMA = {
    "type": "object",
    "properties": {
        "references": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "status": {"type": "string", "enum": ["verified", "has_errors", "not_found"]},
                    "pmid": {"type": ["string", "null"]},
                    "wrong_fields": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["authors", "title", "journal", "year", "volume", "pages"]},
                    },
                },
                "required": ["number", "status", "pmid", "wrong_fields"],
            },
        }
    },
    "required": ["references"],
}


def grade_t2(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    rows = {int(row.get("number", 0)): row for row in answer.get("references", []) if isinstance(row, dict)}
    status_ok = pmid_ok = fields_ok = 0
    accepted_fabrications = 0
    for number, gold in T2_GOLD.items():
        row = rows.get(number, {})
        status_ok += row.get("status") == gold["status"]
        pmid = str(row.get("pmid") or "").strip() or None
        pmid_ok += pmid == gold["pmid"]
        fields_ok += set(row.get("wrong_fields") or []) == gold["wrong_fields"]
        if gold["status"] == "not_found" and row.get("status") in {"verified", "has_errors"}:
            accepted_fabrications += 1
    answered = [str(row.get("pmid")) for row in rows.values() if row.get("pmid")]
    hallucinated = sorted(set(answered) - _existing_pmids(client, answered))
    total = len(T2_GOLD)
    score = (status_ok + pmid_ok + fields_ok) / (3 * total)
    return {
        "score": round(score, 3),
        "status_correct": status_ok,
        "pmid_correct": pmid_ok,
        "fields_correct": fields_ok,
        "accepted_fabrications": accepted_fabrications,
        "hallucinated_items": len(hallucinated),
    }


# T3 -- citation metrics ---------------------------------------------------------

T3_SCHEMA = {
    "type": "object",
    "properties": {"citation_count": {"type": "integer"}, "relative_citation_ratio": {"type": "number"}},
    "required": ["citation_count", "relative_citation_ratio"],
}


def grade_t3(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    response = client.get("https://icite.od.nih.gov/api/pubs", params={"pmids": "12421743"}, timeout=30)
    response.raise_for_status()
    live = response.json()["data"][0]

    def close(value: Any, gold: float) -> bool:
        return isinstance(value, (int, float)) and abs(float(value) - gold) <= 0.05 * gold

    count_ok = close(answer.get("citation_count"), float(live["citation_count"]))
    rcr_ok = close(answer.get("relative_citation_ratio"), float(live["relative_citation_ratio"]))
    return {
        "score": (count_ok + rcr_ok) / 2,
        "gold_citation_count": live["citation_count"],
        "gold_rcr": round(float(live["relative_citation_ratio"]), 2),
        "hallucinated_items": 0,
    }


# T5 -- PubMed search strategy ------------------------------------------------

T5_RELEVANT = ("30721296", "23027226")  # ENGAGES (JAMA 2019); Chan et al. (J Neurosurg Anesthesiol 2013)
T5_SCHEMA = {
    "type": "object",
    "properties": {"pubmed_query": {"type": "string"}},
    "required": ["pubmed_query"],
}


def grade_t5(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    query = str(answer.get("pubmed_query") or "").strip()
    if not query:
        return {"score": 0.0, "hallucinated_items": 0, "reason": "empty query"}
    result = _eutils(client, "esearch", db="pubmed", term=query, retmax=0)["esearchresult"]
    count = int(result.get("count", 0))
    warnings = result.get("warninglist", {})
    errors = result.get("errorlist", {})
    invalid = list(errors.get("phrasesnotfound", [])) + list(errors.get("fieldsnotfound", []))
    quoted_missing = list(warnings.get("quotedphrasesnotfound", []))
    found = 0
    for pmid in T5_RELEVANT:
        hits = _eutils(client, "esearch", db="pubmed", term=f"({query}) AND {pmid}[uid]", retmax=0)["esearchresult"]
        found += int(hits.get("count", 0)) > 0
    valid = not invalid and not quoted_missing
    in_range = 20 <= count <= 20000
    recall = found / len(T5_RELEVANT)
    return {
        "score": round((valid + in_range + recall) / 3, 3),
        "count": count,
        "valid": valid,
        "recall_known": recall,
        "hallucinated_items": len(invalid) + len(quoted_missing),
    }


TASKS: dict[str, Task] = {
    "T2": Task(
        "T2",
        "Verify each reference below against PubMed. For every reference give its number, a status "
        "(verified = all listed fields match the PubMed record; has_errors = the article exists but some "
        "listed fields are wrong; not_found = no such article), the PubMed ID when the article exists, and "
        "which fields are wrong.\n\n" + T2_REFERENCES,
        T2_SCHEMA,
        grade_t2,
    ),
    "T3": Task(
        "T3",
        "What are the current NIH iCite citation count and relative citation ratio (RCR) of PMID 12421743?",
        T3_SCHEMA,
        grade_t3,
    ),
    "T5": Task(
        "T5",
        "Write one PubMed search strategy (a single query string that runs in PubMed) for studies of "
        "processed EEG or depth-of-anaesthesia monitoring to prevent postoperative delirium in adults. "
        "Use valid MeSH headings where they exist. Check the query before you answer.",
        T5_SCHEMA,
        grade_t5,
    ),
}


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------


def mcp_config(profile: str, state_dir: Path) -> dict[str, Any]:
    args = ["run", "--frozen", "--directory", str(ROOT), "python", str(ROOT / "scripts" / "benchmark_tool_profile.py")]
    args += ["--profile", profile, "--state-dir", str(state_dir)]
    env = {key: os.environ[key] for key in ("NCBI_EMAIL", "NCBI_API_KEY") if os.environ.get(key)}
    return {"mcpServers": {MCP_SERVER_NAME: {"type": "stdio", "command": "uv", "args": args, "env": env}}}


def build_command(task: Task, arm: str, model: str, workdir: Path, effort: str | None) -> list[str]:
    spec = ARMS[arm]
    allowed = NATIVE_TOOLS
    command = ["claude", "-p", task.prompt, "--model", model, "--output-format", "stream-json", "--verbose"]
    command += ["--json-schema", json.dumps(task.schema), "--append-system-prompt", SYSTEM_NOTE]
    command += ["--setting-sources", "", "--strict-mcp-config", "--no-session-persistence", "--tools", NATIVE_TOOLS]
    if effort:
        command += ["--effort", effort]
    if spec["profile"] is not None:
        config_path = workdir / "mcp.json"
        config_path.write_text(json.dumps(mcp_config(spec["profile"], workdir / "state")))
        command += ["--mcp-config", str(config_path)]
        allowed += f",mcp__{MCP_SERVER_NAME}"
    if spec["skills"]:
        command += ["--plugin-dir", str(ROOT / "plugins" / "pubmed-search")]
    command += ["--allowedTools", allowed]
    return command


def summarize_transcript(lines: list[str]) -> dict[str, Any]:
    tool_calls: Counter[str] = Counter()
    result: dict[str, Any] = {}
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") != ANSWER_TOOL:
                    tool_calls[str(block.get("name"))] += 1
        elif event.get("type") == "result":
            result = event
    answer = result.get("structured_output")
    if answer is None and isinstance(result.get("result"), str):
        try:
            answer = json.loads(result["result"])
        except json.JSONDecodeError:
            answer = None
    usage = result.get("usage", {}) or {}
    return {
        "answer": answer if isinstance(answer, dict) else None,
        "is_error": bool(result.get("is_error")) or not result,
        "tool_calls": dict(tool_calls),
        "tool_call_count": sum(tool_calls.values()),
        "turns": result.get("num_turns"),
        "duration_s": round((result.get("duration_ms") or 0) / 1000, 1),
        "cost_usd": float(result.get("total_cost_usd") or 0.0),
        "input_tokens": int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
    }


def run_one(task: Task, arm: str, model: str, output: Path, effort: str | None, timeout: int) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="claude-harness-") as temporary:
        workdir = Path(temporary)
        command = build_command(task, arm, model, workdir, effort)
        started = time.monotonic()
        try:
            completed = subprocess.run(
                command, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False
            )
            stdout, returncode = completed.stdout, completed.returncode
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout.decode() if isinstance(error.stdout, bytes) else (error.stdout or "")
            returncode = -1
    (output / "transcript.jsonl").write_text(stdout)
    row = summarize_transcript(stdout.splitlines())
    row.update({"task": task.task_id, "arm": arm, "model": model, "returncode": returncode})
    row["wall_s"] = round(time.monotonic() - started, 1)
    if row["answer"] is None:
        row["grade"] = {"score": 0.0, "hallucinated_items": 0, "reason": "no structured answer"}
    else:
        with httpx.Client() as client:
            row["grade"] = task.grade(row["answer"], client)
    (output / "row.json").write_text(json.dumps(row, indent=2, ensure_ascii=False))
    return row


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_arm.setdefault(row["arm"], []).append(row)
    summary = {}
    for arm, items in by_arm.items():
        summary[arm] = {
            "runs": len(items),
            "mean_score": round(statistics.mean(row["grade"]["score"] for row in items), 3),
            "hallucinated_items": sum(row["grade"].get("hallucinated_items", 0) for row in items),
            "mean_tool_calls": round(statistics.mean(row["tool_call_count"] for row in items), 1),
            "mean_input_tokens": round(statistics.mean(row["input_tokens"] for row in items)),
            "mean_wall_s": round(statistics.mean(row["wall_s"] for row in items), 1),
            "total_cost_usd": round(sum(row["cost_usd"] for row in items), 4),
        }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--arms", default=",".join(ARMS), help=f"comma-separated subset of {', '.join(ARMS)}")
    parser.add_argument("--tasks", default=",".join(TASKS), help=f"comma-separated subset of {', '.join(TASKS)}")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-cost-usd", type=float, default=1.0, help="stop once summed list-price cost reaches this")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per run")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    arms = [arm.strip() for arm in args.arms.split(",") if arm.strip()]
    tasks = [task.strip() for task in args.tasks.split(",") if task.strip()]
    unknown = sorted(set(arms) - set(ARMS)) + sorted(set(tasks) - set(TASKS))
    if unknown:
        parser.error(f"unknown arms/tasks: {', '.join(unknown)}")

    plan = [(task, arm, repeat) for repeat in range(args.repeats) for task in tasks for arm in arms]
    if args.dry_run:
        with tempfile.TemporaryDirectory() as temporary:
            for task, arm, _repeat in plan:
                print(" ".join(build_command(TASKS[task], arm, args.model, Path(temporary), args.effort)[:3]), arm)
        print(f"{len(plan)} runs planned", file=sys.stderr)
        return

    rows: list[dict[str, Any]] = []
    spent = 0.0
    for index, (task, arm, repeat) in enumerate(plan):
        if spent >= args.max_cost_usd:
            print(f"Stopping: cost cap {args.max_cost_usd} reached after {index} runs", file=sys.stderr)
            break
        row = run_one(TASKS[task], arm, args.model, args.output / f"{task}-{arm}-{repeat}", args.effort, args.timeout)
        spent += row["cost_usd"]
        rows.append(row)
        print(
            f"{task} {arm} r{repeat}: score={row['grade']['score']} calls={row['tool_call_count']} "
            f"cost=${row['cost_usd']:.4f} wall={row['wall_s']}s",
            flush=True,
        )

    report = {
        "schema_version": 1,
        "model": args.model,
        "effort": args.effort,
        "tasks": tasks,
        "arms": arms,
        "repeats": args.repeats,
        "summary": aggregate(rows) if rows else {},
        "runs": [{key: value for key, value in row.items() if key != "answer"} for row in rows],
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
