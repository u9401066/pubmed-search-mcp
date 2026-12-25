"""What a verified reference list says about each reference, in words.

The verification service returns evidence per field; this module turns one row
into its findings (what differs, which notice, what occupies the cited place)
and into a one-word verdict. The MCP tool and the shell command print the same
findings, so the wording takes a :class:`Markup` instead of assuming Markdown.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.domain.services.publication_integrity import (
    CAUTION_STATUSES,
    STATUS_CORRECTED,
    STATUS_EXPRESSION_OF_CONCERN,
)

from .matching import BIBLIOGRAPHIC_FIELDS, NO_PAGES, NOT_IN_RECORD

if TYPE_CHECKING:
    from collections.abc import Callable

Verdict = Literal["OK", "FIX", "RETRACTED", "CONCERN", "CORRECTED", "NOT_FOUND", "UNSURE", "NOT_CHECKED"]


@dataclass(frozen=True)
class Markup:
    """How provider text, a DOI and a query are written; plain text by default."""

    text: Callable[[str], str] = str
    inline: Callable[[str], str] = str
    code: Callable[[str], str] = str


PLAIN = Markup()
_MAX_QUOTED_CHARS = 120


def reference_verdict(row: dict[str, Any]) -> Verdict:
    """The one word a reader acts on; a notice about the cited work outranks a wrong field."""
    integrity = row["integrity"]
    if integrity["status"] in CAUTION_STATUSES:
        return "CONCERN" if integrity["status"] == STATUS_EXPRESSION_OF_CONCERN else "RETRACTED"
    if row["status"] in {"source_unavailable", "not_checked"}:
        return "NOT_CHECKED"
    if row.get("holds_several_references"):
        return "UNSURE"
    if row["status"] == "unresolved":
        # What could not be read may have been searched for by the wrong words.
        return "UNSURE" if row["parsed_reference"]["unread_fields"] else "NOT_FOUND"
    if row["corrections"]:
        return "FIX"
    if row["status"] != "verified" or integrity.get("is_notice"):
        return "UNSURE"
    return "CORRECTED" if integrity["status"] == STATUS_CORRECTED else "OK"


def reference_findings(row: dict[str, Any], markup: Markup = PLAIN) -> list[str]:
    """Every finding about one reference; empty when all is well.

    What differs comes before the notices, which can be long, and a retracted work also says when
    nothing differs or nothing could: its verdict is about the notice, not about the fields.
    """
    notices = integrity_text(row["integrity"], markup.text)
    if row["matched_article"]:
        changes = _changes(markup, row["corrections"] or row.get("differences", []))
        if not changes and row["integrity"]["status"] in CAUTION_STATUSES:
            compared = BIBLIOGRAPHIC_FIELDS.intersection(row["matched_fields"])
            changes = "every field compared matches" if compared else "no field but the identifier was compared"
        parts = [changes, notices, *_matched_parts(markup, row)]
    elif row["status"] == "unresolved":
        parts = [notices, *_unresolved_parts(markup, row)]
    else:
        parts = [notices, _identifier(markup, row), markup.text("; ".join(row["notes"]))]
    if row.get("holds_several_references"):
        parts.insert(0, "holds more than one reference: put each on a line of its own")
    return [part for part in parts if part]


def _label(field: str) -> str:
    return "other authors" if field == "authors" else field.replace("_", " ")


def _changes(m: Markup, changes: list[dict[str, str]], source: str = "pubmed") -> str:
    return "; ".join(_change(m, item, item[source]) for item in changes)


def _change(m: Markup, item: dict[str, str], value: str) -> str:
    if "omitted" in item:
        return f'title omits "{m.text(item["omitted"])}"'
    if "listed" in item:
        return f"not among the authors: {m.text(item['cited'])} (PubMed has {m.text(value)})"
    return f"{_label(item['field'])} {m.text(item['cited'])} -> {m.text(value)}"


def _unchecked(row: dict[str, Any]) -> str:
    fields = [
        _label(field) + (" (none in PubMed)" if reason in {NOT_IN_RECORD, NO_PAGES} else "")
        for field, reason in row["fields_not_checked"].items()
    ]
    return f"not checked: {', '.join(fields)}" if fields else ""


def _shortened(text: str) -> str:
    return text if len(text) <= _MAX_QUOTED_CHARS else f"{text[:_MAX_QUOTED_CHARS].rstrip()}…"


def _identifier(m: Markup, row: dict[str, Any]) -> str:
    assessment = row.get("identifier_assessment")
    if not assessment:
        return ""
    record = assessment["resolved_article"]
    where = " ".join(part for part in (record["journal_abbrev"] or record["journal"], record["year"]) if part)
    resolved = "" if assessment["field"] == "pmid" else f"PMID {record['pmid']} "
    return (
        f"cited {assessment['field'].upper()} {m.text(assessment['cited'])} is {resolved}"
        f'"{m.text(record["title"])}", {m.text(where)}: {assessment["assessment"].replace("_", " ")}'
    )


def _article(m: Markup, item: dict[str, str]) -> str:
    issue = f"issue {m.text(item['issue'])}, " if item["issue"] else ""
    return f"{m.text(item['pages'])} ({issue}PMID {item['pmid']})"


def _cited_place(m: Markup, place: dict[str, Any]) -> str:
    if place["status"] == "unavailable":
        return "cited place: PubMed lookup failed"
    if place["status"] == "not_checked":
        return f"cited place not checked: {place['reason']}"
    if place["status"] == "no_such_volume":
        container = f"volume {place['volume']}" if place["volume"] else place["year"]
        return (
            f'cited place not checked: PubMed has no "{m.text(place["journal"])}" {m.text(container)} under that name'
        )
    where = " ".join((place["journal"], place["volume"] or place["year"]))
    lead = f"{m.text(where)} p {m.text(place['page'])}"
    if place["starts_here"]:
        here = "; ".join(f'"{m.text(item["title"])}" (PMID {item["pmid"]})' for item in place["starts_here"])
        return f"{lead} is {here}"
    before, after = place.get("before"), place.get("after")
    if place.get("inside"):
        following = f"; the next article is {_article(m, after)}" if after else ""
        return f"{lead} is inside {', '.join(_article(m, item) for item in place['inside'])}{following}"
    if not place["complete"]:
        return f"too many articles start near {lead} to name its neighbours"
    neighbours = [f"{name} {_article(m, item)}" for name, item in (("before it", before), ("after it", after)) if item]
    if neighbours:
        return f"no article starts at {lead}; {', '.join(neighbours)}"
    return f"PubMed has no article {'starting near' if place['page'].isdecimal() else 'at'} {lead}"


def _crossref(m: Markup, crossref: dict[str, Any]) -> str:
    if crossref["status"] == "found":
        work = crossref["work"]
        where = " ".join(str(part) for part in (work["journal_abbrev"] or work["journal"], work["year"]) if part)
        agreeing = (
            f"agrees on {', '.join(_label(field) for field in crossref['agreeing'])}" if crossref["agreeing"] else ""
        )
        evidence = "; ".join(part for part in (agreeing, _changes(m, crossref["differences"], "crossref")) if part)
        return f"Crossref has it: {m.text(where)}, doi {m.inline(work['doi'])} ({evidence})"
    if crossref["status"] == "no_match":
        return "no matching work in Crossref"
    return f"Crossref not checked: {crossref['reason']}"


def _matched_parts(m: Markup, row: dict[str, Any]) -> list[str]:
    order = "co-authors in another order than in PubMed" if row.get("author_order_differs") else ""
    initials = "; ".join(
        f"{m.text(item['cited'])} (PubMed {m.text(item['pubmed'])})" for item in row.get("author_initials_differ", [])
    )
    unread = row.get("text_not_read", "")
    parts = [
        order,
        initials and f"initials differ: {initials}",
        _unchecked(row),
        unread and f'text not read: "{m.text(_shortened(unread))}"',
        _identifier(m, row),
    ]
    if row["integrity"]["status"] == "not_checked":
        parts.append("integrity not checked")
    if reason := row.get("corrections_withheld_reason"):
        parts.append(f"confirm the match: {m.text(reason)}")
    if same_title := row.get("same_title_records"):
        others = ", ".join(f"{item['pmid']} ({item['year']})" for item in same_title)
        parts.append(f"same title: PMID {others}")
    return parts


def _unresolved_parts(m: Markup, row: dict[str, Any]) -> list[str]:
    unread = [_label(field) for field in row["parsed_reference"]["unread_fields"]]
    parts = [
        _identifier(m, row),
        f"no {' or '.join(unread)} could be read in this text, so finding no PubMed record says little about the work"
        if unread
        else "not found in PubMed",
        _cited_place(m, row["cited_place"]),
        _crossref(m, row["crossref"]),
    ]
    if closest := row.get("closest_candidate"):
        parts.append(f'closest PMID {closest["pmid"]} "{m.text(closest["title"])}": {m.text(closest["reason"])}')
    if queries := row["retry_queries"]:
        parts.append("try " + ", ".join(f"{m.code(q['query'])} ({q['hits']} hits)" for q in queries))
    return parts


__all__ = ["PLAIN", "Markup", "Verdict", "reference_findings", "reference_verdict"]
