"""PubMed as the citation authority: merged records, author names, books, queries and PICO.

Provider fixtures are trimmed live responses of 2026-12-23. PubMed XML goes
through ``Bio.Entrez`` and the real parser.
"""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from datetime import date
from itertools import permutations
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch
from xml.sax.saxutils import escape

import pytest
from Bio import Entrez

from pubmed_search.application.export.formats import export_bibtex, export_medline, export_ris
from pubmed_search.application.export.notes import export_csl_json
from pubmed_search.application.pipeline.run_recorder import _article_record
from pubmed_search.application.search.query_analyzer import QueryAnalyzer
from pubmed_search.application.search.query_materials import build_fallback_query_materials, topic_terms
from pubmed_search.application.search.result_aggregator import ResultAggregator
from pubmed_search.domain.entities.article import (
    ArticleType,
    Author,
    OpenAccessStatus,
    SourceMetadata,
    UnifiedArticle,
)
from pubmed_search.domain.services.article_mapper import (
    article_from_crossref,
    article_from_europe_pmc,
    article_from_openalex,
    article_from_pubmed,
)
from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import NCBIInfrastructureError
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator

if TYPE_CHECKING:
    from collections.abc import Iterator

_HEADER = (
    '<?xml version="1.0" ?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
    '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">\n'
)

COCHRANE_2025 = """<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">39812173</PMID>
<Article PubModel="Electronic"><Journal><ISSN IssnType="Electronic">1469-493X</ISSN>
<JournalIssue CitedMedium="Internet"><Volume>1</Volume><Issue>1</Issue>
<PubDate><Year>2025</Year><Month>Jan</Month><Day>15</Day></PubDate></JournalIssue>
<Title>The Cochrane database of systematic reviews</Title>
<ISOAbbreviation>Cochrane Database Syst Rev</ISOAbbreviation></Journal>
<ArticleTitle>Tranexamic acid for preventing postpartum haemorrhage after vaginal birth.</ArticleTitle>
<Pagination><StartPage>CD007872</StartPage><MedlinePgn>CD007872</MedlinePgn></Pagination>
<Abstract><AbstractText>Current evidence does not show a benefit of TXA for blood loss outcomes.</AbstractText></Abstract>
<AuthorList CompleteYN="Y">
<Author ValidYN="Y"><LastName>Rohwer</LastName><ForeName>Christa</ForeName><Initials>C</Initials></Author>
<Author ValidYN="Y"><LastName>Hofmeyr</LastName><ForeName>G Justus</ForeName><Initials>GJ</Initials></Author>
</AuthorList><Language>eng</Language><PublicationTypeList>
<PublicationType UI="D016428">Journal Article</PublicationType>
<PublicationType UI="D017418">Meta-Analysis</PublicationType>
<PublicationType UI="D000078182">Systematic Review</PublicationType></PublicationTypeList></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">39812173</ArticleId>
<ArticleId IdType="doi">10.1002/14651858.CD007872.pub4</ArticleId></ArticleIdList></PubmedData></PubmedArticle>"""

# OpenAlex W1823910575 carries the 2025 DOI and PMID on the 2015 version.
OPENALEX_2015: dict[str, Any] = {
    "id": "https://openalex.org/W1823910575",
    "doi": "https://doi.org/10.1002/14651858.cd007872.pub4",
    "ids": {
        "openalex": "https://openalex.org/W1823910575",
        "doi": "https://doi.org/10.1002/14651858.cd007872.pub4",
        "pmid": "https://pubmed.ncbi.nlm.nih.gov/39812173",
        "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/12043208",
    },
    "title": "Tranexamic acid for preventing postpartum haemorrhage",
    "type": "review",
    "publication_year": 2015,
    "publication_date": "2015-06-16",
    "primary_location": {
        "source": {
            "id": "https://openalex.org/S4210172715",
            "display_name": "Cochrane Database of Systematic Reviews",
            "type": "journal",
        },
        "raw_type": "journal-article",
    },
    "biblio": {"volume": "2025", "issue": "1", "first_page": "CD007872", "last_page": "CD007872"},
    "open_access": {"is_oa": True, "oa_status": "bronze", "oa_url": "https://example.org/cd007872.pdf"},
    "authorships": [
        {"author": {"display_name": "Christa Rohwer", "orcid": "https://orcid.org/0000-0002-6365-3493"}},
        {"author": {"display_name": "G. Justus Hofmeyr", "orcid": "https://orcid.org/0000-0002-3080-1007"}},
    ],
    "abstract_inverted_index": {"TA": [0], "decreases": [1], "postpartum": [2], "blood": [3], "loss.": [4]},
    "cited_by_count": 175,
}

CROSSREF_2025: dict[str, Any] = {
    "DOI": "10.1002/14651858.cd007872.pub4",
    "type": "journal-article",
    "title": ["Tranexamic acid for preventing postpartum haemorrhage after vaginal birth"],
    "container-title": ["Cochrane Database of Systematic Reviews"],
    "short-container-title": ["Cochrane Database of Systematic Reviews"],
    "author": [{"given": "Christa", "family": "Rohwer"}, {"given": "G Justus", "family": "Hofmeyr"}],
    "published": {"date-parts": [[2025, 1, 16]]},
    "volume": "2025",
}

