"""PubMed publication types that mark secondary literature.

Shared by the research chronicle (primary studies, stalled lines) and the
evidence ledger (primary/secondary split of gap-grid cells), so both count
the same papers as secondary.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Publication types that report, comment on or plan research rather than
#: adding primary data.
SECONDARY_PUBLICATION_TYPES: tuple[str, ...] = (
    "review",
    "systematic review",
    "meta-analysis",
    "network meta-analysis",
    "scoping review",
    "letter",
    "comment",
    "editorial",
    "news",
    "guideline",
    "practice guideline",
    "consensus statement",
    "clinical trial protocol",
    "bibliography",
)


def publication_type_filter(terms: Iterable[str]) -> str:
    """Return a PubMed clause matching any of the publication types *terms*."""
    return " OR ".join(f'"{term}"[pt]' for term in terms)


#: PubMed clause matching secondary literature.
SECONDARY_FILTER = publication_type_filter(SECONDARY_PUBLICATION_TYPES)

__all__ = ["SECONDARY_FILTER", "SECONDARY_PUBLICATION_TYPES", "publication_type_filter"]
