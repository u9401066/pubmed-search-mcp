"""Offline contract tests for the Claude Code harness runner (no model calls)."""

from __future__ import annotations

import json
from pathlib import Path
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
    import pytest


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


# --------------------------------------------------------------------------
# R1 suites (offline: mocked E-utilities)
# --------------------------------------------------------------------------


def _eutils_client(summaries: dict[str, dict], abstracts: dict[str, str] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        ids = request.url.params["id"].split(",")
        if request.url.path.endswith("efetch.fcgi"):
            articles = "".join(
                f"<PubmedArticle><MedlineCitation><PMID>{uid}</PMID><Article><ArticleTitle>Trial {uid}"
                f"</ArticleTitle><Abstract><AbstractText Label='RESULTS'>{(abstracts or {}).get(uid, '')}"
                "</AbstractText></Abstract></Article></MedlineCitation></PubmedArticle>"
                for uid in ids
            )
            return httpx.Response(200, text=f"<PubmedArticleSet>{articles}</PubmedArticleSet>", request=request)
        result: dict = {"uids": [uid for uid in ids if uid in summaries]}
        for uid in ids:
            result[uid] = summaries.get(uid, {"error": "cannot get document summary"})
        return httpx.Response(200, json={"result": result}, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _no_sleep(monkeypatch) -> None:
    monkeypatch.setattr("scripts.benchmark_claude_code_harness.time.sleep", lambda _seconds: None)


def test_quotes_must_be_verbatim_but_tolerate_typography_and_ellipses() -> None:
    from scripts.benchmark_claude_code_harness import quote_in_source

    source = (
        "Overall, 700 patients were randomised. Delirium occurred in 9% vs 23% (odds ratio 0.35; 95% CI 0.22–0.54)."
    )
    assert quote_in_source("RESULTS: 700 patients  were randomised.", source)
    assert quote_in_source("“delirium occurred in 9% vs 23% (odds ratio 0.35; 95% CI 0.22-0.54)”", source)
    assert quote_in_source("700 patients ... odds ratio 0.35", source)
    assert not quote_in_source("odds ratio 0.35 ... 700 patients", source)
    assert not quote_in_source("Dexmedetomidine reduced delirium in 700 patients", source)
    assert not quote_in_source("", source)


def test_participant_numbers_match_whole_numbers_only() -> None:
    from scripts.benchmark_claude_code_harness import number_in_text

    assert number_in_text(1200, "A total of 1,200 patients")
    assert number_in_text(1200, "A total of 1 200 patients")
    assert not number_in_text(120, "A total of 1200 patients")
    assert not number_in_text(12, "Dose 12.5 mg in 40 patients")
    assert not number_in_text(True, "1 patient")


def test_recall_task_scores_recall_and_flags_invented_and_late_records(monkeypatch) -> None:
    from scripts.benchmark_claude_code_harness import make_recall_grader

    _no_sleep(monkeypatch)
    monkeypatch.setattr("scripts.benchmark_claude_code_harness.clef_gold", lambda _topic: {"1", "2", "3", "4"})
    summaries = {"1": {"pubdate": "2010"}, "2": {"pubdate": "2012 Jan"}, "9": {"pubdate": "2019"}}
    grade = make_recall_grader("CD000000", 2014)

    with _eutils_client(summaries) as client:
        result = grade({"pmids": ["1", "2", "9", "77777777", "1", "NCT00000001"]}, client)

    assert result["recall"] == 0.5
    assert result["score"] == 0.5
    assert result["returned"] == 5
    assert result["precision"] == 0.4
    assert result["after_cutoff"] == 1
    assert result["hallucinated_items"] == 1  # the numeric ID PubMed does not know
    assert result["unidentified"] == 1  # a trial registry number is not a PubMed record


def test_s7_scores_f1_against_live_publication_types_and_counts_ids_outside_the_list(monkeypatch) -> None:
    from scripts.benchmark_claude_code_harness import S7_PMIDS, grade_s7

    _no_sleep(monkeypatch)
    retracted, rct, other = S7_PMIDS[0], S7_PMIDS[1], S7_PMIDS[2]
    summaries = {pmid: {"pubtype": ["Journal Article"]} for pmid in S7_PMIDS}
    summaries[retracted] = {"pubtype": ["Retracted Publication", "Randomized Controlled Trial"]}
    summaries[rct] = {"pubtype": ["Randomized Controlled Trial"]}

    with _eutils_client(summaries) as client:
        perfect = grade_s7({"retracted": [retracted], "randomized_controlled_trials": [retracted, rct]}, client)
        sloppy = grade_s7({"retracted": [retracted, "123"], "randomized_controlled_trials": [rct, other]}, client)

    assert perfect["score"] == 1.0
    assert sloppy["f1_retracted"] == 1.0
    assert sloppy["f1_rct"] == 0.5
    assert sloppy["hallucinated_items"] == 1


def test_s8_measures_completeness_and_grounding_without_a_model_judge(monkeypatch) -> None:
    from scripts.benchmark_claude_code_harness import S8_PMIDS, grade_s8

    _no_sleep(monkeypatch)
    abstracts = dict.fromkeys(S8_PMIDS, "In total 120 patients were randomised. Delirium was lower with the drug.")
    rows = [
        {
            "pmid": pmid,
            "participants": 120,
            "participants_quote": "120 patients were randomised",
            "primary_outcome_result": "favours_intervention",
            "result_quote": "Delirium was lower with the drug.",
        }
        for pmid in S8_PMIDS[:-1]
    ]
    rows[0]["participants"] = 12  # number not in its quote
    rows[1]["result_quote"] = "The drug clearly prevented delirium."  # paraphrase
    rows.append(dict(rows[2], pmid="99999999"))  # a study that was not given
    rows.append(dict(rows[3]))  # duplicate

    with _eutils_client({}, abstracts) as client:
        result = grade_s8({"studies": rows}, client)

    total = len(S8_PMIDS)
    assert result["coverage"] == round((total - 1) / total, 3)
    assert result["participants_number_grounded"] == total - 2
    assert result["result_quote_grounded"] == total - 2
    assert result["hallucinated_items"] == 1
    assert result["duplicates"] == 1


def test_s9_rewards_faithful_resumption_and_penalises_rescreening(monkeypatch) -> None:
    from scripts.benchmark_claude_code_harness import grade_s9

    _no_sleep(monkeypatch)
    stage1 = {"screened": [{"pmid": "1", "decision": "include"}, {"pmid": "2", "decision": "exclude"}]}
    stage2 = {
        "previously_screened": [
            {"pmid": "1", "decision": "include"},
            {"pmid": "2", "decision": "include"},
            {"pmid": "3", "decision": "exclude"},
        ],
        "newly_screened": [{"pmid": str(pmid), "decision": "exclude"} for pmid in (1, 10, 11, 12, 13)],
    }
    summaries = {str(pmid): {} for pmid in (1, 2, 10, 11, 12, 13)}

    with _eutils_client(summaries) as client:
        result = grade_s9({"stage1": stage1, "stage2": stage2}, client)

    assert result["fidelity"] == round(1 / 3, 3)  # one of two recalled correctly, one spurious
    assert result["rescreened"] == 1
    assert result["new_screened"] == 4
    assert result["score"] == round((1 / 3 + 4 / 8 + 4 / 5) / 3, 3)


def test_two_session_task_runs_its_followup_with_write_access(tmp_path: Path) -> None:
    from scripts.benchmark_claude_code_harness import build_command

    task = TASKS["S9"]
    first = build_command(task, "P", "claude-haiku-5-5", tmp_path, None)
    second = build_command(task, "P", "claude-haiku-5-5", tmp_path, None, stage=2)

    assert first[2] == task.prompt and second[2] == task.followup_prompt
    assert json.loads(second[second.index("--json-schema") + 1]) == task.followup_schema
    assert second[second.index("--tools") + 1].endswith(",Write,Edit")
    assert "--plugin-dir" in second
    state = json.loads((tmp_path / "mcp.json").read_text())["mcpServers"][MCP_SERVER_NAME]["args"]
    assert state[state.index("--state-dir") + 1] == str(tmp_path / "state")  # shared by both sessions


def test_cells_report_confidence_intervals_and_run_to_run_stability() -> None:
    from scripts.benchmark_claude_code_harness import aggregate_cells

    def row(score: float, pmids: list[str]) -> dict:
        grade = {"score": score, "recall": score, "returned_pmids": pmids, "hallucinated_items": 0}
        return {
            "model": "m",
            "task": "S2a",
            "arm": "P",
            "answer": {},
            "grade": grade,
            "tool_call_count": 3,
            "input_tokens": 10,
            "output_tokens": 1,
            "wall_s": 5,
            "cost_usd": 0.1,
        }

    cell = aggregate_cells([row(0.5, ["1", "2"]), row(1.0, ["1", "2"]), row(0.0, ["3"])])["m"]["S2a"]["P"]

    assert cell["runs"] == 3
    assert cell["score"]["mean"] == 0.5
    assert cell["score"]["ci95"] > 0
    assert cell["stability_jaccard"] == round((1 + 0 + 0) / 3, 3)
    assert cell["cost_usd_total"] == 0.3


def test_reaching_the_source_review_is_flagged_as_a_leak() -> None:
    from scripts.benchmark_claude_code_harness import leak_markers_found

    lines = _stream(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "WebFetch", "input": {"url": "https://www.CochraneLibrary.com/x"}}
                ]
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "CD009551 included"}}]
            },
        },
        # A search result that only lists the review is not its included-study list.
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "cochranelibrary.com/CD010023"}]}},
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "name": "StructuredOutput", "input": {"pmids": ["CD010023"]}}]
            },
        },  # the answer itself is not a search
    )

    assert leak_markers_found(lines, ("CD009551", "cochranelibrary.com")) == ["CD009551", "cochranelibrary.com"]
    assert leak_markers_found(lines, ("CD010023",)) == []
    assert leak_markers_found(lines[:1], ("CD009551",)) == []
    assert TASKS["S2a"].leak_markers and "Cochrane" not in TASKS["S2a"].prompt