CHAPTER = """<PubmedBookArticle><BookDocument><PMID Version="1">25577942</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK268647</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>University of Washington, Seattle</PublisherName>
<PublisherLocation>Seattle (WA)</PublisherLocation></Publisher>
<BookTitle book="gene">GeneReviews<sup>&#xae;</sup></BookTitle><PubDate><Year>1993</Year></PubDate>
<AuthorList Type="editors" CompleteYN="Y"><Author ValidYN="Y"><LastName>Adam</LastName>
<ForeName>Margaret P</ForeName><Initials>MP</Initials></Author></AuthorList><Medium>Internet</Medium></Book>
<ArticleTitle book="gene" part="als-ftd"><i>C9orf72</i> Frontotemporal Dementia and/or Amyotrophic Lateral Sclerosis\
</ArticleTitle><Language>eng</Language>
<AuthorList Type="authors" CompleteYN="Y">
<Author ValidYN="Y"><LastName>Gossye</LastName><ForeName>Helena</ForeName><Initials>H</Initials></Author>
<Author ValidYN="Y"><LastName>van der Zee</LastName><ForeName>Julie</ForeName><Initials>J</Initials></Author>
</AuthorList><PublicationType UI="D016454">Review</PublicationType>
<ContributionDate><Year>2015</Year><Month>1</Month><Day>8</Day></ContributionDate></BookDocument></PubmedBookArticle>"""

BOOK_WITH_AUTHORS = """<PubmedBookArticle><BookDocument><PMID Version="1">33074631</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK563020</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>Johns Hopkins University</PublisherName>
<PublisherLocation>Baltimore (MD)</PublisherLocation></Publisher>
<BookTitle book="nycgacute">Diagnosis and Management of Acute HIV Infection</BookTitle>
<PubDate><Year>2026</Year><Month>12</Month></PubDate>
<AuthorList Type="authors" CompleteYN="Y">
<Author ValidYN="Y"><LastName>Shah</LastName><ForeName>Sanjiv S.</ForeName><Initials>SS</Initials></Author>
<Author ValidYN="Y"><LastName>Vail</LastName><ForeName>Rona M.</ForeName><Initials>RM</Initials></Author></AuthorList>
<Medium>Internet</Medium></Book><Language>eng</Language>
<PublicationType UI="D016454">Review</PublicationType></BookDocument></PubmedBookArticle>"""

BOOK_WITH_EDITORS_ONLY = (
    BOOK_WITH_AUTHORS.replace("33074631", "20301295").replace("NBK563020", "NBK1116").replace('"authors"', '"editors"')
)

GROUP_AUTHORED_BOOK = """<PubmedBookArticle><BookDocument><PMID Version="1">40393408</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK614692</ArticleId>
<ArticleId IdType="doi">10.17226/28582</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>National Academies Press (US)</PublisherName></Publisher>
<BookTitle book="nap28582">Review of Evidence on Alcohol and Health</BookTitle>
<PubDate><Year>2025</Year><Month>04</Month></PubDate><AuthorList Type="authors" CompleteYN="Y"><Author ValidYN="Y">
<CollectiveName>Committee on Review of Evidence on Alcohol and Health</CollectiveName></Author></AuthorList></Book>
<Language>eng</Language><PublicationType UI="D016454">Review</PublicationType></BookDocument></PubmedBookArticle>"""


def _rows(*records: str, pmids: list[str]) -> list[dict[str, Any]]:
    parsed: Any = Entrez.read(io.BytesIO(f"{_HEADER}<PubmedArticleSet>{''.join(records)}</PubmedArticleSet>".encode()))
    return LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(parsed, expected_pmids=pmids)


def _cochrane() -> UnifiedArticle:
    return article_from_pubmed(_rows(COCHRANE_2025, pmids=["39812173"])[0])


# --- merged records -------------------------------------------------------------


def test_merged_record_cites_pubmed_whatever_the_source_order() -> None:
    expected = _cochrane()
    records = (_cochrane, lambda: article_from_openalex(OPENALEX_2015), lambda: article_from_crossref(CROSSREF_2025))
    for order in permutations(records):
        [merged], _stats = ResultAggregator().aggregate([[build()] for build in order])

        assert merged.article_type == ArticleType.META_ANALYSIS
        assert merged.title == "Tranexamic acid for preventing postpartum haemorrhage after vaginal birth."
        assert (merged.year, merged.publication_date) == (2025, date(2025, 1, 15))
        assert merged.abstract == "Current evidence does not show a benefit of TXA for blood loss outcomes."
        assert merged.journal == "The Cochrane database of systematic reviews"
        assert merged.cite_vancouver().casefold() == expected.cite_vancouver().casefold()
        assert [author.display_name for author in merged.authors] == ["Rohwer Christa", "Hofmeyr G Justus"]
        assert {source.source for source in merged.sources} == {"pubmed", "openalex", "crossref"}


def test_pubmed_citation_does_not_change_provenance_open_access_or_metrics() -> None:
    openalex, pubmed = article_from_openalex(OPENALEX_2015), _cochrane()
    links = [link.url for link in openalex.oa_links]

    openalex.merge_from(pubmed)

    assert openalex.primary_source == "openalex"
    assert openalex.oa_status == OpenAccessStatus.BRONZE
    assert [link.url for link in openalex.oa_links] == links
    assert openalex.citation_metrics is not None
    assert openalex.citation_metrics.citation_count == 175
    assert [author.orcid for author in openalex.authors] == [
        "https://orcid.org/0000-0002-6365-3493",
        "https://orcid.org/0000-0002-3080-1007",
    ]
    assert all(author.orcid is None for author in pubmed.authors)  # the merged-in record is not modified


