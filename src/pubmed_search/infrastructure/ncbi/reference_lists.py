"""The reference lists of PubMed records, and which PubMed record a reference given by DOI is.

PubMed adds the PMID to most references. Of the rest, one in ten to twenty has only a DOI or an address
with one, and a quarter of these DOIs are in PubMed (2,309 DOIs in 716 records, 2026-12-25). A tenth of
those lead to a paper that is not the one cited, because the publisher deposited a wrong DOI. A DOI
therefore counts only when the citation also names the first author or the title of its paper. A reference
without any identifier is only compared with the papers ELink links to its article, by author and title both.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from defusedxml import ElementTree

from pubmed_search.domain.value_objects.article_identifiers import try_normalize_pmid
from pubmed_search.shared.article_identity import normalize_article_doi, plain_title

from .base import NCBIProviderSchemaError

if TYPE_CHECKING:
    from collections.abc import Mapping

_WORD_RE = re.compile(r"\w+")
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"]+")
#: The initials and the suffix after a surname, as ESummary writes them: ``Smith JA Jr``.
_INITIALS_RE = re.compile(r" \w{1,4}(?: (?:Jr|Sr|2nd|3rd|II|III|IV))?$")
#: Shorter titles ("Schizophrenia") also stand in the citations of other papers.
_MIN_TITLE_WORDS = 3


def _folded(text: str) -> str:
    """The words of *text* without case, accents and punctuation, with a space on either side."""
    plain = "".join(char for char in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(char))
    return " ".join(["", *_WORD_RE.findall(plain), ""])


@dataclass(frozen=True, slots=True)
class Reference:
    """One reference: its PMID, or else the citation text and the DOI, if it has one."""

    pmid: str | None
    doi: str = ""
    citation: str = ""


@dataclass(frozen=True, slots=True)
class Work:
    """What a PubMed summary says of a paper that references without a PMID may name."""

    pmid: str
    doi: str
    title: str
    first_author: str

    def is_cited_as(self, reference: Reference) -> bool:
        """Whether *reference*, which has no PMID, is this paper: see the module for what each identifier needs."""
        if reference.doi and reference.doi != self.doi:
            return False
        text, title = _folded(reference.citation), _folded(self.title)
        author = _folded(self.first_author)
        named = bool(author.strip()) and author in text
        titled = len(title.split()) >= _MIN_TITLE_WORDS and title in text
        return named or titled if reference.doi else named and titled


def _reference(element: Any) -> Reference:
    given = [(item.get("IdType"), item.text or "") for item in element.iterfind("ArticleIdList/ArticleId")]
    for kind, value in given:
        if kind == "pubmed" and (pmid := try_normalize_pmid(value)) is not None:
            return Reference(pmid)
    citation = " ".join((element.findtext("Citation") or "").split())
    # Some publishers have the DOI only in the text.
    dois = {normalize_article_doi(value) for kind, value in given if kind == "doi"} - {""} or {
        normalize_article_doi(item.rstrip(".,;)]")) for item in _DOI_RE.findall(citation)
    }
    return Reference(None, dois.pop() if len(dois) == 1 else "", citation)


def parse_reference_lists(payload: bytes, operation: str) -> dict[str, tuple[Reference, ...]]:
    """The references of each article, book and chapter of an EFetch response, in its order."""
    root = ElementTree.fromstring(payload)
    if root.tag != "PubmedArticleSet":
        raise NCBIProviderSchemaError(operation)
    lists = {}
    for record in root:
        pmid = try_normalize_pmid(record.findtext("MedlineCitation/PMID") or record.findtext("BookDocument/PMID") or "")
        if pmid is not None:
            found = map(_reference, record.iter("Reference"))
            lists[pmid] = tuple(item for item in found if item.pmid != pmid)
    return lists


def parse_works(reply: Mapping[str, Any], operation: str) -> list[Work]:
    """The papers of an ESummary response; a PMID without a record is left out."""
    result = reply.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("uids"), list):
        raise NCBIProviderSchemaError(operation)
    works = []
    for pmid in result["uids"]:
        row = result.get(pmid) or {}
        if not row or row.get("error"):
            continue
        doi = next((item.get("value") for item in row.get("articleids") or () if item.get("idtype") == "doi"), "")
        author: dict[str, Any] = next(iter(row.get("authors") or ()), {})
        # A publisher's name goes on with its divisions and boards, which no citation has.
        name = str(author.get("name") or "").split(";")[0]
        surname = name if author.get("authtype") == "CollectiveName" else _INITIALS_RE.sub("", name)
        # A book has its title in a field of its own.
        title = plain_title(row.get("title") or row.get("booktitle"))
        works.append(Work(str(pmid), normalize_article_doi(doi), title, surname))
    return works


__all__ = ["Reference", "Work", "parse_reference_lists", "parse_works"]
