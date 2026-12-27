"""What a verified reference list says about each reference, in words.

The verification service returns evidence per field; this module turns one row
into its findings (what differs, which notice, what occupies the cited place)
and into a one-word verdict. The MCP tool and the shell command print the same
findings, so the wording takes a :class:`Markup` instead of assuming Markdown.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.domain.services.publication_integrity import (
    CAUTION_STATUSES,
    STATUS_CORRECTED,
    STATUS_EXPRESSION_OF_CONCERN,
)

from .matching import (
    BIBLIOGRAPHIC_FIELDS,
    BOOK_LOOKUP_FAILED,
    BOOK_NEARLY_NAMED,
    BOOK_UNKNOWN,
    FIRST_VERSION_ONLY,
    NO_PAGES,
    NOT_IN_CITATION,
    NOT_IN_CROSSREF,
    NOT_IN_RECORD,
    SERIES_ONLY,
    SERVER_NOT_NAMED,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

Verdict = Literal["OK", "FIX", "RETRACTED", "CONCERN", "CORRECTED", "NOT_FOUND", "UNSURE", "NOT_CHECKED"]


@dataclass(frozen=True)
class Markup:
    """How provider text, a DOI and a query are written; plain text by default."""

    text: Callable[[str], str] = str
    inline: Callable[[str], str] = str
    code: Callable[[str], str] = str


PLAIN = Markup()
_MAX_QUOTED_CHARS = 120
_NO_VALUE_IN = {
    NOT_IN_RECORD: " (none in PubMed)",
    NO_PAGES: " (none in PubMed)",
    NOT_IN_CROSSREF: " (none in Crossref)",
    SERVER_NOT_NAMED: " (none in Crossref)",
}
#: What each search of PubMed went by.
_SEARCHED_BY = {
    "pmid": "PMID",
    "doi_search": "DOI",
    "ecitmatch": "place",
    "title_search": "title words",
    "metadata_search": "author",
    "clause_search": "title words",
    "locator_search": "author",
    "place_search": "place",
    "text_search": "all words",
    "broad_search": "main title words",
}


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


def summary_remarks(rows: Iterable[dict[str, Any]]) -> list[str]:
    """What a count of the verdicts hides, each with its number of references; empty when there is nothing."""
    counts = dict.fromkeys(("online", "newer", "wrong", "erratum"), 0)
    for row in rows:
        verdict, integrity = reference_verdict(row), row["integrity"]
        confirmed = "corrections_withheld_reason" not in row
        counts["online"] += bool(row.get("cites_online_year") and confirmed)
        counts["newer"] += confirmed and any(
            notice.get("version") == "newer_version" for notice in integrity["notices"]
        )
        counts["wrong"] += verdict != "FIX" and bool(wrong_fields(row))
        counts["erratum"] += verdict == "FIX" and integrity["status"] == STATUS_CORRECTED
    remarks = {
        "online": "cite the year of the online publication, not of the issue",
        "newer": "have a newer version",
        "wrong": "with a notice also have a wrong field",
        "erratum": "to fix also have an erratum",
    }
    return [f"{count} {remarks[name]}" for name, count in counts.items() if count]


def wrong_fields(row: dict[str, Any]) -> list[str]:
    """The fields that differ from the record a verdict is about; empty where the match itself is in doubt.

    A retraction is reported for the record at the cited place or identifier, so every difference from it counts.
    """
    noticed = reference_verdict(row) in {"RETRACTED", "CONCERN"}
    return [item["field"] for item in row["corrections"] or (row.get("differences", []) if noticed else [])]


def repeated_works(rows: Iterable[dict[str, Any]]) -> dict[str, list[int]]:
    """The works that several rows were found to be, ``PMID 1`` or ``doi 10.1/x``, with the position of each row.

    A match that the reader is asked to confirm may be another work, so it is no evidence of a repeat.
    """
    places: dict[str, list[int]] = defaultdict(list)
    for place, row in enumerate(rows, start=1):
        crossref = row.get("crossref") or {}
        if row.get("corrections_withheld_reason"):
            continue
        if row["matched_article"]:
            places[f"PMID {row['matched_article']['pmid']}"].append(place)
        elif crossref.get("status") == "found" and "subtitle_not_cited" not in crossref:
            places[f"doi {crossref['work']['doi']}"].append(place)
    return {work: found for work, found in places.items() if len(found) > 1}


def reference_findings(row: dict[str, Any], markup: Markup = PLAIN) -> list[str]:
    """Every finding about one reference; empty when all is well.

    What differs comes before the notices, which can be long, and a retracted work also says when
    nothing differs or nothing could: its verdict is about the notice, not about the fields.
    """
    notices = _notices(markup, row)
    if row["matched_article"]:
        changes = _changes(markup, row["corrections"] or row.get("differences", []))
        if notice := row.get("place_of_notice"):
            named = f", PMID {notice['pmid']}" if "pmid" in notice else ""
            changes += f" (the cited place is that of its {notice['kind']}{named})"
        if not changes and row["integrity"]["status"] in CAUTION_STATUSES:
            compared = BIBLIOGRAPHIC_FIELDS.intersection(row["matched_fields"])
            changes = "every field compared matches" if compared else "no field but the identifier was compared"
        parts = [changes, *notices, *_matched_parts(markup, row)]
    elif row["status"] == "unresolved":
        parts = [*notices, *_unresolved_parts(markup, row)]
    else:
        parts = [*notices, _identifier(markup, row), markup.text("; ".join(row["notes"]))]
    if row.get("holds_several_references"):
        parts.insert(0, "holds more than one reference: put each on a line of its own")
    return [part for part in parts if part]


def _notices(m: Markup, row: dict[str, Any]) -> list[str]:
    """The notices about the cited work; for a preprint those that PubMed has are about a journal article, which is named."""
    integrity, preprint = row["integrity"], row.get("preprint")
    if not preprint:
        return [integrity_text(integrity, m.text)]
    article = f"PMID {row['matched_article']['pmid']}"
    if other := preprint.get("article_integrity"):
        about = f"{article}, which is not the publication of the cited preprint, is "
        return [integrity_text(integrity, m.text), integrity_text(other, m.text, about=about)]
    about = f"{'its' if preprint.get('match_is_its_article') else 'the'} journal article {article} is "
    of_article = [notice for notice in integrity["notices"] if notice["source"] == "pubmed"]
    of_preprint = [notice for notice in integrity["notices"] if notice["source"] != "pubmed"]
    return [
        integrity_text({"notices": of_preprint}, m.text),
        integrity_text(integrity | {"notices": of_article}, m.text, about=about),
    ]


def _label(field: str) -> str:
    return "other authors" if field == "authors" else field.replace("_", " ")


def _changes(m: Markup, changes: list[dict[str, str]], source: str = "pubmed") -> str:
    # PubMed has no title of a book, so a wrong one is corrected from Crossref.
    return "; ".join(
        _change(m, item, item[source]) if source in item else f"{_change(m, item, item['crossref'])} (Crossref)"
        for item in changes
    )


def _change(m: Markup, item: dict[str, str], value: str) -> str:
    if "omitted" in item:
        return f'title omits "{m.text(item["omitted"])}"'
    if "listed" in item:
        return f"not among the authors: {m.text(item['cited'])} (PubMed has {m.text(value)})"
    remark = f" ({m.text(item['cited'])} is {item['cited_is']})" if "cited_is" in item else ""
    return f"{_label(item['field'])} {m.text(item['cited'])} -> {m.text(value)}{remark}"


def _unchecked(m: Markup, row: dict[str, Any]) -> str:
    record = row["matched_article"] or {}
    journal = record.get("journal_abbrev", "")
    in_books = {
        SERIES_ONLY: f"book (PubMed names the series, {journal})",
        BOOK_UNKNOWN: f"book (PubMed names only {journal})",
        BOOK_LOOKUP_FAILED: f"book (PubMed names only {journal}, and Crossref did not answer: check this one again)",
        FIRST_VERSION_ONLY: f"year (Crossref has that of the first version, {row.get('preprint', {}).get('year')})",
        BOOK_NEARLY_NAMED: f'book (nearly the same name in Crossref: "{m.text(record.get("book", ""))}")',
    }
    fields = [
        in_books.get(reason) or _label(field) + _NO_VALUE_IN.get(reason, "")
        for field, reason in row["fields_not_checked"].items()
    ]
    if not fields:
        return ""
    # An article cited before it had an issue.
    unplaced = all(row["fields_not_checked"].get(field) == NOT_IN_CITATION for field in ("volume", "first_page"))
    return f"not checked: {', '.join(fields)}" + (f" (PubMed has {m.text(_place(record))})" if unplaced else "")


def _place(record: dict[str, Any]) -> str:
    issue = f"({record['issue']})" if record["issue"] else ""
    return f"{record['year']};{record['volume']}{issue}:{record['pages']}".rstrip(":")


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
    if place["page"].isdecimal():
        return f"PubMed has no article starting near {lead}"
    bare = "".join(
        f'; {m.text(item["pages"])} is "{m.text(item["title"])}" (PMID {item["pmid"]})'
        for item in place.get("without_letter", ())
    )
    return f"PubMed has {m.text(where)}, but no article with the number {m.text(place['page'])}{bare}"


def _published_as(m: Markup, article: dict[str, str] | None) -> str:
    """The journal article of a preprint, by its PMID when PubMed has it."""
    if not article:
        return ""
    where = " ".join(article[key] for key in ("journal_abbrev", "year") if key in article)
    named = f"PMID {article['pmid']}, {m.text(where)}" if "pmid" in article else f"doi {m.inline(article['doi'])}"
    return f", published as {named}"


def _crossref(m: Markup, crossref: dict[str, Any]) -> str:
    if crossref["status"] in {"found", "similar"}:
        work = crossref["work"]
        where = " ".join(str(part) for part in (work["journal_abbrev"] or work["journal"], work["year"]) if part)
        agreeing = (
            f"agrees on {', '.join(_label(field) for field in crossref['agreeing'])}" if crossref["agreeing"] else ""
        )
        absent = f"it gives no {', '.join(_label(field) for field in crossref.get('not_in_record', []))}"
        parts = (
            agreeing,
            _subtitle(m, crossref),
            _changes(m, crossref["differences"], "crossref"),
            crossref.get("not_in_record") and absent,
        )
        evidence = "; ".join(part for part in parts if part)
        lead = "Crossref has it" if crossref["status"] == "found" else "Crossref has a similar work, which differs"
        record = f", PMID {work['pmid']}" if "pmid" in work else ""
        published = _published_as(m, crossref.get("published_as"))
        return f"{lead}: {m.text(where)}, doi {m.inline(work['doi'])}{record} ({evidence}){published}"
    if crossref["status"] == "no_match":
        return "no matching work in Crossref"
    return f"Crossref not checked: {crossref['reason']}"


def _matched_parts(m: Markup, row: dict[str, Any]) -> list[str]:
    order = "co-authors in another order than in PubMed" if row.get("author_order_differs") else ""
    initials = "; ".join(
        f"{m.text(item['cited'])} (PubMed {m.text(item['pubmed'])})" for item in row.get("author_initials_differ", [])
    )
    unread = row.get("text_not_read", "")
    online = row.get("cites_online_year")
    place = row.get("at_cited_place")
    volume = row.get("volume_cited_as")
    parts = [
        _preprint(m, row),
        order,
        initials and f"initials differ: {initials}",
        f"{online['online']} is the year of the online publication{' (Crossref)' * ('source' in online)}, "
        f"the issue is of {online['issue']}"
        if online
        else "",
        "online year not checked: Crossref did not answer" if row.get("online_year_not_checked") else "",
        "not checked whether the cited DOI is that of a preprint: Crossref did not answer"
        if row.get("cited_doi_not_checked")
        else "",
        f"volume {volume['cited']} is the {volume['is_the']}: PubMed has {m.text(_place(row['matched_article']))}"
        if volume
        else "",
        _subtitle(m, row),
        _unchecked(m, row),
        _book(m, row),
        unread and f'text not read: "{m.text(_shortened(unread))}"',
        _title_group(m, row.get("title_group")),
        f'PMID {place["pmid"]} "{m.text(_shortened(place["title"]))}" is what stands at the cited place'
        if place
        else "",
        _identifier(m, row),
    ]
    if row["integrity"]["status"] == "not_checked":
        parts.append("integrity not checked")
    if reason := row.get("corrections_withheld_reason"):
        parts.append(f"confirm the match: {m.text(reason)}")
    if same_title := row.get("same_title_records"):
        others = ", ".join(f"{item['pmid']} ({_year_and_subtitle(m, item)})" for item in same_title)
        parts.append(f"same or nearly the same title: PMID {others}")
    return parts


def _preprint(m: Markup, row: dict[str, Any]) -> str:
    """That the entry cites a preprint, and that the record is its journal article as far as a source says so."""
    if not (preprint := row.get("preprint")):
        return ""
    record = row["matched_article"]
    article = f"PMID {record['pmid']}, {m.text(record['journal_abbrev'] or record['journal'])} {record['year']}"
    if "doi" not in preprint:
        compared = {True: " of that title", False: " of a similar title"}
        return f"{article}, is a journal article{compared.get(row['comparison']['title'], '')}"
    where = " ".join(part for part in (m.text(preprint["server"]), preprint["year"]) if part)
    cited = f"cites the preprint, {where} (Crossref)"
    if preprint.get("match_is_its_article"):
        return f"{cited}, published as {article}"
    published = f", published as doi {m.inline(preprint['published_as'])}" if "published_as" in preprint else ""
    title = "the same title"
    if not preprint["match_has_cited_title"]:
        title = f'a similar title: "{m.text(_shortened(record["title"]))}"'
    return f"{cited}{published}; {article}, has {title}"


def _subtitle(m: Markup, evidence: dict[str, Any]) -> str:
    subtitle = evidence.get("subtitle_not_cited")
    return f'subtitle left out: "{m.text(_shortened(subtitle))}"' if subtitle else ""


def _year_and_subtitle(m: Markup, item: dict[str, str]) -> str:
    behind = item.get("title_goes_on")
    return f'{item["year"]}, "{m.text(_shortened(behind))}"' if behind else item["year"]


def _book(m: Markup, row: dict[str, Any]) -> str:
    record = row["matched_article"]
    if "book" not in record or "journal" not in row["matched_fields"]:
        return ""
    return f"Crossref has the book; PubMed names the series, {m.text(record['journal_abbrev'])}"


def _title_group(m: Markup, group: dict[str, str] | None) -> str:
    if not group:
        return ""
    whose = "PubMed's title" if group["only_in"] == "pubmed" else "the cited title"
    return f'only {whose} ends with the group: "{m.text(group["group"])}"'


def _closest(m: Markup, records: list[dict[str, Any]]) -> str:
    listed = "; ".join(
        f'PMID {item["pmid"]} {m.text(item["first_author"])} {item["year"]} "{m.text(_shortened(item["title"]))}"'
        + (f" (same {', '.join(map(_label, item['agrees_on']))})" if item["agrees_on"] else "")
        for item in records
    )
    return f"closest in PubMed, not confirmed as the cited work: {listed}" if records else ""


def _unresolved_parts(m: Markup, row: dict[str, Any]) -> list[str]:
    unread = [_label(field) for field in row["parsed_reference"]["unread_fields"]]
    cited = row["parsed_reference"]
    has_place = cited["volume"] or cited["first_page"]
    # The citation match goes by whatever of the place is cited.
    names = _SEARCHED_BY if has_place else _SEARCHED_BY | {"ecitmatch": "journal and year"}
    searched = ", ".join(dict.fromkeys(names[method] for method in row["attempted_strategies"]))
    # The one record that was weighed and refused is named with the reason.
    weighed = row.get("closest_candidate")
    closest = [item for item in row.get("closest_records", []) if not weighed or item["pmid"] != weighed["pmid"]]
    queries = row["retry_queries"] if not weighed and not closest else []
    trials = row.get("trial_registrations", [])
    if row["crossref"]["status"] == "found":
        trials = []
        # The work itself is named, so what lies near it does not matter.
        closest = queries = []
    parts = [
        _identifier(m, row),
        f"PubMed has no record with PMID {m.text(cited['pmid'])}"
        if cited["pmid"] and len(unread) == 3  # A bare number: nothing else to look for.
        else f"no {' or '.join(unread)} could be read in this text, so finding no PubMed record says little about the work"
        if unread
        else "not found in PubMed",
        "a chapter of a book, and PubMed has few of them" if cited.get("book") else "",
        f'an article or a chapter of the book "{m.text(cited["possible_book"])}": the text does not tell which'
        if "possible_book" in cited and row["crossref"]["status"] != "found"
        else "",
        f"names a trial registration, which is no article: pubmed-search trials {' '.join(trials)}" if trials else "",
        _cited_place(m, row["cited_place"]),
        _crossref(m, row["crossref"]),
    ]
    if weighed:
        parts.append(f'closest PMID {weighed["pmid"]} "{m.text(weighed["title"])}": {m.text(weighed["reason"])}')
    parts.append(_closest(m, closest))
    if queries:
        parts.append(
            "too few words in common with the title in the first results of "
            + ", ".join(f"{m.code(q['query'])} ({q['hits']} hit{'s' * (q['hits'] != 1)})" for q in queries)
        )
    parts.append(f"searched by {searched}" if searched else "")
    return parts


__all__ = [
    "PLAIN",
    "Markup",
    "Verdict",
    "reference_findings",
    "reference_verdict",
    "repeated_works",
    "summary_remarks",
    "wrong_fields",
]