@pytest.mark.parametrize(
    ("pubmed", "provider", "expected"),
    [
        # Same people in another order; accents, initials and middle names differ between sources.
        ([("Smith", "Alice"), ("Smith", "Bob")], [("Bob Smith", "b"), ("Alice Smith", "a")], ["a", "b"]),
        ([("Müller", "J P"), ("de la Cruz", "Ana M")], [("Jean P. Muller", "j"), ("Ana de la Cruz", "c")], ["j", "c"]),
        # Different people: a similar surname, another given name.
        ([("Chen", "Wei")], [("Wei Cheng", "x")], [None]),
        ([("Smith", "Alice")], [("Bob Smith", "x")], [None]),
        # Two people who fit equally well.
        ([("Wang", "Y"), ("Li", "Na")], [("Yan Wang", "x"), ("Yu Wang", "y")], [None, None]),
        ([("Wang", "Y"), ("Wang", "Yan")], [("Yan Wang", "x"), ("Na Li", "y")], [None, None]),
    ],
)
def test_orcids_are_only_copied_to_the_same_person(
    pubmed: list[tuple[str, str]], provider: list[tuple[str, str]], expected: list[str | None]
) -> None:
    merged = UnifiedArticle(
        title="T", primary_source="openalex", authors=[Author(full_name=name, orcid=orcid) for name, orcid in provider]
    )

    merged.merge_from(
        UnifiedArticle(
            title="T",
            primary_source="pubmed",
            authors=[Author(family_name=family, given_name=given) for family, given in pubmed],
            sources=[SourceMetadata(source="pubmed")],
        )
    )

    assert [author.orcid for author in merged.authors] == expected


def test_fields_pubmed_does_not_have_are_still_filled() -> None:
    row = {**_rows(COCHRANE_2025, pmids=["39812173"])[0], "publication_types": [], "volume": "", "authors": []}
    row = {**row, "title": "[Not Available].", "abstract": "", "pub_date": "2025/Jan", "authors_full": []}
    pubmed = article_from_pubmed(row)

    from_openalex = article_from_openalex(OPENALEX_2015)
    from_openalex.merge_from(pubmed)

    assert from_openalex.title == "Tranexamic acid for preventing postpartum haemorrhage"
    assert from_openalex.abstract == "TA decreases postpartum blood loss."
    assert from_openalex.article_type == ArticleType.REVIEW
    assert from_openalex.volume == "2025"
    assert from_openalex.author_string == "Christa Rohwer, G. Justus Hofmeyr"
    # 2015-06-16 is the date of the earlier version, so no exact date is known.
    assert (from_openalex.year, from_openalex.publication_date) == (2025, None)
    pubmed.merge_from(article_from_openalex(OPENALEX_2015))
    assert (pubmed.year, pubmed.publication_date) == (2025, None)


def test_merging_without_a_pubmed_record_keeps_the_first_citation() -> None:
    openalex = article_from_openalex(OPENALEX_2015)
    openalex.merge_from(article_from_crossref(CROSSREF_2025))

    assert (openalex.year, openalex.article_type) == (2015, ArticleType.REVIEW)
    assert openalex.title == "Tranexamic acid for preventing postpartum haemorrhage"


# --- author names ---------------------------------------------------------------


def test_citations_use_one_author_form_across_sources() -> None:
    pubmed = _cochrane()
    crossref = article_from_crossref(CROSSREF_2025)
    europe_pmc = article_from_europe_pmc({"pmid": "1", "title": "T", "authors": ["Rohwer C", "Hofmeyr GJ"]})

    assert pubmed.author_string == crossref.author_string == europe_pmc.author_string == "Rohwer C, Hofmeyr GJ"
    assert pubmed.cite_apa().startswith("Rohwer, C., & Hofmeyr, G. J. (2025).")
    # Fields other code reads keep the PubMed string.
    assert pubmed.authors[0].display_name == "Rohwer Christa"
    assert pubmed.to_dict()["authors"][0]["name"] == "Rohwer Christa"


def test_pubmed_group_initials_only_and_unaligned_authors() -> None:
    data = {
        "pmid": "1",
        "title": "T",
        "authors": ["RECOVERY Collaborative Group", "Page", "Dupont Jean-Pierre"],
        "authors_full": [
            {"collective_name": "RECOVERY Collaborative Group"},
            {"last_name": "Page", "fore_name": "", "initials": "MJ"},
            {"last_name": "Dupont", "fore_name": "Jean-Pierre", "initials": "JP"},
        ],
    }

    assert article_from_pubmed(data).author_string == "RECOVERY Collaborative Group, Page MJ, Dupont JP"
    unaligned = article_from_pubmed({**data, "authors_full": data["authors_full"][:1]})
    assert unaligned.author_string == "RECOVERY Collaborative Group, Page, Dupont Jean-Pierre"


def test_run_records_name_the_surname_of_non_pubmed_authors() -> None:
    article = article_from_crossref({**CROSSREF_2025, "author": [{"given": "Julie", "family": "van der Zee"}]})
    article.authors.append(Author(full_name="Chunyan Zhou"))

    row = _article_record(article)

    assert row["authors"] == ["van der Zee Julie", "Chunyan Zhou"]
    assert "AU  - van der Zee, Julie\n" in export_ris([row])


# --- books ----------------------------------------------------------------------


