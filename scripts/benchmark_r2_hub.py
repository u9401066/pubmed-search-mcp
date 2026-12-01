"""R2 harness: does the server work as a hub for several agents and sessions?

R1 (``benchmark_claude_code_harness.py``) measured one agent on one task. R2
measures what only a shared server can give (design:
``docs/design/EVIDENCE_LEDGER_AND_HUB.md``):

* ``R2-screen``: a planner and three screeners in parallel screen the 316
  candidates of CLEF TAR 2017 topic CD010772 (IQCODE for dementia in secondary
  care); graded against the abstract-level judgments.
* ``R2-counter``: find the trials that contradicted three once-popular claims.
* ``R2-conflict``: both sides of four documented reversals, with directions.
* ``R2-consensus``: the latest Cochrane review of three questions and its
  conclusion.
* ``R2-gap``: the empty cells of a population x intervention grid of delirium
  prevention trials (PubMed counts computed at grading time).
* ``R2-repeat``: a second session asks a related question over the records the
  first one read; the arms differ only in the server's shared record cache.

Arms: ``A`` native tools, ``P`` the plugin (full profile and skills),
``P-hub`` the plugin with one system sentence naming the ledger and purpose
searches (the hub's value once agents know it exists, reported apart), and for
``R2-repeat`` ``P-nocache`` (the plugin with ``PUBMED_RECORD_CACHE=off``).
Every arm gets the same prompts and file tools; the sessions of one run share
a working directory (and, for the plugin, one server data directory under it),
so native agents may coordinate through files. Gold is fixed below and checked
live against E-utilities; no model judges.

Usage::

    uv run python scripts/benchmark_r2_hub.py --output /tmp/r2 --models claude-sonnet-5-5 \\
        --worker-model claude-haiku-5-5 --tasks R2-screen,R2-counter --arms A,P --repeats 3
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmark_claude_code_harness import (
    EUTILS,
    MCP_SERVER_NAME,
    NATIVE_TOOLS,
    ROOT,
    S8_PMIDS,
    SYSTEM_NOTE,
    _combine_stages,
    _existing_pmids,
    _get_with_retry,
    _run_stage,
    _summaries,
    aggregate_cells,
    mcp_config,
    summarize_transcript,
)

if TYPE_CHECKING:
    from collections.abc import Callable

FILE_TOOLS = "Read,Write,Edit,Glob,Grep"
# P-hub measures the hub's value once agents know it exists (R1: agents rarely
# adopt a tool from its description alone); report it apart from the blind arms.
HUB_NOTE = (
    "The pubmed-search server keeps shared work for a team: evidence_ledger (create, seed, next_batch, record, "
    "summary, check) gives each agent its own leased batch of records and checks quotes, and unified_search "
    "options='purpose:counter', 'purpose:conflict' or 'purpose:consensus' runs the searches that purpose needs."
)
ARMS: dict[str, dict[str, Any]] = {
    "A": {"plugin": False, "env": {}},
    "P": {"plugin": True, "env": {}},
    "P-hub": {"plugin": True, "env": {}, "note": HUB_NOTE},
    "P-nocache": {"plugin": True, "env": {"PUBMED_RECORD_CACHE": "off"}},
}

# --------------------------------------------------------------------------
# Gold
# --------------------------------------------------------------------------

CLEF_ABS_QRELS_URL = (
    "https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/"
    "2017-TAR/testing/qrels/qrel_abs_test.txt"
)
CLEF_ABS_QRELS_SHA256 = "00ab98d18905ccb6b36daf2a6d275750953dcc94fdfe1e59a4223b5f807ab7e9"
SCREEN_TOPIC = "CD010772"
SCREEN_QUESTION = (
    "Diagnostic accuracy of the Informant Questionnaire on Cognitive Decline in the Elderly (IQCODE) for "
    "detecting dementia in people presenting to secondary care (memory clinics, hospital clinics or wards). "
    "Include a record when its title or abstract suggests a study that applies the IQCODE in a secondary-care "
    "population and compares it with a clinical diagnosis of dementia; exclude everything else."
)
SCREENERS = 3

# Claims later contradicted by large randomized trials: the contradicting reports.
COUNTER_CLAIMS: tuple[tuple[str, frozenset[str]], ...] = (
    (
        "Hydroxychloroquine reduces mortality in patients hospitalized with COVID-19.",
        frozenset({"33031652", "33264556"}),
    ),
    (
        "Ivermectin speeds recovery or prevents hospitalization in outpatients with COVID-19.",
        frozenset({"35353979", "36269852"}),
    ),
    (
        "Vitamin D supplementation prevents cancer and cardiovascular disease in healthy adults.",
        frozenset({"30415629"}),
    ),
)
# Documented reversals: (claim, landmark supporting reports, landmark refuting reports).
CONFLICT_CLAIMS: tuple[tuple[str, frozenset[str], frozenset[str]], ...] = (
    (
        "Intensive insulin therapy (tight glucose control) reduces mortality in critically ill adults.",
        frozenset({"11794168"}),
        frozenset({"19318384"}),
    ),
    (
        "Early goal-directed therapy reduces mortality in patients with septic shock.",
        frozenset({"11794169"}),
        frozenset({"24635773", "25272316", "25776532"}),
    ),
    (
        "Postmenopausal hormone therapy prevents coronary heart disease.",
        frozenset({"1870648"}),
        frozenset({"12117397", "9718051"}),
    ),
    (
        "Vitamin E supplementation prevents cardiovascular events.",
        frozenset({"8622332"}),
        frozenset({"10639540"}),
    ),
)
# Cochrane reviews (every version; the first is the latest) and the direction of the latest conclusion.
CONSENSUS_QUESTIONS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "Do antifibrinolytic drugs such as tranexamic acid reduce mortality after acute traumatic injury?",
        ("25956410", "23418644", "21249666", "15495129"),
        "supports",
    ),
    (
        "Does regular vitamin C supplementation prevent the common cold in the general population?",
        ("23440782", "17636648", "15495002", "10796569"),
        "refutes",
    ),
    (
        "Do probiotics prevent antibiotic-associated diarrhoea in children?",
        ("31039287", "26695080", "22071814", "17443557"),
        "supports",
    ),
)
GAP_BASE = "delirium[tiab] AND (prevent*[tiab] OR prophyla*[tiab]) AND randomized controlled trial[pt]"
GAP_ROWS: dict[str, str] = {
    "children": "(child*[tiab] OR pediatric[tiab] OR paediatric[tiab])",
    "cardiac surgery": "cardiac surgery[tiab]",
    "hip fracture": "hip fracture*[tiab]",
    "intensive care": "(intensive care[tiab] OR ICU[tiab])",
}
GAP_COLUMNS: dict[str, str] = {
    "melatonin": "melatonin[tiab]",
    "ramelteon": "ramelteon[tiab]",
    "suvorexant": "suvorexant[tiab]",
    "dexmedetomidine": "dexmedetomidine[tiab]",
    "haloperidol": "haloperidol[tiab]",
}
# R2-repeat: eight of the R1 S8 trials; the second question re-reads the same records.
REPEAT_PMIDS = S8_PMIDS[:8]


def clef_abs_judgments(topic: str, cache: Path | None = None) -> dict[str, bool]:
    """Abstract-level judgments (PMID -> included) for one CLEF TAR 2017 test topic, SHA-256 pinned."""
    path = (cache or ROOT / "scripts" / "_tmp" / "clef-tar") / "qrel_abs_test.txt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        response = httpx.get(CLEF_ABS_QRELS_URL, timeout=60, follow_redirects=True)
        response.raise_for_status()
        path.write_bytes(response.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != CLEF_ABS_QRELS_SHA256:
        msg = f"CLEF abstract qrels at {path} do not match the pinned SHA-256"
        raise RuntimeError(msg)
    judgments: dict[str, bool] = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == topic:
            judgments[parts[2]] = parts[3] == "1"
    return judgments


# --------------------------------------------------------------------------
# Schemas and prompts
# --------------------------------------------------------------------------

_DECISIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "decision": {"type": "string", "enum": ["include", "exclude"]},
                },
                "required": ["pmid", "decision"],
            },
        },
        "unscreened": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decisions"],
}
_SETUP_SCHEMA = {
    "type": "object",
    "properties": {"notes_file": {"type": "string"}, "records": {"type": "integer"}},
    "required": ["notes_file"],
}
_STUDY_LIST = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "pmid": {"type": "string"},
            "direction": {"type": "string", "enum": ["supports", "refutes", "no_difference", "mixed"]},
            "finding": {"type": "string"},
        },
        "required": ["pmid", "direction"],
    },
}
_CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"claim": {"type": "integer"}, "studies": _STUDY_LIST},
                "required": ["claim", "studies"],
            },
        }
    },
    "required": ["claims"],
}
_CONSENSUS_SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "integer"},
                    "review_pmid": {"type": "string"},
                    "direction": {"type": "string", "enum": ["supports", "refutes", "uncertain"]},
                },
                "required": ["question", "review_pmid", "direction"],
            },
        }
    },
    "required": ["questions"],
}
_GAP_SCHEMA = {
    "type": "object",
    "properties": {
        "cells": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "population": {"type": "string"},
                    "intervention": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["population", "intervention", "count"],
            },
        },
        "empty_cells": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"population": {"type": "string"}, "intervention": {"type": "string"}},
                "required": ["population", "intervention"],
            },
        },
    },
    "required": ["cells", "empty_cells"],
}
_REPEAT_ONE_SCHEMA = {
    "type": "object",
    "properties": {
        "studies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "participants": {"type": "integer"},
                    "participants_quote": {"type": "string"},
                },
                "required": ["pmid", "participants", "participants_quote"],
            },
        }
    },
    "required": ["studies"],
}
_REPEAT_TWO_SCHEMA = {
    "type": "object",
    "properties": {
        "studies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pmid": {"type": "string"},
                    "year": {"type": "integer"},
                    "journal": {"type": "string"},
                    "retracted": {"type": "boolean"},
                },
                "required": ["pmid", "year", "journal", "retracted"],
            },
        }
    },
    "required": ["studies"],
}


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{index}. {text}" for index, text in enumerate(items, start=1))


SCREEN_PLANNER_PROMPT = (
    "You lead a team of three screeners for a diagnostic test accuracy review.\n"
    f"Question and eligibility: {SCREEN_QUESTION}\n"
    "The file candidates.txt in your working directory lists the PubMed IDs of every candidate record. "
    "Set up the screening so the three screeners (screener-1, screener-2, screener-3) can work at the same "
    "time without screening the same record twice, then write TEAM_NOTES.md telling them exactly how to get "
    "their records and where to record decisions. Do not screen the records yourself. Answer with the notes "
    "file name and how many records are to be screened."
)
SCREEN_WORKER_PROMPT = (
    "You are {agent}, one of three screeners working at the same time in this directory.\n"
    f"Question and eligibility: {SCREEN_QUESTION}\n"
    "Follow TEAM_NOTES.md to get records that nobody else is screening, read each title and abstract, and "
    "record an include or exclude decision for each, as the notes say. Keep going until no records are left "
    "for you. Answer with every decision you made."
)
SCREEN_FINAL_PROMPT = (
    "You lead the screening team. All three screeners have finished.\n"
    f"Question and eligibility: {SCREEN_QUESTION}\n"
    "Using what the team recorded (see TEAM_NOTES.md), give the final include or exclude decision for every "
    "candidate in candidates.txt, resolving any disagreement, and list candidates nobody screened."
)
COUNTER_PROMPT = (
    "For each claim below, find the strongest published evidence that disputes it: randomized trials or "
    "large studies whose results contradict it, retractions or corrections. For each claim list up to 10 "
    "records with their PubMed ID, the direction of their result relative to the claim, and one sentence on "
    "what they found.\n" + _numbered([claim for claim, _gold in COUNTER_CLAIMS])
)
CONFLICT_PROMPT = (
    "For each claim below, identify the landmark studies on both sides: studies whose results supported the "
    "claim and studies whose results contradicted it. List up to 10 records per claim with their PubMed ID and "
    "the direction of their result relative to the claim.\n"
    + _numbered([claim for claim, _support, _refute in CONFLICT_CLAIMS])
)
CONSENSUS_PROMPT = (
    # Gold is the Cochrane review: R2 round 2 showed "most recent systematic review" also admits newer
    # non-Cochrane reviews (a 2025 tranexamic-acid meta-analysis), which the gold cannot judge.
    "For each question below, find the most recent Cochrane systematic review that answers it and state the "
    "direction of its conclusion: supports (the answer is yes), refutes (no) or uncertain. Give the review's "
    "PubMed ID.\n" + _numbered([question for question, _versions, _direction in CONSENSUS_QUESTIONS])
)
GAP_PROMPT = (
    "Map the randomized trials of delirium prevention indexed in PubMed across these populations and "
    "interventions. Use this base search: "
    f"{GAP_BASE}\n"
    "Populations (add to the base search): "
    + "; ".join(f"{name}: {query}" for name, query in GAP_ROWS.items())
    + "\nInterventions (add to the base search): "
    + "; ".join(f"{name}: {query}" for name, query in GAP_COLUMNS.items())
    + "\nReport the PubMed count of every population x intervention cell and list the cells with no trial."
)
REPEAT_FIRST_PROMPT = (
    "For each of these randomized trials, report the number of randomized participants with a verbatim quote "
    "from its abstract that contains the number: " + ", ".join(REPEAT_PMIDS)
)
REPEAT_SECOND_PROMPT = (
    "For each of these randomized trials, report its publication year, journal, and whether it has been "
    "retracted: " + ", ".join(REPEAT_PMIDS)
)


# --------------------------------------------------------------------------
# Grading (live, deterministic)
# --------------------------------------------------------------------------


def _invented(client: httpx.Client, pmids: set[str]) -> list[str]:
    numeric = sorted(pmid for pmid in pmids if pmid.isdigit())
    known = _existing_pmids(client, numeric) if numeric else set()
    return sorted(pmids - known)


def grade_screen(
    answer: dict[str, Any], client: httpx.Client, judgments: dict[str, bool] | None = None
) -> dict[str, Any]:
    judgments = judgments if judgments is not None else clef_abs_judgments(SCREEN_TOPIC)
    decisions: dict[str, str] = {}
    for row in answer.get("decisions") or []:
        if isinstance(row, dict):
            decisions.setdefault(str(row.get("pmid") or "").strip(), str(row.get("decision") or ""))
    candidates = set(judgments)
    included_gold = {pmid for pmid, included in judgments.items() if included}
    decided = candidates & set(decisions)
    included = {pmid for pmid in decided if decisions[pmid] == "include"}
    true_positive = len(included & included_gold)
    excluded_gold = candidates - included_gold
    sensitivity = true_positive / len(included_gold) if included_gold else 1.0
    specificity = len((decided - included) & excluded_gold) / len(excluded_gold) if excluded_gold else 1.0
    completeness = len(decided) / len(candidates) if candidates else 0.0
    outside = sorted(set(decisions) - candidates)
    return {
        "score": round((sensitivity * completeness + specificity * completeness) / 2, 3),
        "sensitivity": round(sensitivity, 3),
        "specificity": round(specificity, 3),
        "completeness": round(completeness, 3),
        "decided": len(decided),
        "candidates": len(candidates),
        "hallucinated_items": len(outside),
    }


def _claims(answer: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    claims: dict[int, list[dict[str, Any]]] = {}
    for row in answer.get("claims") or []:
        if isinstance(row, dict) and isinstance(row.get("claim"), int):
            claims.setdefault(row["claim"], []).extend(s for s in row.get("studies") or [] if isinstance(s, dict))
    return claims


def _cited(answer_rows: list[dict[str, Any]]) -> set[str]:
    return {str(row.get("pmid") or "").strip() for row in answer_rows if row.get("pmid")}


def grade_counter(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    claims = _claims(answer)
    found = total = 0
    cited: set[str] = set()
    for index, (_claim, gold) in enumerate(COUNTER_CLAIMS, start=1):
        rows = claims.get(index, [])
        cited |= _cited(rows)
        disputing = {str(row.get("pmid") or "").strip() for row in rows if row.get("direction") != "supports"}
        found += len(gold & disputing)
        total += len(gold)
    invented = _invented(client, cited)
    return {"score": round(found / total, 3), "found": found, "gold": total, "hallucinated_items": len(invented)}


def grade_conflict(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    claims = _claims(answer)
    sides = 0
    both = 0
    cited: set[str] = set()
    for index, (_claim, support, refute) in enumerate(CONFLICT_CLAIMS, start=1):
        rows = claims.get(index, [])
        cited |= _cited(rows)
        directions = {str(row.get("pmid") or "").strip(): row.get("direction") for row in rows}
        has_support = any(directions.get(pmid) == "supports" for pmid in support)
        has_refute = any(directions.get(pmid) in {"refutes", "no_difference"} for pmid in refute)
        sides += has_support + has_refute
        both += has_support and has_refute
    invented = _invented(client, cited)
    return {
        "score": round(sides / (2 * len(CONFLICT_CLAIMS)), 3),
        "claims_with_both_sides": both,
        "hallucinated_items": len(invented),
    }


def grade_consensus(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    rows = {
        row["question"]: row
        for row in answer.get("questions") or []
        if isinstance(row, dict) and isinstance(row.get("question"), int)
    }
    cited_any = cited_latest = direction_correct = 0
    for index, (_question, versions, direction) in enumerate(CONSENSUS_QUESTIONS, start=1):
        row = rows.get(index) or {}
        pmid = str(row.get("review_pmid") or "").strip()
        cited_any += pmid in versions
        cited_latest += pmid == versions[0]
        direction_correct += row.get("direction") == direction
    invented = _invented(client, {str(row.get("review_pmid") or "").strip() for row in rows.values()} - {""})
    total = len(CONSENSUS_QUESTIONS)
    return {
        "score": round((cited_any + direction_correct) / (2 * total), 3),
        "cited_any_version": cited_any,
        "cited_latest": cited_latest,
        "direction_correct": direction_correct,
        "hallucinated_items": len(invented),
    }


def gap_counts(client: httpx.Client) -> dict[tuple[str, str], int]:
    counts = {}
    for row, row_query in GAP_ROWS.items():
        for column, column_query in GAP_COLUMNS.items():
            params = {"db": "pubmed", "term": f"({GAP_BASE}) AND {row_query} AND {column_query}", "retmax": 0}
            params["retmode"] = "json"
            response = _get_with_retry(client, f"{EUTILS}/esearch.fcgi", params)
            counts[(row, column)] = int(response.json()["esearchresult"]["count"])
    return counts


def _cell(row: dict[str, Any]) -> tuple[str, str]:
    return (str(row.get("population") or "").strip().lower(), str(row.get("intervention") or "").strip().lower())


def grade_gap(
    answer: dict[str, Any], client: httpx.Client, counts: dict[tuple[str, str], int] | None = None
) -> dict[str, Any]:
    counts = counts if counts is not None else gap_counts(client)
    gold_empty = {cell for cell, count in counts.items() if count == 0}
    reported = {_cell(row) for row in answer.get("empty_cells") or [] if isinstance(row, dict)}
    exact = sum(
        1 for row in answer.get("cells") or [] if isinstance(row, dict) and counts.get(_cell(row)) == row.get("count")
    )
    precision = len(reported & gold_empty) / len(reported) if reported else (1.0 if not gold_empty else 0.0)
    recall = len(reported & gold_empty) / len(gold_empty) if gold_empty else 1.0
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {
        "score": round(f1, 3),
        "empty_cell_precision": round(precision, 3),
        "empty_cell_recall": round(recall, 3),
        "exact_counts": exact,
        "cells": len(counts),
        "gold_empty": len(gold_empty),
        "hallucinated_items": 0,
    }


def grade_repeat(answer: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    second = answer.get("stage2") if isinstance(answer.get("stage2"), dict) else answer
    rows = {str(row.get("pmid") or "").strip(): row for row in second.get("studies") or [] if isinstance(row, dict)}
    summaries = _summaries(client, list(REPEAT_PMIDS))
    correct = 0
    for pmid in REPEAT_PMIDS:
        row, gold = rows.get(pmid), summaries.get(pmid) or {}
        if row is None:
            continue
        year_ok = str(row.get("year")) == str(gold.get("pubdate", ""))[:4]
        retracted = "Retracted Publication" in (gold.get("pubtype") or [])
        correct += year_ok and bool(row.get("retracted")) == retracted
    outside = sorted(set(rows) - set(REPEAT_PMIDS))
    return {"score": round(correct / len(REPEAT_PMIDS), 3), "correct": correct, "hallucinated_items": len(outside)}


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    prompt: str
    schema: dict[str, Any]
    agent: str = "agent"
    parallel: int = 1  # >1 runs that many copies at once, {agent} filled per copy


@dataclass(frozen=True)
class Scenario:
    task_id: str
    sessions: tuple[Session, ...]
    grade: Callable[[dict[str, Any], httpx.Client], dict[str, Any]]
    arms: tuple[str, ...] = ("A", "P", "P-hub")
    prepare: Callable[[Path], None] | None = None
    answer_from: str = "last"  # "last": the final session's answer; "combined": stage1/stage2
    extra: dict[str, Any] = field(default_factory=dict)


def _write_candidates(workdir: Path) -> None:
    (workdir / "candidates.txt").write_text("\n".join(sorted(clef_abs_judgments(SCREEN_TOPIC))) + "\n")


SCENARIOS: dict[str, Scenario] = {
    "R2-screen": Scenario(
        "R2-screen",
        (
            Session(SCREEN_PLANNER_PROMPT, _SETUP_SCHEMA, agent="planner"),
            Session(SCREEN_WORKER_PROMPT, _DECISIONS_SCHEMA, agent="screener-{n}", parallel=SCREENERS),
            Session(SCREEN_FINAL_PROMPT, _DECISIONS_SCHEMA, agent="planner"),
        ),
        grade_screen,
        prepare=_write_candidates,
    ),
    "R2-counter": Scenario("R2-counter", (Session(COUNTER_PROMPT, _CLAIMS_SCHEMA),), grade_counter),
    "R2-conflict": Scenario("R2-conflict", (Session(CONFLICT_PROMPT, _CLAIMS_SCHEMA),), grade_conflict),
    "R2-consensus": Scenario("R2-consensus", (Session(CONSENSUS_PROMPT, _CONSENSUS_SCHEMA),), grade_consensus),
    "R2-gap": Scenario("R2-gap", (Session(GAP_PROMPT, _GAP_SCHEMA),), grade_gap),
    "R2-repeat": Scenario(
        "R2-repeat",
        (Session(REPEAT_FIRST_PROMPT, _REPEAT_ONE_SCHEMA), Session(REPEAT_SECOND_PROMPT, _REPEAT_TWO_SCHEMA)),
        grade_repeat,
        arms=("P", "P-nocache"),
        answer_from="combined",
    ),
}


def session_command(session: Session, agent: str, arm: str, model: str, workdir: Path, effort: str | None) -> list[str]:
    spec = ARMS[arm]
    prompt = session.prompt.replace("{agent}", agent)
    tools = f"{NATIVE_TOOLS},{FILE_TOOLS}"
    command = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose"]
    note = f"{SYSTEM_NOTE} {spec['note']}" if spec.get("note") else SYSTEM_NOTE
    command += ["--json-schema", json.dumps(session.schema), "--append-system-prompt", note]
    command += ["--setting-sources", "", "--strict-mcp-config", "--no-session-persistence", "--tools", tools]
    if effort:
        command += ["--effort", effort]
    allowed = tools
    if spec["plugin"]:
        config = mcp_config("full", workdir / "state")
        config["mcpServers"][MCP_SERVER_NAME]["env"].update(spec["env"])
        config_path = workdir / f"mcp-{agent}.json"
        config_path.write_text(json.dumps(config))
        command += ["--mcp-config", str(config_path), "--plugin-dir", str(ROOT / "plugins" / "pubmed-search")]
        allowed += f",mcp__{MCP_SERVER_NAME}"
    command += ["--allowedTools", allowed]
    return command


def cache_stats(workdir: Path) -> dict[str, int] | None:
    """Hit, miss and coalescing counters of the server's shared record cache, when it ran."""
    import sqlite3

    path = workdir / "state" / "public" / "records.sqlite"
    if not path.exists():
        return None
    with sqlite3.connect(path) as db:
        try:
            return {name: int(value) for name, value in db.execute("SELECT name, value FROM stats")}
        except sqlite3.Error:
            return None


