"""``count``: what each line of a search strategy finds, how PubMed read it and which known records it misses."""

from __future__ import annotations

import itertools
import re
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import failure_reason, resolve_pmids
from pubmed_search.application.search.mesh_lookup import advice_terms, heading_advice
from pubmed_search.application.search.pubmed_query import pubmed_query
from pubmed_search.application.search.strategy_lines import (
    WORD_WITH_SIGN,
    found_seeds,
    is_only_numbers,
    line_reference,
    lost_seeds,
    name_notes,
    overlap_queries,
    parse_strategy,
    resolve_strategy,
    smallest_cover,
)
from pubmed_search.domain.services.mesh_correction import subheading_problems, unresolved_mesh_terms
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics, issues_of_many
from pubmed_search.infrastructure.mesh.dictionary import LOCAL_ONLY, get_mesh_dictionary
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshUnavailableError
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_identifiers, read_text
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, shortened, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from pubmed_search.domain.services.mesh_correction import TaggedMeshTerm
    from pubmed_search.domain.value_objects.query_diagnostics import QueryIssue
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: A word of three letters or more in capitals, of which PubMed also searches forms that are no acronym.
_ACRONYM = re.compile(r"[A-Z]{3}[A-Z0-9-]*")


def checked_query(query: str, name: str = "") -> str:
    """The query as PubMed has to be given it, or a refusal that says what PubMed could not read."""
    where = f"line {name}: " if name else ""
    if not query.strip():
        raise PublicRequestError(f"{where}the query is empty")
    if reference := line_reference(query):
        raise PublicRequestError(f"{where}{reference} refers to a strategy line, which needs --file ({WORD_WITH_SIGN})")
    try:
        return pubmed_query(query)
    except PublicRequestError as exc:
        raise PublicRequestError(f"{where}{exc}") from None


def interpretation(snapshot: Mapping[str, Any], typed: str) -> list[str]:
    """What was run, where it is not the query as typed, and the terms PubMed searched as something else."""
    ran = str(snapshot.get("physical_query") or snapshot.get("logical_query"))
    facts = [] if ran.strip() == typed.strip() else [f"ran: {shortened(ran)}"]
    diagnostics = PubMedQueryDiagnostics.from_snapshot(snapshot)
    # The words before a tag that covers only the last ones are named with that tag.
    named = " ".join(short.untagged for short in diagnostics.short_tags(ran))
    if words := [word for word in diagnostics.untagged_expansions(ran) if word not in named]:
        acronym = next(filter(_ACRONYM.fullmatch, words), None)
        how = f'only the word as typed: "{acronym}"[tiab]' if acronym else "how: pubmed-search count"
        facts.append(f"PubMed expanded untagged words itself: {some(words)} ({how})")
    return facts + renamed_terms(diagnostics)