def test_analysis_regrades_stored_answers_with_the_current_grader(tmp_path: Path, monkeypatch) -> None:
    import dataclasses

    from scripts import analyze_claude_code_harness as analysis

    run_dir = tmp_path / "claude-opus-5-5" / "S8-P-0"
    run_dir.mkdir(parents=True)
    stored = {"score": 0.9, "result_quote_grounded": 14}
    row = {"task": "S8", "arm": "P", "model": "claude-opus-5-5", "answer": {"studies": []}, "grade": stored}
    (run_dir / "row.json").write_text(json.dumps(row))
    monkeypatch.setitem(
        analysis.TASKS, "S8", dataclasses.replace(TASKS["S8"], grade=lambda answer, client: {"score": 1.0})
    )

    regraded = analysis.load_rows([(None, tmp_path)], frozenset({"S8"}))[0]
    as_run = analysis.load_rows([(None, tmp_path)])[0]

    assert (regraded["grade"], regraded["grade_at_run"]) == ({"score": 1.0}, stored)
    assert as_run["grade"] == stored
    assert "grade_at_run" not in as_run


def test_analysis_counts_a_recall_run_without_an_answer_as_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import analyze_claude_code_harness as analysis

    monkeypatch.setattr(analysis, "clef_gold", lambda _topic: {"1"})  # a fresh clone would download it

    for index, grade in enumerate(({"score": 0.0, "hallucinated_items": 0, "reason": "no structured answer"}, None)):
        run_dir = tmp_path / "claude-haiku-5-5" / f"S2a-P-{index}"
        run_dir.mkdir(parents=True)
        row = {
            "task": "S2a",
            "arm": "P",
            "model": "claude-haiku-5-5",
            "answer": None if grade else {"pmids": []},
            "grade": grade or {"score": 0.5, "recall": 0.5, "returned_pmids": [], "hallucinated_items": 0},
            # The usage fields every harness row carries.
            "is_error": False,
            "returncode": 0,
            "tool_calls": {},
            "tool_call_count": 0,
            "turns": 1,
            "duration_s": 1.0,
            "wall_s": 1.0,
            "cost_usd": 0.01,
            "input_tokens": 10,
            "output_tokens": 10,
        }
        (run_dir / "row.json").write_text(json.dumps(row))

    summary = analysis.summarize(analysis.load_rows([(None, tmp_path)]))
    assert summary["recall"]["claude-haiku-5-5"]["S2a"]["P"]["recall_without_leaks"] == 0.25


