"""PMIDs linked to one article, with what each source listed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

#: How the linked articles relate to the article they were asked for.
LinkRelation = Literal["related", "citing", "references"]


@dataclass(frozen=True, slots=True)
class LinkedPmids:
    """The union of the sources' lists for one article.

    PubMed's citation links exist only for reference lists deposited in PMC;
    NIH iCite knows many more. Neither contains the other, so both are read.

    Attributes:
        pmids: Distinct linked PMIDs in display order.
        pubmed: How many PubMed links.
        icite: How many NIH iCite lists; ``None`` when it was not asked or could not be read.
        sources: Who lists each PMID: ``("pubmed", "icite")`` or one of them.
        icite_unavailable: iCite was asked and could not be read, so the list may be short.
    """

    pmids: tuple[str, ...] = ()
    pubmed: int = 0
    icite: int | None = None
    icite_unavailable: bool = False
    sources: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


__all__ = ["LinkRelation", "LinkedPmids"]
