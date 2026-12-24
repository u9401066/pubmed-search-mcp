"""A line-by-line search strategy: named queries, references between them, and the known records each finds."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_NAMED_RE = re.compile(r"#?([A-Za-z0-9][\w-]*)\s*:\s+(\S.*)")
_REFERENCE_RE = re.compile(r"#([A-Za-z0-9][\w-]*)")
_BARE_NUMBERS_RE = re.compile(r"(?:[\s()]|\d+|\b(?:AND|OR|NOT)\b)+")
#: Known records looked up per search.
_SEED_BATCH = 200


class CountSource(Protocol):
    """The searcher operation a strategy is tested with."""

    async def esearch_snapshot(self, query: str, *, retmax: int, use_history: bool = True) -> dict[str, Any]: ...


def parse_strategy(text: str) -> dict[str, str]:
    """``name: query`` per line; a line without a name gets its number, and ``# `` starts a comment."""
    named: dict[str, str] = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        if line.startswith("# ") or line == "#":
            continue
        match = _NAMED_RE.fullmatch(line)
        name, query = match.groups() if match else (str(len(named) + 1), line)
        if name in named:
            raise PublicRequestError(f"two strategy lines are named {name}")
        named[name] = query
    return named


def resolve_strategy(named: Mapping[str, str]) -> dict[str, str]:
    """Replace every ``#name`` by the query of an earlier or later line."""
    done: dict[str, str] = {}

    def resolve(name: str, above: tuple[str, ...]) -> str:
        if name in above:
            raise PublicRequestError(f"strategy line {name} refers to itself: {' -> '.join((*above, name))}")
        if name not in done:

            def replacement(match: re.Match[str]) -> str:
                if match[1] not in named:
                    raise PublicRequestError(f"strategy line {name} uses #{match[1]}, which no line defines")
                return f"({resolve(match[1], (*above, name))})"

            done[name] = _REFERENCE_RE.sub(replacement, named[name])
        return done[name]

    return {name: resolve(name, ()) for name in named}


def line_reference(query: str) -> str | None:
    """The first ``#name`` in a query that stands outside a strategy, where nothing defines it."""
    match = _REFERENCE_RE.search(re.sub(r'"[^"]*"', "", query))
    return match[0] if match else None


def is_only_numbers(query: str) -> bool:
    """Whether a query is only numbers and operators (``1 OR 2``), which PubMed does not read as line numbers."""
    return bool(_BARE_NUMBERS_RE.fullmatch(query))


async def found_seeds(source: CountSource, query: str, seeds: Sequence[str]) -> set[str]:
    """The *seeds* that *query* finds."""
    found: set[str] = set()
    for start in range(0, len(seeds), _SEED_BATCH):
        batch = seeds[start : start + _SEED_BATCH]
        among = " OR ".join(f"{pmid}[uid]" for pmid in batch)
        snapshot = await source.esearch_snapshot(f"({query}) AND ({among})", retmax=len(batch), use_history=False)
        found.update(snapshot["pmids"])
    return found


__all__ = ["CountSource", "found_seeds", "is_only_numbers", "line_reference", "parse_strategy", "resolve_strategy"]
