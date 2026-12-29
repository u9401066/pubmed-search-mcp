"""The outcome results trials posted in their registry: values by arm with their denominators, and the analyses.

What a sponsor posted is repeated, not interpreted, and nothing is computed. Every outcome has at least one row:
its values, or the statement that it was not posted, has no data or was left out here to keep the table short. When
even these statements would be too many, a trial has one for all outcomes that were left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.domain.services.typography import as_typed

from .adverse_events import term_pattern

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

#: The outcomes of one large trial can be two megabytes.
_TRIALS_PER_REQUEST = 20
_LEFT_OUT: dict[str, Any] = {"kind": "left_out", "groups": [], "group_titles": []}
_NUMBERS = re.compile(r"\d{1,4}(?:\s*,\s*\d{1,4})*")


class OutcomeRegistry(Protocol):
    """The registry operation this module needs."""

    async def outcomes(self, nct_ids: Sequence[str]) -> dict[str, dict[str, Any]]: ...


@dataclass
class PostedOutcomes:
    """Rows, and what has none.

    Attributes:
        rows: One per outcome, class, category and group, and one per analysis; ``None`` is a value the registry
            leaves out.
        no_results: Trials without posted results.
        no_outcomes: Trials whose posted results have no outcomes.
        unmatched: Trials without an outcome that was asked for, and how many outcomes each has.
        no_number: Trials that have some of the outcome numbers asked for, and the ones they do not have.
        only_in_text: Trial and outcome number where the expression is only in description, population, time frame
            or statistic.
        left_out: How many outcomes of each trial have rows that a short table leaves out.
        rows_left_out: How many rows these are.
    """

    rows: list[dict[str, Any]] = field(default_factory=list)
    no_results: list[str] = field(default_factory=list)
    no_outcomes: list[str] = field(default_factory=list)
    unmatched: dict[str, int] = field(default_factory=dict)
    no_number: dict[str, list[int]] = field(default_factory=dict)
    only_in_text: list[tuple[str, int]] = field(default_factory=list)
    left_out: dict[str, int] = field(default_factory=dict)
    rows_left_out: int = 0


@dataclass(frozen=True)
class OutcomeFilter:
    """Whether an outcome is one that is asked for; ``None`` when only its descriptions name it."""

    matches: Callable[[Mapping[str, Any]], bool | None]
    #: The numbers asked for, when it was numbers.
    numbers: frozenset[int] = frozenset()


def outcome_filter(wanted: str) -> OutcomeFilter:
    """What ``--outcome`` asks for.

    *wanted* is the numbers of outcomes, such as ``1,4``, or a regular expression for the title of an outcome or of
    a class or category in it.

    Raises:
        PublicRequestError: It is neither.
    """
    if _NUMBERS.fullmatch(wanted.strip()):
        numbers = frozenset(int(number) for number in wanted.split(","))
        return OutcomeFilter(lambda outcome: outcome["outcome"] in numbers, numbers)
    pattern = term_pattern(wanted, "--outcome")

    def matches(outcome: Mapping[str, Any]) -> bool | None:
        def found(texts: set[str | None]) -> bool:
            return any(pattern.search(as_typed(text)) for text in texts if text)

        if found({outcome["title"], *(row.get(name) for row in outcome["rows"] for name in ("class", "category"))}):
            return True
        others = {outcome[name] for name in ("description", "population", "time_frame")}
        return None if found(others | {row.get("statistic") for row in outcome["rows"]}) else False

    return OutcomeFilter(matches)


def _one_row_per_trial(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* with those that say that an outcome was left out as one for each trial, where its first one was."""
    kept: dict[Any, dict[str, Any]] = {}
    for place, row in enumerate(rows):
        if row["kind"] != "left_out":
            kept[place] = row
            continue
        whole = kept.setdefault(row["nct"], {**dict.fromkeys(row), **_LEFT_OUT, "nct": row["nct"], "of": []})
        whole["of"].append((row["type"], row["left_out_rows"]))
    for row in kept.values():
        if of := row.pop("of", None):
            primary = sum(kind == "PRIMARY" for kind, _ in of)
            row["notes"] = [f"{len(of)} outcomes ({primary} PRIMARY), {sum(count for _, count in of)} rows"]
    return list(kept.values())


async def read_outcomes(
    registry: OutcomeRegistry,
    trials: Sequence[Mapping[str, Any]],
    wanted: OutcomeFilter | None = None,
    *,
    limit: int | None = None,
) -> PostedOutcomes:
    """What *trials*, whose records `read_trials` read, posted as outcome results.

    Args:
        registry: The registry.
        trials: Their records.
        wanted: Only the outcomes for which this is true, whole.
        limit: Rows above which only primary outcomes are given, and of these as many whole ones as fit. When more
            outcomes than this are left out, each trial has one row for all of its own.
    """
    found = PostedOutcomes(no_results=[trial["nct"] for trial in trials if not trial["has_results"]])
    with_results = [trial["nct"] for trial in trials if trial["has_results"]]
    chosen: list[dict[str, Any]] = []
    for start in range(0, len(with_results), _TRIALS_PER_REQUEST):
        numbers = with_results[start : start + _TRIALS_PER_REQUEST]
        read = await registry.outcomes(numbers)
        for nct in numbers:
            outcomes = [{"nct": nct, **outcome} for outcome in read[nct]["outcomes"]]
            if not outcomes:
                found.no_outcomes.append(nct)
            matching = [(outcome, wanted is None or wanted.matches(outcome)) for outcome in outcomes]
            chosen += [outcome for outcome, matched in matching if matched]
            found.only_in_text += [(nct, outcome["outcome"]) for outcome, matched in matching if matched is None]
            if outcomes and not any(matched for _, matched in matching):
                found.unmatched[nct] = len(outcomes)
            elif wanted and (missing := sorted(wanted.numbers - {outcome["outcome"] for outcome in outcomes})):
                found.no_number[nct] = missing
    short = limit is not None and sum(len(outcome["rows"]) for outcome in chosen) > limit
    given = 0
    for outcome in chosen:
        rows = outcome.pop("rows")
        # A row that says that nothing was posted takes no more room than one that says that it was left out.
        if short and len(rows) > 1:
            if outcome["type"] != "PRIMARY" or given + len(rows) > (limit or 0):
                found.left_out[outcome["nct"]] = found.left_out.get(outcome["nct"], 0) + 1
                found.rows_left_out += len(rows)
                rows = [{**_LEFT_OUT, "notes": [f"{len(rows)} rows"], "left_out_rows": len(rows)}]
            else:
                given += len(rows)
        found.rows += [outcome | row for row in rows]
    if limit is not None and sum(found.left_out.values()) > limit:
        found.rows = _one_row_per_trial(found.rows)
    return found


__all__ = ["OutcomeFilter", "OutcomeRegistry", "PostedOutcomes", "outcome_filter", "read_outcomes"]
