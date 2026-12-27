"""Commands that print one line per PubMed record: search, fetch, citing, refs, similar."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext.notices import notices_to_read
from pubmed_search.application.record_filter import Narrowed, narrow, text_pattern
from pubmed_search.application.records import (
    METRIC_FIELDS,
    Reading,
    ResolvedIdentifiers,
    citation_count,
    most_cited_first,
    newer_keys,
    notice_values,
    read_articles,
    read_metrics,
    record_values,
    resolve_pmids,
    unread_citations,
    unrecorded_citations,
)
from pubmed_search.application.untagged import Untagged, wording
from pubmed_search.domain.services.publication_integrity import is_unlinked_preprint
from pubmed_search.domain.value_objects.linked_pmids import (
    BOOK_CITATIONS,
    CITED_IS_NEWER,
    CITES_ITSELF,
    DOI_MISNAMED,
    ELINK_ONLY,
    LINK_SOURCES,
)
from pubmed_search.domain.value_objects.publication_types import book_label, publication_type_terms
from pubmed_search.shared.exceptions import PublicRequestError
from pubmed_search.shared.progress import rows_known

from .inputs import read_identifiers
from .options import DEFAULT_FIELDS, FIELDS, NEW_FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS, TEXT_FIELDS
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, readable, record_summary, some, table

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: Citing papers whose doubtful references are named one by one.
_NAMED_PAPERS = 10
_NAMED_NOTICES = 5
#: Relation of each link command, and how its records are tied to the articles asked about.
_LINKS: dict[str, tuple[LinkRelation, str]] = {
    "citing": ("citing", "citing"),
    "refs": ("references", "cited by"),
    "similar": ("related", "similar to"),
}


def record_columns(args: argparse.Namespace) -> list[str]:
    """The columns a command writes: those of ``--fields``, and what ties each row to what was asked."""
    added = RELATION_FIELDS.get(args.command, ())
    if getattr(args, "grep", None) is not None:
        added = (*added, "match")
    if args.command == "search" and args.file is not None:
        added = (*added, "query", "hits")
    known = (*FIELDS, *OPTIONAL_FIELDS.get(args.command, ()))
    if args.format == "text":
        return list(dict.fromkeys([*TEXT_FIELDS, *chosen_columns(args.fields, TEXT_FIELDS, known, added, NEW_FIELDS)]))
    return chosen_columns(args.fields, DEFAULT_FIELDS, known, added, NEW_FIELDS)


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
    citations: Mapping[str, Sequence[str]] | None = None,
) -> Output:
    """Read the values asked for and render one line per PMID, whatever could be read.

    *types* replaces the type of records that were included for what their text states. *articles* are the
    records when they were read already. *listing* gives the rows when a record may have several or a row
    none: the PMID and the values of its own; *facts* then say how many there are, *cut* whether more were
    found, and *total* is ``None``. *citations* are those the rows are listed for, citing paper to the papers cited.
    """
    columns = record_columns(args)
    wants_article = any(name in FIELDS and name not in METRIC_FIELDS and name != "pmid" for name in columns)
    wants_metrics = any(name in METRIC_FIELDS for name in columns)
    rows_known()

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
        # Sources also link PMIDs that were withdrawn since: nobody asked for those, and asking again finds no more.
        linked = args.command in RELATION_FIELDS
        if articles.absent:
            problems.append(
                f"{len(articles.absent)} linked PMIDs have no PubMed record; their rows have only the PMID: "
                f"{some(articles.absent, 5)}"
                if linked
                else absent_records(articles.absent)
            )
        incomplete = incomplete or bool(articles.failed or (articles.absent and not linked))
        if "abstract" in columns and (in_pmc := notices_to_read(articles.rows)):
            # Some publishers withhold the XML, and the page in PMC is read for one article only.
            several = len(in_pmc) > 1
            named = " ".join(in_pmc[:_NAMED_NOTICES]) + (" ..." if len(in_pmc) > _NAMED_NOTICES else "")
            problems.append(
                f"PubMed has no text of the change for {len(in_pmc)} notice{'s' if several else ''} that PMC lists; read "
                f"{'them one at a time' if several else 'it'} with pubmed-search fulltext{' ID:' if several else ''} {named}"
            )
    of_notices: dict[str, dict[str, list[str]]] = {}
    if articles is not None and {"notice_dates", "notice_titles"} & {*columns}:
        of_notices, notices = await notice_values(searcher, articles)
        if unread := [*notices.failed, *notices.absent]:
            problems.append(f"the records of {len(unread)} notices could not be read: {some(unread)}")
            incomplete = True
    if citations:
        problems += await order_problems(searcher, citations, articles)
    if metrics is not None and wants_metrics:
        if metrics.failed:
            problems.append(f"NIH iCite did not answer for {len(metrics.failed)} records ({metrics.reason})")
            incomplete = True
        without = [pmid for pmid in written if citation_count(metrics.rows.get(pmid)) is None]
        if without and not metrics.failed:
            facts.append(f"{len(without)} without an iCite citation count (empty cell)")
    if articles is not None:
        facts += unlinked_preprints({pmid: articles.rows[pmid] for pmid in written}, columns)
    values = {
        pmid: {
            **(
                record_values(
                    articles.rows.get(pmid) if articles else None, metrics.rows.get(pmid) if metrics else None
                )
            ),
            **({"type": types[pmid]} if articles and types and pmid in types else {}),
            **of_notices.get(pmid, {}),
            **((extra or {}).get(pmid) or {}),
        }
        for pmid in pmids
    }
    rows = [
        {**values.get(pmid or "", {}), **own, "pmid": pmid}
        for pmid, own in (listing if listing is not None else [(pmid, {}) for pmid in pmids])
    ]
    return Output(
        readable(columns, rows) if args.format == "text" else table(columns, rows, args.format),
        " | ".join([*([] if total is None else [f"{len(written)} of {total} records"]), *facts]),
        summary=record_summary(rows, columns),
        problems=problems,
        code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        cut=cut or (total is not None and len(written) < total),
    )


def unlinked_preprints(rows: Mapping[str, Mapping[str, Any]], columns: Sequence[str]) -> list[str]:
    """One fact on the preprints among the records *rows*, when a column is written that is silent about them."""
    if not {"integrity", "marks"} & {*columns}:
        return []
    unlinked = [pmid for pmid, row in rows.items() if is_unlinked_preprint(row)]
    return (
        [
            f"{len(unlinked)} preprints without a later version linked in PubMed, which does not mean that none is "
            f"published: {some(unlinked, 5)} (pubmed-search similar PMID may list it)"
        ]
        if unlinked
        else []
    )


async def _given(value: Reading | None) -> Reading | None:
    return value


def absent_records(items: Sequence[str]) -> str:
    pointer = (
        "; Crossref may have the DOI (of a preprint also that of the published article): "
        "https://api.crossref.org/works/DOI"
        if any(item.startswith("10.") for item in items)
        else ""
    )
    return f"no PubMed record for {len(items)} of the identifiers: {some(items)}{pointer}"


async def given_pmids(searcher: LiteratureSearcher, arguments: Sequence[str]) -> tuple[list[str], list[str], list[str]]:
    """PMIDs named by the arguments, the identifiers without a record, and one problem line per kind."""
    given = read_identifiers(arguments)
    resolved = await resolve_pmids(searcher, given.values)
    problems = [absent_records(resolved.unknown)] if resolved.unknown else []
    if given.without:
        problems.append(f"{given.without} input rows without a PMID were skipped")
    return resolved.pmids, resolved.unknown, problems


async def screened_records(
    searcher: LiteratureSearcher, args: argparse.Namespace, others: Sequence[str | None]
) -> ResolvedIdentifiers:
    """The records that ``--screened`` leaves out; before the first round there may be none.

    *others* are the other inputs of the command, which are to be read after this call.
    """
    if [*args.screened, *others].count("-") > 1:
        # The second reader would find nothing, which an empty list of screened records is allowed to be.
        raise PublicRequestError("- (stdin) can be read once only: give --screened or the other input as a file")
    return await resolve_pmids(searcher, read_identifiers(args.screened, may_be_empty=True).values)


def screened_fact(count: int) -> str:
    return f"{count} already screened left out"


def itself_problem(pmids: Sequence[str]) -> list[str]:
    """One line for the articles that iCite lists as citing themselves."""
    return [f"{some(pmids)}: {CITES_ITSELF}"] if pmids else []


def elink_problem(references: Mapping[str, Sequence[str]]) -> list[str]:
    """One line for the citations that only ELink lists: citing paper to the papers cited."""
    pairs = {paper: cited for paper, cited in references.items() if cited}
    return [f"{ELINK_ONLY} ({sum(map(len, pairs.values()))}): {_named_pairs(pairs)}"] if pairs else []


def _named_pairs(pairs: Mapping[str, Sequence[str]]) -> str:
    named = "; ".join(f"{paper} -> {some(cited)}" for paper, cited in list(pairs.items())[:_NAMED_PAPERS])
    more = f"; and those of {len(pairs) - _NAMED_PAPERS} more papers" if len(pairs) > _NAMED_PAPERS else ""
    return named + more


def misnamed_problem(references: Mapping[str, Mapping[str, str]]) -> list[str]:
    """One line for the records that a reference matched by DOI only: citing paper to these records."""
    pairs = {paper: [f"{pmid} ({doi})" for pmid, doi in found.items()] for paper, found in references.items() if found}
    return [f"{DOI_MISNAMED} ({sum(map(len, pairs.values()))}): {_named_pairs(pairs)}"] if pairs else []


async def order_problems(
    searcher: LiteratureSearcher, citations: Mapping[str, Sequence[str]], articles: Reading | None = None
) -> list[str]:
    """One line for the citations of a record that is newer than the citing paper: citing paper to the papers cited.

    *articles* are records that were read already.
    """
    from pubmed_search.application.citation_network.publication_order import newer_than_citing, undated_citations

    pairs, reading = await newer_than_citing(searcher, citations, articles.rows if articles else None)
    problems = [f"{CITED_IS_NEWER} ({sum(map(len, pairs.values()))}): {_named_pairs(pairs)}"] if pairs else []
    if note := undated_citations(reading):
        problems.append(f"{note}: {some(reading.failed, 5)}")
    return problems


def unchecked_problem(reading: Reading | None) -> list[str]:
    """One line for the citing articles whose records could not be read to check what PubMed's link service says."""
    note = unread_citations(reading) if reading else ""
    return [f"{note}: {some(reading.failed, 5)}"] if reading and note else []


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
            + ("" if args.untagged or untagged.failed else " (--untagged reads them)")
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
class LinkFilter:
    """``--type``, ``--untagged``, ``--match`` and *years* over a list of linked records, before any of it is cut off.

    Attributes:
        types: What the text of each record included by ``--untagged`` states.
        problems: What the filter left out without knowing, or could not read.
        incomplete: Whether a source failed.
    """

    searcher: LiteratureSearcher
    args: argparse.Namespace
    years: tuple[int | None, int | None] = (None, None)
    types: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    incomplete: bool = False

    def __post_init__(self) -> None:
        from pubmed_search.application.citation_network.listing import LinkSelection

        from .strategy import checked_query

        # Refused before anything is read.
        self.selection = LinkSelection(
            min_year=self.years[0],
            max_year=self.years[1],
            publication_type=",".join(publication_types(self.args)) or None,
            records=False,
            include_untagged=self.args.untagged,
            match=checked_query(self.args.match) if self.args.match is not None else None,
        )

    async def keep(self, pmids: Sequence[str], articles: int) -> list[str]:
        """Those of *pmids*, linked to so many *articles*, that pass."""
        from pubmed_search.application.citation_network.listing import select_linked
        from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

        unread_clauses: dict[str, None] = {}

        def check(snapshot: dict[str, Any]) -> None:
            messages = PubMedQueryDiagnostics.from_snapshot(snapshot).issue_messages(self.selection.match or "")
            unread_clauses.update(dict.fromkeys(messages))

        kept, untagged = await select_linked(self.searcher, pmids, self.selection, articles=articles, check=check)
        if self.args.type:
            self.problems += untagged_problems(self.args, untagged)
            self.incomplete = bool(untagged.failed)
            self.types = untagged.types if self.args.untagged else {}
        self.problems += [f"--match: {message}" for message in unread_clauses]
        return kept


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
    patterns = [text_pattern(regex) for regex in args.grep or ()]
    articles = await read_articles(searcher, pmids, needs=newer_keys(record_columns(args)))
    # "all" does not ask for more matches than it did before the column came.
    subheadings = "mesh_full" in (args.fields or "").lower()
    kept = narrow(pmids, articles, patterns=patterns, years=years, subheadings=subheadings)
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
        asked = "--grep" if len(args.grep) == 1 else "every --grep"
        facts.append(f"{sum(kept.unmatched for kept in counts)} without a match for {asked} left out{without}")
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
    from pubmed_search.application.citation_network.listing import read_links, unconfirmed

    filters = LinkFilter(searcher, args, years=(args.since, args.until))
    relation, verb = _LINKS[args.command]
    (column,) = RELATION_FIELDS[args.command]
    if args.all and args.limit:
        raise PublicRequestError("give --all or -n, not both")
    screened = await screened_records(searcher, args, args.ids)
    seeds, unknown, problems = await given_pmids(searcher, args.ids)
    if screened.unknown:
        problems.append(absent_records(screened.unknown))
    incomplete = bool(unknown or screened.unknown)
    found = await read_links(searcher, seeds, relation)
    lists: dict[str, LinkedPmids] = found.rows
    if found.failed:
        incomplete = True
        problems.append(
            f"the articles {verb} {len(found.failed)} of {len(seeds)} could not be read ({found.reason}): "
            f"{some(found.failed)}"
        )
    if unasked := [seed for seed, listed in lists.items() if listed.icite_unavailable]:
        incomplete = True
        problems.append(f"NIH iCite did not answer for PMID {some(unasked)}; only the links PubMed has are listed")
    if unasked := [seed for seed, listed in lists.items() if listed.elink_unavailable]:
        incomplete = True
        problems.append(
            f"NCBI's ELink did not answer for {len(unasked)} of {len(seeds)} articles, and the links that only it has "
            f"are missing: run the same command again for {some(unasked)}"
        )
    problems += itself_problem([seed for seed, listed in lists.items() if listed.cites_itself])
    without = [seed for seed, listed in lists.items() if not listed.pmids and not listed.partial]
    # Citations of books are recorded in part, so every article given has to be told from one.
    if asked := list(lists) if relation == "citing" else without:
        known = await read_articles(searcher, asked)
        if absent := [seed for seed in without if seed in known.absent]:
            incomplete = True
            problems.append(absent_records(absent))
        if unlinked := [seed for seed in without if seed not in absent]:
            problems.append(f"PubMed and NIH iCite list no articles {verb} {len(unlinked)} of them: {some(unlinked)}")
        if relation == "citing" and (books := [pmid for pmid, row in known.rows.items() if book_label(row)]):
            problems.append(f"{some(books)}: {BOOK_CITATIONS}")
    tied: dict[str, list[str]] = {}
    for seed in (seed for seed in seeds if seed in lists):
        for pmid in lists[seed].pmids:
            tied.setdefault(pmid, []).append(seed)
    left_out = [tied.pop(pmid) for pmid in screened.pmids if pmid in tied]
    pmids = await filters.keep(list(tied), len(lists))
    problems += filters.problems
    incomplete = incomplete or filters.incomplete
    metrics = None
    if args.sort == "citations":
        pmids, metrics, unranked = await by_citations(searcher, pmids, args.limit, problems)
        incomplete = incomplete or unranked
    elif args.sort == "date":
        pmids.sort(key=int, reverse=True)
    facts = [f"{verb} {f'PMID {seeds[0]}' if len(seeds) == 1 else f'{len(seeds)} articles'}"]
    if args.screened:
        facts.append(screened_fact(len(left_out)))
    if filters.selection.filtered:
        facts.append(f"{len(tied)} before the filters")
    listed_pmids = frozenset(pmids[: args.limit])
    if relation == "citing":
        rows_known()
        doubtful: dict[str, list[str]] = {}
        for seed, found_for in lists.items():
            for pmid in unconfirmed(found_for, listed_pmids):
                doubtful.setdefault(pmid, []).append(seed)
        missing, reading = await unrecorded_citations(searcher, doubtful)
        lists = {
            seed: found_for.without_record([pmid for pmid in found_for.pmids if seed in missing.get(pmid, ())])
            for seed, found_for in lists.items()
        }
        unread = unchecked_problem(reading)
        problems += unread
        incomplete = incomplete or bool(unread)
    sources: dict[str, set[str]] = {}
    for found_for in lists.values():
        for pmid, names in found_for.sources.items():
            sources.setdefault(pmid, set()).update(names)
    doubted: dict[str, list[str]] = {}
    for seed, found_for in lists.items():
        for pmid in (item for item in found_for.elink_only if item in listed_pmids):
            citing, cited = (pmid, seed) if relation == "citing" else (seed, pmid)
            doubted.setdefault(citing, []).append(cited)
    problems += elink_problem(doubted)
    problems += misnamed_problem({seed: found_for.misnamed for seed, found_for in lists.items()})
    citations: dict[str, list[str]] = {}
    if relation != "related":
        for pmid in pmids[: args.limit]:
            for seed in tied[pmid]:
                citing, cited = (pmid, seed) if relation == "citing" else (seed, pmid)
                citations.setdefault(citing, []).append(cited)
    for name, label in (("icite", "NIH iCite"), ("pubmed", "PubMed")):
        # Only PubMed has similar articles, so there it would say nothing.
        if relation != "related" and (only := sum(sources.get(pmid) == {name} for pmid in pmids)):
            facts.append(f"{only} listed by {label} only")
    return await record_output(
        searcher,
        args,
        pmids[: args.limit],
        total=len(pmids),
        facts=facts,
        extra={
            pmid: {column: ties, "listed_by": [name for name in LINK_SOURCES if name in sources.get(pmid, ())] or None}
            for pmid, ties in tied.items()
        },
        types=filters.types,
        metrics=metrics,
        problems=problems,
        incomplete=incomplete,
        cut=bool(left_out),
        citations=citations,
    )


__all__ = [
    "LinkFilter",
    "Narrowing",
    "absent_records",
    "by_citations",
    "elink_problem",
    "fetch",
    "given_pmids",
    "itself_problem",
    "left_out",
    "links",
    "misnamed_problem",
    "narrowed",
    "order_problems",
    "publication_types",
    "record_output",
    "screened_fact",
    "screened_records",
    "unchecked_problem",
    "unlinked_preprints",
    "untagged_problems",
]
