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

from .coverage import (
    LINK_NOT_REACHED,
    PDF_EXTRA,
    PDF_NOT_READABLE,
    PDF_PREVIEW,
    PDF_READER_MISSING,
    PDF_TOO_SLOW,
    PDF_WITHOUT_TEXT,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .service import FulltextServiceResult

#: Stands in a table column that the heading to its left also covers.
COVERED_COLUMN = "\u2190"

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


def why_no_text(result: FulltextServiceResult) -> list[str]:
    """One phrase per reason: withheld, an unfit page, an unread PDF, no copy, refused, failed, not reached in time."""
    pages = {
        notice.code: notice.source
        for notice in result.source_notices
        if notice.code in {"abstract_page_only", "publisher_page_undecided"}
    }
    withheld = any(notice.code == "front_matter_only" for notice in result.source_notices)
    absent = [
        *result.sources_without_copy,
        *(notice.source for notice in result.source_notices if notice.code in {"no_body", "pdf_only"}),
    ]
    not_open = [notice.source for notice in result.source_notices if notice.code == "not_open_access"]
    unanswered_hosts = result.unanswered_hosts
    groups: dict[str, list[str]] = {"refused": [], "rate limited": [], "failed": [], "late": [], "setup": []}
    for error in result.source_errors:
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
    for reason, named_hosts in hosts.items():
        if reason == LINK_NOT_REACHED or reason in _PDF_REASONS:
            continue
        status = _LINK_STATUS_RE.search(reason)
        refused = status is not None and int(status[1]) in _REFUSALS
        groups["refused" if refused else "failed"].append(f"{', '.join(sorted(named_hosts))} ({reason})")
    groups["late"] += unanswered_hosts
    groups["late"] += [skipped.source for skipped in result.sources_skipped if skipped.reason == "deadline"]
    groups["setup"] += [skipped.source for skipped in result.sources_skipped if skipped.reason == "not_configured"]
    unanswered = {source for sources in groups.values() for source in sources}
    absent = [source for source in absent if source not in unanswered | set(pages.values())]

    def named(sources: list[str]) -> str:
        return ", ".join(sorted(set(sources)))

    waited = result.waited_seconds or result.deadline_seconds
    seconds = f" within {waited:.0f} s" if waited else ""
    phrases = {
        "not offered for download by ": not_open,
        "no copy at ": absent,
        "refused by ": groups["refused"],
        "rate limited, retry later: ": groups["rate limited"],
        "request failed: ": groups["failed"],
        f"no answer{seconds}, not waited for: ": groups["late"],
        "needs NCBI_EMAIL or UNPAYWALL_EMAIL: ": groups["setup"],
    }
    return [
        *(["the publisher does not allow text download from PMC"] if withheld else []),
        *(f"{_PAGE_REASONS[code]}: {doi_resolver_url(result.doi or '')}" for code in pages),
        *(f"{lead}: {named(list(hosts[reason]))}" for reason, lead in _PDF_REASONS.items() if reason in hosts),
        *(lead + named(sources) for lead, sources in phrases.items() if sources),
    ]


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


def table_legend(text: str) -> str:
    """What :data:`COVERED_COLUMN` means, when a table in *text* contains it."""
    return f"In tables, {COVERED_COLUMN} = covered by the heading to its left." if f"| {COVERED_COLUMN}" in text else ""


__all__ = ["COVERED_COLUMN", "table_legend", "version_note", "why_no_text"]
