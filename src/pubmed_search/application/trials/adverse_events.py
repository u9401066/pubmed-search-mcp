"""The adverse events trials posted in their registry: totals of each group, or the terms that match an expression.

What a sponsor posted is repeated, not interpreted. A trial without posted
events is named apart, because a row of zeros would say that nothing happened.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.fulltext.sections import search_pattern
from pubmed_search.domain.services.typography import as_typed
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_TRIALS_PER_REQUEST = 100
#: The terms of one large trial can be half a megabyte, so a reply of these stays near 10 MB at most.
_TRIALS_WITH_TERMS_PER_REQUEST = 25


class AdverseEventRegistry(Protocol):
    """The registry operation this module needs."""

    async def adverse_events(self, nct_ids: Sequence[str], *, terms: bool) -> dict[str, dict[str, Any]]: ...


@dataclass
class PostedAdverseEvents:
    """Rows, and the trials that have none.

    Attributes:
        rows: One per trial and group, or per matching term and group; ``None`` is a value the registry leaves out.
        no_results: Trials without posted results.
        no_events: Trials whose posted results have no adverse events.
        unmatched: Trials of which no posted term matches, and the percentage above which each lists other events.
        only_in_notes: Trial and term where the expression is found only in what the sponsor noted about the term.
    """

    rows: list[dict[str, Any]] = field(default_factory=list)
    no_results: list[str] = field(default_factory=list)
    no_events: list[str] = field(default_factory=list)
    unmatched: dict[str, str | None] = field(default_factory=dict)
    only_in_notes: list[tuple[str, str]] = field(default_factory=list)


def term_pattern(regex: str, option: str = "--event") -> re.Pattern[str]:
    """What ``--event`` or another *option* looks for. Case never counts: each sponsor writes the terms in its own.

    Raises:
        PublicRequestError: *regex* is not a regular expression.
    """
    try:
        return re.compile(search_pattern(regex).pattern, re.IGNORECASE)
    except re.error as exc:
        raise PublicRequestError(f"{option} {regex!r} is not a regular expression: {exc}") from None


def _only_in_notes(posted: Mapping[str, Any], pattern: re.Pattern[str]) -> list[tuple[str, str]]:
    """The terms *pattern* misses though a note on them has it, such as 'Infection' with the note 'Urinary tract'."""
    terms = [
        term["term"]
        for term in posted["terms"]
        if not pattern.search(as_typed(term["term"])) and pattern.search(as_typed(term["notes"] or ""))
    ]
    return [(posted["nct"], term) for term in dict.fromkeys(terms)]


def _term_rows(posted: Mapping[str, Any], pattern: re.Pattern[str]) -> list[dict[str, Any]]:
    return [
        {**posted, **group, **term, **term["counts"].get(group["group"], {})}
        for term in posted["terms"]
        if pattern.search(as_typed(term["term"]))
        for group in posted["groups"]
    ]


async def read_adverse_events(
    registry: AdverseEventRegistry, trials: Sequence[Mapping[str, Any]], pattern: re.Pattern[str] | None = None
) -> PostedAdverseEvents:
    """What *trials*, whose records `read_trials` read, posted; with *pattern* the terms it matches, not the totals."""
    found = PostedAdverseEvents(no_results=[trial["nct"] for trial in trials if not trial["has_results"]])
    with_results = [trial["nct"] for trial in trials if trial["has_results"]]
    size = _TRIALS_WITH_TERMS_PER_REQUEST if pattern else _TRIALS_PER_REQUEST
    for start in range(0, len(with_results), size):
        numbers = with_results[start : start + size]
        read = await registry.adverse_events(numbers, terms=pattern is not None)
        for nct in numbers:
            posted = read[nct]
            if pattern:
                found.only_in_notes += _only_in_notes(posted, pattern)
            if not posted["groups"]:
                found.no_events.append(nct)
            elif pattern is None:
                found.rows += [{**posted, **group} for group in posted["groups"]]
            elif rows := _term_rows(posted, pattern):
                found.rows += rows
            else:
                found.unmatched[nct] = posted["other_threshold"]
    return found


__all__ = ["AdverseEventRegistry", "PostedAdverseEvents", "read_adverse_events", "term_pattern"]
