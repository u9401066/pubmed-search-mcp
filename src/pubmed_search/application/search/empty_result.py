"""Why a PubMed query found nothing: the hits of each part it has to match.

A query is an AND of parts, written as such or made by PubMed out of plain
words, and one part without hits empties the set. :func:`why_nothing` counts
the parts and names that one; of an OR, no alternative has a hit, and each is
taken apart for itself. It changes no query and never raises: what could not
be counted is said.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any, cast

from pubmed_search.application.pipeline.boolean_query import (
    QueryDecompositionError,
    decompose_pubmed_query,
    required_parts,
)
from pubmed_search.application.records import failure_reason
from pubmed_search.application.reference_verification.queries import PUBMED_STOPWORDS
from pubmed_search.domain.value_objects.query_diagnostics import NEAR_FIELDS, PubMedQueryDiagnostics
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pubmed_search.application.records import HitSource

logger = logging.getLogger(__name__)

#: Parts counted at one level; each takes one request.
MAX_PARTS = 12
#: Alternatives of an OR taken apart.
MAX_ALTERNATIVES = 4
#: Time a tool gives the counts: a query without hits must not take much longer than one with.
EMPTY_RESULT_BUDGET_SECONDS = 10.0
_SHOWN = 90
#: Words that must stand near each other in one field: ``"hip pain"[tiab:~2]``.
_PROXIMITY = re.compile(r'"([^"]+)"\s*\[([^\[\]:]+):\s*~\s*(\d+)\s*\]')
#: A quoted phrase in a field that can also be searched for words near each other.
_PHRASE = re.compile(r'"([^"]+)"\s*\[([^\[\]:]+)\]')


def _named(part: str) -> str:
    text = " ".join(part.split())
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN].rstrip()} ..."


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", text.casefold()))


def _parts(query: str) -> tuple[list[str], list[str]]:
    try:
        return required_parts(query)
    except QueryDecompositionError:
        return [query], []


def _alternatives(query: str) -> list[str]:
    """The terms of a query that is nothing but an OR."""
    try:
        blocks = decompose_pubmed_query(query)
    except QueryDecompositionError:
        return []
    return list(blocks.and_blocks[0].terms) if len(blocks.and_blocks) == 1 and not blocks.not_blocks else []


async def _snapshot(source: HitSource, query: str) -> dict[str, Any]:
    return await source.esearch_snapshot(query, retmax=0, use_history=False)


async def _counted(source: HitSource, parts: Sequence[str]) -> list[dict[str, Any]]:
    return await asyncio.gather(*(_snapshot(source, part) for part in parts))


async def _account(
    source: HitSource, heading: str, parts: Sequence[str], labels: Sequence[str]
) -> tuple[list[str], list[dict[str, Any]]]:
    """The hits of each part and, when all have some, the first one that shares no record with those before it."""
    counted = parts[:MAX_PARTS]
    snapshots = await _counted(source, counted)
    counts = [int(item["count"]) for item in snapshots]
    listed = "; ".join(f"{label} {count:,}" for label, count in zip(labels, counts, strict=False))
    if left_out := len(parts) - len(counted):
        listed += f"; {left_out} more were not counted"
    notes = [f"{heading}: {listed}"]
    if all(counts):
        for size in range(2, len(counted) + 1):
            if not (await _snapshot(source, " AND ".join(counted[:size])))["count"]:
                before = labels[0] if size == 2 else f"the {size - 1} before it"
                notes.append(f"no record has {labels[size - 1]} together with {before}")
                break
    return notes, snapshots


async def _too_far_apart(source: HitSource, part: str, near: re.Match[str]) -> list[str]:
    """How many records have the words of a proximity search anywhere in the field, or which word has none."""
    words = [f"{word}[{near[2].strip()}]" for word in near[1].split() if word.casefold() not in PUBMED_STOPWORDS]
    if len(words) < 2:
        return []
    if anywhere := (await _snapshot(source, " AND ".join(words)))["count"]:
        apart = "side by side" if near[3] == "0" else f"with at most {near[3]} other words between them"
        distance = f"no record has the words of {_named(part)} {apart}"
        return [f"{distance}; {' AND '.join(words)} finds {anywhere:,}"]
    return (await _account(source, f"hits of each word of {_named(part)}", words, words))[0]


async def _read_as(source: HitSource, part: str, snapshot: Mapping[str, Any]) -> list[str]:
    """The hits of what PubMed made out of *part*, when that is several things that must all match."""
    if near := _PROXIMITY.fullmatch(part.strip()):
        return await _too_far_apart(source, part, near)
    if (phrase := _PHRASE.fullmatch(part.strip())) and phrase[2].strip().casefold() in NEAR_FIELDS and " " in phrase[1]:
        # PubMed finds a phrase only when its index has it; this search does without the index.
        beside = f'"{phrase[1]}"[{phrase[2].strip()}:~0]'
        if found := (await _snapshot(source, beside))["count"]:
            return [f"PubMed has no such phrase in its index; as {beside} it finds {found:,}"]
        return await _too_far_apart(source, beside, cast("re.Match[str]", _PROXIMITY.fullmatch(beside)))
    pieces, _excluded = _parts(str(snapshot.get("query_translation") or ""))
    if len(pieces) < 2:
        return []
    typed = {
        _words(entry.target): entry.source for entry in PubMedQueryDiagnostics.from_snapshot(snapshot).translation_set
    }
    labels = [typed.get(_words(piece)) or _named(piece) for piece in pieces]
    heading = f"PubMed read {_named(part)} as {len(pieces)} parts that must all match"
    notes, _snapshots = await _account(source, heading, pieces, labels)
    return notes


async def _explained(
    source: HitSource, query: str, snapshot: Mapping[str, Any] | None, *, min_year: int | None, max_year: int | None
) -> list[str]:
    if snapshot is None:
        snapshot = await _snapshot(source, query)
    if min_year or max_year:
        undated = await _snapshot(source, query)
        if undated["count"]:
            return [f"the years left nothing: over all years the query finds {undated['count']:,}"]
    alternatives = _alternatives(query)
    if len(alternatives) < 2:
        return await _taken_apart(source, query, snapshot)
    notes = [f"none of the {len(alternatives)} alternatives joined with OR has a hit"]
    for alternative in alternatives[:MAX_ALTERNATIVES]:
        found = await _taken_apart(source, alternative, await _snapshot(source, alternative))
        notes += [f"{_named(alternative)}: {note}" for note in found]
    if len(alternatives) > MAX_ALTERNATIVES:
        notes.append(f"only the first {MAX_ALTERNATIVES} were taken apart")
    return notes


async def _taken_apart(source: HitSource, query: str, snapshot: Mapping[str, Any]) -> list[str]:
    parts, excluded = _parts(query)
    if len(parts) == 1 and not excluded:
        return await _read_as(source, parts[0], snapshot)
    notes, snapshots = await _account(source, "hits of each part", parts, [_named(part) for part in parts])
    for part, found in zip(parts, snapshots, strict=False):
        if not found["count"]:
            notes += await _read_as(source, part, found)
    if len(notes) == 1 and excluded and len(parts) <= MAX_PARTS and all(found["count"] for found in snapshots):
        notes.append(f"NOT {' NOT '.join(map(_named, excluded))} excludes every record the other parts find")
    return notes


async def why_nothing(
    source: HitSource,
    query: str,
    snapshot: Mapping[str, Any] | None = None,
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    budget_seconds: float | None = None,
) -> list[str]:
    """One line per finding about *query*, for which PubMed's reply *snapshot* has no hit.

    Without a *snapshot* PubMed is asked again how it reads the query. A tool
    whose caller waits passes *budget_seconds*.
    """
    try:
        explained = _explained(source, query, snapshot, min_year=min_year, max_year=max_year)
        return await asyncio.wait_for(explained, budget_seconds)
    except asyncio.TimeoutError:
        return ["which part of the query has no hits could not be counted in time"]
    except PubMedSearchError as exc:
        return [f"which part of the query has no hits could not be counted ({failure_reason(exc)})"]
    except PublicRequestError as exc:
        return [f"which part of the query has no hits could not be counted: {exc}"]
    except Exception as exc:
        # The search itself has answered; a failed explanation must not take that answer away.
        logger.warning("Counting the parts of an empty query failed (%s)", type(exc).__name__)
        return [f"which part of the query has no hits could not be counted ({type(exc).__name__})"]


__all__ = ["EMPTY_RESULT_BUDGET_SECONDS", "MAX_PARTS", "why_nothing"]
