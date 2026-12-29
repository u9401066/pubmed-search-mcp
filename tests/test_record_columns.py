"""Columns read from a PubMed record: its dates, what it is about, and the trials it names.

The XML is cut from the records NCBI sent on 2026-12-25.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

from pubmed_search.application.record_filter import matching_text, text_pattern
from pubmed_search.application.records import record_values
from pubmed_search.domain.services.publication_integrity import _REFERS_TO, assess_integrity
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import Entrez
from pubmed_search.presentation.cli.fields import MEANINGS
from pubmed_search.presentation.cli.options import FIELDS

_HEADER = (
    '<?xml version="1.0" ?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
    '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
)
_DAY = "<Year>{}</Year><Month>{}</Month><Day>{}</Day>"
_OF_2024 = _DAY.format("2024", "Oct", "23")
_SEASON = "<Year>2011</Year><Season>Sep-Oct</Season>"
_ABSTRACT = "<Abstract><AbstractText>We asked.</AbstractText></Abstract>"
_OTHER = '<OtherAbstract Type="{}" Language="{}"><AbstractText>{}</AbstractText></OtherAbstract>'


def _values(
    pmid: str, issue: str, *, online: str = "", inside: str = "", after: str = "", history: str = ""
) -> dict[str, Any]:
    electronic = f'<ArticleDate DateType="Electronic">{online}</ArticleDate>' if online else ""
    xml = (
        f'{_HEADER}<PubmedArticleSet><PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM">'
        f'<PMID Version="1">{pmid}</PMID><Article PubModel="Print-Electronic"><Journal>'
        f'<JournalIssue CitedMedium="Internet"><PubDate>{issue}</PubDate></JournalIssue><Title>J</Title></Journal>'
        f"<ArticleTitle>Title {pmid}</ArticleTitle>{inside}<Language>eng</Language>"
        f"<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>{electronic}"
        f"</Article>{after}</MedlineCitation><PubmedData>{history}<PublicationStatus>ppublish</PublicationStatus>"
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


def test_a_listed_number_of_digits_alone_names_its_databank() -> None:
    """As PMIDs 36303476 and 40890417 have them."""
    entry = "<DataBank><DataBankName>{}</DataBankName><AccessionNumberList>{}</AccessionNumberList></DataBank>"
    banks = [("ISRCTN", "49474281"), ("EudraCT", "2017-003674-17"), ("JPRN", "UMIN000051525")]
    listed = "".join(entry.format(name, f"<AccessionNumber>{number}</AccessionNumber>") for name, number in banks)
    row = _values("1", _OF_2024, inside=f'<Language>eng</Language><DataBankList CompleteYN="Y">{listed}</DataBankList>')
    assert row["registry"] == ["ISRCTN 49474281", "2017-003674-17", "UMIN000051525"]


def test_the_substances_of_a_record_have_their_numbers() -> None:
    """As PMID 31593484 has them."""
    chemical = '<Chemical><RegistryNumber>{}</RegistryNumber><NameOfSubstance UI="{}">{}</NameOfSubstance></Chemical>'
    after = (
        f"<ChemicalList>{chemical.format('0', 'D009944', 'Organoplatinum Compounds')}"
        f"{chemical.format('04ZR38536J', 'D000077150', 'Oxaliplatin')}</ChemicalList>"
        '<SupplMeshList><SupplMeshName Type="Protocol" UI="C410216">Folfox protocol</SupplMeshName></SupplMeshList>'
    )
    assert _values("31593484", _OF_2024, after=after)["substances"] == [
        "Organoplatinum Compounds [D009944]",
        "Oxaliplatin [04ZR38536J; D000077150]",
        "Folfox protocol [C410216]",
    ]
    assert _values("1", _OF_2024)["substances"] is None


@pytest.mark.parametrize(
    ("inside", "after", "kinds"),
    [
        ("", _OTHER.format("PIP", "eng", "The 1984 survey."), ["PIP (eng)"]),
        (_ABSTRACT, _OTHER.format("PIP", "eng", "The 1984 survey."), None),
        ("", _OTHER.format("PIP", "eng", " "), None),
        (
            "",
            _OTHER.format("Publisher", "fre", "Un.") + _OTHER.format("AIDS", "eng", "One."),
            ["Publisher (fre)", "AIDS (eng)"],
        ),
        ("", "", None),
    ],
)
def test_the_other_abstract_is_named_where_a_record_has_no_abstract(
    inside: str, after: str, kinds: list[str] | None
) -> None:
    assert _values("12316814", _OF_2024, inside=inside, after=after)["other_abstracts"] == kinds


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


_AUTHORS = """<AuthorList CompleteYN="Y">
<Author ValidYN="Y"><LastName>Tsai</LastName><ForeName>Chi Sheng</ForeName><Initials>CS</Initials>
<Identifier Source="ORCID">0000000218250097</Identifier><AffiliationInfo><Affiliation>Unit A.</Affiliation></AffiliationInfo>
<AffiliationInfo><Affiliation>Unit B.</Affiliation></AffiliationInfo></Author>
<Author ValidYN="Y"><CollectiveName>PAIN Group</CollectiveName>
<AffiliationInfo><Affiliation>Unit C.</Affiliation></AffiliationInfo></Author>
<Author ValidYN="Y"><LastName>Lee</LastName><Initials>A</Initials>
<Identifier Source="ORCID">https://orcid.org/0000-0001-5109-370X</Identifier></Author></AuthorList>"""
_LEE_ID, _TSAI_ID = "0000-0001-5109-370X", "0000-0002-1825-0097"


