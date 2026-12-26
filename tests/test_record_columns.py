"""Columns read from a PubMed record: its dates, what it is about, and the trials it names.

The XML is cut from the records NCBI sent on 2026-12-25.
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from Bio import Entrez

from pubmed_search.application.record_filter import matching_text, text_pattern
from pubmed_search.application.records import record_values
from pubmed_search.domain.services.publication_integrity import _REFERS_TO, assess_integrity
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.presentation.cli.fields import MEANINGS

_HEADER = (
    '<?xml version="1.0" ?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
    '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
)
_DAY = "<Year>{}</Year><Month>{}</Month><Day>{}</Day>"
_OF_2024 = _DAY.format("2024", "Oct", "23")
_SEASON = "<Year>2011</Year><Season>Sep-Oct</Season>"


def _values(pmid: str, issue: str, *, online: str = "", inside: str = "", after: str = "") -> dict[str, Any]:
    electronic = f'<ArticleDate DateType="Electronic">{online}</ArticleDate>' if online else ""
    xml = (
        f'{_HEADER}<PubmedArticleSet><PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM">'
        f'<PMID Version="1">{pmid}</PMID><Article PubModel="Print-Electronic"><Journal>'
        f'<JournalIssue CitedMedium="Internet"><PubDate>{issue}</PubDate></JournalIssue><Title>J</Title></Journal>'
        f"<ArticleTitle>Title {pmid}</ArticleTitle>{inside}<Language>eng</Language>"
        f"<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>{electronic}"
        f"</Article>{after}</MedlineCitation><PubmedData><PublicationStatus>ppublish</PublicationStatus>"
        f"</PubmedData></PubmedArticle></PubmedArticleSet>"
    )
    parsed: Any = Entrez.read(io.BytesIO(xml.encode()))
    (row,) = LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(parsed, expected_pmids=[pmid])
    return {**record_values(row), "label": assess_integrity([("pubmed", row)]).label}


@pytest.mark.parametrize(
    ("issue", "online", "issue_date", "epub_date"),
    [
        (_OF_2024, _DAY.format("2024", "10", "23"), "2024-10-23", "2024-10-23"),
        ("<Year>2022</Year><Month>Feb</Month>", _DAY.format("2021", "11", "24"), "2022-02", "2021-11-24"),
        ("<Year>2008</Year>", "", "2008", None),
        (_SEASON, _DAY.format("2011", "08", "02"), "2011 Sep-Oct", "2011-08-02"),
        ("<MedlineDate>1998 Dec-1999 Jan</MedlineDate>", "", "1998 Dec-1999 Jan", None),
    ],
)
def test_the_two_dates_of_an_article_are_apart_and_as_exact_as_pubmed_has_them(
    issue: str, online: str, issue_date: str, epub_date: str | None
) -> None:
    row = _values("1", issue, online=online)
    assert (row["issue_date"], row["epub_date"]) == (issue_date, epub_date)


def test_every_word_of_refers_to_is_explained() -> None:
    assert all(word in MEANINGS["refers_to"] for word in _REFERS_TO.values())


def _link(kind: str, source: str, pmid: str = "") -> str:
    number = f'<PMID Version="1">{pmid}</PMID>' if pmid else ""
    return (
        f'<CommentsCorrectionsList><CommentsCorrections RefType="{kind}"><RefSource>{source}</RefSource>{number}'
        "</CommentsCorrections></CommentsCorrectionsList>"
    )


@pytest.mark.parametrize(
    ("link", "refers_to"),
    [
        (_link("CommentOn", "Farm Hosp. 2011 Sep-Oct;35(5):225-35.", "21807543"), ["comment_on:21807543"]),
        (_link("ErratumFor", "Kidney Int Rep. 2021 Nov 24;7(2):177-188.", "35155857"), ["erratum_for:35155857"]),
        (_link("RetractionOf", "J Clin Anesth. 2019 Aug;55:4.", "30579154"), ["retraction_of:30579154"]),
        (
            _link("CommentOn", "doi: 10.1016/j.ijcha.2020.100566"),
            ["comment_on (no PMID: doi: 10.1016/j.ijcha.2020.100566)"],
        ),
        (_link("CommentIn", "JAMA. 2023 Jan 10;329(2):125-126.", "36625822"), None),
    ],
)
def test_a_comment_or_notice_names_the_article_it_is_about(link: str, refers_to: list[str] | None) -> None:
    row = _values("21813310", _SEASON, after=link)
    assert row["refers_to"] == refers_to
    # A comment is no notice, given or received.
    if 'RefType="Comment' in link:
        assert row["label"] == "none_found"


def test_a_trial_number_of_the_abstract_is_told_from_one_pubmed_lists() -> None:
    listed = (
        '<DataBankList CompleteYN="Y"><DataBank><DataBankName>ClinicalTrials.gov</DataBankName><AccessionNumberList>'
        "<AccessionNumber>NCT03759938</AccessionNumber></AccessionNumberList></DataBank></DataBankList>"
    )
    text = "OPTIMAS is registered with ISRCTN (ISRCTN17896007) and ClinicalTrials.gov (NCT03759938)."
    abstract = f"<Abstract><AbstractText>{text}</AbstractText></Abstract>"
    row = _values("39491870", _OF_2024, inside=abstract)
    assert row["registry"] == ["ISRCTN17896007?", "NCT03759938?"]
    # The list stands behind the authors in a record.
    xml = abstract + '<AuthorList CompleteYN="Y"><Author ValidYN="Y"><LastName>Werring</LastName></Author></AuthorList>'
    row = _values("39491870", _OF_2024, inside=f"{xml}<Language>eng</Language>{listed}")
    assert row["registry"] == ["NCT03759938", "ISRCTN17896007?"]


@pytest.mark.parametrize(
    ("pattern", "text", "matches"),
    [
        ("12579", "We enrolled 12,579 patients.", True),
        ("12579", "We enrolled 12\u2009579 patients.", True),
        ("12579", "We enrolled 12\u00b7579 patients.", True),
        ("12,579", "We enrolled 12,579 patients.", True),
        (r"\b1234567\b", "Of 1,234,567 records.", True),
        ("0\\.65", "HR 0\u00b765 (95% CI 0\u00b754-0\u00b778).", True),
        ("0\u00b765", "HR 0\u00b765 (95% CI 0\u00b754-0\u00b778).", True),
        # Two numbers in a list, a decimal and a longer number are not one.
        ("2020202", "in 2020, 2021 and 202 others.", False),
        ("0125", "p = 0.125.", False),
        ("12579", "A total of 312,579 patients.", True),
        (r"\b12579\b", "A total of 312,579 patients.", False),
        ("12579", "in groups of 12, 579 were women.", False),
        ("19100", "Among COVID-19 100 patients died.", False),
        ("12579", "A range of 10 000-12 579 patients.", True),
    ],
)
def test_a_number_is_found_however_the_journal_writes_it(pattern: str, text: str, matches: bool) -> None:
    abstract = f"Background was stated. {text} It ended."
    found = matching_text(text_pattern(pattern), {"title": "T", "abstract": abstract})
    # What is shown is the sentence as printed.
    assert found == ([f"abstract: {text}"] if matches else [])