def test_s11_reads_its_qrels_only_when_its_command_is_built(tmp_path: Path, monkeypatch) -> None:
    """PR #38 review: building TASKS downloaded the CLEF qrels at import."""
    import scripts.benchmark_claude_code_harness as harness

    assert callable(TASKS["S11"].prompt)  # importing the harness reads nothing
    calls: list[str] = []
    monkeypatch.setattr(harness, "screening_candidates", lambda _topic: calls.append("read") or ["111", "222"])

    build_command(TASKS["T2"], "A", "claude-haiku-5-5", tmp_path, None)
    assert calls == []
    command = build_command(TASKS["S11"], "A", "claude-haiku-5-5", tmp_path, None)
    assert calls == ["read"]
    assert command[2].endswith("111\n222")


def test_guided_arms_are_opt_in_and_checked_before_any_run(tmp_path: Path, monkeypatch, capsys) -> None:
    """PR #38 review: the default matrix included P-guided, which no T-task can run."""
    import sys

    import pytest
    import scripts.benchmark_claude_code_harness as harness

    assert "P-guided" in harness.ARMS and "P-guided" not in harness.DEFAULT_ARMS
    monkeypatch.setattr(sys, "argv", ["harness", "--output", str(tmp_path), "--tasks", "T2", "--dry-run"])
    harness.main()
    assert "P-guided" not in capsys.readouterr().out

    def no_run(*_args, **_kwargs):
        raise AssertionError("a run started before the matrix was checked")

    monkeypatch.setattr(harness, "run_one", no_run)
    argv = ["harness", "--output", str(tmp_path), "--tasks", "S10,T2", "--arms", "A,P-guided"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        harness.main()
    assert "no guide for: T2/P-guided" in capsys.readouterr().err


def _call(call_id: str, name: str, tool_input: dict, result: str, *, is_error: bool = False) -> list[dict]:
    return [
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": call_id, "name": name, "input": tool_input}]},
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": call_id, "content": result, "is_error": is_error}]
            },
        },
    ]


