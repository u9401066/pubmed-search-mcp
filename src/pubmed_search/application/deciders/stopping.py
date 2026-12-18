"""When prioritized screening has probably found what there is to find.

A ranked queue saves work only if the screeners know when to stop reading it.
Two deterministic rules read the screening decisions in the order they were
made (1 = include, 0 = exclude) and the size of the candidate set:

- ``budget`` (Cormack and Grossman, SIGIR 2016): screened at least 75% of the
  set, or the gain curve's knee slope ratio reached 6 with at least
  ``10 * N / includes`` records screened.
- ``consecutive_excludes``: the last 100 decisions were all excludes, after at
  least one include.

Why these. Replaying evidence-ledger screening (batches of 25, ranked by the
shipped lexical -> learned deciders, abstract-level reviewer decisions
revealed) on 12 CLEF TAR 2017 reviews of 64 to 5,220 records:

- budget fired on 12/12 after 47% screened on average, lowest recall of the
  final includes 0.98;
- 100 consecutive excludes fired on 10/12 (not on the two sets under 120
  records) after 52%, recall 1.00 wherever it fired;
- the earlier of the two stopped after 38% (18% on the five sets of 1,600 or
  more), lowest recall 0.98; an oracle reaching 95% recall needed 23%;
- the knee rule alone (156 - min(includes, 150)) fired on only 2/12, and 50
  consecutive excludes fell to 0.94 recall once, so neither is a rule here.

The decisions replayed were the reviewers' own; an agent's noisier decisions
can stop earlier or later. The signal is advice for the agent and the person
running the review: it never excludes a record or closes a ledger, and records
left unscreened must be reported.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Version of the stopping rules; changes when a rule or a threshold changes.
STOPPING_VERSION = "screening-stop/1"
BUDGET_SLOPE_RATIO = 6.0
BUDGET_MAX_FRACTION = 0.75
CONSECUTIVE_EXCLUDES = 100
_EVIDENCE = (
    "In replays on 12 CLEF TAR 2017 reviews, stopping at the first rule met screened 38% of records on average "
    "and kept at least 98% of the final includes; that was with the reviewers' own decisions."
)


@dataclass(frozen=True)
class StopSignal:
    """Where prioritized screening stands against the stopping rules."""

    screened: int
    candidates: int
    includes: int
    knee_at: int | None
    slope_ratio: float | None
    since_last_include: int
    met: tuple[str, ...]

    def describe(self) -> dict[str, Any]:
        if self.met:
            note = (
                f"Stopping rule met ({', '.join(self.met)}): in prioritized order, includes have become rare. "
                "Stopping is the review team's decision. If you stop, close the ledger with force and a note "
                "naming the rule and the records left unscreened, and report them. " + _EVIDENCE
            )
        else:
            note = "No stopping rule is met yet; keep screening in the given order."
        return {
            "rules": STOPPING_VERSION,
            "met": list(self.met),
            "screened": self.screened,
            "candidates": self.candidates,
            "unscreened": self.candidates - self.screened,
            "includes": self.includes,
            "since_last_include": self.since_last_include,
            "knee_at": self.knee_at,
            "slope_ratio": None if self.slope_ratio is None else round(self.slope_ratio, 2),
            "note": note,
        }


def knee(gains: Sequence[int]) -> tuple[int | None, float | None]:
    """(knee position, slope ratio) of a cumulative gain curve; ``None`` before any include.

    The knee is the point farthest from the line joining the origin and the
    last point; the ratio compares the include rate before it with the rate
    after it, counting one more include after it (Cormack and Grossman, 2016).
    """
    screened, found = len(gains), gains[-1] if gains else 0
    if screened < 2 or found == 0:
        return None, None
    best_rank, best_distance = 1, float("-inf")
    for rank in range(1, screened):
        # Proportional to the perpendicular distance from (rank, gains[rank-1]) to that line.
        distance = gains[rank - 1] * screened - rank * found
        if distance > best_distance:
            best_rank, best_distance = rank, distance
    before = gains[best_rank - 1] / best_rank
    after = (found - gains[best_rank - 1] + 1) / (screened - best_rank)
    return best_rank, before / after


def stop_signal(decisions: Sequence[int], candidates: int) -> StopSignal:
    """The stopping rules for *decisions* (in the order made) over *candidates* records."""
    gains: list[int] = []
    found = 0
    for decision in decisions:
        found += 1 if decision else 0
        gains.append(found)
    screened = len(gains)
    knee_at, ratio = knee(gains)
    last_include = max((index for index, decision in enumerate(decisions) if decision), default=-1)
    since_last_include = screened - 1 - last_include
    met: list[str] = []
    if 0 < screened < candidates:
        if screened >= BUDGET_MAX_FRACTION * candidates or (
            ratio is not None and ratio >= BUDGET_SLOPE_RATIO and screened >= 10 * candidates / found
        ):
            met.append("budget")
        if found > 0 and since_last_include >= CONSECUTIVE_EXCLUDES:
            met.append("consecutive_excludes")
    return StopSignal(
        screened=screened,
        candidates=candidates,
        includes=found,
        knee_at=knee_at,
        slope_ratio=ratio,
        since_last_include=since_last_include,
        met=tuple(met),
    )


__all__ = ["CONSECUTIVE_EXCLUDES", "STOPPING_VERSION", "StopSignal", "knee", "stop_signal"]
