"""Commands that print one line per PubMed record: search, fetch, citing, refs, similar."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.application.record_filter import Narrowed, narrow, text_pattern
from pubmed_search.application.records import (
    METRIC_FIELDS,
    Reading,
    citation_count,
    failure_reason,
    most_cited_first,
    notice_dates,
    read_articles,
    read_metrics,
    record_values,
    resolve_pmids,
)
from pubmed_search.application.untagged import Untagged, wording
from pubmed_search.domain.value_objects.publication_types import publication_type_terms
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_identifiers
from .options import DEFAULT_FIELDS, FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, record_summary, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from pubmed_search.domain.value_objects.linked_pmids import LinkRelation
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: Relation of each link command, and how its records are tied to the articles asked about.
_LINKS: dict[str, tuple[LinkRelation, str]] = {
    "citing": ("citing", "citing"),
    "refs": ("references", "cited by"),
    "similar": ("related", "similar to"),
}

#: Columns read from a key that records cached by an earlier version lack.
_NEWER_KEYS = {
    "epub_year": "epub_date",
    "crdt": "crdt",
    "edat": "edat",
    "language": "languages",
    "registry": "accession_numbers",
}


def record_columns(args: argparse.Namespace) -> list[str]:
    """The columns a command writes: those of ``--fields``, and what ties each row to what was asked."""
    added = RELATION_FIELDS.get(args.command, ())
    if getattr(args, "grep", None) is not None:
        added = (*added, "match")
    if args.command == "search" and args.file is not None:
        added = (*added, "query", "hits")
    return chosen_columns(args.fields, DEFAULT_FIELDS, (*FIELDS, *OPTIONAL_FIELDS.get(args.command, ())), added)


def newer_keys(columns: Sequence[str]) -> list[str]:
    return [_NEWER_KEYS[name] for name in columns if name in _NEWER_KEYS]


async def record_output(
    searcher: LiteratureSearcher,
    args: argparse.Namespace,
    pmids: Sequence[str],
    *,
    total: int | None,
    facts: Sequence[str] = (),
    extra: Mapping[str, Mapping[str, Any]] | None = None,
    types: Mapping[str, str] | None = None,
    metrics: Reading | None = None,
    problems: Sequence[str] = (),
    incomplete: bool = False,
    articles: Reading | None = None,
    cut: bool = False,
    listing: Sequence[tuple[str | None, Mapping[str, Any]]] | None = None,
) -> Output:
    """Read the values asked for and render one line per PMID, whatever could be read.

    *types* replaces the type of records that were included for what their text states. *articles* are the
    records when they were read already. *listing* gives the rows when a record may have several or a row
    none: the PMID and the values of its own; *facts* then say how many there are, *cut* whether more were
    found, and *total* is ``None``.
    """
    columns = record_columns(args)
    wants_article = any(name in FIELDS and name not in METRIC_FIELDS and name != "pmid" for name in columns)
    wants_metrics = any(name in METRIC_FIELDS for name in columns)

    articles, metrics = await asyncio.gather(
        read_articles(searcher, pmids, needs=newer_keys(columns))
        if wants_article and articles is None
        else _given(articles),
        read_metrics(searcher, pmids) if wants_metrics and metrics is None else _given(metrics),
    )
    problems = list(problems)
    facts = list(facts)
    written = list(pmids)
    if articles is not None:
        written = [pmid for pmid in pmids if pmid in articles.rows]
        if articles.failed:
            problems.append(
                f"PubMed did not return {len(articles.failed)} records ({articles.reason}); "
                f"their rows have only the PMID: {some(articles.failed, 5)}"
            )
        if articles.absent:
            problems.append(absent_records(articles.absent))
        incomplete = incomplete or bool(articles.failed or articles.absent)
    dates: dict[str, list[str]] = {}
    if articles is not None and "notice_dates" in columns:
        dates, notices = await notice_dates(searcher, articles)
        if unread := [*notices.failed, *notices.absent]:
            problems.append(f"the records of {len(unread)} notices could not be read: {some(unread)}")
            incomplete = True
    if metrics is not None and wants_metrics:
        if metrics.failed:
            problems.append(f"NIH iCite did not answer for {len(metrics.failed)} records ({metrics.reason})")
            incomplete = True
        without = [pmid for pmid in written if citation_count(metrics.rows.get(pmid)) is None]
        if without and not metrics.failed:
            facts.append(f"{len(without)} without an iCite citation count (empty cell)")
    values = {
        pmid: {
            **(
                record_values(
                    articles.rows.get(pmid) if articles else None, metrics.rows.get(pmid) if metrics else None
                )
            ),
            **({"type": types[pmid]} if articles and types and pmid in types else {}),
            "notice_dates": dates.get(pmid) or None,
            **((extra or {}).get(pmid) or {}),
        }
        for pmid in pmids
    }
    rows = [
        {**values.get(pmid or "", {}), **own, "pmid": pmid}
        for pmid, own in (listing if listing is not None else [(pmid, {}) for pmid in pmids])
    ]
    return Output(
        table(columns, rows, args.format),
        " | ".join([*([] if total is None else [f"{len(written)} of {total} records"]), *facts]),
        summary=record_summary(rows, columns),
        problems=problems,
        code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        cut=cut or (total is not None and len(written) < total),
    )


async def _given(value: Reading | None) -> Reading | None:
    return value


def absent_records(items: Sequence[str]) -> str:
    return f"no PubMed record for {len(items)} of the identifiers: {some(items)}"


async def given_pmids(searcher: LiteratureSearcher, arguments: Sequence[str]) -> tuple[list[str], list[str], list[str]]:
    """PMIDs named by the arguments, the identifiers without a record, and one problem line per kind."""
    given = read_identifiers(arguments)
    resolved = await resolve_pmids(searcher, given.values)
    problems = [absent_records(resolved.unknown)] if resolved.unknown else []
    if given.without:
        problems.append(f"{given.without} input rows without a PMID were skipped")
    return resolved.pmids, resolved.unknown, problems


async def by_citations(
    searcher: LiteratureSearcher, pmids: list[str], limit: int | None, problems: list[str]
) -> tuple[list[str], Reading, bool]:
    """The most cited first, the counts of those listed, and whether any count is unknown.

    A paper without an answer could belong among the first, whether or not it is listed.
    """
    metrics = await read_metrics(searcher, pmids)
    if metrics.failed:
        problems.append(f"the order is not by citations for {len(metrics.failed)} of {len(pmids)} records")
    ordered = most_cited_first(pmids, metrics.rows)
    problems += _tie_at_cut(ordered, metrics, limit)
    listed = set(ordered[:limit])
    shown = Reading(metrics.rows, [pmid for pmid in metrics.failed if pmid in listed], metrics.reason)
    return ordered, shown, bool(metrics.failed)


def _tie_at_cut(pmids: Sequence[str], metrics: Reading, limit: int | None) -> list[str]:
    """One line when records with as many citations as the last one written were cut off."""
    if limit is None or len(pmids) <= limit:
        return []
    last = citation_count(metrics.rows.get(pmids[limit - 1]))
    left_out = [pmid for pmid in pmids[limit:] if citation_count(metrics.rows.get(pmid)) == last]
    if last is None or not left_out:
        return []
    return [
        f"{len(left_out)} more with {last} citations, as many as the last one written (-n {limit + len(left_out)} adds them)"
    ]


def untagged_problems(args: argparse.Namespace, untagged: Untagged) -> list[str]:
    """What the type filter left out, or could not tell."""
    problems = []
    named = ",".join(args.type)
    if untagged.pmids and not args.untagged:
        problems.append(
            f"{len(untagged.pmids)} more read as {named} by title or abstract but are not tagged so by PubMed: "
            f"{some(untagged.pmids, 5)} (--untagged includes them)"
        )
    if untagged.unread is None:
        problems.append(f"records not tagged as {named} could not be looked for ({untagged.reason})")
    elif untagged.unread:
        problems.append(
            f"{untagged.unread} records use words of {named} but are not tagged so, and were not read "
            f"({untagged.reason}): how many are of that type is unknown"
        )
    return problems


def publication_types(args: argparse.Namespace) -> tuple[str, ...]:
    try:
        terms = publication_type_terms(",".join(args.type or ()))
    except ValueError as exc:
        raise PublicRequestError(f"--type: {exc}") from None
    if args.untagged and not wording(terms):
        raise PublicRequestError("--untagged goes with --type rct, trial, meta or systematic review")
    return terms


@dataclass
class Narrowing:
    """The records ``--grep`` and ``--date issue`` leave, as read, and how many others there were."""

    kept: Narrowed
    articles: Reading
    extra: dict[str, dict[str, Any]]
    problems: list[str]
    incomplete: bool


async def narrowed(
    searcher: LiteratureSearcher,
    args: argparse.Namespace,
    pmids: Sequence[str],
    *,
    years: tuple[int | None, int | None] = (None, None),
) -> Narrowing:
    """Read *pmids* and keep those whose text matches ``--grep`` and whose issue year is within *years*."""
    pattern = None if args.grep is None else text_pattern(args.grep)
    articles = await read_articles(searcher, pmids, needs=newer_keys(record_columns(args)))
    kept = narrow(pmids, articles, pattern=pattern, years=years)
    problems = []
    if articles.failed:
        problems.append(
            f"PubMed did not return {len(articles.failed)} records ({articles.reason}), so whether they fit is "
            f"unknown: {some(articles.failed)}"
        )
    if articles.absent:
        problems.append(absent_records(articles.absent))
    rows = {pmid: articles.rows[pmid] for pmid in kept.pmids}
    extra = {pmid: {"match": found} for pmid, found in kept.matches.items()}
    incomplete = bool(articles.failed or articles.absent)
    return Narrowing(kept, Reading(rows), extra, problems, incomplete)


def left_out(args: argparse.Namespace, counts: Sequence[Narrowed]) -> list[str]:
    """How many records ``--grep`` and ``--date issue`` left out, over all queries."""
    facts = []
    if other_years := sum(kept.other_years for kept in counts):
        undated = sum(kept.undated for kept in counts)
        without = f", {undated} of them without a year" if undated else ""
        facts.append(f"{other_years} of another issue year left out{without}")
    if args.grep is not None:
        silent = sum(kept.without_abstract for kept in counts)
        without = f", {silent} of them without an abstract to search" if silent else ""
        facts.append(f"{sum(kept.unmatched for kept in counts)} without a match for --grep left out{without}")
    return facts


async def fetch(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    pmids, unknown, problems = await given_pmids(searcher, args.ids)
    total = len(pmids) + len(unknown)
    if args.grep is None:
        return await record_output(searcher, args, pmids, total=total, problems=problems, incomplete=bool(unknown))
    left = await narrowed(searcher, args, pmids)
    return await record_output(
        searcher,
        args,
        left.kept.pmids,
        total=total,
        facts=left_out(args, [left.kept]),
        extra=left.extra,
        problems=[*problems, *left.problems],
        incomplete=bool(unknown) or left.incomplete,
        articles=left.articles,
        cut=True,
    )


async def links(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """``citing``, ``refs`` and ``similar``: the union over the articles asked about."""
    from pubmed_search.application.citation_network.listing import LinkSelection, list_linked
    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

    from .strategy import checked_query

    match = checked_query(args.match) if args.match is not None else None
    relation, verb = _LINKS[args.command]
    (column,) = RELATION_FIELDS[args.command]
    seeds, unknown, problems = await given_pmids(searcher, args.ids)
    incomplete = bool(unknown)
    if args.all and args.limit:
        raise PublicRequestError("give --all or -n, not both")
    selection = LinkSelection(
        min_year=args.since,
        max_year=args.until,
        publication_type=",".join(publication_types(args)) or None,
        records=False,
        include_untagged=args.untagged,
        match=match,
    )
    unread_clauses: dict[str, None] = {}

    def check(snapshot: dict[str, Any]) -> None:
        messages = PubMedQueryDiagnostics.from_snapshot(snapshot).issue_messages(match or "")
        unread_clauses.update(dict.fromkeys(messages))

    tied: dict[str, list[str]] = {}
    linked: set[str] = set()
    sources: dict[str, set[str]] = {}
    untagged: list[Untagged] = []
    without = []
    for seed in seeds:
        try:
            found = await list_linked(searcher, seed, relation, selection, check=check)
        except PubMedSearchError as exc:
            incomplete = True
            problems.append(f"the articles {verb} PMID {seed} could not be read ({failure_reason(exc)})")
            continue
        linked.update(found.linked.pmids)
        untagged.append(found.untagged)
        for pmid in found.pmids:
            tied.setdefault(pmid, []).append(seed)
            sources.setdefault(pmid, set()).update(found.linked.sources.get(pmid, ()))
        if found.linked.icite_unavailable:
            incomplete = True
            problems.append(f"NIH iCite did not answer for PMID {seed}; only the links PubMed has are listed")
        elif not found.linked.pmids:
            without.append(seed)
    if without:
        known = await read_articles(searcher, without)
        if known.absent:
            incomplete = True
            problems.append(absent_records(known.absent))
        if listed := [seed for seed in without if seed not in known.absent]:
            problems.append(f"PubMed and NIH iCite list no articles {verb} {len(listed)} of them: {some(listed)}")
    stated: dict[str, str] = {}
    if args.type:
        unread = [item for item in untagged if item.unread != 0]
        merged = Untagged(
            {pmid: key for item in untagged for pmid, key in item.designs.items()},
            unread=None if any(item.unread is None for item in unread) else sum(item.unread or 0 for item in unread),
            reason=unread[0].reason if unread else "",
        )
        problems += untagged_problems(args, merged)
        incomplete = incomplete or any(item.failed for item in untagged)
        stated = merged.types if args.untagged else {}
    problems += [f"--match: {message}" for message in unread_clauses]
    pmids = list(tied)
    metrics = None
    if args.sort == "citations":
        pmids, metrics, unranked = await by_citations(searcher, pmids, args.limit, problems)
        incomplete = incomplete or unranked
    elif args.sort == "date":
        pmids.sort(key=int, reverse=True)
    facts = [f"{verb} {f'PMID {seeds[0]}' if len(seeds) == 1 else f'{len(seeds)} articles'}"]
    if selection.filtered:
        facts.append(f"{len(linked)} before the filters")
    for name, label in (("icite", "NIH iCite"), ("pubmed", "PubMed")):
        if only := sum(sources[pmid] == {name} for pmid in pmids):
            facts.append(f"{only} listed by {label} only")
    return await record_output(
        searcher,
        args,
        pmids[: args.limit],
        total=len(pmids),
        facts=facts,
        extra={
            pmid: {column: ties, "listed_by": [name for name in ("pubmed", "icite") if name in sources[pmid]] or None}
            for pmid, ties in tied.items()
        },
        types=stated,
        metrics=metrics,
        problems=problems,
        incomplete=incomplete,
    )


__all__ = [
    "Narrowing",
    "absent_records",
    "by_citations",
    "fetch",
    "given_pmids",
    "left_out",
    "links",
    "narrowed",
    "publication_types",
    "record_output",
    "untagged_problems",
]