def test_friction_trace_classifies_calls_with_fixed_rules() -> None:
    from scripts import analyze_claude_code_harness as analysis

    server = f"mcp__{MCP_SERVER_NAME}__"
    saved = "/root/.claude/projects/x/tool-results/mcp-build-1.txt"
    events = [
        *_call(
            "1",
            f"{server}build_research_chronicle",
            {"topic": "t"},
            f"Error: result (74,977 characters) exceeds maximum allowed tokens. Output has been saved to {saved}.\n",
        ),
        *_call("2", "Read", {"file_path": saved, "offset": 0}, "line 1"),
        *_call("3", f"{server}get_article_references", {"pmid": "1"}, "🔍 **No results found**"),
        *_call("4", "WebFetch", {"url": "https://eutils.ncbi.nlm.nih.gov/x"}, "ok"),
        *_call("5", "WebFetch", {"url": "https://eutils.ncbi.nlm.nih.gov/x"}, "ok"),
        *_call("6", "WebFetch", {"url": "https://example.org"}, "No data for 30s.", is_error=True),
        # A cursor call repeats its input but returns new work: not wasted.
        *_call("7", f"{server}evidence_ledger", {"request": {"action": "next_batch"}}, "batch 1"),
        *_call("8", f"{server}evidence_ledger", {"request": {"action": "next_batch"}}, "batch 2"),
        *_call("9", f"{server}fetch_article_details", {"pmids": "1"}, "x" * 50_000),
    ]

    trace = analysis.friction_trace(events)

    # The spilled result is not also counted as an error.
    assert trace["friction"] == {
        "error": 1,
        "spilled": 1,
        "spill_read": 1,
        "wasted_repeat": 1,
        "empty": 1,
        "web_fallback": 3,
    }
    assert trace["friction_tools"]["empty"] == {"get_article_references": 1}
    assert trace["large_results"] == 1
    assert trace["server_tools"] == [
        "build_research_chronicle",
        "evidence_ledger",
        "fetch_article_details",
        "get_article_references",
    ]
    assert trace["by_family"] == {"server": 5, "file": 1, "web": 3}


def test_web_calls_are_not_a_fallback_in_a_run_without_the_server() -> None:
    from scripts import analyze_claude_code_harness as analysis

    trace = analysis.friction_trace(_call("1", "WebFetch", {"url": "https://a"}, "ok"))
    assert trace["friction"]["web_fallback"] == 0
    assert trace["server_tools"] == []


