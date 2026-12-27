"""``search``: the records of one query, or of every line of a file with the line each belongs to."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import Reading, failure_reason
from pubmed_search.application.search.complete_set import WINDOW, complete_set
from pubmed_search.application.search.empty_result import why_nothing
from pubmed_search.application.search.strategy_lines import name_notes, parse_strategy, resolve_strategy, unnamed_lines
from pubmed_search.application.untagged import MAX_READ, Untagged, untagged_hits, wording
from pubmed_search.domain.value_objects.publication_types import filter_not_run, publication_type_filter
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics, issues_of_many
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_text
from .options import DEFAULT_PAGE
from .output import shortened, some
from .records import (
    absent_records,
    by_citations,
    left_out,
    narrowed,
    publication_types,
    record_output,
    screened_fact,
    screened_records,
    untagged_problems,
)
from .strategy import checked_query, interpretation, renamed_terms

if TYPE_CHECKING:
    import argparse
    from collections.abc import Collection, Sequence

    from pubmed_search.application.record_filter import Narrowed
    from pubmed_search.application.search.complete_set import SetOrder
    from pubmed_search.domain.value_objects.query_diagnostics import QueryIssue
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

    from .output import Output

_NCT_RE = re.compile(r"NCT\d{8}(?:\[\w+\])?", re.IGNORECASE)
#: Queries of a file run at once; the client keeps PubMed's rate limit.
_CONCURRENCY = 3


@dataclass
class _Found:
    """The records of one query in the order asked for, and what has to be said about them.

    Attributes:
        pmids: Those to write.
        hits: What PubMed counts for the query with its filters.
        total: How many could be written without ``-n``.
        facts: How PubMed ran the query, where it is not as typed.
        issues: What PubMed did not search as written, for a query of a file.
        expanded: Whether PubMed expanded words without a field tag.
        stopwords: The words without a field tag that PubMed skipped.
        untagged: How many records only state the type asked for, with ``--untagged``.
        screened: How many were left out as already screened.
        left_out: What the filters on the records left out.
        articles: The records, when a filter has read them.
    """

    pmids: list[str]
    hits: int
    total: int
    facts: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    types: dict[str, str] | None = None
    metrics: Reading | None = None
    extra: dict[str, dict[str, Any]] = field(default_factory=dict)
    articles: Reading | None = None
    incomplete: bool = False
    issues: list[QueryIssue] = field(default_factory=list)
    expanded: bool = False
    stopwords: tuple[str, ...] = ()
    untagged: int = 0
    screened: int = 0
    left_out: Narrowed | None = None


def _filtered(args: argparse.Namespace, results: Sequence[_Found]) -> list[str]:
    """What the filters added and left out, over the *results* of all queries."""
    counts = [found.left_out for found in results if found.left_out]
    facts = [screened_fact(sum(found.screened for found in results))] if args.screened else []
    facts += left_out(args, counts) if counts else []
    if args.untagged:
        facts.append(f"{sum(found.untagged for found in results)} of them untagged")
    return facts


def _reads_records(args: argparse.Namespace) -> bool:
    """Whether a filter needs the records themselves, so the whole set is read before ``-n`` cuts it."""
    return args.grep is not None or (args.date == "issue" and bool(args.since or args.until))


async def search(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    if (args.query is None) == (args.file is None):
        swallowed = "; --screened takes everything behind it, so put the QUERY first" if args.screened else ""
        raise PublicRequestError(f"give a QUERY, or --file with one query per line{swallowed}")
    screened = await screened_records(searcher, args, [args.file])
    unknown = [absent_records(screened.unknown)] if screened.unknown else []
    if args.file is not None:
        return await _several(args, searcher, frozenset(screened.pmids), unknown)
    found = await _run(args, searcher, args.query, frozenset(screened.pmids), alone=True)
    return await record_output(
        searcher,
        args,
        found.pmids,
        total=found.total,
        facts=[*_filtered(args, [found]), *found.facts],
        extra=found.extra,
        types=found.types,
        metrics=found.metrics,
        problems=[*unknown, *found.problems],
        incomplete=bool(unknown) or found.incomplete,
        articles=found.articles,
        cut=found.total < found.hits,
    )


async def _run(
    args: argparse.Namespace, searcher: LiteratureSearcher, typed: str, screened: Collection[str], *, alone: bool
) -> _Found:
    """Run one query and leave out what is *screened*.

    *alone* it has the notes that would bury the others when every line of a file had them.
    """
    query = asked = checked_query(typed)
    terms = publication_types(args)
    if terms:
        tagged = publication_type_filter(terms)
        also = f"({tagged}) OR {wording(terms)}" if args.untagged else tagged
        query = f"({query}) AND ({also})"
    order: SetOrder = "pub_date" if args.sort == "date" else "relevance"
    limit = None if args.all else args.limit or DEFAULT_PAGE
    reads_all = _reads_records(args)
    split = False
    if limit is None or limit + len(screened) > WINDOW or args.sort == "citations" or args.untagged or reads_all:
        most = {"maximum": WINDOW} if reads_all else {}
        found = await complete_set(searcher, query, sort=order, min_year=args.since, max_year=args.until, **most)
        pmids, snapshot, split = found.pmids, found.snapshot, found.split
    else:
        # As many as one reply holds, which are PMIDs only, tell how many of the hits were screened.
        page = WINDOW if screened else limit
        snapshot = await searcher.esearch_snapshot(
            query, retmax=page, min_year=args.since, max_year=args.until, use_history=False, sort=order
        )
        pmids = list(dict.fromkeys(snapshot["pmids"]))
    if dropped := filter_not_run(snapshot, terms):
        raise PublicRequestError(f"PubMed has no publication type {', '.join(dropped)}")
    result = _Found(pmids, snapshot["count"], snapshot["count"])
    problems = result.problems
    diagnostics = PubMedQueryDiagnostics.from_snapshot(snapshot)
    issues = diagnostics.issues(query, stopwords=alone)
    if alone:
        result.facts = interpretation(snapshot, typed)
        problems += [issue.text for issue in issues]
    else:
        result.issues = issues
        # The clauses that options add are the same for every line of a file, so only a changed query is named.
        run = snapshot["physical_query"] if snapshot.get("reread") else asked
        ran = [] if run == typed.strip() else [f"ran: {shortened(run)}"]
        result.facts = [*ran, *renamed_terms(diagnostics)]
        result.expanded = bool(diagnostics.untagged_expansions(query))
        result.stopwords = tuple(word for word in diagnostics.phrases_ignored if "[" not in word)
    if result.hits and _NCT_RE.fullmatch(query.strip()):
        problems.append(
            "a hit names this trial in its abstract or databank list: --fields +registry,abstract shows which"
        )
    if not result.hits and alone:
        problems += await why_nothing(searcher, query, snapshot, min_year=args.since, max_year=args.until)
    if wording(terms):
        await _add_untagged(args, searcher, asked, terms, result, screened)
    if screened:
        if len(result.pmids) < result.total:
            result.facts.append(f"looked for screened records among the first {len(result.pmids):,} hits only")
        kept = [pmid for pmid in result.pmids if pmid not in screened]
        result.screened = len(result.pmids) - len(kept)
        result.pmids = kept
        result.total -= result.screened
    if reads_all:
        years = (args.since, args.until) if args.date == "issue" else (None, None)
        left = await narrowed(searcher, args, result.pmids, years=years)
        result.left_out = left.kept
        result.pmids, result.total = left.kept.pmids, len(left.kept.pmids)
        result.articles, result.extra = left.articles, left.extra
        problems += left.problems
        result.incomplete = result.incomplete or left.incomplete
    if args.sort == "citations":
        result.pmids, result.metrics, unranked = await by_citations(searcher, result.pmids, limit, problems)
        result.incomplete = result.incomplete or unranked
    elif split:
        problems.append(f"listed newest PMID first: PubMed sorts by {args.sort} only within {WINDOW:,} records")
    result.pmids = result.pmids[:limit]
    expected = result.total if limit is None else min(limit, result.total)
    if len(result.pmids) != expected:
        problems.append(
            f"PubMed counted {result.total} records but listed {len(result.pmids)} of the {expected} asked for"
        )
        result.incomplete = True
    return result


async def _add_untagged(
    args: argparse.Namespace,
    searcher: LiteratureSearcher,
    asked: str,
    terms: tuple[str, ...],
    result: _Found,
    screened: Collection[str],
) -> None:
    """Say how many records state the type without its tag, or with ``--untagged`` keep only those of the wording."""
    untagged: Untagged = await untagged_hits(
        searcher,
        asked,
        terms,
        min_year=args.since,
        max_year=args.until,
        maximum=WINDOW if args.untagged else MAX_READ,
    )
    new = {pmid: stated for pmid, stated in untagged.types.items() if pmid not in screened}
    result.problems += untagged_problems(args, replace(untagged, types=new))
    result.incomplete = untagged.failed
    if not args.untagged:
        return
    if untagged.unread is None or (untagged.unread and not untagged.candidates):
        raise PublicRequestError(f"{result.problems[-1]}; run without --untagged, or narrow the query")
    # The query also found records that only use the words of the type.
    other = {*untagged.candidates} - {*untagged.pmids}
    result.pmids = [pmid for pmid in result.pmids if pmid not in other]
    result.hits = result.total = len(result.pmids)
    result.untagged = len(new)
    result.types = untagged.types


async def _several(
    args: argparse.Namespace, searcher: LiteratureSearcher, screened: Collection[str], unknown: Sequence[str]
) -> Output:
    """One row per query and record; a query without any keeps one row, so that no line disappears."""
    text = read_text(args.file)
    named, unnamed = parse_strategy(text), unnamed_lines(text)
    if not named:
        raise PublicRequestError(f"{'stdin' if args.file == '-' else args.file} has no query")
    refused: dict[str, str] = {}
    queries = resolve_strategy(named, refused)
    for name, query in queries.items():
        try:
            checked_query(query)
        except PublicRequestError as exc:
            refused[name] = str(exc)
    slots = asyncio.Semaphore(_CONCURRENCY)
    problems = [*unknown]

    async def run(name: str) -> _Found | None:
        if name in refused:
            return None
        async with slots:
            try:
                return await _run(args, searcher, queries[name], screened, alone=False)
            except PubMedSearchError as exc:
                problems.append(f"line {name} was not run ({failure_reason(exc)})")
            except PublicRequestError as exc:
                refused[name] = str(exc)
        return None

    results = dict(zip(named, await asyncio.gather(*map(run, named)), strict=True))
    refusals = [f"line {name} was not run: {refused[name]}" for name in named if name in refused]
    if len(refusals) == len(named):
        raise PublicRequestError(refusals[0])
    problems += refusals
    problems += name_notes(named)
    listing: list[tuple[str | None, dict[str, Any]]] = []
    types: dict[str, str] = {}
    articles: dict[str, dict[str, Any]] = {}
    counts: dict[str, dict[str, Any]] = {}
    uncounted: dict[str, None] = {}
    for name, found in results.items():
        # A line is known by the name or number written in front of it, one without by its text.
        label = queries.get(name, named[name]) if name in unnamed else name
        if found is None:
            listing.append((None, {"query": label, "hits": None}))
            continue
        problems += [f"line {name}: {note}" for note in [*found.problems, *found.facts]]
        own = {"query": label, "hits": found.hits}
        listing += [(pmid, {**own, **found.extra.get(pmid, {})}) for pmid in found.pmids] or [(None, own)]
        types.update(found.types or {})
        articles.update(found.articles.rows if found.articles else {})
        if found.metrics:
            counts.update(found.metrics.rows)
            uncounted.update(dict.fromkeys(found.metrics.failed))
    problems += issues_of_many({name: found.issues for name, found in results.items() if found})
    ran = [found for found in results.values() if found]
    if empty := [name for name, found in results.items() if found and not found.hits]:
        problems.append(
            f"{len(empty)} of {len(named)} queries found nothing: line {', '.join(empty)} "
            "(give one to `search` as its QUERY to see which part has no hits)"
        )
    if emptied := [
        name for name, found in results.items() if found and found.hits and not (found.pmids or found.incomplete)
    ]:
        problems.append(
            f"{len(emptied)} of {len(named)} queries found records, but none that the filters keep: "
            f"line {', '.join(emptied)}"
        )
    pmids = list(dict.fromkeys(pmid for pmid, _own in listing if pmid))
    written = sum(len(found.pmids) for found in ran)
    return await record_output(
        searcher,
        args,
        pmids,
        total=None,
        facts=[
            f"{len(ran)} of {len(named)} queries run",
            f"{written} of {sum(found.hits for found in ran)} hits, {len(pmids)} distinct records",
            *_filtered(args, ran),
            *_words_without_tag(ran),
        ],
        types=types,
        metrics=Reading(counts, list(uncounted), "see above") if args.sort == "citations" else None,
        problems=problems,
        incomplete=bool(unknown) or len(ran) < len(named) or any(found.incomplete for found in ran),
        articles=Reading(articles) if _reads_records(args) else None,
        listing=listing,
        cut=written < sum(found.hits for found in ran),
    )


def _words_without_tag(results: Sequence[_Found]) -> list[str]:
    """What PubMed did with words that have no field tag, in one line for all queries."""
    facts = []
    if expanded := sum(found.expanded for found in results):
        facts.append(
            f"PubMed expanded untagged words itself in {expanded} of {len(results)} queries (how: pubmed-search count --file)"
        )
    if stopwords := sorted({word.casefold() for found in results for word in found.stopwords if word[0].isalnum()}):
        lines = sum(bool(found.stopwords) for found in results)
        facts.append(f"PubMed ignored stopwords in {lines} of {len(results)} queries: {some(stopwords)}")
    return facts


__all__ = ["search"]
