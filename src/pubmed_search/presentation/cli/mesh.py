"""``mesh``: the heading of each term, what the vocabulary says about it, or the headings that come close."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from pubmed_search.application.search.mesh_lookup import subheading_clause, without_reordered
from pubmed_search.infrastructure.mesh.dictionary import LOCAL_ONLY, get_mesh_dictionary
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshUnavailableError
from pubmed_search.shared.exceptions import PublicRequestError

from .inputs import read_text
from .options import MESH_DEFAULT_FIELDS, MESH_FIELDS
from .output import Output, SourceFailedError, chosen_columns, some, table, tsv_line

if TYPE_CHECKING:
    import argparse

    from pubmed_search.application.search.mesh_lookup import MeshEntry
    from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher


def _row(entry: MeshEntry, *, all_terms: bool) -> dict[str, Any]:
    row: dict[str, Any] = {"term": entry.term, "match": entry.match, "heading": "none"}
    if record := entry.record:
        around = entry.neighbours
        terms = record.entry_terms if all_terms else without_reordered(record.preferred, record.entry_terms)
        row |= {
            "heading": record.preferred,
            "id": around.mesh_ui or record.mesh_ui,
            "search": entry.clause,
            "matched_term": entry.matched_term,
            "kind": record.record_type,
            "year_introduced": around.year_introduced,
            "tree_numbers": list(record.tree_numbers),
            "broader": list(around.broader),
            "narrower": list(around.narrower),
            "entry_terms": terms,
            "all_narrower": around.all_narrower,
            "previous_indexing": around.previous_indexing,
            "mapped_to": around.mapped_to,
            "pharmacological_actions": around.pharmacological_actions,
        }
    else:
        row["candidates"] = [_name(record) for record in entry.candidates]
    return row


def _name(record: MeshRecord) -> str:
    return record.preferred + (" [supplementary]" if record.record_type == "supplementary_concept" else "")


async def mesh(args: argparse.Namespace, _searcher: LiteratureSearcher) -> Output:
    columns = chosen_columns(args.fields, MESH_DEFAULT_FIELDS, MESH_FIELDS)
    # Whoever names the column wants every term.
    named = chosen_columns(args.fields.removeprefix("+"), (), MESH_FIELDS) if args.fields else []
    all_terms = "entry_terms" in named
    lines = read_text(args.file).splitlines() if args.file else []
    terms = list(dict.fromkeys(term for given in (*args.terms, *lines) if (term := given.strip())))
    if not terms:
        raise PublicRequestError("give a TERM, or one term per line with --file")
    try:
        answer = await get_mesh_dictionary().look_up(terms, candidates=args.candidates)
    except LocalMeshUnavailableError as exc:
        raise SourceFailedError(LOCAL_ONLY) from exc
    entries = answer.entries
    problems = []
    if without := [entry.term for entry in entries if entry.record is None]:
        problems.append(f"no heading for {len(without)}: {some(without)}")
    problems += [
        f"{entry.term}: a subheading, not a heading; it is searched as {subheading_clause(entry.subheading)}"
        for entry in entries
        if entry.subheading
    ]
    problems += [
        f"{entry.term}: {len(entry.candidates)} of {entry.close} candidates listed (--candidates N)"
        for entry in entries
        if entry.close > len(entry.candidates)
    ]
    problems += [
        f"{entry.term}: {entry.unread} more records of the word search were not read, so a candidate may be missing; give more words"
        for entry in entries
        if entry.unread
    ]
    if "mapped_to" not in columns and not args.quiet:
        problems += [
            f"{entry.term}: a supplementary concept, indexed under {'; '.join(entry.neighbours.mapped_to)}"
            for entry in entries
            if entry.neighbours.mapped_to
        ]
    lacking = " or ".join(name for name in answer.lacks if name in columns)
    if lacking and answer.remedy:
        lacking += f" until {answer.remedy} is run"
    matches = Counter(entry.match for entry in entries)
    return Output(
        table(columns, [_row(entry, all_terms=all_terms) for entry in entries], args.format),
        f"{len(entries) - len(without)} of {len(entries)} terms have a heading | from {answer.source}"
        + (f", which has no {lacking}" if lacking else ""),
        summary=[tsv_line(("match", match, count)) for match, count in matches.most_common()],
        problems=problems,
    )


__all__ = ["mesh"]