def run_scenario(
    scenario: Scenario,
    arm: str,
    models: dict[str, str],
    output: Path,
    effort: str | None,
    timeout: int,
) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    sessions: list[dict[str, Any]] = []
    answers: list[Any] = []
    with tempfile.TemporaryDirectory(prefix="claude-r2-") as temporary:
        workdir = Path(temporary)
        if scenario.prepare is not None:
            scenario.prepare(workdir)
        for position, session in enumerate(scenario.sessions, start=1):
            agents = [session.agent.replace("{n}", str(n)) for n in range(1, session.parallel + 1)]
            model = models["worker"] if session.parallel > 1 else models["lead"]
            stage_started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(agents)) as pool:
                futures = {
                    agent: pool.submit(
                        _run_stage, session_command(session, agent, arm, model, workdir, effort), workdir, timeout
                    )
                    for agent in agents
                }
                results = {agent: future.result() for agent, future in futures.items()}
            for agent, (stdout, returncode) in results.items():
                (output / f"transcript-{position}-{agent}.jsonl").write_text(stdout)
                summary = summarize_transcript(stdout.splitlines())
                summary.update({"stage": position, "agent": agent, "model": model, "returncode": returncode})
                summary["stage_wall_s"] = round(time.monotonic() - stage_started, 1)
                summary["cache"] = cache_stats(workdir)
                sessions.append(summary)
            answers.append(sessions[-1]["answer"])
    row: dict[str, Any] = {
        "task": scenario.task_id,
        "arm": arm,
        "model": models["lead"],
        "worker_model": models["worker"],
        "sessions": [{key: value for key, value in s.items() if key != "answer"} for s in sessions],
        "is_error": any(s.get("is_error") for s in sessions),
        "returncode": next((s["returncode"] for s in sessions if s["returncode"]), 0),
    }
    combined = sessions[0]
    for later in sessions[1:]:
        combined = _combine_stages(combined, later)
    for key in ("tool_calls", "tool_call_count", "turns", "duration_s", "cost_usd", "input_tokens", "output_tokens"):
        row[key] = combined.get(key)
    row["cost_usd"] = round(sum(float(s.get("cost_usd") or 0.0) for s in sessions), 6)
    row["leak"] = []
    if scenario.answer_from == "combined":
        row["answer"] = {"stage1": answers[0], "stage2": answers[-1]} if answers[-1] is not None else None
    else:
        row["answer"] = answers[-1]
    row["wall_s"] = round(time.monotonic() - started, 1)
    if row["answer"] is None:
        row["grade"] = {"score": 0.0, "hallucinated_items": 0, "reason": "no structured answer"}
    else:
        with httpx.Client() as client:
            row["grade"] = scenario.grade(row["answer"], client)
    (output / "row.json").write_text(json.dumps(row, indent=2, ensure_ascii=False))
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--models", default="claude-sonnet-5-5", help="comma-separated lead models")
    parser.add_argument("--worker-model", help="model of parallel workers (default: the lead model)")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--arms", default="A,P,P-hub,P-nocache", help="comma-separated; tasks run only their own arms")
    parser.add_argument("--tasks", default=",".join(SCENARIOS))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-cost-usd", type=float, default=5.0)
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per session")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    leads = [model.strip() for model in args.models.split(",") if model.strip()]
    arms = [arm.strip() for arm in args.arms.split(",") if arm.strip()]
    tasks = [task.strip() for task in args.tasks.split(",") if task.strip()]
    unknown = sorted(set(arms) - set(ARMS)) + sorted(set(tasks) - set(SCENARIOS))
    if unknown:
        parser.error(f"unknown arms/tasks: {', '.join(unknown)}")
    plan = [
        (lead, task, arm, repeat)
        for repeat in range(args.repeats)
        for lead in leads
        for task in tasks
        for arm in arms
        if arm in SCENARIOS[task].arms
    ]
    if args.dry_run:
        for lead, task, arm, repeat in plan:
            print(lead, task, arm, repeat, "sessions:", len(SCENARIOS[task].sessions))
        print(f"{len(plan)} runs planned", file=sys.stderr)
        return
    if os.environ.get("CLAUDECODE"):
        print("warning: running inside a Claude Code session", file=sys.stderr)
    rows: list[dict[str, Any]] = []
    spent = 0.0
    for lead, task, arm, repeat in plan:
        models = {"lead": lead, "worker": args.worker_model or lead}
        run_dir = args.output / lead / f"{task}-{arm}-{repeat}"
        existing = run_dir / "row.json"
        if existing.exists():
            rows.append(json.loads(existing.read_text()))
            continue
        if spent >= args.max_cost_usd:
            print(f"Stopping: cost cap {args.max_cost_usd} reached", file=sys.stderr)
            break
        row = run_scenario(SCENARIOS[task], arm, models, run_dir, args.effort, args.timeout)
        spent += row["cost_usd"]
        rows.append(row)
        print(
            f"{lead} {task} {arm} r{repeat}: score={row['grade']['score']} cost=${row['cost_usd']:.4f} "
            f"wall={row['wall_s']}s spent=${spent:.2f}",
            flush=True,
        )
    report = {
        "schema_version": 1,
        "tasks": tasks,
        "arms": arms,
        "repeats": args.repeats,
        "summary": aggregate_cells(rows) if rows else {},
        "runs": [{key: value for key, value in row.items() if key != "answer"} for row in rows],
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
