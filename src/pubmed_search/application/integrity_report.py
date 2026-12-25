"""Integrity reports that name their notices, for the tools that check citations.

PubMed links a retracted article to its notices by PMID and locator only, so a
partial retraction ("Retraction of an interpretation.") reads like the full one
that followed. The notices' own titles tell them apart. A record that was never
found, or whose provider data carries no notice links, is ``not_checked``:
``none_found`` is reserved for a record that was actually looked at.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import (
    CAUTION_STATUSES,
    MARK_NOTICE_RECORD,
    STATUS_NONE_FOUND,
    STATUS_SEVERITY,
    assess_integrity,
)
from pubmed_search.shared.article_identity import plain_title

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

logger = logging.getLogger(__name__)

STATUS_NOT_CHECKED = "not_checked"
_FETCH_BATCH = 200
_MAX_NOTICES = 4
# PubMed opened in 1996; an older record has the month of its issue as its entry date.
_PUBMED_OPENED = "1996"


def integrity_not_checked(reason: str = "No matched record, so no notices were looked up.") -> dict[str, Any]:
    """The integrity report of a reference without a record to check."""
    return {
        "status": STATUS_NOT_CHECKED,
        "caution": False,
        "notices": [],
        "checked_sources": [],
        "note": reason,
    }


def pubmed_integrity(record: dict[str, Any]) -> dict[str, Any]:
    """Assess one PubMed record; without notice links in the record nothing was checked."""
    integrity = assess_integrity([("pubmed", record)])
    if integrity.status == STATUS_NONE_FOUND and not integrity.is_notice and not integrity.checked_sources:
        return integrity_not_checked("The record carries no notice data.")
    return integrity.to_dict()


async def add_notice_titles(
    reports: Iterable[dict[str, Any]], fetch_details: Callable[[list[str]], Awaitable[list[dict[str, Any]]]]
) -> None:
    """Add ``title``, ``year`` and, since PubMed exists, the day it entered PubMed to every notice that names a PMID.

    The titles only describe notices already found, so a failed lookup leaves
    the notices as they are instead of failing the check.
    """
    notices = [notice for report in reports for notice in report.get("notices", []) if notice.get("pmid")]
    pmids = list(dict.fromkeys(str(notice["pmid"]) for notice in notices))
    records: dict[str, dict[str, Any]] = {}
    try:
        for offset in range(0, len(pmids), _FETCH_BATCH):
            for row in await fetch_details(pmids[offset : offset + _FETCH_BATCH]) or []:
                if isinstance(row, dict) and row.get("pmid"):
                    records[str(row["pmid"])] = row
    except Exception as exc:
        logger.warning("Integrity notice titles are unavailable (%s)", type(exc).__name__)
    for notice in notices:
        record = records.get(str(notice["pmid"]), {})
        if title := plain_title(record.get("title")):
            notice["title"] = title
        if year := str(record.get("year") or ""):
            notice["year"] = year
        if (entered := str(record.get("crdt") or "")) >= _PUBMED_OPENED:
            notice["in_pubmed_since"] = entered


def _notice(notice: dict[str, Any]) -> str:
    where = notice.get("pmid") or notice.get("doi") or notice["source"]
    if version := notice.get("version"):
        # Another version of the article: neither a notice nor a reason to doubt it.
        where = f"{version.replace('_', ' ')} {notice.get('pmid') or ''}".rstrip()
    parts = [str(where), str(notice.get("year") or notice.get("date") or "")]
    if title := notice.get("title"):
        parts.append(f'"{title}"')
    elif citation := notice.get("citation"):
        parts.append(str(citation))
    if entered := notice.get("in_pubmed_since"):
        parts.append(f"(in PubMed since {entered})")
    return " ".join(part for part in parts if part)


def integrity_text(integrity: dict[str, Any], escape: Callable[[str], str] = str) -> str:
    """Name every status with its notices, most severe first; ``""`` when nothing was found.

    ``escape`` is applied to provider text, for output that has a markup.
    """
    groups = []
    for status in STATUS_SEVERITY:
        notices = sorted(
            (notice for notice in integrity["notices"] if notice["status"] == status),
            key=lambda notice: "version" in notice,
        )
        if not notices:
            continue
        label = status.replace("_", " ")
        more = f"; +{len(notices) - _MAX_NOTICES} more" if len(notices) > _MAX_NOTICES else ""
        groups.append(
            f"{label.upper() if status in CAUTION_STATUSES else label}: "
            + "; ".join(escape(_notice(notice)) for notice in notices[:_MAX_NOTICES])
            + more
        )
    if integrity.get("is_notice"):
        links = [escape(_notice(notice)) for notice in integrity["notices"] if notice["status"] == MARK_NOTICE_RECORD]
        about = "NOTICE RECORD: a published retraction, concern or erratum notice, not a study"
        groups.append("; ".join([about, *links]))
    return " | ".join(groups)


__all__ = [
    "STATUS_NOT_CHECKED",
    "add_notice_titles",
    "integrity_not_checked",
    "integrity_text",
    "pubmed_integrity",
]
