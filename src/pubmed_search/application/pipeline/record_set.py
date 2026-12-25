"""What a persisted record set tells a reader before any abstract is opened.

Rows keep what decides the next step: identity, publication types, integrity
status and citation count. Empty fields are omitted, and a value nobody
reported is absent rather than zero or "none".
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import (
    CAUTION_STATUSES,
    STATUS_NONE_FOUND,
    assess_integrity,
)
from pubmed_search.domain.value_objects.publication_types import book_label, count_publication_types

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: Types that say how a record was funded or filed, not what kind of study it is.
_UNINFORMATIVE_TYPES = ("journal article", "research support", "english abstract")
_MOST_CITED = 5


def study_types(row: Mapping[str, Any]) -> list[str]:
    """PubMed publication types without the funding and filing ones."""
    return [
        str(value)
        for value in row.get("publication_types") or []
        if not str(value).casefold().startswith(_UNINFORMATIVE_TYPES)
    ]


def integrity_status(row: Mapping[str, Any]) -> str | None:
    """The record's notice status, ``notice`` for a notice itself, or ``None`` when nothing was found."""
    if row.get("integrity_status"):
        return str(row["integrity_status"])
    integrity = assess_integrity([("pubmed", row)])
    if integrity.status != STATUS_NONE_FOUND:
        return integrity.status
    return "notice" if integrity.is_notice else None


def record_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """One listed record."""
    compact = {
        "pmid": str(row.get("pmid")),
        "title": str(row.get("title") or "")[:300],
        "year": str(row.get("year") or ""),
        "journal": book_label(row) or str(row.get("journal") or ""),
        "doi": str(row.get("doi") or ""),
        "publication_types": study_types(row),
        "integrity": integrity_status(row),
        "citation_count": row.get("citation_count"),
        "metadata_missing": bool(row.get("metadata_missing")),
    }
    return {key: value for key, value in compact.items() if value or (key == "citation_count" and value == 0)}


def record_set_summary(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts by publication type as PubMed's [pt] search counts them, every flagged PMID and the most cited records of the whole set."""
    types, includes = count_publication_types(study_types(row) for row in records)
    flagged: dict[str, list[str]] = {}
    for row in records:
        status = integrity_status(row)
        if status in CAUTION_STATUSES:
            flagged.setdefault(str(status), []).append(str(row.get("pmid")))
    counted = [row for row in records if isinstance(row.get("citation_count"), int)]
    summary: dict[str, Any] = {
        "publication_types": dict(types.most_common()),
        **({"publication_types_include": includes} if includes else {}),
        "retracted": flagged.pop("retracted", []),
        **flagged,
        "citation_counts_known": len(counted),
    }
    if counted:
        ranked = sorted(counted, key=lambda row: int(row["citation_count"]), reverse=True)[:_MOST_CITED]
        summary["most_cited"] = {str(row.get("pmid")): row["citation_count"] for row in ranked}
    if missing := sum(bool(row.get("metadata_missing")) for row in records):
        summary["types_and_integrity_unknown"] = missing
    return summary


__all__ = ["integrity_status", "record_row", "record_set_summary", "study_types"]
