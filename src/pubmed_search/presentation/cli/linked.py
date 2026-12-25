"""Commands about a set of papers: ``shared``, what they cite in common, and ``expand``, what they are tied to."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pubmed_search.application.records import resolve_pmids
from pubmed_search.shared.exceptions import PublicRequestError

from .inputs import read_identifiers
from .options import DEFAULT_PAGE
from .output import EXIT_INCOMPLETE, EXIT_OK, Output, some, table
from .records import absent_records, given_pmids, record_output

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
        problems.append(f"{found.icite_only} reference lists are NIH iCite's alone, without PubMed's links ({why})")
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
        values["merged_on"] = f"title, year {merged.year}, authors {', '.join(merged.authors)}"
    return values


async def shared(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """References that several papers have in common, or with ``--edges`` who in the set cites whom."""
    from pubmed_search.application.citation_network.listing import shared_references

    papers, unknown, problems = await given_pmids(searcher, args.ids)
    if len(papers) < 2:
        raise PublicRequestError("shared needs at least two papers; use refs for the references of one")
    # No list of references is longer; the cut below is by how many papers cite a work.
    found = await shared_references(searcher, papers, limit=10**9, records=False, merge_versions=not args.by_pmid)
    incomplete = bool(unknown) or found.links_failed
    problems += _list_problems(found, len(papers))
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
    if merged := [record.pmid for record in works if record.versions]:
        problems.append(
            f"{len(merged)} works are counted over several PMIDs; versions says who cites which, merged_on why they "
            f"count as one (--by-pmid counts each): {some(merged, 5)}"
        )
    if alike := [record.pmid for record in works if record.near_identical]:
        problems.append(
            f"{len(alike)} have nearly the same title as a reference they were not merged with, which near_identical "
            f"names with the reason: {some(alike, 5)}"
        )
    if apart := [f"{one} and {other} ({why})" for one, other, why in found.only_together(args.min)]:
        problems.append(
            f"{len(apart)} pairs with nearly the same title are not listed, because only both together are cited by "
            f"{args.min}: {'; '.join(apart)}"
        )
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
                **_version_values(record),
            }
            for record in works
        },
        problems=problems,
        incomplete=incomplete,
    )


async def expand(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """What the included records cite, are cited by and resemble, ranked or by a minimum of links."""
    from pubmed_search.application.evidence_ledger.expansion import find_candidates

    if args.all and args.limit:
        raise PublicRequestError("give --all or -n, not both")
    given = read_identifiers(args.included)
    screened = read_identifiers(args.screened, may_be_empty=True)
    seeds = await resolve_pmids(searcher, given.values)
    known = await resolve_pmids(searcher, screened.values)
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
    )
    unknown = [*seeds.unknown, *known.unknown]
    problems = [absent_records(unknown)] if unknown else []
    if without := found.without_links:
        problems.append(f"no source links {len(without)} of the included records to any other: {', '.join(without)}")
    if unlisted := found.without_icite_references:
        problems.append(
            f"NIH iCite lists no references for {len(unlisted)} of the included records ({', '.join(unlisted)}): "
            "their references come from PubMed's links alone, if any"
        )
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
    ties = "linked by citation" if args.no_similar else "tied"
    facts = [f"{ties} to {len(seeds.pmids)} included records and not among {len(known.pmids)} screened"]
    if minimum:
        facts.append(f"{minimum} or more links; {found.fewer_links} more have fewer")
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
                "links": item.links,
                "cites": item.cites,
                "cited_by": item.cited_by,
                "similar_to": item.similar_to,
                "linked_to": [f"{relation}:{seed}" for relation, seed in found.linked_to[item.pmid]],
            }
            for item in found.chosen
        },
        problems=problems,
        incomplete=bool(unknown),
    )


__all__ = ["expand", "shared"]
