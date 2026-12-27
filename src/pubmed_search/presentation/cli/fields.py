"""``fields``: what each column of a record means, in the one place every ``--fields`` help refers to."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .options import DEFAULT_FIELDS, FIELDS, GREP_OPTIONAL_FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS
from .output import Output, chosen_columns, table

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
    "PubMed has not tagged it; rct|protocol? or rct|secondary_analysis? is a trial by its tag and reads as a protocol "
    "or design paper, or as a secondary, post hoc, subgroup or pooled analysis; secondary_analysis? alone is such an "
    "analysis of a trial without a tag. No mark does not prove a main report. Empty (null in jsonl) means no type known",
    "integrity": "the most serious of retracted, partially_retracted, expression_of_concern, corrected (has an erratum, "
    "still valid evidence, or an editor's note that PubMed files as one: notice_titles tells which), updated (no "
    "notice; another version exists: a newer one, or the article was republished); "
    "else notice_record (is itself a retraction, concern or erratum notice, not a study) or none_found: PubMed links "
    "no notice from the record. A few errata name their article by citation only and are not linked: check-refs looks for them",
    "citations": "NIH iCite's count, which has the paper itself where iCite lists it as citing itself; empty when it "
    "has none, as for the newest papers",
    "title": "title",
    "abstract": "abstract as plain text, each labelled section on its line in jsonl; a power is 10^6; "
    "the label UNLABELLED is left out, and so is PubMed's OtherAbstract (PIP's, for example, or one for lay "
    "readers or in another language), also when it is the only one, which --format text says",
    "doi": "DOI",
    "pmcid": "PubMed Central identifier, when the article is there",
    "authors": "surname and given names or initials, as PubMed has them, in order; a group by its name",
    "author_details": "every author in order with name, group (true for a group author), orcid and affiliations; in TSV "
    "as JSON. PubMed has the affiliation of the first author alone for most papers until 2013, and none for many older ones",
    "orcids": "the authors with an ORCID iD in PubMed, as NAME:ID; that others have none there says nothing about them",
    "pubtypes": "every publication type PubMed lists",
    "mesh": "MeSH headings, without subheadings and the mark of major topics; empty for a record PubMed has not indexed yet",
    "mesh_full": "MeSH headings with their subheadings, * before a major topic: Midwifery/economics/*methods; when "
    "--fields names it, --grep reads it in place of mesh",
    "substances": "substances with registry number and MeSH ID: Oxaliplatin [04ZR38536J; D000077150]; one without a "
    "number has the ID alone. The name can be a chemical or an older one, so look for the ID, which `mesh` gives. Then "
    "the other supplementary concepts: drug protocols, rare diseases, populations, organisms. Empty for a record PubMed "
    "has not indexed yet",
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
    "received": "day the journal received the manuscript; empty when the publisher did not tell PubMed",
    "accepted": "day the journal accepted it, likewise",
    "notice_pmid": "the notices behind integrity, whichever kind it names; empty when PubMed cites the notice "
    "without a PMID",
    "marks": "every notice with its PMID (retracted:N, corrected:N), or with PubMed's citation when it has no PMID, and "
    "the other versions: replaced_by:N, newer_version:N (the next one, which may be outdated itself; "
    "of a Cochrane review check-refs finds the newest), republished_in:N, republished_from:N, "
    "retracted_and_republished_in:N (its notice or its replacement: PubMed does not say); on a notice "
    "republished_article:N",
    "notices": "every notice with PubMed's citation of it, which has its date",
    "notice_dates": "day each notice entered PubMed (its crdt), as PMID:DATE; read only when asked for. For edat, "
    "epub_date or issue_date fetch the notice PMIDs, with +refers_to for the paper each is about",
    "notice_titles": "title of each notice that has a PMID, as PMID:TITLE; read only when asked for",
    "refers_to": "the article a comment or notice is about: comment_on:N, erratum_for:N, retraction_of:N, "
    "partial_retraction_of:N, expression_of_concern_for:N, update_of:N (this is the newer version); empty when PubMed links none, as for many letters",
    "rcr": "NIH iCite's relative citation ratio; 1 is the median of NIH-funded papers of field and year",
    "language": "language of the article",
    "registry": "trial registrations and other numbers of PubMed's databank list; with ? a trial number only title or "
    "abstract have, which may be another trial than the one reported",
    "grants": "the grants PubMed lists, each with id, acronym, agency and country as printed (one project can have "
    "several spellings); in TSV as JSON. Empty does not mean that the work had no funding",
    "match": "with --grep: the title, sentences, headings, types and keywords that match, behind the field they are in",
    "query": "with search --file: the name or number in front of the line, or the text of a line without one",
    "hits": "with search --file: records PubMed counts for that line with the filters",
    "cites": "citing: which of the given articles it cites. expand: how many included records it cites. "
    "fulltext --grep --fields +cites: the references of the passage, as 12:PMID with the number or name in the reference "
    "list, else its position there; 12 (doi ...) or 12 (no PMID) when the list has none; in a Cochrane review the name "
    "of the study with each of its reports. Only links of the article's XML count, and a range between two of them; "
    "1-4 (only the linked ones listed): look up the others of that range",
    "cited_by": "refs, shared: which of the given articles cite it. expand: how many included records cite it",
    "similar_to": "similar: which of the given articles it is similar to. expand: to how many included records",
    "first_author": "the first of authors",
    "last_author": "the last of authors, which may be a group; empty where PubMed keeps only part of the list, or may "
    "(10 authors in 1984 to 1995, 25 in 1996 to 1999)",
    "listed_by": "who lists the citation, or any of them when the row has several: pubmed, icite, or elink: "
    "only NCBI's ELink has it, it was not found by PMID or DOI in the citing paper's record, and is often a wrong match",
    "cited_in_set": "how many of the given papers cite it",
    "co_published": "other PMIDs of the same work, counted together",
    "versions": "the journal of each of those versions, with the given papers that cite it: PMID journal <- PMID,PMID",
    "merged_on": "what those versions have in common: title, year and leading authors",
    "near_identical": "references with nearly the same title, or versions of one Cochrane review, that count apart, "
    "each with the reason",
    "links": "expand: how many included records it is linked to by citation, in either direction, each counted once",
    "linked_to": "expand: which ones and how: cites:PMID, cited_by:PMID, similar_to:PMID",
    "score": "expand: how strongly it is tied to the included records; for the order only",
}


async def fields(args: argparse.Namespace, _searcher: LiteratureSearcher) -> Output:
    """One line per column, or per column named.

    It says whether the column is written by default, else the command it belongs to, and its meaning.
    """
    tied: dict[str, list[str]] = {"match": ["search", "fetch"], "query": ["search"], "hits": ["search"]}
    for group in (RELATION_FIELDS, OPTIONAL_FIELDS, {"fulltext": GREP_OPTIONAL_FIELDS}):
        for command, names in group.items():
            for name in names:
                tied.setdefault(name, []).append(command)
    asked = chosen_columns(",".join(args.names) or None, tuple(MEANINGS), tuple(MEANINGS))
    rows = [
        {
            "field": name,
            "written": "default" if name in DEFAULT_FIELDS else "--fields" if name in FIELDS else " ".join(tied[name]),
            "meaning": MEANINGS[name],
        }
        for name in asked
    ]
    return Output(table(["field", "written", "meaning"], rows, args.format), f"{len(rows)} columns")


__all__ = ["MEANINGS", "fields"]
