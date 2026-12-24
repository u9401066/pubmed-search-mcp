"""What a reader must be told about a retrieval: why there is no text, which version it is, what a mark means.

All of it comes from facts already recorded in the service result, so the shell
command and the tool say the same.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pubmed_search.shared.article_identity import normalize_article_title

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .service import FulltextServiceResult

#: Stands in a table column that the heading to its left also covers.
COVERED_COLUMN = "\u2190"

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
    """One phrase per reason: withheld, no copy, refused, rate limited, failed, not reached in time."""
    withheld = any(notice.code == "front_matter_only" for notice in result.source_notices)
    absent = [
        *result.sources_without_copy,
        *(notice.source for notice in result.source_notices if notice.code in {"no_body", "pdf_only"}),
    ]
    groups: dict[str, list[str]] = {"refused": [], "rate limited": [], "failed": [], "late": [], "setup": []}
    for error in result.source_errors:
        if error.status_code in _ABSENT:
            absent.append(error.source)
        elif error.code == "rate_limited":
            groups["rate limited"].append(error.source)
        elif error.code == "configuration_required":
            groups["setup"].append(error.source)
        elif error.code == "deadline_exceeded":
            groups["late"].append(error.source)
        else:
            groups["refused" if error.status_code in _REFUSALS else "failed"].append(error.source)
    hosts: dict[str, set[str]] = {}
    for url, reason in result.failed_links:
        hosts.setdefault(reason, set()).add(urlsplit(url).hostname or url)
    for reason, named_hosts in hosts.items():
        if reason == "not reached in time":
            groups["late"] += sorted(named_hosts)
            continue
        status = _LINK_STATUS_RE.search(reason)
        refused = status is not None and int(status[1]) in _REFUSALS
        groups["refused" if refused else "failed"].append(f"{', '.join(sorted(named_hosts))} ({reason})")
    groups["late"] += [skipped.source for skipped in result.sources_skipped if skipped.reason == "deadline"]
    groups["setup"] += [skipped.source for skipped in result.sources_skipped if skipped.reason == "not_configured"]
    unanswered = {source for sources in groups.values() for source in sources}
    absent = [source for source in absent if source not in unanswered]

    def named(sources: list[str]) -> str:
        return ", ".join(sorted(set(sources)))

    seconds = f" within {result.deadline_seconds:.0f} s" if result.deadline_seconds else ""
    phrases = {
        "no copy at ": absent,
        "refused by ": groups["refused"],
        "rate limited, retry later: ": groups["rate limited"],
        "request failed: ": groups["failed"],
        f"not answered{seconds}: ": groups["late"],
        "needs NCBI_EMAIL or UNPAYWALL_EMAIL: ": groups["setup"],
    }
    return [
        *(["the publisher does not allow text download from PMC"] if withheld else []),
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
