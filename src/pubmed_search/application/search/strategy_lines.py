"""A line-by-line search strategy: named queries, references between them, and the known records each finds."""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.application.search.query_validator import pubmed_field_tags
from pubmed_search.domain.services.pubmed_boolean import LINE_SIGN
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

_NAMED_RE = re.compile(r"#?([A-Za-z0-9][\w-]*)\s*:\s+(\S.*)")
#: Text in quotes, which has none, or one or more references.
_REFERENCE_RE = re.compile(rf'"[^"]*"|{LINE_SIGN}((?:#[A-Za-z0-9][\w-]*)+)')
#: Lines joined by AND and NOT alone, where each line that has to match, or must not, can lose a record by itself.
_CHAIN_RE = re.compile(r"\s*#([A-Za-z0-9][\w-]*)((?:\s+(?:AND|NOT)\s*#[A-Za-z0-9][\w-]*)*)\s*")
_CHAINED_RE = re.compile(r"(AND|NOT)\s*#([\w-]+)")
#: Where the words a line begins with end: at a field tag, a quoted phrase or an operator.
_OPENING_END_RE = re.compile(r'[\["]|\b(?:AND|OR|NOT)\b')
#: The distance in a tag for words near each other: ``[tiab:~0]``.
_DISTANCE_RE = re.compile(r":~\d+(?=\])")
WORD_WITH_SIGN = "a word that starts with # goes in quotes"
#: So many words in front of one field tag are a title rather than a term of a strategy.
_TITLE_WORDS = 4
_BARE_NUMBERS_RE = re.compile(r"(?:[\s()]|\d+|\b(?:AND|OR|NOT)\b)+")
#: Combinations of lines tried for the smallest one, well under a second.
_MAX_COMBINATIONS = 100_000
#: Known records looked up per search.
_SEED_BATCH = 200


class CountSource(Protocol):
    """The searcher operation a strategy is tested with."""

    async def esearch_snapshot(
        self,
        query: str,
        *,
        retmax: int,
        min_year: int | None = None,
        max_year: int | None = None,
        use_history: bool = True,
    ) -> dict[str, Any]: ...


def _lines(text: str) -> list[tuple[str | None, str]]:
    """The name written in front of each query, if any, and the query."""
    lines = [line for line in map(str.strip, text.splitlines()) if line and not line.startswith("# ") and line != "#"]
    return [(match[1], match[2]) if (match := _NAMED_RE.fullmatch(line)) else (None, line) for line in lines]


def parse_strategy(text: str) -> dict[str, str]:
    """``name: query`` per line; a line without a name gets its number, and ``# `` starts a comment.

    Lines that would have the same name are told apart as ``name (line 2)``, which no ``#name`` can mean.
    """
    lines = _lines(text)
    names = [name or str(number) for number, (name, _query) in enumerate(lines, start=1)]
    lines_named = Counter(names)
    return {
        name if lines_named[name] == 1 else f"{name} (line {number})": query
        for number, (name, (_given, query)) in enumerate(zip(names, lines, strict=True), start=1)
    }


def unnamed_lines(text: str) -> set[str]:
    """The names :func:`parse_strategy` made up: numbers of lines that nobody wrote."""
    return {str(number) for number, (name, _query) in enumerate(_lines(text), start=1) if name is None}


def _references(query: str) -> list[str]:
    return [name for match in _REFERENCE_RE.finditer(query) if match[1] for name in match[1][1:].split("#")]


def _is_name(name: str, query: str) -> bool:
    """Whether what stands before a colon is the name of a line, and not the first word of a title.

    A strategy has a reference, or a field tag after a few words; a title has none, or one tag at its end.
    A single letter is no word that a search would miss.
    """
    if len(name) == 1 or _references(query):
        return True
    return bool(pubmed_field_tags(_DISTANCE_RE.sub("", query))) and (
        len(_OPENING_END_RE.split(query)[0].split()) < _TITLE_WORDS
    )


def name_notes(named: Mapping[str, str]) -> list[str]:
    """What the names of a strategy leave in doubt: whether one is meant as a word of the query, and shared ones."""
    referred = {name for query in named.values() for name in _references(query)}
    shared = [name for name in named if " (line " in name]
    # The number of a line is no word of it.
    doubtful = [
        name
        for number, (name, query) in enumerate(named.items(), start=1)
        if name != str(number) and not (name in referred or _is_name(name, query))
    ]
    notes = []
    if shared:
        notes.append(f"several lines have the same name and are listed as {', '.join(shared)}")
    if doubtful:
        notes.append(
            f"what stands before the colon is the name of the line and was not searched: {', '.join(doubtful)} "
            "(to search a title with a colon whole, put the number of its line before it: `3: TITLE`)"
        )
    return notes