def test_whole_books_take_their_authors_from_the_book() -> None:
    book, edited = _rows(BOOK_WITH_AUTHORS, BOOK_WITH_EDITORS_ONLY, pmids=["33074631", "20301295"])

    assert book["authors"] == ["Shah Sanjiv S.", "Vail Rona M."]
    assert book["publisher"] == "Johns Hopkins University"
    assert edited["authors"] == []  # editors are never authors
    # The title is not repeated as the journal of the book.
    assert article_from_pubmed(book).cite_vancouver() == (
        "Shah SS, Vail RM. Diagnosis and Management of Acute HIV Infection. 2026."
    )


def test_local_exports_write_chapters_and_books_as_such() -> None:
    chapter, book, article = _rows(
        CHAPTER, BOOK_WITH_AUTHORS, COCHRANE_2025, pmids=["25577942", "33074631", "39812173"]
    )

    chapter_ris, book_ris, article_ris = (export_ris([row]).splitlines() for row in (chapter, book, article))
    assert chapter_ris[0] == "TY  - CHAP"
    assert {"T2  - GeneReviews", "BT  - GeneReviews", "PB  - University of Washington, Seattle"} <= set(chapter_ris)
    assert "AU  - van der Zee, Julie" in chapter_ris
    assert book_ris[0] == "TY  - BOOK"
    assert article_ris[0] == "TY  - JOUR"
    assert "JA  - Cochrane Database Syst Rev" in article_ris
    assert not any(line.startswith(("JO", "JF", "JA", "J2")) for line in chapter_ris + book_ris)
    assert not any(line.startswith(("T2", "BT")) for line in book_ris)

    chapter_bib, book_bib, article_bib = (export_bibtex([row]) for row in (chapter, book, article))
    assert chapter_bib.startswith("@incollection{Gossye2015_25577942,")
    assert "booktitle = {GeneReviews}" in chapter_bib
    assert "author = {Gossye, Helena and van der Zee, Julie}" in chapter_bib
    assert book_bib.startswith("@book{Shah2026_33074631,")
    assert "publisher = {Johns Hopkins University}" in book_bib
    assert "journal" not in chapter_bib + book_bib
    assert "booktitle" not in book_bib
    assert article_bib.startswith("@article{Rohwer2025_39812173,")

    chapter_csl, book_csl, article_csl = json.loads(export_csl_json([chapter, book, article]))
    assert (chapter_csl["type"], chapter_csl["container-title"]) == ("chapter", "GeneReviews")
    assert (book_csl["type"], book_csl.get("container-title")) == ("book", None)
    assert article_csl["type"] == "article-journal"

    medline = export_medline([chapter, book])
    assert medline.count("BTI - ") == 2
    assert "JT  - " not in medline
    assert medline.count("TI  - ") == 1  # a whole book has only a book title


def test_group_authors_are_not_exported_as_persons() -> None:
    row = _rows(GROUP_AUTHORED_BOOK, pmids=["40393408"])[0]
    group = "Committee on Review of Evidence on Alcohol and Health"

    assert f"AU  - {group}\n" in export_ris([row])
    assert f"author = {{{{{group}}}}}" in export_bibtex([row])
    assert json.loads(export_csl_json([row]))[0]["author"] == [{"literal": group}]


GROUP_AMONG_AUTHORS = """<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">39461793</PMID>
<Article PubModel="Print-Electronic"><Journal><JournalIssue CitedMedium="Internet"><Volume>404</Volume>
<Issue>10463</Issue><PubDate><Year>2024</Year><Month>Oct</Month><Day>26</Day></PubDate></JournalIssue>
<Title>Lancet (London, England)</Title><ISOAbbreviation>Lancet</ISOAbbreviation></Journal>
<ArticleTitle>Tranexamic acid for postpartum bleeding.</ArticleTitle><AuthorList CompleteYN="Y">
<Author ValidYN="Y"><LastName>Ker</LastName><ForeName>Katharine</ForeName><Initials>K</Initials></Author>
<Author ValidYN="Y"><CollectiveName>Anti-fibrinolytics Trialists Collaborators Obstetric Group</CollectiveName></Author>
</AuthorList><Language>eng</Language><PublicationTypeList>
<PublicationType UI="D016428">Journal Article</PublicationType></PublicationTypeList></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">39461793</ArticleId></ArticleIdList></PubmedData></PubmedArticle>"""


def test_run_records_export_group_authors_as_groups() -> None:
    [row] = _rows(GROUP_AMONG_AUTHORS, pmids=["39461793"])
    group = "Anti-fibrinolytics Trialists Collaborators Obstetric Group"

    record = _article_record(article_from_pubmed(row))

    assert json.loads(export_csl_json([record]))[0]["author"] == [
        {"family": "Ker", "given": "Katharine"},
        {"literal": group},
    ]
    assert f"AU  - {group}\n" in export_ris([record])
    assert f"author = {{Ker, Katharine and {{{group}}}}}" in export_bibtex([record])


def test_run_records_keep_authors_whose_surname_is_unknown() -> None:
    article = article_from_crossref(CROSSREF_2025)
    article.authors.append(Author(full_name="WOMAN Trial Collaborators"))

    [item] = json.loads(export_csl_json([_article_record(article)]))

    assert [author.get("family") for author in item["author"]] == ["Rohwer", "Hofmeyr", None]
    assert item["author"][-1] == {"literal": "WOMAN Trial Collaborators"}


