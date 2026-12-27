"""Rendering of citation lists: one line per record, always with the total behind the page.

Shared by ``find_related_articles``, ``find_citing_articles``,
``get_article_references`` and ``get_citation_metrics``. A reply that leaves
records out says so in its first line and ends with the call for the next page.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.application.citation_network.listing import EDGE_REFERENCES, PUBMED_LINKS_LIMIT
from pubmed_search.application.citation_network.publication_order import undated_citations
from pubmed_search.application.records import record_values, unread_citations
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.value_objects.linked_pmids import (
    BOOK_CITATIONS,
    CITED_IS_NEWER,
    DOI_MISNAMED,
    ELINK_ONLY,
)
from pubmed_search.shared.markdown import escape_markdown_text
from pubmed_search.shared.settings import load_settings

from .agent_output import fit_markdown_records_to_budget, fit_record_list_to_budget

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pubmed_search.application.citation_network.listing import (
        LinkedList,
        LinkedRecord,
        LinkSelection,
        SharedReferences,
    )
    from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids, LinkRelation

ListFormat = Literal["lines", "abstracts", "pmids", "json"]

#: Up to this many papers, the reply names which of them cite each reference.
_SMALL_SET = 10
#: Untagged look-alikes named in a text reply; JSON lists every one.
_LISTED_UNTAGGED = 50
#: Explicit PMIDs a continuation call repeats; longer lists are named, not echoed.
_MAX_CALL_PMIDS = 20
_LEGEND = (
    'type: study design by PubMed publication type or MeSH heading ("?" = title or abstract, "-" = none); '
    'cited: NIH iCite ("-" = unknown).'
)
_NOUNS: dict[LinkRelation, str] = {
    "related": "articles PubMed computes as similar to",
    "citing": "articles cite",
    "references": "references listed for",
}
_ORDERS: dict[LinkRelation, str] = {
    "related": "most similar first",
    "citing": "newest PMID first",
    "references": "as the sources list them",
}


def call_text(tool: str, arguments: Mapping[str, Any]) -> str:
    """The tool call an agent can copy; long PMID lists are named instead of repeated."""
    parts = []
    for name, value in arguments.items():
        if value is None:
            continue
        if isinstance(value, list):
            text = '"' + ",".join(value) + '"' if len(value) <= _MAX_CALL_PMIDS else "<the same PMIDs>"
        elif isinstance(value, str):
            text = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        else:
            text = str(value)
        parts.append(f"{name}={text}")
    return f"{tool}({', '.join(parts)})"


@dataclass(frozen=True)
class PageCall:
    """The call that produced a page, able to name the page after it."""

    tool: str
    arguments: Mapping[str, Any]
    offset: int = 0

    def after(self, shown: int) -> str:
        return call_text(self.tool, {**self.arguments, "offset": self.offset + shown})


def _record_fields(record: LinkedRecord) -> dict[str, Any]:
    values = record_values(record.article)
    row: dict[str, Any] = {
        "pmid": record.pmid,
        "year": str(record.article.get("year") or "") or None,
        "journal": values["journal"],
        "type": values["type"],
        "cited": record.citations,
        "integrity": assess_integrity([("pubmed", dict(record.article))]).status if record.in_pubmed else None,
        "title": values["title"],
    }
    if record.versions:
        row["co_published"] = list(record.versions)
    if merged := record.merged:
        row["cited_by_version"] = {pmid: list(citing) for pmid, citing in merged.cited_by.items()}
        row["merged_on"] = {"title": "same", "year": merged.year, "authors": list(merged.authors)}
    if record.near_identical:
        row["near_identical_not_merged"] = dict(record.near_identical)
    return row


def _line(record: LinkedRecord) -> str:
    row = _record_fields(record)
    # Spaces, because an underscore needs an escape in Markdown.
    kind = row["type"] and row["type"].replace("_", " ")
    cells = [row["pmid"], row["year"], row["journal"], kind, row["cited"]]
    badge = assess_integrity([("pubmed", dict(record.article))]).badge
    if not record.in_pubmed:
        badge = "[not in PubMed's reply: retraction status unknown]"
    title = (f"{badge} " if badge else "") + escape_markdown_text(row["title"] or "(no title)")
    if record.versions:
        title += f" (+ co-published {', '.join(record.versions)}"
        title += (
            f"; same title and year, authors {escape_markdown_text(', '.join(record.merged.authors))}"
            if record.merged
            else ""
        )
        title += ")"
    if record.near_identical:
        title += f" (not merged: {'; '.join(f'{pmid}, {why}' for pmid, why in record.near_identical.items())})"
    return " | ".join("-" if cell is None else escape_markdown_text(cell) for cell in cells) + f" | {title}"


def _sources(linked: LinkedPmids) -> str:
    if linked.icite_unavailable:
        return f"PubMed links {linked.pubmed:,}; NIH iCite could not be read, so the list may be incomplete"
    if linked.elink_unavailable:
        return "NCBI's ELink did not answer, so links that only it has are missing"
    if linked.icite is None:
        return ""
    return f"union of NIH iCite {linked.icite:,} and PubMed links {linked.pubmed:,}"


def _span(offset: int, shown: int, total: str) -> str:
    return f"Showing {offset + 1:,}-{offset + shown:,} of {total}" if shown else f"Showing none of {total}"


def _cut(shown: int, asked: int) -> str:
    """Why a page holds fewer records than ``limit`` asked for."""
    return f" (page cut by size: {asked:,} asked for)" if shown < asked else ""


def _fit(count: int, render: Callable[[int], str]) -> str:
    return fit_markdown_records_to_budget(count, render, budget_chars=load_settings().response_budget_chars or None)


def _with_abstract(record: LinkedRecord) -> str:
    abstract = escape_markdown_text(record.article.get("abstract") or "(PubMed has no abstract)")
    return f"{_line(record)}\n    {abstract}"


def _filter_text(selection: LinkSelection) -> str:
    parts = [selection.publication_type] if selection.publication_type else []
    if selection.min_year is not None or selection.max_year is not None:
        parts.append(f"published {selection.min_year or ''}-{selection.max_year or ''} by print or electronic date")
    return ", ".join(parts)


def _named_citations(note: str, pairs: Mapping[str, Sequence[str]]) -> str:
    """*note* as a sentence with the citations it is about: citing paper to the papers cited."""
    named = "; ".join(f"{paper} -> {', '.join(cited)}" for paper, cited in list(pairs.items())[:_LISTED_UNTAGGED])
    more = f"; and those of {len(pairs) - _LISTED_UNTAGGED} more papers" if len(pairs) > _LISTED_UNTAGGED else ""
    return f"{note[0].upper()}{note[1:]} ({sum(map(len, pairs.values()))}): {named}{more}."


def _newer_payload(result: LinkedList | SharedReferences) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if result.newer:
        payload["cited_is_newer"] = {"note": CITED_IS_NEWER, "references": result.newer}
    if note := undated_citations(result.undated):
        payload["dates_unchecked"] = {"note": note, "pmids": result.undated.failed}
    return payload


def format_linked_list(
    result: LinkedList, relation: LinkRelation, pmid: str, selection: LinkSelection, call: PageCall, fmt: ListFormat
) -> str:
    """One article's related, citing or referenced records, with total, filters and next page."""
    total, matched = len(result.linked.pmids), len(result.pmids)
    order = "most cited first" if selection.most_cited_first else _ORDERS[relation]
    if fmt == "json":
        return _linked_json(result, relation, pmid, selection, call)
    sources = _sources(result.linked)
    head = f"{total:,} {_NOUNS[relation]} PMID {pmid}" + (f" ({sources})" if sources else "") + "."
    if selection.filtered:
        head += f" {matched:,} match {escape_markdown_text(_filter_text(selection))}."
    notes = []
    if untagged := result.title_only:
        reads = f"{len(untagged)} more read as {escape_markdown_text(selection.publication_type)} by title or abstract but PubMed does not tag them so"
        if selection.offset:
            notes.append(f"{reads}: listed on the first page.")
        elif len(untagged) <= _LISTED_UNTAGGED:
            notes.append(f"{reads}: {', '.join(untagged)}")
        else:
            every = call_text(call.tool, {**call.arguments, "limit": 1, "output_format": "json"})
            notes.append(
                f"{reads}. First {_LISTED_UNTAGGED}: {', '.join(untagged[:_LISTED_UNTAGGED])}. All: title_only_matches in `{every}`"
            )
    if only := result.linked.elink_only:
        notes.append(f"{ELINK_ONLY[0].upper()}{ELINK_ONLY[1:]} ({len(only)}): {', '.join(only)}.")
    if misnamed := result.linked.misnamed:
        named = ", ".join(f"{found} ({escape_markdown_text(doi)})" for found, doi in misnamed.items())
        notes.append(f"{DOI_MISNAMED[0].upper()}{DOI_MISNAMED[1:]} ({len(misnamed)}): {named}.")
    if result.newer:
        notes.append(_named_citations(CITED_IS_NEWER, result.newer))
    for note, reading in (
        (unread_citations(result.unchecked), result.unchecked),
        (undated_citations(result.undated), result.undated),
    ):
        if note:
            notes.append(f"{note[0].upper()}{note[1:]}: {', '.join(reading.failed)}.")
    if result.of_book:
        notes.append(f"PMID {pmid} is {BOOK_CITATIONS}.")
    if result.metrics_unavailable:
        notes.append("NIH iCite could not be read: citation counts are unknown.")
    if fmt == "pmids":
        rows, legend = result.page, []
    else:
        rows = [(_with_abstract if fmt == "abstracts" else _line)(record) for record in result.records]
        legend = [_LEGEND, "", "PMID | year | journal | type | cited | title"]

    def render(shown: int) -> str:
        span = f"{_span(selection.offset, shown, f'{matched:,}')}, {order}{_cut(shown, len(rows))}."
        body = [",".join(rows[:shown])] if fmt == "pmids" else rows[:shown]
        rest = (
            ["", f"{matched - selection.offset - shown:,} more: `{call.after(shown)}`"]
            if selection.offset + shown < matched
            else []
        )
        return "\n".join([f"{head} {span}", *notes, *legend, *body, *rest])

    return _fit(len(rows), render)


