"""Stopping rules for prioritized screening: published thresholds, advice only."""

from __future__ import annotations

from pubmed_search.application.deciders.stopping import CONSECUTIVE_EXCLUDES, knee, stop_signal


def test_no_rule_fires_before_any_include_or_once_everything_is_screened() -> None:
    assert stop_signal([0] * 500, 1000).met == ()
    assert stop_signal([], 1000).met == ()
    finished = [1] * 10 + [0] * 990
    assert stop_signal(finished, 1000).met == ()  # nothing left to stop before


def test_a_long_run_of_excludes_after_the_last_include_meets_the_consecutive_rule() -> None:
    decisions = [1, 0, 1] + [0] * (CONSECUTIVE_EXCLUDES - 1)
    assert "consecutive_excludes" not in stop_signal(decisions, 5000).met
    signal = stop_signal([*decisions, 0], 5000)
    assert "consecutive_excludes" in signal.met
    assert signal.since_last_include == CONSECUTIVE_EXCLUDES


def test_budget_needs_a_flat_gain_curve_and_enough_screened_for_the_includes_found() -> None:
    # 20 includes early, then excludes: the knee ratio is high early on, but the
    # budget also needs 10 * N / includes = 500 records screened.
    early = [1] * 20 + [0] * 380
    assert "budget" not in stop_signal(early, 1000).met
    assert "budget" in stop_signal([*early, *[0] * 100], 1000).met
    # Three quarters screened always meets it.
    assert "budget" in stop_signal([1, *[0] * 749], 1000).met


def test_includes_still_arriving_keep_both_rules_quiet() -> None:
    # One include in every ten records, all the way: no knee, no run of excludes.
    steady = [1 if index % 10 == 9 else 0 for index in range(600)]
    assert stop_signal(steady, 1000).met == ()


def test_knee_is_the_point_farthest_from_the_diagonal() -> None:
    gains = [1, 2, 3, 4, 5, 5, 5, 5, 5, 5]
    at, ratio = knee(gains)
    assert at == 5
    assert ratio == (5 / 5) / ((5 - 5 + 1) / (10 - 5))
    assert knee([0, 0, 0]) == (None, None)


def test_the_description_tells_the_agent_how_to_stop_honestly() -> None:
    described = stop_signal([1, *[0] * CONSECUTIVE_EXCLUDES], 4000).describe()
    assert described["met"] == ["consecutive_excludes"]
    assert described["unscreened"] == 4000 - 1 - CONSECUTIVE_EXCLUDES
    assert "close the ledger with force" in described["note"]
    assert "reviewers' own decisions" in described["note"]
    assert stop_signal([1, 0], 4000).describe()["note"].startswith("No stopping rule")