def test_each_author_has_the_affiliations_and_the_orcid_that_pubmed_has() -> None:
    row = _values("1", _OF_2024, inside=_AUTHORS)
    assert row["authors"] == ["Tsai Chi Sheng", "PAIN Group", "Lee"]
    assert row["orcids"] == [f"Tsai Chi Sheng:{_TSAI_ID}", f"Lee:{_LEE_ID}"]
    assert row["author_details"] == [
        {"name": "Tsai Chi Sheng", "group": False, "orcid": _TSAI_ID, "affiliations": ["Unit A.", "Unit B."]},
        {"name": "PAIN Group", "group": True, "orcid": None, "affiliations": ["Unit C."]},
        {"name": "Lee", "group": False, "orcid": _LEE_ID, "affiliations": []},
    ]
    assert "given names" in MEANINGS["authors"]


def test_the_days_of_the_manuscript_are_those_of_the_history() -> None:
    day = '<PubMedPubDate PubStatus="{}"><Year>2023</Year><Month>{}</Month><Day>7</Day></PubMedPubDate>'
    history = "<History>{}</History>".format(day.format("received", 1) + day.format("accepted", 11))
    row = _values("1", _OF_2024, history=history)
    assert (row["received"], row["accepted"]) == ("2023-01-07", "2023-11-07")
    without = _values("1", _OF_2024)
    assert (without["received"], without["accepted"], without["orcids"]) == (None, None, None)


def test_new_columns_stand_behind_those_a_script_may_count_on() -> None:
    """``--fields all | cut -f12`` keeps its meaning."""
    released = (
        "pmid year journal type integrity citations title abstract doi pmcid authors pubtypes mesh keywords volume issue "
        "pages epub_year epub_date issue_date crdt edat notice_pmid marks notices notice_dates refers_to rcr language "
        "registry"
    )
    assert " ".join(FIELDS).startswith(f"{released} ")


def _headings(*headings: tuple[tuple[str, str], ...]) -> str:
    """Name and major-topic mark of each heading and its subheadings, as in PMID 18843666."""
    parts = [
        f'<DescriptorName UI="D1" MajorTopicYN="{major}">{name}</DescriptorName>'
        + "".join(f'<QualifierName UI="Q1" MajorTopicYN="{mark}">{text}</QualifierName>' for text, mark in rest)
        for (name, major), *rest in headings
    ]
    return "<MeshHeadingList>" + "".join(f"<MeshHeading>{part}</MeshHeading>" for part in parts) + "</MeshHeadingList>"


_MIDWIFERY = _headings(
    (("Midwifery", "N"), ("economics", "N"), ("methods", "Y")),
    (("Humans", "N"),),
    (("Continuity of Patient Care", "Y"), ("organization &amp; administration", "N")),
)


def test_mesh_full_has_the_subheadings_and_marks_the_major_topics() -> None:
    row = _values("18843666", _OF_2024, after=_MIDWIFERY)
    assert row["mesh"] == ["Midwifery", "Humans", "Continuity of Patient Care"]
    assert row["mesh_full"] == [
        "Midwifery/economics/*methods",
        "Humans",
        "*Continuity of Patient Care/organization & administration",
    ]
    assert _values("1", _OF_2024)["mesh_full"] is None


@pytest.mark.parametrize(
    ("pattern", "heading"),
    [
        ("midwifery.*methods", "Midwifery/economics/*methods"),
        ("economics/methods", "Midwifery/economics/*methods"),
        (r"/\*methods", "Midwifery/economics/*methods"),
        # What matched the plain heading still does.
        ("^Midwifery$", "Midwifery/economics/*methods"),
        ("^continuity of patient care$", "*Continuity of Patient Care/organization & administration"),
    ],
)
def test_a_pattern_reads_the_subheadings_when_asked(pattern: str, heading: str) -> None:
    row = _values("18843666", _OF_2024, after=_MIDWIFERY)
    assert matching_text(text_pattern(pattern), row, subheadings=True) == [f"mesh_full: {heading}"]


def test_grants_are_as_pubmed_prints_them() -> None:
    grants = (
        '<Language>eng</Language><GrantList CompleteYN="Y"><Grant><GrantID>R01 HL066391</GrantID><Acronym>HL</Acronym>'
        "<Agency>NHLBI NIH HHS</Agency><Country>United States</Country></Grant>"
        "<Grant><Agency>Wellcome Trust</Agency><Country>United Kingdom</Country></Grant></GrantList>"
    )
    assert _values("24041942", _OF_2024, inside=grants)["grants"] == [
        {"id": "R01 HL066391", "acronym": "HL", "agency": "NHLBI NIH HHS", "country": "United States"},
        {"id": None, "acronym": None, "agency": "Wellcome Trust", "country": "United Kingdom"},
    ]
    assert _values("1", _OF_2024)["grants"] is None