def _linked_json(
    result: LinkedList, relation: LinkRelation, pmid: str, selection: LinkSelection, call: PageCall
) -> str:
    matched = len(result.pmids)
    payload: dict[str, Any] = {
        "tool": call.tool,
        "pmid": pmid,
        "relation": relation,
        "total": len(result.linked.pmids),
        "sources": {"pubmed_links": result.linked.pubmed, "nih_icite": result.linked.icite},
        "matched": matched,
        "offset": selection.offset,
        "next": None,
        "records": [_record_fields(record) for record in result.records],
    }
    if result.linked.icite_unavailable or result.metrics_unavailable:
        payload["warning"] = "NIH iCite could not be read: the list or its citation counts may be incomplete"
    elif result.linked.elink_unavailable:
        payload["warning"] = "NCBI's ELink did not answer: links that only it has are missing"
    if result.title_only:
        payload["title_only_matches"] = result.title_only
    if result.linked.elink_only:
        payload["elink_only"] = {"note": ELINK_ONLY, "pmids": list(result.linked.elink_only)}
    if result.linked.misnamed:
        payload["misnamed"] = {"note": DOI_MISNAMED, "dois": dict(result.linked.misnamed)}
    if note := unread_citations(result.unchecked):
        payload["unchecked"] = {"note": note, "pmids": result.unchecked.failed}
    payload |= _newer_payload(result)
    if result.of_book:
        payload["coverage"] = f"PMID {pmid} is {BOOK_CITATIONS}"
    return _paged_json(payload, call, more=selection.offset + len(result.records) < matched)


