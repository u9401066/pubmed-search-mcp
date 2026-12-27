"""Commands about a set of papers: ``shared``, what they cite in common, and ``expand``, what they are tied to."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pubmed_search.application.records import resolve_pmids
from pubmed_search.shared.exceptions import PublicRequestError
from pubmed_search.shared.progress import rows_known

from .inputs import read_identifiers
from .options import DEFAULT_PAGE
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, some, table
from .records import (
    LinkFilter,
    absent_records,
    elink_problem,
    given_pmids,
    itself_problem,
    misnamed_problem,
    order_problems,
    record_output,
    screened_records,
    unchecked_problem,
)

if TYPE_CHECKING:
    import argparse

    from pubmed_search.application.citation_network.listing import LinkedRecord, SharedReferences
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher


def _list_problems(found: SharedReferences, papers: int) -> list[str]:
    """What the reference lists behind the counts lack. Every paper is named: no column of the output does."""
    problems = []
    if without := found.without_references:
        problems.append(f"{len(without)} of {papers} papers have no reference list: {', '.join(without)}")
    if found.icite_only:
        why = "PubMed did not answer" if found.links_failed else "read only in smaller sets"
        problems.append(
            f"{found.icite_only} reference lists are NIH iCite's alone, without those of PubMed, which alone name books ({why})"
        )
    for side, name in enumerate(("PubMed", "NIH iCite")):
        if only := [pmid for pmid, counts in found.listed.items() if counts[side] and not counts[1 - side]]:
            problems.append(
                f"the reference lists of {len(only)} of {papers} papers come from {name} only: {', '.join(only)}"
            )
    return problems


def _version_values(record: LinkedRecord) -> dict[str, object]:
    """How the row's PMIDs came to count as one work, and which look-alikes do not count with them."""
    values: dict[str, object] = {
        "co_published": list(record.versions) or None,
        "near_identical": [f"{pmid}: {why}" for pmid, why in record.near_identical.items()] or None,
    }
    if merged := record.merged:
        values["versions"] = [
            f"{pmid} {merged.journals[pmid]} <- {','.join(citing)}" for pmid, citing in merged.cited_by.items()
        ]
        values["merged_on"] = (
            "--merge" if merged.given else f"title, year {merged.year}, authors {', '.join(merged.authors)}"
        )
    return values


def _same_work(groups: list[str]) -> list[list[str]]:
    """The PMIDs that each ``--merge`` counts as one work; one value may hold several groups."""
    found = [group.split(",") for value in groups for group in value.split()]
    if wrong := [group for group in found if len(group) < 2 or not all(map(re.compile(r"[1-9]\d*").fullmatch, group))]:
        raise PublicRequestError(f"--merge {','.join(wrong[0])}: give two or more PMIDs with commas between them")
    return found