def test_run_records_export_books_like_the_provider_row() -> None:
    rows = _rows(CHAPTER, BOOK_WITH_AUTHORS, pmids=["25577942", "33074631"])
    records = [_article_record(article_from_pubmed(row)) for row in rows]

    for export in (export_ris, export_bibtex, export_medline, export_csl_json):
        assert export(records) == export(rows)


def test_run_records_prefer_the_merged_article_to_the_pubmed_row() -> None:
    row = {**_rows(COCHRANE_2025, pmids=["39812173"])[0], "title": "[Not Available].", "doi": ""}
    article = article_from_openalex(OPENALEX_2015)
    article.merge_from(article_from_pubmed(row))

    record = _article_record(article)

    assert record["title"] == "Tranexamic acid for preventing postpartum haemorrhage"
    assert record["doi"].casefold() == "10.1002/14651858.cd007872.pub4"
    assert (record["metadata_source"], record["year"]) == ("openalex", "2025")
    # The row of another record is not mixed in.
    article.pmid = "1"
    assert "journal_abbrev" not in _article_record(article)


# --- query suggestions ----------------------------------------------------------


@pytest.mark.parametrize(
    ("topic", "terms"),
    [
        ("hepatitis A vaccine", ['"hepatitis A"', "vaccine"]),
        ("influenza A virus pneumonia", ['"influenza A"', "virus", "pneumonia"]),
        ("type A aortic dissection", ['"type A"', "aortic", "dissection"]),
        ("vitamin A", ['"vitamin A"']),
        ("type I interferon", ['"type I"', "interferon"]),
        ("ALL relapse blinatumomab", ['"ALL relapse"', "blinatumomab"]),
        ("childhood ALL relapse", ['"childhood ALL"', "relapse"]),
        ("relapse of ALL", None),  # PubMed cannot search the bare acronym
        ("TREATMENT OF SEPSIS", ["TREATMENT", "SEPSIS"]),
        ("treatment with a statin", ["treatment", "statin"]),
        ("cyclosporin A nephrotoxicity", ['"cyclosporin A"', "nephrotoxicity"]),
        # A subtitle starts with an article.
        (
            "Remimazolam for procedural sedation: A systematic review",
            ["Remimazolam", "procedural", "sedation", "systematic", "review"],
        ),
        ("Procedural Sedation - A Meta-Analysis", ["Procedural", "Sedation", "Meta-Analysis"]),
        ("Procedural sedation\N{EM DASH} A review", ["Procedural", "sedation", "review"]),
        # An article after a content word looks like the letter of a name, so the topic is not split.
        ("is obesity a risk factor for asthma", None),
        ("IS OBESITY A RISK FACTOR", None),
        ("outcomes following a stroke", None),
        ("Outcomes Following A Stroke", None),
        ("is hepatitis a risk factor for liver cancer", None),
        ("Is obesity a risk factor for hepatitis A infection", None),
        ("Remimazolam for Sedation A Meta-Analysis", None),
        ("hepatitis a vaccine", None),
        ("coenzyme a", None),
        ("botulinum toxin a, dysport", None),
        ("troponin i elevation", None),
        ("VITAMIN A DEFICIENCY", None),
        ("hepatitis B vs. A", None),
        ("vitamin E and A deficiency", None),
        ("vancomycin + piperacillin", ["vancomycin", "piperacillin"]),
        ("remimazolam delirium & elderly", ["remimazolam", "delirium", "elderly"]),
        ("+", None),
    ],
)
def test_topic_terms_keep_stopwords_that_name_the_topic(topic: str, terms: list[str] | None) -> None:
    assert topic_terms(topic) == terms


def test_fallback_queries_keep_the_hepatitis_type() -> None:
    materials = build_fallback_query_materials(
        "hepatitis A vaccine", strategy="focused", include_suggestions=True, fallback_reason="test"
    )

    assert [item["query"] for item in materials["suggested_queries"]][:3] == [
        '"hepatitis A"[ti] AND vaccine[ti]',
        '"hepatitis A"[tiab] AND vaccine[tiab]',
        '("hepatitis a" AND vaccine)',
    ]


def test_fallback_queries_quote_numbers() -> None:
    materials = build_fallback_query_materials(
        "type 2 diabetes metformin", strategy="focused", include_suggestions=True, fallback_reason="test"
    )

    assert materials["suggested_queries"][2]["query"] == '(type AND "2" AND diabetes AND metformin)'


#: Titles and abstracts in PubMed with each word, live 2026-12-24. A word not listed is as common as any real word.
_PUBMED_HITS = {
    "crispr": 67708,
    "crisp": 1992,
    "crispri": 3000,
    "ozempic": 320,
    "oze mpic": 0,
    "tirzepatide": 2986,
    "irzepatide": 1,
    "rehydration": 11148,
    "dehydration": 43879,
    "treatment": 5_000_000,
    "reatment": 100,
    "hearttransplant": 227,
    "heart transplant": 15194,
    "arterybypass": 18,
    "artery bypass": 55790,
    "kemotherapy": 0,
    "chemotherapy": 542993,
    "tyroid": 27,
    "hyroid": 40,
}
_TYPOS = {
    "vacine", "sedaton", "hepatits", "deficency", "inhibitr", "disese", "diseese", "dementa", "depresion", "retinopaty",
    "pneumona", "sepssis", "phsyiotherapy", "readmision", "metformn", "diarea",
}  # fmt: skip


async def _pubmed_count(_self: SearchStrategyGenerator, query: str) -> dict[str, int]:
    word = query.removesuffix("[tiab]").strip('"')
    return {"count": _PUBMED_HITS.get(word, 5 if word in _TYPOS else 50_000)}


