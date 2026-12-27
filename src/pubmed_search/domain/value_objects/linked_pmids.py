"""PMIDs linked to one article, with what each source listed."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

#: How the linked articles relate to the article they were asked for.
LinkRelation = Literal["related", "citing", "references"]
#: Who can list a link, in the order they are named. ``elink`` is a citation that NCBI's link service
#: has while the reference list in the PubMed record of the citing article does not name the paper by PMID or DOI.
LINK_SOURCES = ("pubmed", "elink", "icite")
#: What to know about a citation only ``elink`` lists.
ELINK_ONLY = "listed only by NCBI's ELink, not found by PMID or DOI in the PubMed record of the citing paper, and often a wrong match"
#: What to know about :attr:`LinkedPmids.misnamed`: what was compared, which is not all that a citation can name.
DOI_MISNAMED = (
    "not counted as references: the citation has the DOI of the PubMed record, but did not match it by first author "
    "or title as PubMed writes them (a title under three words is not compared); check these"
)
#: What to know about a citation of a record that is from more than a year after the citing paper.
CITED_IS_NEWER = (
    "the cited record is over a year newer than the citing paper, which cites an earlier or unpublished version of it, "
    "or the link is wrong"
)
#: What to know about a link of an article to itself, after its PMID.
CITES_ITSELF = "listed by NIH iCite as citing itself: left out here, but in its count of citations"
#: What to know about the articles that cite a book or chapter.
BOOK_CITATIONS = "a book or chapter, whose citations are recorded only in part"


@dataclass(frozen=True, slots=True)
class LinkedPmids:
    """The union of the sources' lists for one article.

    PubMed has the reference lists that publishers deposit, books and chapters included;
    NIH iCite knows many more, but no books. Neither contains the other, so both are read.

    Attributes:
        pmids: Distinct linked PMIDs in display order.
        pubmed: How many PubMed links, those of ``elink`` included.
        icite: How many NIH iCite lists; ``None`` when it was not asked or could not be read.
        sources: Who lists each PMID, some of :data:`LINK_SOURCES`.
        icite_unavailable: iCite was asked and could not be read, so the list may be short.
        misnamed: The records, by PMID, whose DOI a reference has, which it gives, while neither first author nor
            title matched, and that no source lists. The DOI is wrong, or the citation writes the name otherwise,
            has a title too short to compare, or one that is cut or in another language.
        elink_unavailable: ELink did not answer, so what only it lists is missing.
        cites_itself: iCite lists the article as citing itself, which is left out here and counted in iCite's count.
    """

    pmids: tuple[str, ...] = ()
    pubmed: int = 0
    icite: int | None = None
    icite_unavailable: bool = False
    sources: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    misnamed: Mapping[str, str] = field(default_factory=dict)
    elink_unavailable: bool = False
    cites_itself: bool = False

    @property
    def partial(self) -> bool:
        """Whether a source was not read, so that the list may be short."""
        return self.icite_unavailable or self.elink_unavailable

    @property
    def elink_only(self) -> tuple[str, ...]:
        """The PMIDs that only ELink lists."""
        return tuple(pmid for pmid in self.pmids if self.sources.get(pmid) == ("elink",))

    def without_record(self, pmids: Collection[str]) -> LinkedPmids:
        """The same list with *pmids*, whose records were not found to have the citation, as ELink's alone."""
        return replace(self, sources={**self.sources, **dict.fromkeys(pmids, ("elink",))}) if pmids else self


__all__ = [
    "BOOK_CITATIONS",
    "CITES_ITSELF",
    "CITED_IS_NEWER",
    "DOI_MISNAMED",
    "ELINK_ONLY",
    "LINK_SOURCES",
    "LinkRelation",
    "LinkedPmids",
]