def _paged_json(payload: dict[str, Any], call: PageCall, *, more: bool) -> str:
    count = len(payload["records"])
    if more:
        payload["next"] = call.after(count)

    def adjust(candidate: dict[str, Any], shown: int) -> dict[str, Any]:
        return {**candidate, "next": call.after(shown)} if shown < count else candidate

    return fit_record_list_to_budget(
        payload,
        key="records",
        output_format="json",
        budget_chars=load_settings().response_budget_chars or None,
        remainder_call=lambda rest: call.after(count - len(rest)),
        adjust=adjust,
    )


def _edge_lines(edges: Mapping[str, Sequence[str]]) -> list[str]:
    return [f"{citing} -> {', '.join(cited)}" for citing, cited in edges.items()]


def _doubted(result: SharedReferences) -> dict[str, list[str]]:
    """The references shown, and the citations among the papers, that only ELink lists for a paper."""
    shown = {pmid for record in result.records for pmid in (record.pmid, *record.versions)}
    shown.update(*result.set_edges.values())
    found = {paper: [item for item in cited if item in shown] for paper, cited in result.elink_only.items()}
    return {paper: cited for paper, cited in found.items() if cited}


def _list_sources(result: SharedReferences) -> str:
    if not result.icite_only:
        return "PubMed links and NIH iCite"
    reason = "PubMed did not answer" if result.links_failed else f"sets over {PUBMED_LINKS_LIMIT} papers"
    rest = result.papers - result.icite_only
    return f"NIH iCite alone for {result.icite_only:,} papers ({reason})" + (
        f", PubMed links for the other {rest:,}" if rest else ""
    )