def resolve_strategy(named: Mapping[str, str], refused: dict[str, str] | None = None) -> dict[str, str]:
    """Replace every ``#name`` by the query of an earlier or later line.

    A line that cannot be resolved raises, or with *refused* is left out and named there with the reason.
    """
    done: dict[str, str] = {}

    def resolve(name: str, above: tuple[str, ...]) -> str:
        if name in above:
            raise PublicRequestError(f"strategy line {name} refers to itself: {' -> '.join((*above, name))}")
        if name not in done:

            def query_of(other: str) -> str:
                if other not in named:
                    shared = any(line.startswith(f"{other} (line ") for line in named)
                    which = "which names several lines" if shared else f"which no line defines ({WORD_WITH_SIGN})"
                    raise PublicRequestError(f"strategy line {name} uses #{other}, {which}")
                return f"({resolve(other, (*above, name))})"

            def replacement(match: re.Match[str]) -> str:
                return "".join(map(query_of, match[1][1:].split("#"))) if match[1] else match[0]

            done[name] = _REFERENCE_RE.sub(replacement, named[name])
        return done[name]

    resolved = {}
    for name in named:
        try:
            resolved[name] = resolve(name, ())
        except PublicRequestError as exc:
            if refused is None:
                raise
            refused[name] = str(exc)
    return resolved


def line_reference(query: str) -> str | None:
    """The first ``#name`` in a query that stands outside a strategy, where nothing defines it."""
    return next((f"#{name}" for name in _references(query)), None)


def is_only_numbers(query: str) -> bool:
    """Whether a query is only numbers and operators (``1 OR 2``), which PubMed does not read as line numbers."""
    return bool(_BARE_NUMBERS_RE.fullmatch(query))


async def found_seeds(source: CountSource, query: str, seeds: Sequence[str], **years: int | None) -> set[str]:
    """The *seeds* that *query* finds, within ``min_year`` and ``max_year`` when given."""
    found: set[str] = set()
    for start in range(0, len(seeds), _SEED_BATCH):
        batch = seeds[start : start + _SEED_BATCH]
        among = " OR ".join(f"{pmid}[uid]" for pmid in batch)
        snapshot = await source.esearch_snapshot(
            f"({query}) AND ({among})", retmax=len(batch), use_history=False, **years
        )
        found.update(snapshot["pmids"])
    return found


def lost_seeds(
    named: Mapping[str, str], found: Mapping[str, Collection[str]], seeds: Sequence[str]
) -> dict[str, dict[str, list[str]]]:
    """For every line that only joins others with AND and NOT, the *seeds* it misses under each line that loses them.

    A line behind NOT is named as ``NOT name``. With OR, a NOT and brackets, or terms of its own a line may have no
    single line to blame, so it is left out; the seeds it misses are known all the same.
    """
    lost: dict[str, dict[str, list[str]]] = {}
    for name, query in named.items():
        # Brackets change nothing among ANDs alone.
        chain = _CHAIN_RE.fullmatch(query if "NOT" in query else re.sub(r"[()]", " ", query))
        if chain is None or not chain[2] or name not in found:
            continue
        parts = dict.fromkeys([("AND", chain[1]), *_CHAINED_RE.findall(chain[2])])
        if any(part not in found for _joined, part in parts):
            continue
        by_line = {
            part if joined == "AND" else f"NOT {part}": [
                seed for seed in seeds if seed not in found[name] and (seed in found[part]) == (joined == "NOT")
            ]
            for joined, part in parts
        }
        lost[name] = {part: missed for part, missed in by_line.items() if missed}
    return {name: by_line for name, by_line in lost.items() if by_line}


def overlap_queries(first: tuple[str, str], second: tuple[str, str]) -> dict[str, str]:
    """What two named lines share and what each has alone, as queries of their own."""
    (name, query), (other_name, other) = first, second
    return {
        f"{name} AND {other_name}": f"({query}) AND ({other})",
        f"{name} NOT {other_name}": f"({query}) NOT ({other})",
        f"{other_name} NOT {name}": f"({other}) NOT ({query})",
    }


def smallest_cover(found: Mapping[str, Collection[str]]) -> tuple[list[str], bool]:
    """The fewest lines that together find every seed any line finds, and whether fewer are proven impossible.

    Every combination is tried up to a limit; beyond it each step takes the line that adds most.
    """
    wanted = {seed for seeds in found.values() for seed in seeds}
    if not wanted:
        return [], True
    sets = {name: frozenset(seeds) for name, seeds in found.items() if seeds}
    # A line that finds no more than another one is never needed.
    distinct = [
        name
        for index, name in enumerate(sets)
        if not any(
            sets[name] < sets[other] or (sets[name] == sets[other] and earlier < index)
            for earlier, other in enumerate(sets)
            if other != name
        )
    ]
    tried = 0
    for size in range(1, len(distinct) + 1):
        tried += math.comb(len(distinct), size)
        if tried > _MAX_COMBINATIONS:
            break
        for names in itertools.combinations(distinct, size):
            if frozenset().union(*(sets[name] for name in names)) == wanted:
                return list(names), True
    chosen: list[str] = []
    while missing := wanted - {seed for name in chosen for seed in sets[name]}:
        chosen.append(max(distinct, key=lambda name: len(sets[name] & missing)))
    return chosen, False


__all__ = [
    "WORD_WITH_SIGN",
    "CountSource",
    "found_seeds",
    "is_only_numbers",
    "lost_seeds",
    "line_reference",
    "name_notes",
    "overlap_queries",
    "parse_strategy",
    "resolve_strategy",
    "smallest_cover",
    "unnamed_lines",
]
