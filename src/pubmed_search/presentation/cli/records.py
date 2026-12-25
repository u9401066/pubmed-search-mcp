"""Commands that print one line per PubMed record: search, fetch, citing, refs, similar, shared, expand."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import (
    METRIC_FIELDS,
    Reading,
    citation_count,
    failure_reason,
    most_cited_first,
    read_articles,
    read_metrics,
    record_values,
    resolve_pmids,
)
from pubmed_search.application.untagged import MAX_READ, Untagged, untagged_hits, wording
from pubmed_search.domain.value_objects.publication_types import publication_type_terms
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError

from .inputs import read_identifiers
from .options import DEFAULT_FIELDS, DEFAULT_PAGE, FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, record_summary, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from pubmed_search.application.search.complete_set import SetOrder
    from pubmed_search.domain.value_objects.linked_pmids import LinkRelation
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: Relation of each link command, and how its records are tied to the articles asked about.
_LINKS: dict[str, tuple[LinkRelation, str]] = {
    "citing": ("citing", "citing"),
    "refs": ("references", "cited by"),
    "similar": ("related", "similar to"),
}


_NCT_RE = re.compile(r"NCT\d{8}(?:\[\w+\])?", re.IGNORECASE)

#: Columns read from a key that records cached by an earlier version lack.
_NEWER_KEYS = {"epub_year": "epub_date", "language": "languages", "registry": "accession_numbers"}


async def record_output(
    searcher: LiteratureSearcher,
    args: argparse.Namespace,
    pmids: Sequence[str],
    *,
    total: int,
    facts: Sequence[str] = (),
    extra: Mapping[str, Mapping[str, Any]] | None = None,
    types: Mapping[str, str] | None = None,
    metrics: Reading | None = None,
    problems: Sequence[str] = (),
    incomplete: bool = False,
) -> Output:
    """Read the values asked for and render one line per PMID, whatever could be read.

    *types* replaces the type of records that were included for what their text states.
    """
    known = (*FIELDS, *OPTIONAL_FIELDS.get(args.command, ()))
    columns = chosen_columns(args.fields, DEFAULT_FIELDS, known, RELATION_FIELDS.get(args.command, ()))
    wants_article = any(name in FIELDS and name not in METRIC_FIELDS and name != "pmid" for name in columns)
    wants_metrics = any(name in METRIC_FIELDS for name in columns)

    async def nothing() -> None:
        return None

    articles, metrics = await asyncio.gather(
        read_articles(searcher, pmids, needs=[_NEWER_KEYS[name] for name in columns if name in _NEWER_KEYS])
        if wants_article
        else nothing(),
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
                f"only their PMIDs are written: {some(articles.failed)}"
            )
        if articles.absent:
            problems.append(_absent(articles.absent))
        incomplete = incomplete or bool(articles.failed or articles.absent)
    if metrics is not None and wants_metrics:
        if metrics.failed:
            problems.append(f"NIH iCite did not answer for {len(metrics.failed)} records ({metrics.reason})")
            incomplete = True
        without = [pmid for pmid in written if citation_count(metrics.rows.get(pmid)) is None]
        if without and not metrics.failed:
            facts.append(f"{len(without)} without an iCite citation count: {some(without)}")
    rows = [
        {
            **(
                record_values(
                    articles.rows.get(pmid) if articles else None, metrics.rows.get(pmid) if metrics else None
                )
            ),
            **({"type": types[pmid]} if articles and types and pmid in types else {}),
            **((extra or {}).get(pmid) or {}),
            "pmid": pmid,
        }
        for pmid in pmids
    ]
    return Output(
        table(columns, rows, args.format),
        " | ".join([f"{len(written)} of {total} records", *facts]),
        summary=record_summary(rows, columns),
        problems=problems,
        code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
    )


async def _given(value: Reading | None) -> Reading | None:
    return value


def _absent(items: Sequence[str]) -> str:
    return f"no PubMed record for {len(items)} of the identifiers: {some(items)}"


async def _pmids(searcher: LiteratureSearcher, arguments: Sequence[str]) -> tuple[list[str], list[str], list[str]]:
    """PMIDs named by the arguments, the identifiers without a record, and one problem line per kind."""
    given = read_identifiers(arguments)
    resolved = await resolve_pmids(searcher, given.values)
    problems = [_absent(resolved.unknown)] if resolved.unknown else []
    if given.without:
        problems.append(f"{given.without} input rows without a PMID were skipped")
    return resolved.pmids, resolved.unknown, problems


async def _by_citations(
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
    return [f"{len(left_out)} more with {last} citations, as many as the last one written: {some(left_out)}"]


def _untagged_problems(args: argparse.Namespace, untagged: Untagged) -> list[str]:
    """What the type filter left out, or could not tell."""
    problems = []
    named = ",".join(args.type)
    if untagged.pmids and not args.untagged:
        problems.append(
            f"{len(untagged.pmids)} more read as {named} by title or abstract but are not tagged so by PubMed: "
            f"{some(untagged.pmids)} (--untagged includes them)"
        )
    if untagged.unread is None:
        problems.append(f"records not tagged as {named} could not be looked for ({untagged.reason})")
    elif untagged.unread:
        problems.append(
            f"{untagged.unread} records use words of {named} but are not tagged so, and were not read "
            f"({untagged.reason}): how many are of that type is unknown"
        )
    return problems


def _publication_types(args: argparse.Namespace) -> tuple[str, ...]:
    try:
        terms = publication_type_terms(",".join(args.type or ()))
    except ValueError as exc:
        raise PublicRequestError(f"--type: {exc}") from None
    if args.untagged and not wording(terms):
        raise PublicRequestError("--untagged goes with --type rct, trial, meta or systematic review")
    return terms


async def fetch(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    pmids, unknown, problems = await _pmids(searcher, args.ids)
    return await record_output(
        searcher, args, pmids, total=len(pmids) + len(unknown), problems=problems, incomplete=bool(unknown)
    )


async def search(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    from pubmed_search.application.search.complete_set import WINDOW, complete_set
    from pubmed_search.domain.value_objects.publication_types import filter_not_run, publication_type_filter
    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

    from .strategy import checked_query, interpretation

    query = asked = checked_query(args.query)
    terms = _publication_types(args)
    if terms:
        tagged = publication_type_filter(terms)
        also = f"({tagged}) OR {wording(terms)}" if args.untagged else tagged
        query = f"({query}) AND ({also})"
    order: SetOrder = "pub_date" if args.sort == "date" else "relevance"
    limit = None if args.all else args.limit or DEFAULT_PAGE
    split = False
    if limit is None or limit > WINDOW or args.sort == "citations" or args.untagged:
        found = await complete_set(searcher, query, sort=order, min_year=args.since, max_year=args.until)
        pmids, snapshot, split = found.pmids, found.snapshot, found.split
    else:
        snapshot = await searcher.esearch_snapshot(
            query, retmax=limit, min_year=args.since, max_year=args.until, use_history=False, sort=order
        )
        pmids = list(dict.fromkeys(snapshot["pmids"]))
    if dropped := filter_not_run(snapshot, terms):
        raise PublicRequestError(f"PubMed has no publication type {', '.join(dropped)}")
    total = snapshot["count"]
    problems = PubMedQueryDiagnostics.from_snapshot(snapshot).issue_messages(query, examples=5)
    facts = interpretation(snapshot)
    if total and _NCT_RE.fullmatch(query.strip()):
        problems.append(
            "a hit names this trial in its abstract or databank list: --fields +registry,abstract shows which"
        )
    untagged = Untagged()
    if wording(terms):
        untagged = await untagged_hits(
            searcher,
            asked,
            terms,
            min_year=args.since,
            max_year=args.until,
            maximum=WINDOW if args.untagged else MAX_READ,
        )
        problems += _untagged_problems(args, untagged)
    if args.untagged:
        if untagged.unread is None or (untagged.unread and not untagged.candidates):
            raise PublicRequestError(f"{problems[-1]}; run without --untagged, or narrow the query")
        # The query also found records that only use the words of the type.
        other = {*untagged.candidates} - {*untagged.pmids}
        pmids = [pmid for pmid in pmids if pmid not in other]
        total = len(pmids)
        facts.insert(0, f"{len(untagged.pmids)} of them untagged")
    metrics = None
    unranked = False
    if args.sort == "citations":
        pmids, metrics, unranked = await _by_citations(searcher, pmids, limit, problems)
    elif split:
        problems.append(f"listed newest PMID first: PubMed sorts by {args.sort} only within {WINDOW:,} records")
    chosen = pmids[:limit]
    expected = total if limit is None else min(limit, total)
    if len(chosen) != expected:
        problems.append(f"PubMed counted {total} records but listed {len(chosen)} of the {expected} asked for")
    return await record_output(
        searcher,
        args,
        chosen,
        total=total,
        facts=facts,
        types=untagged.types if args.untagged else None,
        metrics=metrics,
        problems=problems,
        incomplete=len(chosen) != expected or untagged.failed or unranked,
    )


async def links(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """``citing``, ``refs`` and ``similar``: the union over the articles asked about."""
    from pubmed_search.application.citation_network.listing import LinkSelection, list_linked
    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

    from .strategy import checked_query

    match = checked_query(args.match) if args.match is not None else None
    relation, verb = _LINKS[args.command]
    (column,) = RELATION_FIELDS[args.command]
    seeds, unknown, problems = await _pmids(searcher, args.ids)
    incomplete = bool(unknown)
    if args.all and args.limit:
        raise PublicRequestError("give --all or -n, not both")
    selection = LinkSelection(
        min_year=args.since,
        max_year=args.until,
        publication_type=",".join(_publication_types(args)) or None,
        records=False,
        include_untagged=args.untagged,
        match=match,
    )
    unread_clauses: dict[str, None] = {}

    def check(snapshot: dict[str, Any]) -> None:
        messages = PubMedQueryDiagnostics.from_snapshot(snapshot).issue_messages(match or "", examples=5)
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
            problems.append(_absent(known.absent))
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
        problems += _untagged_problems(args, merged)
        incomplete = incomplete or any(item.failed for item in untagged)
        stated = merged.types if args.untagged else {}
    problems += [f"--match: {message}" for message in unread_clauses]
    pmids = list(tied)
    metrics = None
    if args.sort == "citations":
        pmids, metrics, unranked = await _by_citations(searcher, pmids, args.limit, problems)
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


async def shared(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """References that several papers have in common, or with ``--edges`` who in the set cites whom."""
    from pubmed_search.application.citation_network.listing import shared_references

    papers, unknown, problems = await _pmids(searcher, args.ids)
    incomplete = bool(unknown)
    if len(papers) < 2:
        raise PublicRequestError("shared needs at least two papers; use refs for the references of one")
    # No list of references is longer; the cut below is by how many papers cite a work.
    found = await shared_references(searcher, papers, limit=10**9, records=False, merge_versions=not args.by_pmid)
    if found.without_references:
        without = found.without_references
        problems.append(f"{len(without)} of {len(papers)} papers have no reference list: {some(without)}")
    if found.icite_only:
        why = "PubMed did not answer" if found.links_failed else "read only in smaller sets"
        problems.append(f"{found.icite_only} reference lists are NIH iCite's alone, without PubMed's links ({why})")
        incomplete = incomplete or found.links_failed
    alone = {
        name: [pmid for pmid, counts in found.listed.items() if counts[side] and not counts[1 - side]]
        for side, name in enumerate(("PubMed", "NIH iCite"))
    }
    problems += [
        f"the reference lists of {len(only)} of {len(papers)} papers come from {name} only: {some(only)}"
        for name, only in alone.items()
        if only
    ]
    if merged := [record for record in found.records if record.versions and len(record.cited_by) >= args.min]:
        problems.append(
            f"{len(merged)} works are counted over several PMIDs, which co_published names (--by-pmid counts each): "
            f"{some([record.pmid for record in merged])}"
        )
    if args.edges:
        pairs = [{"citing": citing, "cited": cited} for citing, rows in found.set_edges.items() for cited in rows]
        return Output(
            table(["citing", "cited"], pairs, args.format),
            f"{len(pairs)} citations among {len(papers)} papers",
            summary=[f"pairs\t{len(pairs)}"],
            problems=problems,
            code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        )
    works = [record for record in found.records if len(record.cited_by) >= args.min]
    return await record_output(
        searcher,
        args,
        [record.pmid for record in works[: args.limit]],
        total=len(works),
        facts=[f"cited by {args.min} or more of {len(papers)} papers", f"{found.distinct} distinct references"],
        extra={
            record.pmid: {
                "citations": record.citations,
                "cited_in_set": len(record.cited_by),
                "cited_by": list(record.cited_by),
                "co_published": list(record.versions) or None,
            }
            for record in works
        },
        problems=problems,
        incomplete=incomplete,
    )


async def expand(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """Rank what the included records cite, are cited by and resemble."""
    from pubmed_search.application.evidence_ledger.expansion import find_candidates

    given = read_identifiers(args.included)
    screened = read_identifiers(args.screened, may_be_empty=True)
    seeds = await resolve_pmids(searcher, given.values)
    known = await resolve_pmids(searcher, screened.values)
    if not seeds.pmids:
        raise PublicRequestError("--included names no PubMed record to start from")

    found = await find_candidates(
        searcher,
        seeds.pmids,
        {*seeds.pmids, *known.pmids},
        limit=args.limit or DEFAULT_PAGE,
        years=(args.since, args.until),
    )
    unknown = [*seeds.unknown, *known.unknown]
    problems = [_absent(unknown)] if unknown else []
    if found.without_links:
        problems.append(
            f"no source links {len(found.without_links)} of the included records to any other: {some(found.without_links)}"
        )
    if found.without_icite_references:
        problems.append(
            f"NIH iCite lists no references for {len(found.without_icite_references)} of the included records "
            f"({some(found.without_icite_references)}): those PubMed links, if any, are used"
        )
    facts = [f"tied to {len(seeds.pmids)} included records and not among {len(known.pmids)} screened"]
    if found.outside_years:
        facts.append(f"{found.outside_years} more tied but outside --since/--until")
    return await record_output(
        searcher,
        args,
        [item.pmid for item in found.chosen],
        total=found.candidates,
        facts=facts,
        extra={
            item.pmid: {
                "score": round(item.score, 5),
                "cites": item.cites,
                "cited_by": item.cited_by,
                "similar_to": item.similar_to,
            }
            for item in found.chosen
        },
        problems=problems,
        incomplete=bool(unknown),
    )


__all__ = ["expand", "fetch", "links", "record_output", "search", "shared"]