def format_shared_references(result: SharedReferences, set_note: str, call: PageCall, fmt: ListFormat) -> str:
    """The references a set of papers shares, with n/N, and who cites whom among the first of them."""
    small = result.papers <= _SMALL_SET
    doubted = _doubted(result)
    if fmt == "json":
        records = []
        for record in result.records:
            row = {"cited_in_set": len(record.cited_by), **_record_fields(record)}
            if small:
                row["cited_by"] = list(record.cited_by)
            records.append(row)
        payload = {
            "tool": call.tool,
            "papers": result.papers,
            "papers_note": set_note or None,
            "papers_without_reference_list": len(result.without_references),
            "distinct_references": result.distinct,
            "distinct_works": result.works,
            "reference_lists": _list_sources(result),
            **({"elink_only": {"note": ELINK_ONLY, "references": doubted}} if doubted else {}),
            **({"misnamed": {"note": DOI_MISNAMED, "references": result.misnamed}} if result.misnamed else {}),
            **_newer_payload(result),
            "offset": call.offset,
            "next": None,
            "citation_edges": result.edges,
            "edges_among_papers": result.set_edges if small else None,
            **({} if small else {"edges_among_papers_note": f"listed only for sets of up to {_SMALL_SET} papers"}),
            "records": records,
        }
        return _paged_json(payload, call, more=result.more)

    missing = result.without_references
    head = (
        f"{result.papers:,} papers{f' ({set_note})' if set_note else ''} cite {result.distinct:,} distinct references"
    )
    if result.works is not None and result.works < result.distinct:
        head += f", {result.works:,} after merging co-published versions"
    head += "."
    if missing:
        head += f" {len(missing):,} have no reference list in NIH iCite or PubMed"
        head += f": {', '.join(missing)}." if len(missing) <= _MAX_CALL_PMIDS else " and cannot count."
    misnamed = {
        paper: [f"{pmid} ({escape_markdown_text(doi)})" for pmid, doi in found.items()]
        for paper, found in result.misnamed.items()
    }
    for note, only in ((ELINK_ONLY, doubted), (DOI_MISNAMED, misnamed), (CITED_IS_NEWER, result.newer)):
        if only:
            head += f" {_named_citations(note, only)}"
    if note := undated_citations(result.undated):
        head += f" {note[0].upper()}{note[1:]}."
    legend = (
        f"n/{result.papers}: papers of the set citing it (reference lists: {_list_sources(result)}); "
        "co-published versions are counted as one, shown by the version most of them cite, the lowest PMID among equals. "
        f"{_LEGEND}"
    )
    tail = ""
    if result.edges:
        tail += f"\n\nCitations among the first {min(EDGE_REFERENCES, len(result.records))} (citing -> cited):\n"
        tail += "\n".join(_edge_lines(result.edges))
    if small and result.set_edges:
        tail += "\n\nCitations among the given papers (citing -> cited):\n" + "\n".join(_edge_lines(result.set_edges))

    def render(shown: int) -> str:
        listed = f"{result.works or result.distinct:,}"
        span = f"{_span(call.offset, shown, listed)}, most shared first{_cut(shown, len(result.records))}."
        if fmt == "pmids":
            lines = [f"{head} {span}", ",".join(record.pmid for record in result.records[:shown])]
        else:
            columns = f"n/{result.papers} | PMID | year | journal | type | cited | title" + (
                " | cited by" if small else ""
            )
            lines = [f"{head} {span}", legend, "", columns]
            for record in result.records[:shown]:
                line = f"{len(record.cited_by)}/{result.papers} | {_line(record)}"
                if small:
                    line += f" | {','.join(record.cited_by)}"
                if fmt == "abstracts":
                    line += "\n" + _with_abstract(record).split("\n", 1)[1]
                lines.append(line)
        more = result.more or shown < len(result.records)
        text = "\n".join(lines) + ("" if fmt == "pmids" else tail)
        return text + (f"\n\nMore: `{call.after(shown)}`" if more else "")

    return _fit(len(result.records), render)


__all__ = ["ListFormat", "PageCall", "call_text", "format_linked_list", "format_shared_references"]
