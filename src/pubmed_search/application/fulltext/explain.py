"""What a reader must be told about a retrieval: why there is no text, which version it is, what a mark means.

All of it comes from facts already recorded in the service result, so the shell
command and the tool say the same.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pubmed_search.shared.article_identity import doi_resolver_url, normalize_article_title

from .article_ids import NCBI_IDS
from .coverage import (
    LINK_NOT_OPENED,
    LINK_NOT_REACHED,
    PDF_EXTRA,
    PDF_NOT_READABLE,
    PDF_PREVIEW,
    PDF_READER_MISSING,
    PDF_TOO_SLOW,
    PDF_WITHOUT_TEXT,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .coverage import FulltextSourceNoticeCode
    from .sections import FulltextSection
    from .service import FulltextServiceResult

#: Stands in a table column that the heading to its left also covers.
COVERED_COLUMN = "\u2190"

#: How the text marks an image that stands in it.
_IMAGE_MARK = "[image"

_OTHER_VERSIONS = {"submitted": "submitted version or preprint", "accepted": "accepted manuscript"}

#: A PDF that was there, and why it gave no text.
_PDF_REASONS = {
    PDF_READER_MISSING: f"a PDF was found, but no PDF reader is installed ({PDF_EXTRA} adds one)",
    PDF_WITHOUT_TEXT: "the PDF has no text, as a scan has none",
    PDF_NOT_READABLE: "the PDF is damaged or protected and could not be read",
    PDF_TOO_SLOW: "the PDF took too long to read",
    PDF_PREVIEW: "the PDF is only a preview, the first pages of the article",
}

#: A publisher page that was read, and why its text is not given.
_PAGE_REASONS: dict[str, str] = {
    "abstract_page_only": "the publisher's page shows only an abstract or a preview",
    "publisher_page_undecided": "could not tell whether the publisher's page holds the whole article; open it to see",
}

_BEHIND_PROXY = "publishers' sites are read through this proxy only with PUBMED_TRUST_OUTBOUND_PROXY=true"
_PMC_UNKNOWN = "not known whether PMC has it, because NCBI did not answer (retry)"
_REFUSALS = frozenset({401, 402, 403, 451})
_ABSENT = frozenset({404, 410})
_LINK_STATUS_RE = re.compile(r"HTTP (\d{3})")

#: Words a journal puts in the title of a version it later replaces.
_EARLY_VERSION_RE = re.compile(r"\b(?:preliminary|interim)\s+(?:report|results|analysis|findings)\b", re.IGNORECASE)
_TITLE_PREFIX_RE = re.compile(
    r"^\s*(?:retracted|withdrawn|expression of concern)(?:\s+article)?\s*[:.]\s*", re.IGNORECASE
)
#: Titles more alike than this differ by spelling, punctuation or a subtitle.
_SAME_TITLE = 0.6


def why_no_text(result: FulltextServiceResult, *, behind_proxy: bool = False) -> list[str]:
    """One phrase per reason, the one that says most about the article first.

    Args:
        result: A retrieval without text.
        behind_proxy: Publishers' pages and PDFs could not be read because of a proxy that is not trusted.
    """
    pages = {
        notice.code: notice.source
        for notice in result.source_notices
        if notice.code in {"abstract_page_only", "publisher_page_undecided"}
    }
    withheld = any(notice.code == "front_matter_only" for notice in result.source_notices)
    licence = any(notice.code == "licence_notice" for notice in result.source_notices)
    pdf_only = [notice.source for notice in result.source_notices if notice.code == "pdf_only"]
    absent = [
        *result.sources_without_copy,
        *(notice.source for notice in result.source_notices if notice.code == "no_body"),
    ]
    not_open = [notice.source for notice in result.source_notices if notice.code == "not_open_access"]
    unanswered_hosts = result.unanswered_hosts
    # Whether PMC has the article is known only from its PMCID.
    pmc_unknown = not result.pmcid and NCBI_IDS in {
        *(error.source for error in result.source_errors),
        *(skipped.source for skipped in result.sources_skipped),
    }
    groups: dict[str, list[str]] = {"refused": [], "rate limited": [], "failed": [], "late": [], "setup": []}
    for error in result.source_errors:
        if pmc_unknown and error.source == NCBI_IDS:
            continue
        if error.status_code in _ABSENT:
            absent.append(error.source)
        elif error.code == "rate_limited":
            groups["rate limited"].append(error.source)
        elif error.code == "configuration_required":
            groups["setup"].append(error.source)
        elif error.code in {"deadline_exceeded", "timeout"}:
            # The hosts say more than the name of the step that asked them.
            if not (unanswered_hosts and error.source in {"pdf_retrieval_fallback", "extended"}):
                groups["late"].append(error.source)
        else:
            status_code = f" (HTTP {error.status_code})" if error.status_code else ""
            groups["refused" if error.status_code in _REFUSALS else "failed"].append(error.source + status_code)
    hosts: dict[str, set[str]] = {}
    for url, reason in result.failed_links:
        hosts.setdefault(reason, set()).add(urlsplit(url).hostname or url)
    # Without a link there was nothing to read through the proxy.
    proxy = behind_proxy and bool(result.failed_links or result.pdf_links)
    unopened = hosts.pop(LINK_NOT_OPENED, set()) if proxy else set()
    for reason, named_hosts in hosts.items():
        if reason == LINK_NOT_REACHED or reason in _PDF_REASONS:
            continue
        status = _LINK_STATUS_RE.search(reason)
        refused = status is not None and int(status[1]) in _REFUSALS
        groups["refused" if refused else "failed"].append(f"{', '.join(sorted(named_hosts))} ({reason})")
    groups["late"] += unanswered_hosts
    groups["late"] += [
        skipped.source
        for skipped in result.sources_skipped
        if skipped.reason == "deadline" and not (pmc_unknown and skipped.source == NCBI_IDS)
    ]
    groups["setup"] += [skipped.source for skipped in result.sources_skipped if skipped.reason == "not_configured"]
    unanswered = {source for sources in groups.values() for source in sources}
    absent = [source for source in absent if source not in unanswered | set(pages.values())]

    def named(sources: list[str]) -> str:
        return ", ".join(sorted(set(sources)))

    waited = result.waited_seconds or result.deadline_seconds
    seconds = f" within {waited:.0f} s" if waited else ""
    no_copy = {"no copy at ": absent}
    phrases = {
        "not offered for download by ": not_open,
        "refused by ": groups["refused"],
        # A link that could not be read says more than the places that have none.
        **({} if hosts else no_copy),
        "request failed: ": groups["failed"],
        f"no answer{seconds}, not waited for: ": groups["late"],
        "rate limited, retry later: ": groups["rate limited"],
        **no_copy,
        "needs NCBI_EMAIL or UNPAYWALL_EMAIL: ": groups["setup"],
    }
    return [
        *([_PMC_UNKNOWN] if pmc_unknown else []),
        *(["the publisher does not allow text download from PMC"] if withheld and not licence else []),
        *(
            ["the licence of the preprint does not allow a copy in PMC (read it on the preprint server)"]
            if licence
            else []
        ),
        *([f"in PMC from {result.pmc_embargo_until} (embargo)"] if result.pmc_embargo_until else []),
        *([f"only a PDF, no text at {named(pdf_only)}"] if pdf_only else []),
        *(f"{_PAGE_REASONS[code]}: {doi_resolver_url(result.doi or '')}" for code in pages),
        *(f"{lead}: {named(list(hosts[reason]))}" for reason, lead in _PDF_REASONS.items() if reason in hosts),
        *([_BEHIND_PROXY + (f": {named(list(unopened))}" if unopened else "")] if proxy else []),
        *(lead + named(sources) for lead, sources in phrases.items() if sources),
    ]


def best_links(result: FulltextServiceResult) -> list[dict[str, Any]]:
    """The links of an article without text, those most likely to open first: free ones, then PDFs, then pages."""
    # What this machine could not open or wait for may still open in the reader's browser.
    refused = {url for url, reason in result.failed_links if reason not in {LINK_NOT_REACHED, LINK_NOT_OPENED}}

    def rank(link: Mapping[str, Any]) -> tuple[bool, bool, bool]:
        free = link.get("access") in {"gold", "green", "hybrid", "bronze", "open_access", "free_to_read"}
        return link.get("url") in refused, not free, link.get("type") != "pdf"

    return sorted(result.pdf_links, key=rank)


def article_page(result: FulltextServiceResult) -> str:
    """The address of a page that is certainly of this article; a link from elsewhere can be of another text."""
    # For some preprints PMC shows only that their licence does not allow a copy there.
    if result.pmcid and not (result.pmc_embargo_until or notices_of(result, "licence_notice")):
        return f"https://pmc.ncbi.nlm.nih.gov/articles/{result.pmcid}/"
    if result.doi:
        return doi_resolver_url(result.doi)
    return f"https://pubmed.ncbi.nlm.nih.gov/{result.pmid}/" if result.pmid else ""


def other_version(link: Mapping[str, Any]) -> str:
    """What a source calls the text behind *link* when that is not the published version."""
    return _OTHER_VERSIONS.get(str(link.get("version") or "").removesuffix("Version"), "")


def _citation(record: Mapping[str, Any]) -> str:
    volume, issue, pages = (str(record.get(key) or "") for key in ("volume", "issue", "pages"))
    place = volume + (f"({issue})" if issue else "") + (f":{pages}" if pages else "")
    return ";".join(filter(None, (str(record.get("year") or ""), place)))


def version_note(text_title: str | None, record: Mapping[str, Any]) -> str:
    """Say when the retrieved text is not the version PubMed's *record* describes; empty when it is.

    PMC keeps the manuscript or first release of some articles, while PubMed updates the one record.
    Only titles are compared: a corrected number under an unchanged title is not noticed. Without a
    record, a text that calls itself preliminary is still named.
    """
    recorded = str(record.get("title") or "")
    if not text_title:
        return ""
    early = _EARLY_VERSION_RE.search(text_title)
    if not recorded:
        return f'this text calls itself "{early[0]}"; PubMed may describe a later version' if early else ""
    cited = f" ({citation})" if (citation := _citation(record)) else ""
    if early and not _EARLY_VERSION_RE.search(recorded):
        return (
            f'this text is an earlier version ("{early[0]}") than the PubMed record{cited}; '
            "its numbers can differ from the final ones"
        )
    if recorded.startswith("["):
        return ""  # PubMed's translation of a title in another language.
    first, second = (normalize_article_title(_TITLE_PREFIX_RE.sub("", title)) for title in (text_title, recorded))
    if first in second or second in first or SequenceMatcher(None, first, second).ratio() >= _SAME_TITLE:
        return ""
    return f'this text has another title than the PubMed record{cited} and may be another version: "{text_title}"'


def table_gap_note(parsed: Mapping[str, Any]) -> str:
    """Which tables of the source are not all in the text; empty when every row is."""
    gaps = [
        f"{gap['table']} ({gap['missing']} of {gap['rows']} rows missing)" for gap in parsed.get("table_gaps") or ()
    ]
    return f"not all of the source's table rows are in this text: {', '.join(gaps)}" if gaps else ""


def table_gap_notes(result: FulltextServiceResult) -> list[str]:
    """What :func:`table_gap_note` said about the text that was used."""
    return notices_of(result, "table_incomplete")


def text_notes(result: FulltextServiceResult) -> list[str]:
    """What kind of text was read, when it is not the article as the journal structured it."""
    return notices_of(result, "conference_abstract", "texts_left_out", "text_from_pdf")


def notices_of(result: FulltextServiceResult, *codes: FulltextSourceNoticeCode) -> list[str]:
    """What the notices with one of these *codes* say."""
    return [notice.message for notice in result.source_notices if notice.code in codes]


def text_warnings(result: FulltextServiceResult) -> list[str]:
    """What is wrong with the article or with the text of it, as opposed to how it was found."""
    return [*notices_of(result, "publication_status", "other_version", "table_incomplete"), *text_notes(result)]


def no_figures(outline: Sequence[FulltextSection]) -> str:
    """That the source has no figure, so that none was lost on the way; empty when *outline* has one."""
    if any(section.path[0] == "Figures" for section in outline):
        return ""
    marked = any(_IMAGE_MARK in section.content for section in outline if not section.is_table)
    return "no figures in the source" + (f", only images in the text, marked {_IMAGE_MARK} ...]" if marked else "")


def missing_parts(result: FulltextServiceResult) -> list[str]:
    """What belongs to the article and is not in the text that was asked for, and that it has no figures if so."""
    missing = notices_of(result, "supplements_not_read", "tables_elsewhere")
    selection = result.section_selection
    if selection and selection.outline and selection.structured:
        missing += filter(None, [no_figures(selection.outline)])
    return missing


def table_legend(text: str) -> str:
    """What :data:`COVERED_COLUMN` means, when a table in *text* contains it."""
    return f"In tables, {COVERED_COLUMN} = covered by the heading to its left." if f"| {COVERED_COLUMN}" in text else ""


__all__ = [
    "COVERED_COLUMN",
    "article_page",
    "best_links",
    "missing_parts",
    "no_figures",
    "notices_of",
    "other_version",
    "table_gap_note",
    "table_gap_notes",
    "table_legend",
    "text_notes",
    "text_warnings",
    "version_note",
    "why_no_text",
]