@contextmanager
def _espell_returning(topic: str, corrected: str) -> Iterator[None]:
    body = (
        '<?xml version="1.0"?><!DOCTYPE eSpellResult PUBLIC "-//NLM//DTD eSpellResult, 23 November 2004//EN" '
        '"https://www.ncbi.nlm.nih.gov/entrez/query/DTD/eSpell.dtd"><eSpellResult><Database>pubmed</Database>'
        f"<Query>{escape(topic)}</Query><CorrectedQuery>{corrected}</CorrectedQuery><SpelledQuery/><ERROR/>"
        "</eSpellResult>"
    )
    parsed = Entrez.read(io.BytesIO(body.encode()))
    with (
        patch("pubmed_search.infrastructure.ncbi.strategy.Entrez.espell", return_value=MagicMock()),
        patch("pubmed_search.infrastructure.ncbi.strategy.Entrez.read", return_value=parsed),
        patch.object(SearchStrategyGenerator, "analyze_query", _pubmed_count),
    ):
        yield


@pytest.mark.parametrize(
    ("topic", "returned", "expected"),
    [
        # ESpell returns every query in lower case without punctuation, corrected or not.
        ("Childhood ALL relapse", "childhood all relapse", ("Childhood ALL relapse", False)),
        ("heart AND lung transplant", "heart and lung transplant", ("heart AND lung transplant", False)),
        ("hepatitis A vacine", "hepatitis a vaccine", ("hepatitis A vaccine", True)),
        (
            "Is obesity a risk factor for hepatitis A infection",
            "is obesity a risk factor for hepatitis a infection",
            ("Is obesity a risk factor for hepatitis A infection", False),
        ),
        (
            "Remimazolam for Procedural Sedaton: A systematic review",
            "remimazolam for procedural sedation a systematic review",
            ("Remimazolam for Procedural Sedation: A systematic review", True),
        ),
        # Live 2026-12-24: numbers are dropped, and names are "corrected" into others.
        (
            "IL-6 / TNF-α in COVID-19, vitamin D & hepatits B",
            "il tnf in covid vitamin d hepatitis b",
            ("IL-6 / TNF-α in COVID-19, vitamin D & hepatitis B", True),
        ),
        (
            "vitamins E, A, and D deficency",
            "vitamins e a and c deficiency",
            ("vitamins E, A, and D deficiency", True),
        ),
        (
            "HbA1c in SGLT2 inhibitr trials",
            "hbalc in sgly inhibitor trials",
            ("HbA1c in SGLT2 inhibitor trials", True),
        ),
        ("Ménière's disese", "mire s disease", ("Ménière's disease", True)),
        (
            'asthma[tiab] AND "hart failure"[ti]',
            "asthma at af and heart failureiti",
            ('asthma[tiab] AND "hart failure"[ti]', False),
        ),
        # A typo next to a word that ESpell split or joined.
        (
            "Alzheimers diseese and dementa",
            "alzheimer s disease and dementia",
            ("Alzheimers disease and dementia", True),
        ),
        (
            "breastfeeding & post partum depresion",
            "breastfeeding postpartum depression",
            ("breastfeeding & post partum depression", True),
        ),
        ("bevacizumab: is it safe?", "bevacizumabs it safe", ("bevacizumab: is it safe?", False)),
        # Two words written as one.
        (
            "coronary arterybypass graft surgery outcomes",
            "coronary artery bypass graft surgery outcomes",
            ("coronary artery bypass graft surgery outcomes", True),
        ),
        ("hearttransplant rejection", "heart transplant rejection", ("heart transplant rejection", True)),
        ("SEDATON WITH REMIMAZOLAM", "sedat n with remimazolam", ("SEDATON WITH REMIMAZOLAM", False)),
        # A topic all in capitals.
        ("DIABETIC RETINOPATY SCREENING", "diabetic retinopathy screening", ("DIABETIC RETINOPATHY SCREENING", True)),
        (
            "VENTILATOR ASSOCIATED PNEUMONA",
            "ventilator associated pneumonia",
            ("VENTILATOR ASSOCIATED PNEUMONIA", True),
        ),
        ("STAGE IIIB NSCLC TREATMENT", "tage iii nsclc treatment", ("STAGE IIIB NSCLC TREATMENT", False)),
        ("CRISPR SCREENING CANCER", "crispri screening cancer", ("CRISPR SCREENING CANCER", False)),
        # A quoted phrase stays, the words around it do not have to.
        ('"heart failure" readmision', "heart failure readmission", ('"heart failure" readmission', True)),
        ('"hart failure" metformn', "heart failure metformin", ('"hart failure" metformin', True)),
        # ESpell loses first letters, and offers rarer words than the one typed.
        ("crispr gene therapy", "crisp gene therapy", ("crispr gene therapy", False)),
        ("ozempic side effects", "oze mpic side effects", ("ozempic side effects", False)),
        ("tyroid cancer", "hyroid cancer", ("tyroid cancer", False)),
        ("adjuvant kemotherapy", "adjuvant chemotherapy", ("adjuvant chemotherapy", True)),
        ("TREATMENT OF SEPSSIS", "reatment of sepsis", ("TREATMENT OF SEPSIS", True)),
        ("tirzepatide weight loss", "irzepatide weight loss", ("tirzepatide weight loss", False)),
        ("diarea rehydration", "di area dehydration", ("diarea rehydration", False)),
        ("low back pain phsyiotherapy", "low back in physiotherapy", ("low back pain physiotherapy", True)),
    ],
)
async def test_spelling_changes_only_the_misspelled_words(
    topic: str, returned: str, expected: tuple[str, bool]
) -> None:
    generator = SearchStrategyGenerator(email="test@example.invalid")
    with _espell_returning(topic, returned):
        assert await generator.spell_check(topic) == expected