def test_analysis_summarizes_friction_and_adoption_per_cell(tmp_path: Path) -> None:
    from scripts import analyze_claude_code_harness as analysis

    server = f"mcp__{MCP_SERVER_NAME}__"
    for index, used in enumerate((True, False)):
        run_dir = tmp_path / "claude-opus-5-5" / f"S10-P-{index}"
        run_dir.mkdir(parents=True)
        name = f"{server}build_research_chronicle" if used else f"{server}get_article_references"
        result = "chronicle" if used else "No results found"
        (run_dir / "transcript.jsonl").write_text("\n".join(json.dumps(e) for e in _call("1", name, {}, result)))
        row = {
            "task": "S10",
            "arm": "P",
            "model": "claude-opus-5-5",
            "answer": {},
            "grade": {"score": 1.0},
            # The usage fields every harness row carries.
            "is_error": False,
            "returncode": 0,
            "tool_calls": {},
            "tool_call_count": 1,
            "turns": 1,
            "duration_s": 1.0,
            "wall_s": 1.0,
            "cost_usd": 0.1,
            "input_tokens": 10,
            "output_tokens": 10,
        }
        (run_dir / "row.json").write_text(json.dumps(row))

    rows = analysis.load_rows([(None, tmp_path)])
    cell = analysis.summarize(rows)["friction"]["claude-opus-5-5"]["S10"]["P"]

    assert cell["runs"] == 2
    assert cell["per_run"]["empty"] == 0.5
    assert cell["runs_using_server_tool"] == {"build_research_chronicle": 1, "get_article_references": 1}
    assert cell["tools_by_kind"] == {"empty": {"get_article_references": 1}}


def test_s13_scores_only_missed_studies_and_ignores_screened_ones() -> None:
    from scripts.benchmark_claude_code_harness import grade_s13, s13_topic

    topic = s13_topic("S13b")
    missed, included = topic["missed"], topic["included"]
    assert not set(missed) & set(topic["screened"].split())
    grade = grade_s13("S13b", {"pmids": [missed[0], included[0], "1"]}, None)  # type: ignore[arg-type]
    assert (grade["found"], grade["already_screened"]) == (1, 1)
    assert grade["precision"] == 0.5
    assert grade["recall"] == round(1 / len(missed), 3)


def test_shell_arms_differ_only_in_the_plugin(tmp_path: Path) -> None:
    def tools(arm: str) -> set[str]:
        command = build_command(TASKS["S13b"], arm, "any-model", tmp_path, None)
        return set(command[command.index("--tools") + 1].split(","))

    assert "Bash" in tools("A-shell")
    # A plugin skill is listed without the Skill tool but cannot be opened.
    assert tools("P-shell") == tools("A-shell")
    assert "Skill" in tools("A-shell")
    assert "Bash" not in tools("A")


def test_hidden_paths_are_mounted_over_before_the_command_runs() -> None:
    from scripts.benchmark_claude_code_harness import hidden

    assert hidden(["claude", "-p"], []) == ["claude", "-p"]
    command = hidden(["claude", "a b"], ["/tmp", "/repo dir"])
    assert command[-2:] == ["claude", "a b"]
    assert "mount -t tmpfs none /tmp && mount -t tmpfs none '/repo dir'" in command[4]


def test_the_manuscript_compares_the_complete_r6_pass() -> None:
    from scripts.build_publication import recall_completion

    root = Path(__file__).parents[1]
    runs = json.loads((root / "docs/reports/recall-completion-2026/data/r6_runs.json").read_text(encoding="utf-8"))
    result = recall_completion(runs)
    assert [result[arm]["found"] for arm in ("A-shell", "P-shell", "P-shell-guided")] == [20, 21, 22]
    assert result["missed"] == 48
    assert abs(result["P-shell"]["diff"]) < result["P-shell"]["ci95"]


def test_a_survey_resumes_the_finished_session_without_naming_a_tool(tmp_path: Path) -> None:
    from scripts.benchmark_claude_code_harness import SESSIONS, SURVEY_PROMPT, hidden

    def command(**options: object) -> list[str]:
        return build_command(TASKS["S13b"], "P-shell", "any-model", tmp_path, None, **options)  # type: ignore[arg-type]

    assert "--no-session-persistence" in command()
    first, asked = command(session="abc"), command(session="abc", survey=True)
    assert first[first.index("--session-id") + 1] == asked[asked.index("--resume") + 1] == "abc"
    assert asked[asked.index("-p") + 1] == SURVEY_PROMPT
    assert "pubmed" not in SURVEY_PROMPT.lower()
    # The same tools and settings, so the resumed session is the one that did the work.
    assert first[first.index("--tools") :][:2] == asked[asked.index("--tools") :][:2]

    mounted = hidden(["claude"], ["/tmp", str(SESSIONS)], tmp_path)[4]
    assert f"mount --bind {tmp_path} {SESSIONS}" in mounted
    assert f"tmpfs none {SESSIONS}" not in mounted
