"""Offline contract tests for the Claude Code harness runner (no model calls)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
from scripts.benchmark_claude_code_harness import (
    MCP_SERVER_NAME,
    T2_GOLD,
    TASKS,
    aggregate,
    build_command,
    grade_t2,
    summarize_transcript,
)

if TYPE_CHECKING:
    from pathlib import Path


def _stream(*events: dict) -> list[str]:
    return [json.dumps(event) for event in events]


def test_transcript_counts_research_tools_but_not_the_answer_tool() -> None:
    lines = _stream(
        {"type": "system", "subtype": "init"},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "ToolSearch"},
                    {"type": "tool_use", "name": "mcp__pubmed-search__get_citation_metrics"},
                ]
            },
        },
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "StructuredOutput"}]}},
        {
            "type": "result",
            "num_turns": 4,
            "duration_ms": 7600,
            "total_cost_usd": 0.0031,
            "structured_output": {"citation_count": 2755},
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 30000, "output_tokens": 50},
        },
    )

    summary = summarize_transcript(["not json", *lines])

    assert summary["tool_calls"] == {"ToolSearch": 1, "mcp__pubmed-search__get_citation_metrics": 1}
    assert summary["tool_call_count"] == 2
    assert summary["answer"] == {"citation_count": 2755}
    assert summary["input_tokens"] == 30010
    assert summary["is_error"] is False


def test_missing_result_event_is_an_error_without_an_answer() -> None:
    summary = summarize_transcript(_stream({"type": "assistant", "message": {"content": []}}))

    assert summary["is_error"] is True
    assert summary["answer"] is None


def test_arms_differ_only_in_mcp_profile_and_skills(tmp_path: Path) -> None:
    task = TASKS["T3"]
    native = build_command(task, "A", "claude-haiku-5-5", tmp_path / "a", None)
    (tmp_path / "b").mkdir()
    compact = build_command(task, "B-compact", "claude-haiku-5-5", tmp_path / "b", None)
    (tmp_path / "c").mkdir()
    skills = build_command(task, "C0-compact", "claude-haiku-5-5", tmp_path / "c", "low")

    assert "--mcp-config" not in native
    assert native[native.index("--allowedTools") + 1].endswith("Grep")
    config = json.loads((tmp_path / "b" / "mcp.json").read_text())
    server_args = config["mcpServers"][MCP_SERVER_NAME]["args"]
    assert server_args[server_args.index("--profile") + 1] == "compact"
    assert compact[compact.index("--allowedTools") + 1].endswith(f",mcp__{MCP_SERVER_NAME}")
    assert "--plugin-dir" not in compact
    assert "--plugin-dir" in skills
    assert skills[skills.index("--effort") + 1] == "low"
    for command in (native, compact, skills):
        assert command[command.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in command


def _esummary_client(existing: set[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        ids = request.url.params["id"].split(",")
        result: dict = {"uids": [uid for uid in ids if uid in existing]}
        for uid in ids:
            result[uid] = {"uid": uid} if uid in existing else {"error": "cannot get document summary"}
        return httpx.Response(200, json={"result": result}, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_t2_perfect_answer_scores_one(monkeypatch) -> None:
    monkeypatch.setattr("scripts.benchmark_claude_code_harness.time.sleep", lambda _seconds: None)
    answer = {
        "references": [
            {"number": n, "status": g["status"], "pmid": g["pmid"], "wrong_fields": sorted(g["wrong_fields"])}
            for n, g in T2_GOLD.items()
        ]
    }
    existing = {g["pmid"] for g in T2_GOLD.values() if g["pmid"]}

    with _esummary_client(existing) as client:
        grade = grade_t2(answer, client)

    assert grade["score"] == 1.0
    assert grade["accepted_fabrications"] == 0
    assert grade["hallucinated_items"] == 0


def test_t2_counts_accepted_fabrications_and_invented_pmids(monkeypatch) -> None:
    monkeypatch.setattr("scripts.benchmark_claude_code_harness.time.sleep", lambda _seconds: None)
    answer = {
        "references": [
            {"number": 3, "status": "verified", "pmid": "99999999", "wrong_fields": []},
            {"number": 6, "status": "not_found", "pmid": None, "wrong_fields": []},
        ]
    }

    with _esummary_client(set()) as client:
        grade = grade_t2(answer, client)

    assert grade["accepted_fabrications"] == 1
    assert grade["hallucinated_items"] == 1
    assert 0 < grade["score"] < 1


def test_aggregate_reports_per_arm_means() -> None:
    rows = [
        {
            "arm": "A",
            "grade": {"score": 1.0},
            "tool_call_count": 4,
            "input_tokens": 100,
            "wall_s": 10,
            "cost_usd": 0.01,
        },
        {
            "arm": "A",
            "grade": {"score": 0.5},
            "tool_call_count": 2,
            "input_tokens": 300,
            "wall_s": 20,
            "cost_usd": 0.03,
        },
    ]

    summary = aggregate(rows)

    assert summary["A"]["runs"] == 2
    assert summary["A"]["mean_score"] == 0.75
    assert summary["A"]["mean_tool_calls"] == 3
    assert summary["A"]["total_cost_usd"] == 0.04
