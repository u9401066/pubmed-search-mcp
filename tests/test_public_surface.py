"""Nothing that a release offered disappears without an entry that says what to use instead."""

from __future__ import annotations

import pytest
from scripts.public_surface import offered, read_ever, read_removed, tool_lines, unexplained


@pytest.fixture(scope="module")
def now() -> set[str]:
    return offered()


def test_whatever_a_release_offered_is_still_there_or_its_removal_is_explained(now):
    gone = unexplained(read_ever(), now, read_removed())

    assert not gone, f"Restore them, or say in scripts/removed_features.yaml what does the same now: {gone}"


def test_what_is_new_is_on_the_list(now):
    new = sorted(now - set(read_ever()))

    assert not new, f"Run `uv run --frozen python scripts/public_surface.py --add`; not listed yet: {new}"


def test_an_entry_names_something_gone_and_says_what_to_use_or_why_nothing_does(now):
    ever = read_ever()
    for entry in read_removed():
        assert entry["since"]
        assert entry["use"] or entry["why"], entry
        for pattern in entry["what"]:
            assert len(unexplained(ever, now, [])) > len(unexplained(ever, now, [{"what": [pattern]}])), pattern


def test_a_removed_tool_covers_its_parameters_but_not_a_longer_name():
    ever = ["tool read", "tool read id", "tool read id=a", "tool read_more"]

    assert unexplained(ever, set(), [{"what": ["tool read"]}]) == ["tool read_more"]
    assert unexplained(ever, {"tool read"}, []) == ["tool read id", "tool read id=a", "tool read_more"]


def test_parameters_inside_an_object_and_their_values_are_listed():
    schema = {
        "properties": {"source": {"anyOf": [{"$ref": "#/$defs/Paper"}, {"type": "null"}]}},
        "$defs": {"Paper": {"properties": {"kind": {"const": "pmid"}, "parts": {"items": {"enum": ["a", "b"]}}}}},
    }

    assert set(tool_lines("read", schema)) == {
        "tool read",
        "tool read source",
        "tool read source.kind",
        "tool read source.kind=pmid",
        "tool read source.parts",
        "tool read source.parts=a",
        "tool read source.parts=b",
    }