async def test_a_word_stays_as_typed_when_pubmed_cannot_count_it() -> None:
    generator = SearchStrategyGenerator(email="test@example.invalid")
    with (
        _espell_returning("metformn", "metformin"),
        patch.object(
            SearchStrategyGenerator,
            "analyze_query",
            side_effect=NCBIInfrastructureError("count", upstream_type="TimeoutError", retryable=True),
        ),
    ):
        assert await generator.spell_check("metformn") == ("metformn", False)


async def test_refused_corrections_are_reported_with_their_counts() -> None:
    # Live 2026-12-24: a real drug name, thirty times rarer than the word ESpell offers for it.
    counts = {
        '"trospium"[tiab]': 566,
        '"tropism"[tiab]': 16863,
        '"schizofrenia"[tiab]': 60,
        '"schizophrenia"[tiab]': 150000,
    }
    generator = SearchStrategyGenerator(email="test@example.invalid")
    with (
        _espell_returning("xanomeline trospium schizofrenia", "anomeline tropism schizophrenia"),
        patch.object(generator, "analyze_query", side_effect=lambda query: {"count": counts.get(query, 100)}),
    ):
        result = await generator.generate_strategies(
            "xanomeline trospium schizofrenia", use_mesh=False, analyze_queries=False
        )

    assert result["corrected_topic"] == "xanomeline trospium schizophrenia"
    assert result["spelling"]["refused"] == [
        {"word": "xanomeline", "records": 100, "suggested": "anomeline", "suggested_records": 100},
        {"word": "trospium", "records": 566, "suggested": "tropism", "suggested_records": 16863},
    ]


def test_a_synonym_told_apart_only_by_an_optical_sign_is_not_offered() -> None:
    # PubMed drops the sign: "(-)-Ketamine"[tiab] is all of "ketamine" (27,265 records, 2,285 for esketamine).
    record = MeshRecord(
        uid="C000629870",
        preferred="Esketamine",
        entry_terms=("L-Ketamine", "(-)-Ketamine", "Ketamine, (+-)-", "(S)-ketamine", "NH4(+)-exchanger"),
    )
    assert record.text_synonyms(10) == ["L-Ketamine", "(S)-ketamine", "NH4(+)-exchanger"]


@pytest.mark.parametrize(
    ("topic", "returned", "first_query"),
    [
        (
            "Is obesity a risk factor for hepatitis A infection",
            "is obesity a risk factor for hepatitis a infection",
            "Is obesity a risk factor for hepatitis A infection",
        ),
        (
            "Remimazolam for procedural sedation: A systematic review",
            "remimazolam for procedural sedation a systematic review",
            "Remimazolam[ti] AND procedural[ti] AND sedation[ti] AND systematic[ti] AND review[ti]",
        ),
        (
            "Remimazolam for postoperative delirium: A systematic review and meta-analysis",
            "remimazolam for postoperative delirium a systematic review and meta analysis",
            "Remimazolam[ti] AND postoperative[ti] AND delirium[ti] AND systematic[ti] AND review[ti] "
            "AND meta-analysis[ti]",
        ),
        (
            "Efficacy and Safety of Remimazolam for Procedural Sedation: A Meta-Analysis",
            "efficacy and safety of remimazolam for procedural sedation a meta analysis",
            "Efficacy[ti] AND Safety[ti] AND Remimazolam[ti] AND Procedural[ti] AND Sedation[ti] AND Meta-Analysis[ti]",
        ),
        (
            "immunoglobulin A nephropathy in a pediatric cohort",
            "immunoglobulin a nephropathy in a pediatric cohort",
            '"immunoglobulin A"[ti] AND nephropathy[ti] AND pediatric[ti] AND cohort[ti]',
        ),
    ],
)
async def test_suggestions_after_spell_check_read_the_letter_a_as_written(
    topic: str, returned: str, first_query: str
) -> None:
    generator = SearchStrategyGenerator(email="test@example.invalid")
    with _espell_returning(topic, returned):
        result = await generator.generate_strategies(topic, use_mesh=False, analyze_queries=False)

    assert result["corrected_topic"] == topic
    assert result["suggested_queries"][0]["query"] == first_query


@pytest.mark.parametrize(
    ("topic", "returned", "and_query"),
    [
        # PubMed reads a bare number as a PMID.
        ("type 2 diabetes metformin", "type diabetes metformin", '(type AND "2" AND diabetes AND metformin)'),
        ("COVID 19 vaccine myocarditis", "covid vaccine myocarditis", '(COVID AND "19" AND vaccine AND myocarditis)'),
        (
            "30 day mortality after hip fracture",
            "day mortality after hip fracture",
            '("30" AND day AND mortality AND after AND hip AND fracture)',
        ),
        (
            "aspirin 100 mg/day for preeclampsia",
            "aspirin mg day for preeclampsia",
            '(aspirin AND "100" AND mg/day AND preeclampsia)',
        ),
    ],
)
async def test_suggestions_after_spell_check_never_search_a_number_as_a_pmid(
    topic: str, returned: str, and_query: str
) -> None:
    generator = SearchStrategyGenerator(email="test@example.invalid")
    with _espell_returning(topic, returned):
        result = await generator.generate_strategies(topic, use_mesh=False, analyze_queries=False)

    assert result["corrected_topic"] == topic
    assert result["suggested_queries"][2]["query"] == and_query