async def shared(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """References that several papers have in common, or with ``--edges`` who in the set cites whom."""
    from pubmed_search.application.citation_network.listing import shared_references

    if args.edges and args.format == "text":
        raise PublicRequestError("--edges gives pairs of PMIDs: use --format tsv or jsonl")
    if args.merge and (args.by_pmid or args.edges):
        raise PublicRequestError(f"give --merge or {'--by-pmid' if args.by_pmid else '--edges'}, not both")
    unused = [name for name, given in (("--fields", args.fields), ("--min", args.min), ("-n", args.limit)) if given]
    if args.edges and unused:
        raise PublicRequestError(
            f"--edges gives every pair as citing, cited, listed_by: leave out {' and '.join(unused)}"
        )
    minimum = args.min or 2
    same_work = _same_work(args.merge)
    papers, unknown, problems = await given_pmids(searcher, args.ids)
    if len(papers) < 2:
        raise PublicRequestError("shared needs at least two papers; use refs for the references of one")
    # No list of references is longer; the cut below is by how many papers cite a work. The pairs need no reference.
    limit = 1 if args.edges else 10**9
    found = await shared_references(
        searcher, papers, limit=limit, records=False, merge_versions=not args.by_pmid, same_work=same_work
    )
    incomplete = bool(unknown) or found.links_failed
    problems += _list_problems(found, len(papers))
    if args.edges:
        given_too = set(papers)
        problems += elink_problem(
            {paper: [item for item in cited if item in given_too] for paper, cited in found.elink_only.items()}
        )
        problems += misnamed_problem(
            {
                paper: {pmid: doi for pmid, doi in cited.items() if pmid in given_too}
                for paper, cited in found.misnamed.items()
            }
        )
        problems += itself_problem(found.citing_themselves)
        rows_known()
        problems += await order_problems(searcher, found.set_edges)
        pairs = [
            {"citing": citing, "cited": cited, "listed_by": names}
            for citing, rows in found.set_edge_sources.items()
            for cited, names in rows.items()
        ]
        return Output(
            table(["citing", "cited", "listed_by"], pairs, args.format),
            f"{len(pairs)} citations among {len(papers)} papers",
            summary=[f"pairs\t{len(pairs)}"],
            problems=problems,
            code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        )
    works = [record for record in found.records if len(record.cited_by) >= minimum]
    counted = {pmid for record in works[: args.limit] for pmid in (record.pmid, *record.versions)}
    problems += elink_problem(
        {paper: [item for item in cited if item in counted] for paper, cited in found.elink_only.items()}
    )
    problems += misnamed_problem(found.misnamed)
    citations: dict[str, list[str]] = {}
    for record in works[: args.limit]:
        # A work of several versions says itself which paper cites which.
        for pmid, citing in (record.merged.cited_by if record.merged else {record.pmid: record.cited_by}).items():
            for paper in citing:
                citations.setdefault(paper, []).append(pmid)
    if merged := [record.pmid for record in works if record.versions]:
        problems.append(
            f"{len(merged)} works are counted over several PMIDs: pmid is the version most of the papers cite, "
            f"co_published the others, versions who cites which, merged_on why (--by-pmid counts each): "
            f"{some(merged, 5)}"
        )
    likely = found.likely_versions()
    listed = {record.pmid for record in works}
    if unmerged := [",".join(pair) for pair in likely if not listed.isdisjoint(pair)]:
        problems.append(
            f"{len(unmerged)} pairs that may be versions of one work count apart, near_identical says why; "
            f"--merge PMID,PMID counts one that is the same work once: {' '.join(unmerged)}"
        )
    paired = {pmid for pair in likely for pmid in pair}
    if alike := [record.pmid for record in works if record.near_identical and record.pmid not in paired]:
        problems.append(
            f"{len(alike)} have nearly the same title as another reference, which near_identical names with the reason "
            f"why they count apart: {some(alike, 5)}"
        )
    if apart := [f"{one},{other} ({why})" for one, other, why in found.only_together(minimum)]:
        problems.append(
            f"{len(apart)} pairs that look alike are not listed, because only both together are cited by {minimum}; "
            f"--merge PMID,PMID counts one that is the same work once: {'; '.join(apart)}"
        )
    return await record_output(
        searcher,
        args,
        [record.pmid for record in works[: args.limit]],
        total=len(works),
        facts=[f"cited by {minimum} or more of {len(papers)} papers", f"{found.distinct} distinct references"],
        extra={
            record.pmid: {
                "citations": record.citations,
                "cited_in_set": len(record.cited_by),
                "cited_by": list(record.cited_by),
                **_version_values(record),
            }
            for record in works
        },
        problems=problems,
        incomplete=incomplete,
        citations=citations,
    )


async def expand(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """What the included records cite, are cited by and resemble, ranked or by a minimum of links."""
    from pubmed_search.application.evidence_ledger.expansion import find_candidates

    if args.all and args.limit:
        raise PublicRequestError("give --all or -n, not both")
    filters = LinkFilter(searcher, args)
    known = await screened_records(searcher, args, args.included)
    seeds = await resolve_pmids(searcher, read_identifiers(args.included).values)
    if not seeds.pmids:
        raise PublicRequestError("--included names no PubMed record to start from")
    minimum = args.min_links or 0
    if minimum > len(seeds.pmids):
        raise PublicRequestError(f"--min-links {minimum} is more than the {len(seeds.pmids)} papers of --included")

    limit = args.limit or (None if args.all or minimum else DEFAULT_PAGE)
    found = await find_candidates(
        searcher,
        seeds.pmids,
        {*seeds.pmids, *known.pmids},
        limit=limit,
        years=(args.since, args.until),
        min_links=minimum,
        similar=not args.no_similar,
        check_citing=True,
        keep=lambda pmids: filters.keep(pmids, len(seeds.pmids)),
    )
    unknown = [*seeds.unknown, *known.unknown]
    problems = [absent_records(unknown)] if unknown else []
    if without := found.without_links:
        problems.append(f"no source links {len(without)} of the included records to any other: {', '.join(without)}")
    if unlisted := found.without_icite_references:
        problems.append(
            f"NIH iCite lists no references for {len(unlisted)} of the included records ({', '.join(unlisted)}): "
            "their references come from PubMed alone, if any"
        )
    citations: dict[str, list[str]] = {}
    for item in found.chosen:
        for relation, seed in found.linked_to[item.pmid]:
            if relation != "similar_to":
                citing, cited = (item.pmid, seed) if relation == "cites" else (seed, item.pmid)
                citations.setdefault(citing, []).append(cited)
    problems += [
        *filters.problems,
        *elink_problem(found.elink_only),
        *(unread := unchecked_problem(found.unchecked)),
    ]
    if found.known_linked:
        included = [pmid for pmid in found.known_linked if pmid in seeds.pmids]
        screened_too = [pmid for pmid in found.known_linked if pmid not in seeds.pmids]
        named = [
            *([f"{len(included)} included ({', '.join(included)})"] if included else []),
            *([f"{len(screened_too)} screened ({some(screened_too, 5)})"] if screened_too else []),
        ]
        problems.append(
            f"{' and '.join(named)} records are linked to {minimum} or more of the included ones too, and are not listed"
        )
    facts = []
    if limit == DEFAULT_PAGE and not args.limit and found.candidates > limit:
        closest = ", --min-links 2 those linked to two or more" if len(seeds.pmids) > 1 else ""
        facts.append(f"--all writes every one{closest}")
    ties = "linked by citation" if args.no_similar else "tied"
    facts.append(f"{ties} to {len(seeds.pmids)} included records, which are not listed")
    if known.pmids:
        facts.append(f"nor are {len(known.pmids)} screened")
    if found.among_seeds:
        facts.append(f"{found.among_seeds} citations among the included (shared --edges)")
    if minimum:
        facts.append(f"{minimum} or more links; {found.fewer_links} more have fewer")
    if found.outside_years:
        facts.append(f"{found.outside_years} more tied but outside --since/--until")
    if found.filtered_out:
        used = "/".join(name for name, value in (("--type", args.type), ("--match", args.match)) if value)
        facts.append(f"{found.filtered_out} more tied but left out by {used}")
    return await record_output(
        searcher,
        args,
        [item.pmid for item in found.chosen],
        total=found.candidates,
        facts=facts,
        extra={
            item.pmid: {
                "score": round(item.score, 5),
                "links": item.links,
                "cites": item.cites,
                "cited_by": item.cited_by,
                "similar_to": item.similar_to,
                "listed_by": list(found.listed_by[item.pmid]) or None,
                "linked_to": [f"{relation}:{seed}" for relation, seed in found.linked_to[item.pmid]],
            }
            for item in found.chosen
        },
        types=filters.types,
        problems=problems,
        incomplete=bool(unknown or unread) or filters.incomplete,
        citations=citations,
    )


__all__ = ["expand", "shared"]
