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
    NEWER_VERSION,
    STATUS_NONE_FOUND,
    STATUS_SEVERITY,
    assess_integrity,
    newer_versions,
)
from pubmed_search.shared.article_identity import plain_title

from .cochrane_versions import ReviewVersions

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

logger = logging.getLogger(__name__)

STATUS_NOT_CHECKED = "not_checked"
_FETCH_BATCH = 200
_MAX_NOTICES = 4
# Reviews of the Cochrane Library reach five or six versions, each of which names the next one only.
_MAX_VERSION_STEPS = 10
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
    reports: Iterable[dict[str, Any]],
    fetch_details: Callable[[list[str]], Awaitable[list[dict[str, Any]]]],
    reviews: ReviewVersions | None = None,
) -> None:
    """Add ``title``, ``year`` and, since PubMed exists, the day it entered PubMed to every notice that names a PMID.

    A newer version may have been superseded itself: ``latest_version`` is then the last one, or, with
    ``not_looked_up``, one that was not read and may have a newer one. PubMed's links may miss the last version of a
    Cochrane review: one that is not among the *reviews* looked up is only the last ``by_links``. The titles only
    describe notices already found, so a failed lookup leaves the notices as they are instead of failing the check.
    """
    notices = [notice for report in reports for notice in report.get("notices", []) if notice.get("pmid")]
    reviews = reviews or ReviewVersions()
    records = reviews.records()

    async def read(pmids: list[str]) -> bool:
        try:
            for offset in range(0, len(pmids), _FETCH_BATCH):
                for row in await fetch_details(pmids[offset : offset + _FETCH_BATCH]) or []:
                    if isinstance(row, dict) and row.get("pmid"):
                        records[str(row["pmid"])] = row
        except Exception as exc:
            logger.warning("Integrity notice titles are unavailable (%s)", type(exc).__name__)
            return False
        return True

    versions = [notice for notice in notices if notice.get("version") == NEWER_VERSION]
    # Noted before each lookup, so that one that fails or is interrupted leaves what is known so far.
    _follow_versions(versions, records, reviews)
    await read([pmid for pmid in dict.fromkeys(str(notice["pmid"]) for notice in notices) if pmid not in records])
    for notice in notices:
        notice.update(_description(records.get(str(notice["pmid"]), {})))
    asked: set[str] = set()
    for _ in range(_MAX_VERSION_STEPS):
        beyond = _follow_versions(versions, records, reviews) - asked
        if not beyond or not await read(sorted(beyond)):
            return
        asked |= beyond
    _follow_versions(versions, records, reviews)


def _follow_versions(
    notices: list[dict[str, Any]], records: dict[str, dict[str, Any]], reviews: ReviewVersions
) -> set[str]:
    """Note the last version that the *records* lead to from each newer one, and return those not among them.

    A record may name several newer versions, of which only one has a newer one in turn. Of several without one the last
    is that of the latest year; when the years do not tell, none is called the last.
    """
    unread: set[str] = set()
    for notice in notices:
        reached = [str(notice["pmid"])]
        for pmid in reached:
            reached += [newer for newer in newer_versions(records.get(pmid, {})) if newer not in reached]
        notice.pop("latest_version", None)
        if len(reached) == 1 and reached[0] in records:
            continue
        if missing := [pmid for pmid in reached if pmid not in records]:
            unread.update(missing)
            notice["latest_version"] = {"pmid": max(missing, key=int), "not_looked_up": True}
            continue
        # Versions that name each other have no end.
        ends = [pmid for pmid in reached if not newer_versions(records[pmid])] or reached[-1:]
        years = [str(records[pmid].get("year") or "") for pmid in ends]
        if years.count(max(years)) == 1:
            last = ends[years.index(max(years))]
            by_links = {"by_links": True} if reviews.unread(records[last]) else {}
            notice["latest_version"] = {"pmid": last} | _description(records[last]) | by_links
    return unread


def _description(record: dict[str, Any]) -> dict[str, Any]:
    described = {"title": plain_title(record.get("title")), "year": str(record.get("year") or "")}
    if (entered := str(record.get("crdt") or "")) >= _PUBMED_OPENED:
        described["in_pubmed_since"] = entered
    return {key: value for key, value in described.items() if value}


def _notice(notice: dict[str, Any]) -> str:
    if latest := notice.get("latest_version"):
        # The version that the record names is outdated itself.
        if "not_looked_up" in latest:
            cited = f"{notice['citation']} " if latest["pmid"] == notice["pmid"] and notice.get("citation") else ""
            return f"newer version {latest['pmid']} {cited}(not looked up: there may be a later one)"
        notice = latest | {"version": "latest_linked_version" if "by_links" in latest else "latest_version"}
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
    if "by_links" in notice:
        parts.append("(there may be a later one)")
    return " ".join(part for part in parts if part)


def integrity_text(integrity: dict[str, Any], escape: Callable[[str], str] = str, *, about: str = "") -> str:
    """Name every status with its notices, most severe first; ``""`` when nothing was found.

    ``escape`` is applied to provider text, for output that has a markup. ``about`` stands before every status and
    names the work, ``its journal article is``, when that is not the one a reader would think of.
    """
    groups = []
    # A record may name several versions, of which one is the last of the others.
    latest = {
        notice["latest_version"]["pmid"]
        for notice in integrity["notices"]
        if "latest_version" in notice and notice["latest_version"]["pmid"] != notice["pmid"]
    }
    for status in STATUS_SEVERITY:
        notices = sorted(
            (
                notice
                for notice in integrity["notices"]
                if notice["status"] == status and not (notice.get("version") and notice.get("pmid") in latest)
            ),
            key=lambda notice: "version" in notice,
        )
        if not notices:
            continue
        label = status.replace("_", " ")
        # Several versions may lead to the same last one.
        listed = list(dict.fromkeys(map(_notice, notices)))
        more = f"; +{len(listed) - _MAX_NOTICES} more" if len(listed) > _MAX_NOTICES else ""
        groups.append(
            f"{about}{label.upper() if status in CAUTION_STATUSES else label}: "
            + "; ".join(map(escape, listed[:_MAX_NOTICES]))
            + more
        )
    if integrity.get("is_notice"):
        links = [escape(_notice(notice)) for notice in integrity["notices"] if notice["status"] == MARK_NOTICE_RECORD]
        about = "NOTICE RECORD: a published retraction, concern or erratum notice, not a study"
        groups.append("; ".join([about, *links]))
    if integrity.get("versions_not_looked_up"):
        groups.append("not checked for a newer version: PubMed did not answer")
    return " | ".join(groups)


__all__ = [
    "STATUS_NOT_CHECKED",
    "add_notice_titles",
    "integrity_not_checked",
    "integrity_text",
    "pubmed_integrity",
]
