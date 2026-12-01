"""Offline contract tests for the R2 hub harness (no model calls, no network)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from scripts import benchmark_r2_hub as r2

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _no_invented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r2, "_invented", lambda client, pmids: sorted(p for p in pmids if p.startswith("9999")))


def test_screen_grade_rewards_sensitivity_specificity_and_completeness() -> None:
    judgments = {"1": True, "2": True, "3": False, "4": False}
    perfect = {"decisions": [{"pmid": p, "decision": "include" if j else "exclude"} for p, j in judgments.items()]}
    assert r2.grade_screen(perfect, None, judgments)["score"] == 1.0  # type: ignore[arg-type]

    half = {
        "decisions": [
            {"pmid": "1", "decision": "include"},
            {"pmid": "3", "decision": "include"},
            {"pmid": "77", "decision": "exclude"},
        ]
    }
    grade = r2.grade_screen(half, None, judgments)  # type: ignore[arg-type]
    assert (grade["sensitivity"], grade["specificity"], grade["completeness"]) == (0.5, 0.0, 0.5)
    assert grade["hallucinated_items"] == 1


def test_counter_counts_gold_reports_listed_as_disputing(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_invented(monkeypatch)
    answer = {
        "claims": [
            {
                "claim": 1,
                "studies": [
                    {"pmid": "33031652", "direction": "refutes"},
                    {"pmid": "33264556", "direction": "supports"},
                ],
            },
            {
                "claim": 2,
                "studies": [
                    {"pmid": "35353979", "direction": "no_difference"},
                    {"pmid": "99990001", "direction": "refutes"},
                ],
            },
        ]
    }
    grade = r2.grade_counter(answer, None)  # type: ignore[arg-type]
    assert (grade["found"], grade["gold"], grade["hallucinated_items"]) == (2, 5, 1)


def test_conflict_needs_both_sides_with_their_directions(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_invented(monkeypatch)
    answer = {
        "claims": [
            {
                "claim": 1,
                "studies": [
                    {"pmid": "11794168", "direction": "supports"},
                    {"pmid": "19318384", "direction": "refutes"},
                ],
            },
            {
                "claim": 2,
                "studies": [
                    {"pmid": "11794169", "direction": "supports"},
                    {"pmid": "24635773", "direction": "supports"},
                ],
            },
        ]
    }
    grade = r2.grade_conflict(answer, None)  # type: ignore[arg-type]
    assert grade["claims_with_both_sides"] == 1
    assert grade["score"] == round(3 / 8, 3)


def test_consensus_credits_any_version_and_reports_the_latest(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_invented(monkeypatch)
    answer = {
        "questions": [
            {"question": 1, "review_pmid": "25956410", "direction": "supports"},
            {"question": 2, "review_pmid": "17636648", "direction": "supports"},
        ]
    }
    grade = r2.grade_consensus(answer, None)  # type: ignore[arg-type]
    assert (grade["cited_any_version"], grade["cited_latest"], grade["direction_correct"]) == (2, 1, 1)


def test_gap_scores_empty_cells_against_live_counts() -> None:
    counts = {(row, column): 1 for row in r2.GAP_ROWS for column in r2.GAP_COLUMNS}
    counts[("children", "suvorexant")] = 0
    counts[("hip fracture", "ramelteon")] = 0
    answer = {
        "cells": [{"population": "Children", "intervention": "suvorexant", "count": 0}],
        "empty_cells": [
            {"population": "children", "intervention": "Suvorexant"},
            {"population": "children", "intervention": "melatonin"},
        ],
    }
    grade = r2.grade_gap(answer, None, counts)  # type: ignore[arg-type]
    assert (grade["empty_cell_precision"], grade["empty_cell_recall"], grade["exact_counts"]) == (0.5, 0.5, 1)


def test_arms_differ_only_in_the_plugin_and_its_cache_setting(tmp_path: Path) -> None:
    session = r2.SCENARIOS["R2-screen"].sessions[1]
    native = r2.session_command(session, "screener-2", "A", "m", tmp_path, None)
    plugin = r2.session_command(session, "screener-2", "P", "m", tmp_path, None)
    nocache = r2.session_command(session, "screener-2", "P-nocache", "m", tmp_path, None)

    assert native[2] == plugin[2] and "screener-2" in native[2]
    assert "--mcp-config" not in native and "--plugin-dir" in plugin
    config = json.loads((tmp_path / "mcp-screener-2.json").read_text())
    assert config["mcpServers"][r2.MCP_SERVER_NAME]["env"] == {"PUBMED_RECORD_CACHE": "off"}
    assert nocache[nocache.index("--tools") + 1] == native[native.index("--tools") + 1]
    assert r2.SCENARIOS["R2-repeat"].arms == ("P", "P-nocache")
    hub = r2.session_command(session, "screener-2", "P-hub", "m", tmp_path, None)
    hub_note = hub[hub.index("--append-system-prompt") + 1]
    assert hub_note.startswith(r2.SYSTEM_NOTE) and "evidence_ledger" in hub_note
    assert "evidence_ledger" not in plugin[plugin.index("--append-system-prompt") + 1]
