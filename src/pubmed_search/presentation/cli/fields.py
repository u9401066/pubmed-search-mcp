"""``fields``: what each column of a record means, in the one place every ``--fields`` help refers to."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .options import DEFAULT_FIELDS, FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS
from .output import Output, table

if TYPE_CHECKING:
    import argparse

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: One entry per column of a record or of its tie to what was asked for.
MEANINGS = {
    "pmid": "PubMed identifier; empty in a row that stands for a query of which there is no record to show: it found "
    "nothing (hits 0), its records did not pass --grep or --date issue, or it was not run (hits empty)",
    "year": "year of the issue, as PubMed prints it. An issue over two years has its first; an article without an "
    "issue the year of its electronic publication; a book chapter the year PubMed has for the chapter, else the book's. "
    "--since and --until also match the electronic year (epub_year): search --date issue goes by this column",
    "journal": "abbreviated title; 'book: TITLE' for a chapter, 'book' for a whole book",
    "type": "study design from PubMed's publication types and MeSH. ? means read from title or abstract because "
    "PubMed has not tagged it; rct|protocol? or rct|secondary_analysis? is tagged as a trial and reads as a protocol "
    "or design paper, or as a secondary or post hoc analysis; empty (null in jsonl) means no type known",
    "integrity": "the most serious of retracted, partially_retracted, expression_of_concern, corrected (has an erratum, "
    "still valid evidence), updated (no notice; another version exists: a newer one, or the article was republished); "
    "else notice_record (is itself a retraction, concern or erratum notice, not a study) or none_found",
    "citations": "NIH iCite's count; empty when it has none, as for the newest papers",
    "title": "title",
    "abstract": "abstract as plain text, each labelled section on its line in jsonl; a power is 10^6; "
    "the label UNLABELLED and a second abstract (OtherAbstract) are left out",
    "doi": "DOI",
    "pmcid": "PubMed Central identifier, when the article is there",
    "authors": "surname and initials, in order",
    "pubtypes": "every publication type PubMed lists",
    "mesh": "MeSH headings; empty for a record PubMed has not indexed yet",
    "keywords": "the authors' keywords",
    "volume": "volume",
    "issue": "issue",
    "pages": "pages, or the article number",
    "epub_year": "year of epub_date",
    "epub_date": "day of the electronic publication (ArticleDate, DEP); empty when PubMed gives none",
    "issue_date": "date of the issue (PubDate, DP), as exact as PubMed has it: 2020-09-10, 2022-02, 2011 Sep-Oct; "
    "of an article without an issue the electronic date, of a book empty",
    "crdt": "day the record entered PubMed (CRDT, entrez in the history): what a search on an earlier day could not find. Not so for a book or "
    "chapter: it has the day of the last revision (StatPearls, GeneReviews) or the date of publication, and when it "
    "was first there is unknown",
    "edat": "PubMed's entry date (EDAT, [edat]); set to the publication date when an older article was added late, "
    "so crdt tells when it became findable. For a book or chapter the same as crdt",
    "notice_pmid": "the notices behind integrity, whichever kind it names; empty when PubMed cites the notice "
    "without a PMID",
    "marks": "every notice with its PMID (retracted:N, corrected:N), or with PubMed's citation when it has no PMID, and "
    "the other versions: replaced_by:N, newer_version:N, republished_in:N, republished_from:N, "
    "retracted_and_republished_in:N (its notice or its replacement: PubMed does not say); on a notice "
    "republished_article:N",
    "notices": "every notice with PubMed's citation of it, which has its date",
    "notice_dates": "day each notice entered PubMed (its crdt), as PMID:DATE; read only when asked for",
    "refers_to": "the article a comment or notice is about: comment_on:N, erratum_for:N, retraction_of:N, "
    "partial_retraction_of:N, expression_of_concern_for:N, update_of:N (this is the newer version); empty when PubMed links none, as for many letters",
    "rcr": "NIH iCite's relative citation ratio; 1 is the median of NIH-funded papers of field and year",
    "language": "language of the article",
    "registry": "trial registrations and other numbers of PubMed's databank list; with ? a trial number only title or "
    "abstract have, which may be another trial than the one reported",
    "match": "with --grep: the title, sentences, headings, types and keywords that match, behind the field they are in",
    "query": "with search --file: the name of the line, or its text",
    "hits": "with search --file: records PubMed counts for that line with the filters",
    "cites": "citing: which of the given articles it cites. expand: how many included records it cites",
    "cited_by": "refs, shared: which of the given articles cite it. expand: how many included records cite it",
    "similar_to": "similar: which of the given articles it is similar to. expand: to how many included records",
    "listed_by": "who lists the citation, or any of them when the row has several: pubmed, icite, or elink: "
    "only NCBI's ELink has it, it was not found by PMID or DOI in the citing paper's record, and is often a wrong match",
    "cited_in_set": "how many of the given papers cite it",
    "co_published": "other PMIDs of the same work, counted together",
    "versions": "the journal of each of those versions, with the given papers that cite it: PMID journal <- PMID,PMID",
    "merged_on": "what those versions have in common: title, year and leading authors",
    "near_identical": "references with nearly the same title that count apart, each with the reason",
    "links": "expand: how many included records it is linked to by citation, in either direction, each counted once",
    "linked_to": "expand: which ones and how: cites:PMID, cited_by:PMID, similar_to:PMID",
    "score": "expand: how strongly it is tied to the included records; for the order only",
}


async def fields(args: argparse.Namespace, _searcher: LiteratureSearcher) -> Output:
    """One line per column: whether it is written by default, else the command it belongs to, and its meaning."""
    tied: dict[str, list[str]] = {"match": ["search", "fetch"], "query": ["search"], "hits": ["search"]}
    for group in (RELATION_FIELDS, OPTIONAL_FIELDS):
        for command, names in group.items():
            for name in names:
                tied.setdefault(name, []).append(command)
    rows = [
        {
            "field": name,
            "written": "default" if name in DEFAULT_FIELDS else "--fields" if name in FIELDS else " ".join(tied[name]),
            "meaning": meaning,
        }
        for name, meaning in MEANINGS.items()
    ]
    return Output(table(["field", "written", "meaning"], rows, args.format), f"{len(rows)} columns")


__all__ = ["MEANINGS", "fields"]