def renamed_terms(diagnostics: PubMedQueryDiagnostics) -> list[str]:
    """The tagged terms PubMed searched under another name."""
    if not (renamed := diagnostics.renamed_terms):
        return []
    return ["PubMed searched " + "; ".join(f"{term} as {name}" for term, name in renamed)]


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
    problems = name_notes(strategy)
    # A line of the file may already be named by the next number.
    unused = (str(number) for number in itertools.count(len(strategy) + 1) if str(number) not in strategy)
    if names := [query for query in args.queries if query in strategy]:
        raise PublicRequestError(
            f"{', '.join(names)}: the name of a line of --file, not a query. Repeat --compare for each pair of lines; "
            f"to search the word write {names[0]}[all]"
        )
    for query in args.queries:
        strategy[next(unused)] = query
    if not strategy:
        raise PublicRequestError("give a QUERY, or a strategy with --file")
    given = resolve_strategy(strategy) if args.file else strategy
    overlap: dict[str, str] = {}
    for first, second in args.compare or ():
        if unknown := [name for name in (first, second) if name not in given]:
            raise PublicRequestError(f"--compare: no line is named {', '.join(unknown)}; there are {', '.join(given)}")
        overlap |= overlap_queries((first, given[first]), (second, given[second]))
    columns = chosen_columns(args.fields, _count_columns(bool(args.seeds)), _count_columns(True))
    queries = {name: checked_query(query, name) for name, query in {**given, **overlap}.items()}
    seeds: list[str] = []
    in_years: list[str] = []
    failed: list[str] = []
    unknown_seeds: list[str] = []
    if numbers := [name for name, query in strategy.items() if is_only_numbers(query)]:
        problems.append(
            f"line {', '.join(numbers)} has only numbers, which PubMed searches as text or PMIDs; "
            "a line of a strategy file is referred to as #name"
        )
    years = {"min_year": args.since, "max_year": args.until} if args.since or args.until else {}
    if args.seeds:
        resolved = await resolve_pmids(searcher, read_identifiers(args.seeds).values)
        seeds, unknown_seeds = resolved.pmids, resolved.unknown
        if unknown_seeds:
            problems.append(f"no PubMed record found for {len(unknown_seeds)} seeds: {some(unknown_seeds)}")
        dated = await found_seeds(searcher, "all[sb]", seeds, **years) if years else set(seeds)
        if undated := [seed for seed in seeds if seed not in dated]:
            problems.append(f"{len(undated)} seeds lie outside the years given, so no line finds them: {some(undated)}")
        in_years = [seed for seed in seeds if seed in dated]
    rows: list[dict[str, Any]] = []
    no_heading: dict[str, list[TaggedMeshTerm]] = {}
    unused_terms: dict[str, list[str]] = {}
    issues: dict[str, list[QueryIssue]] = {}
    found_by: dict[str, set[str]] = {}
    for name, query in queries.items():
        row: dict[str, Any] = {"line": name, "query": query}
        rows.append(row)
        try:
            snapshot = await searcher.esearch_snapshot(query, retmax=0, use_history=False, **years)
            row["query"] = run = str(snapshot.get("physical_query") or query)
            # The years are the same for every line, and the column query has them.
            rewritten = query != given.get(name) or snapshot.get("reread") or (run != query and not years)
            if name in given and rewritten:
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
            if name in given and row["not_found"]:
                # The issues below say what PubMed did with a tag.
                tags = {f"[{field}]" for field in diagnostics.fields_not_found}
                if terms := [term for term in row["not_found"] if term not in tags]:
                    unused_terms[name] = terms
                unreadable = subheading_problems(run)
                missing = unresolved_mesh_terms(run, diagnostics)
                no_heading[name] = [clause for clause in missing if clause.clause not in unreadable]
            if name in given:
                issues[name] = diagnostics.tag_issues(run)
            if seeds:
                hits = await found_seeds(searcher, run, seeds)
                if name in given:
                    found_by[name] = hits
                row["seeds_found"] = sum(1 for seed in seeds if seed in hits)
                row["seeds_missed"] = [seed for seed in seeds if seed not in hits] or None
        except PubMedSearchError as exc:
            failed.append(name)
            problems.append(f"line {name} was not counted ({failure_reason(exc)})")
        except PublicRequestError as exc:
            failed.append(name)
            problems.append(f"line {name} was not counted: {exc}")
    problems += issues_of_many(issues)
    if unused_terms:
        listed = "; ".join(f"line {name}: {some(terms)}" for name, terms in unused_terms.items())
        problems.append(f"PubMed did not find or use these terms: {listed}")
        problems += await _headings_instead(no_heading)
    facts = [f"{len(rows) - len(failed)} of {len(rows)} queries counted"]
    if seeds:
        facts.append(f"{len(seeds)} seeds")
        if len(found_by) > 1 and in_years:
            problems.append(_cover(found_by, in_years))
        problems += [
            f"line {name} loses seeds to {'; '.join(f'{part}: {some(missed)}' for part, missed in by_line.items())}"
            for name, by_line in lost_seeds(strategy, found_by, in_years).items()
        ]
    return Output(
        table(columns, rows, args.format),
        " | ".join(facts),
        summary=[f"queries\t{len(rows)}"],
        problems=problems,
        code=EXIT_INCOMPLETE if failed or unknown_seeds else EXIT_OK,
    )


def _count_columns(with_seeds: bool) -> list[str]:
    return [
        "line",
        "count",
        "not_found",
        *(("seeds_found", "seeds_missed") if with_seeds else ()),
        "query",
        "translation",
    ]


def _cover(found_by: Mapping[str, set[str]], seeds: Sequence[str]) -> str:
    """The fewest lines to join with OR so that every seed is found, as far as the lines find them."""
    lines, proven = smallest_cover(found_by)
    never = [seed for seed in seeds if not any(seed in found for found in found_by.values())]
    if not lines:
        return "no line finds any seed"
    which = "all seeds" if not never else f"the {len(seeds) - len(never)} of {len(seeds)} seeds that any line finds"
    kind = "fewest lines" if proven else "few lines (not proven to be the fewest)"
    missed = f"; no line finds {some(never)}" if never else ""
    return f"{kind} that together find {which}: {' OR '.join(lines)}{missed}"


__all__ = ["checked_query", "count", "interpretation", "renamed_terms"]
