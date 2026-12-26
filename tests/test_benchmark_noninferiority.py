"""Grading of the R8 tasks: partial credit, extra answers, and keys that cannot be graded."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from scripts.benchmark_noninferiority import grade, load_tasks

if TYPE_CHECKING:
    from pathlib import Path

TASK = {
    "id": "t",
    "prompt": "p",
    "schema": {"type": "object"},
    "key": {"pmids": ["1", "2"], "rows": [{"id": 1, "year": 2001}, {"id": 2, "year": None}], "n": 3},
    "grading": [
        {"path": "pmids", "kind": "set_f1", "weight": 0.5},
        {"path": "rows", "kind": "map_accuracy", "id_field": "id", "fields": ["year"], "weight": 0.25},
        {"path": "n", "kind": "number", "tol": 0.5, "weight": 0.25},
    ],
}


def test_numbers_and_identifiers_agree_across_types() -> None:
    answer = {"pmids": [2, "1"], "rows": [{"id": "2", "year": None}, {"id": "1", "year": "2001"}], "n": 3.4}
    assert grade(TASK, answer)["perfect"]


def test_missing_and_extra_answers_cost_points() -> None:
    answer = {"pmids": ["1", "3"], "rows": [{"id": 1, "year": 2001}, {"id": 2, "year": 0}, {"id": 9, "year": 1}]}
    result = grade(TASK, answer)
    assert result["score"] == round(0.5 * 0.5 + 0.25 / 3, 4)
    assert (result["parts"][0]["missing"], result["parts"][0]["extra"]) == (["2"], ["3"])


def test_two_rules_may_grade_the_same_rows() -> None:
    rows = {"path": "rows", "kind": "map_accuracy", "id_field": "id", "weight": 0.5}
    task = {**TASK, "grading": [{**rows, "fields": ["year"]}, {**rows, "fields": ["title"]}]}
    assert grade(task, TASK["key"])["perfect"]
    assert grade(task, {"rows": [{"id": 1, "year": 2001, "title": "x"}, {"id": 2, "year": None}]})["score"] == 0.75


def test_a_task_whose_weights_do_not_add_up_is_refused(tmp_path: Path) -> None:
    (tmp_path / "t.json").write_text(json.dumps(TASK), encoding="utf-8")
    assert list(load_tasks(tmp_path)) == ["t"]
    (tmp_path / "t.json").write_text(json.dumps({**TASK, "grading": TASK["grading"][:2]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="weights"):
        load_tasks(tmp_path)


def test_a_list_in_a_cell_is_compared_without_its_order() -> None:
    rule = {"path": "rows", "kind": "map_accuracy", "id_field": "id", "fields": ["cites"], "weight": 1}
    task = {**TASK, "key": {"rows": [{"id": 1, "cites": ["7", "8"]}, {"id": 2, "cites": []}]}, "grading": [rule]}
    assert grade(task, {"rows": [{"id": 1, "cites": [8, "7"]}, {"id": 2, "cites": []}]})["perfect"]
    assert grade(task, {"rows": [{"id": 1, "cites": ["7"]}, {"id": 2, "cites": None}]})["score"] == 0
