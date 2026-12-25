"""``count``: what each line of a search strategy finds, how PubMed read it and which known records it misses."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import failure_reason, resolve_pmids
from pubmed_search.application.search.mesh_lookup import advice_terms, heading_advice
from pubmed_search.application.search.pubmed_query import pubmed_query
from pubmed_search.application.search.strategy_lines import (
    found_seeds,
    is_only_numbers,
    line_reference,
    parse_strategy,
    resolve_strategy,
)
from pubmed_search.domain.services.mesh_correction import unresolved_mesh_terms
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.infrastructure.mesh.dictionary import LOCAL_ONLY, get_mesh_dictionary
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshUnavailableError
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_identifiers, read_text
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, shortened, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from pubmed_search.domain.services.mesh_correction import TaggedMeshTerm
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
    """The start of the query that was run, and how many words PubMed expanded itself."""
    facts = [f"ran: {shortened(str(snapshot.get('physical_query') or snapshot.get('logical_query')))}"]
    if snapshot.get("translation_set") and snapshot.get("query_translation"):
        mapped = [str(step.get("from")) for step in snapshot["translation_set"] if isinstance(step, dict)]
        facts.append(f"PubMed expanded untagged words itself: {some(mapped)} (how: pubmed-search count)")
    return facts


async def _headings_instead(missing: Mapping[str, list[TaggedMeshTerm]]) -> list[str]:
    """One line per MeSH clause PubMed did not find: what to write instead."""
    clauses = {clause.clause: clause for found in missing.values() for clause in found}
    if not clauses:
        return []
    lines = {text: [name for name, found in missing.items() if text in {c.clause for c in found}] for text in clauses}
    terms = list(dict.fromkeys(term for clause in clauses.values() for term in advice_terms(clause)))
    try:
        answer = await get_mesh_dictionary().look_up(terms, candidates=5)
    except LocalMeshUnavailableError:
        return [f"the headings PubMed did not find could not be looked up in MeSH: {LOCAL_ONLY}"]
    except PubMedSearchError as exc:
        return [f"the headings PubMed did not find could not be looked up in MeSH ({failure_reason(exc)})"]
    entries = dict(zip(terms, answer.entries, strict=True))
    return [f"line {', '.join(lines[text])}: {heading_advice(clause, entries)}" for text, clause in clauses.items()]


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
    no_heading: dict[str, list[TaggedMeshTerm]] = {}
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
            no_heading[name] = unresolved_mesh_terms(run, diagnostics)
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
        problems += await _headings_instead(no_heading)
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
