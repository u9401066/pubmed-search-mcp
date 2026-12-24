"""``count``: what each line of a search strategy finds, how PubMed read it and which known records it misses."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import failure_reason, resolve_pmids
from pubmed_search.application.search.pubmed_query import pubmed_query
from pubmed_search.application.search.strategy_lines import (
    found_seeds,
    is_only_numbers,
    line_reference,
    parse_strategy,
    resolve_strategy,
)
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_identifiers, read_text
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, shortened, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher


def checked_query(query: str, name: str = "") -> str:
    """The query as PubMed has to be given it, or a refusal that says what PubMed could not read."""
    where = f"line {name}: " if name else ""
    if not query.strip():
        raise PublicRequestError(f"{where}the query is empty")
    if reference := line_reference(query):
        raise PublicRequestError(f"{where}{reference} refers to a strategy line, which needs count --file")
    try:
        return pubmed_query(query)
    except PublicRequestError as exc:
        raise PublicRequestError(f"{where}{exc}") from None


def interpretation(snapshot: Mapping[str, Any]) -> list[str]:
    """The start of the query that was run, and of PubMed's reading of it when it mapped a term itself."""
    facts = [f"ran: {shortened(str(snapshot.get('physical_query') or snapshot.get('logical_query')))}"]
    if snapshot.get("translation_set") and snapshot.get("query_translation"):
        read = str(snapshot["query_translation"])
        cut = " (whole: pubmed-search count)" if shortened(read) != read else ""
        facts.append(f"PubMed read it as: {shortened(read)}{cut}")
    return facts


async def count(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """One line per query: hits, terms PubMed did not use, known records missed."""
    strategy = parse_strategy(read_text(args.file)) if args.file else {}
    # A line of the file may already be named by the next number.
    unused = (str(number) for number in itertools.count(len(strategy) + 1) if str(number) not in strategy)
    for query in args.queries:
        strategy[next(unused)] = query
    if not strategy:
        raise PublicRequestError("give a QUERY, or a strategy with --file")
    given = resolve_strategy(strategy) if args.file else strategy
    queries = {name: checked_query(query, name) for name, query in given.items()}
    seeds: list[str] = []
    problems: list[str] = []
    failed: list[str] = []
    unknown_seeds: list[str] = []
    if numbers := [name for name, query in strategy.items() if is_only_numbers(query)]:
        problems.append(
            f"line {', '.join(numbers)} has only numbers, which PubMed searches as text or PMIDs; "
            "a line of a strategy file is referred to as #name"
        )
    if args.seeds:
        resolved = await resolve_pmids(searcher, read_identifiers(args.seeds).values)
        seeds, unknown_seeds = resolved.pmids, resolved.unknown
        if unknown_seeds:
            problems.append(f"no PubMed record found for {len(unknown_seeds)} seeds: {some(unknown_seeds)}")
    rows: list[dict[str, Any]] = []
    for name, query in queries.items():
        row: dict[str, Any] = {"line": name, "query": query}
        rows.append(row)
        try:
            snapshot = await searcher.esearch_snapshot(query, retmax=0, use_history=False)
            row["query"] = run = str(snapshot.get("physical_query") or query)
            if run != given[name]:
                problems.append(f"line {name} was run as: {shortened(run)}")
            row["count"] = snapshot["count"]
            row["translation"] = snapshot["query_translation"]
            diagnostics = PubMedQueryDiagnostics.from_snapshot(snapshot)
            row["not_found"] = [
                *diagnostics.quoted_phrases_not_found,
                *diagnostics.phrases_not_found,
                *(f"[{name}]" for name in diagnostics.fields_not_found),
                *diagnostics.phrases_ignored,
            ] or None
            if seeds:
                hits = await found_seeds(searcher, run, seeds)
                row["seeds_found"] = sum(1 for seed in seeds if seed in hits)
                row["seeds_missed"] = [seed for seed in seeds if seed not in hits] or None
        except PubMedSearchError as exc:
            failed.append(name)
            problems.append(f"line {name} was not counted ({failure_reason(exc)})")
        except PublicRequestError as exc:
            failed.append(name)
            problems.append(f"line {name} was not counted: {exc}")
    columns = ["line", "count", "not_found", *(("seeds_found", "seeds_missed") if args.seeds else ())]
    dropped = [row["line"] for row in rows if row.get("not_found")]
    if dropped:
        problems.append(f"PubMed did not use every term of line {', '.join(dropped)}: see not_found")
    facts = [f"{len(rows) - len(failed)} of {len(rows)} queries counted"]
    if seeds:
        facts.append(f"{len(seeds)} seeds")
    return Output(
        table([*columns, "query", "translation"], rows, args.format),
        " | ".join(facts),
        summary=[f"queries\t{len(rows)}"],
        problems=problems,
        code=EXIT_INCOMPLETE if failed or unknown_seeds else EXIT_OK,
    )


__all__ = ["checked_query", "count", "interpretation"]