# --- PICO heuristic -------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "rTMS versus electroconvulsive therapy for treatment-resistant depression",
            (None, "rTMS", "electroconvulsive therapy", None),
        ),
        (
            "What is the diagnostic accuracy of troponin compared to CK-MB for myocardial infarction?",
            (None, "troponin", "CK-MB", None),
        ),
        (
            "Does remimazolam reduce hypotension compared with propofol in elderly patients?",
            ("elderly patients", "remimazolam", "propofol", "hypotension"),
        ),
        (
            "sodium bicarbonate versus normal saline for preventing contrast nephropathy in CKD",
            (None, "sodium bicarbonate", "normal saline", "preventing contrast nephropathy"),
        ),
        (
            "early goal-directed therapy versus usual care in septic shock on mortality",
            (None, "early goal-directed therapy", "usual care", "mortality"),
        ),
        (
            "In adults with type 2 diabetes, does semaglutide versus sitagliptin reduce HbA1c?",
            (None, "semaglutide", "sitagliptin", None),
        ),
        (
            "metformin vs glipizide for diabetes patients on glucose control",
            (None, "metformin", "glipizide", "glucose control"),
        ),
        ("dexmedetomidine vs midazolam for sedation", (None, "dexmedetomidine", "midazolam", "sedation")),
        (
            "levetiracetam versus phenytoin for seizure prophylaxis in patients with traumatic brain injury",
            ("patients with traumatic brain injury", "levetiracetam", "phenytoin", "seizure prophylaxis"),
        ),
        # A "for" phrase may be the treated disease, the outcome or the procedure, so it is not the population.
        (
            "apixaban versus warfarin for atrial fibrillation in elderly patients",
            ("elderly patients", "apixaban", "warfarin", None),
        ),
        (
            "insulin glargine versus insulin detemir for type 1 diabetes in children",
            ("children", "insulin glargine", "insulin detemir", None),
        ),
        ("warfarin versus aspirin for treating stroke in adults", ("adults", "warfarin", "aspirin", None)),
        (
            "amlodipine versus losartan for primary hypertension",
            (None, "amlodipine", "losartan", None),
        ),
        ("MRI versus ultrasound for the detection of liver metastases", (None, "MRI", "ultrasound", None)),
        (
            "apixaban versus rivaroxaban for stroke prevention in atrial fibrillation",
            (None, "apixaban", "rivaroxaban", "stroke prevention"),
        ),
        ("remdesivir vs. placebo in COVID-19", (None, "remdesivir", "placebo", None)),
        ("IL-6 vs 5-FU", (None, "IL-6", "5-FU", None)),
        # "patients" or "patients undergoing surgery" would drop the condition that defines them.
        ("apixaban versus warfarin in patients on dialysis", (None, "apixaban", "warfarin", None)),
        (
            "laparoscopic versus open resection in patients undergoing surgery for cancer",
            (None, "laparoscopic", "open resection", None),
        ),
    ],
)
def test_pico_reads_whole_phrases(query: str, expected: tuple[str | None, ...]) -> None:
    pico = QueryAnalyzer().analyze(query).pico

    assert pico is not None
    assert (pico.population, pico.intervention, pico.comparison, pico.outcome) == expected


@pytest.mark.parametrize(
    "query",
    [
        "semaglutide versus tirzepatide for weight loss",
        "SGLT2 inhibitors versus DPP-4 inhibitors for cardiovascular outcomes",
        "denosumab versus alendronate for fracture risk",
        "melatonin versus placebo for sleep quality",
        "propofol versus etomidate for induction of anesthesia",
        "propofol versus sevoflurane for anesthesia maintenance",
        "warfarin versus dabigatran for long-term anticoagulation",
        "albumin versus saline for fluid resuscitation",
        # The same phrases after "in", and places.
        "semaglutide versus tirzepatide in weight loss",
        "ketamine versus morphine for acute pain in the emergency department",
        "warfarin versus aspirin in the treatment of stroke",
        "midazolam versus propofol in patient satisfaction",
        "vaccines versus placebo in children to prevent influenza",
    ],
)
def test_pico_population_is_never_an_outcome_a_goal_or_a_place(query: str) -> None:
    pico = QueryAnalyzer().analyze(query).pico

    assert pico is not None
    assert pico.intervention and pico.comparison
    assert (pico.population, pico.outcome) == (None, None)


@pytest.mark.parametrize(
    "query",
    [
        "effect of music on anxiety compared with midazolam",  # anxiety is the outcome
        "rTMS for depression versus ECT",
        "ketamine and propofol versus etomidate",
        "aspirin vs clopidogrel vs ticagrelor",
        "propofol vs sevoflurane postoperative delirium elderly",
        "melatonin vs placebo delirium",
        "IV vs oral iron",
        "patients with diabetes vs without",
        "quality of life versus survival in cancer patients",
        "early versus late tracheostomy in ICU patients",
        "single versus dual antiplatelet therapy after TAVI",
        "short-course versus long-course antibiotics for pneumonia in children",
    ],
)
def test_pico_returns_nothing_when_a_phrase_edge_is_unclear(query: str) -> None:
    assert QueryAnalyzer().analyze(query).pico is None
