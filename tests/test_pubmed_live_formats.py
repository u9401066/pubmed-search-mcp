"""PubMed and NCBI payloads in the shape the live services sent on 2026-12-23.

Each fixture is a trimmed live response. XML goes through ``Entrez.read`` and
the real parser, so a provider format change that breaks a mapping fails here
without network access.
"""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pubmed_search.application.evidence_ledger.purposes import recipe
from pubmed_search.application.records import record_values
from pubmed_search.application.reference_verification.matching import build_comparison, title_tokens
from pubmed_search.application.reference_verification.parsing import ParsedReference
from pubmed_search.application.search.query_materials import build_fallback_query_materials, topic_terms
from pubmed_search.domain.entities.article import ArticleType
from pubmed_search.domain.services.article_mapper import article_from_europe_pmc, article_from_pubmed
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import Entrez
from pubmed_search.infrastructure.ncbi.citation_exporter import NCBICitationExporter
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
from pubmed_search.presentation.mcp_server.tools.tool_response import format_search_results
from pubmed_search.shared.article_identity import normalize_article_title, plain_title

_HEADER = (
    '<?xml version="1.0" ?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
    '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">\n'
)

TERMINALIA = """<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">41618674</PMID>
<Article PubModel="Print"><Journal><ISSN IssnType="Electronic">1812-5735</ISSN><JournalIssue CitedMedium="Internet">
<Volume>28</Volume><Issue>12</Issue><PubDate><Year>2025</Year><Month>Dec</Month></PubDate></JournalIssue>
<Title>Pakistan journal of biological sciences : PJBS</Title><ISOAbbreviation>Pak J Biol Sci</ISOAbbreviation></Journal>
<ArticleTitle>Medicinal Applications, Phytochemistry and Pharmacological Properties of <i>Terminalia spinosa</i> \
Engl.: A Comprehensive Review.</ArticleTitle><Pagination><MedlinePgn>727-734</MedlinePgn></Pagination>
<Language>eng</Language><PublicationTypeList><PublicationType UI="D016428">Journal Article</PublicationType>
</PublicationTypeList></Article></MedlineCitation></PubmedArticle>"""

GENEREVIEWS = """<PubmedBookArticle><BookDocument><PMID Version="1">25577942</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK268647</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>University of Washington, Seattle</PublisherName>
<PublisherLocation>Seattle (WA)</PublisherLocation></Publisher>
<BookTitle book="gene">GeneReviews<sup>&#xae;</sup></BookTitle><PubDate><Year>1993</Year></PubDate>
<AuthorList Type="editors" CompleteYN="Y"><Author ValidYN="Y"><LastName>Adam</LastName>
<ForeName>Margaret P</ForeName><Initials>MP</Initials></Author></AuthorList><Medium>Internet</Medium></Book>
<ArticleTitle book="gene" part="als-ftd"><i>C9orf72</i> Frontotemporal Dementia and/or Amyotrophic Lateral Sclerosis\
</ArticleTitle><Language>eng</Language>
<AuthorList Type="authors" CompleteYN="Y"><Author ValidYN="Y"><LastName>Gossye</LastName><ForeName>Helena</ForeName>
<Initials>H</Initials></Author></AuthorList>
<AuthorList Type="editors" CompleteYN="Y"><Author ValidYN="Y"><LastName>Mirzaa</LastName>
<ForeName>Ghayda M</ForeName><Initials>GM</Initials></Author></AuthorList>
<PublicationType UI="D016454">Review</PublicationType>
<Abstract><AbstractText Label="MANAGEMENT">Care is multidisciplinary.</AbstractText></Abstract>
<KeywordList Owner="NLM"><Keyword MajorTopicYN="N">C9orf72-FTD/ALS</Keyword></KeywordList>
<ContributionDate><Year>2015</Year><Month>1</Month><Day>8</Day></ContributionDate>
<DateRevised><Year>2026</Year><Month>12</Month><Day>22</Day></DateRevised></BookDocument>
<PubmedBookData><PublicationStatus>ppublish</PublicationStatus></PubmedBookData></PubmedBookArticle>"""

STATPEARLS = """<PubmedBookArticle><BookDocument><PMID Version="1">30137847</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK519563</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>StatPearls Publishing</PublisherName></Publisher>
<BookTitle book="statpearls">StatPearls</BookTitle><PubDate><Year>2026</Year><Month>01</Month></PubDate></Book>
<ArticleTitle book="statpearls" part="article-17948">Atlantoaxial Instability</ArticleTitle><Language>eng</Language>
<AuthorList Type="authors" CompleteYN="Y"><Author ValidYN="Y"><LastName>Bajaj</LastName><ForeName>Jitin</ForeName>
<Initials>J</Initials></Author></AuthorList><PublicationType UI="D000072643">Study Guide</PublicationType>
<ContributionDate><Year>2026</Year><Month>12</Month><Day>9</Day></ContributionDate></BookDocument></PubmedBookArticle>"""

WHOLE_BOOK = """<PubmedBookArticle><BookDocument><PMID Version="1">20301295</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK1116</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>University of Washington, Seattle</PublisherName></Publisher>
<BookTitle book="gene">GeneReviews<sup>&#xae;</sup></BookTitle><PubDate><Year>1993</Year></PubDate></Book>
<Language>eng</Language><PublicationType UI="D016454">Review</PublicationType></BookDocument></PubmedBookArticle>"""


# PMID 36315677, as sent on 2026-12-24.
CHAPTER = """<PubmedBookArticle><BookDocument><PMID Version="1">36315677</PMID>
<ArticleIdList><ArticleId IdType="bookaccession">NBK585558</ArticleId></ArticleIdList>
<Book><Publisher><PublisherName>Springer</PublisherName></Publisher>
<BookTitle book="spr9783030564179">Arts and Health Promotion</BookTitle><PubDate><Year>2021</Year></PubDate></Book>
<ArticleTitle book="spr9783030564179" part="ch6">Work to Address Trauma</ArticleTitle>
<Pagination><StartPage>85</StartPage><EndPage>102</EndPage></Pagination><Language>eng</Language>
</BookDocument></PubmedBookArticle>"""


def _efetch(*records: str) -> Any:
    return Entrez.read(io.BytesIO(f"{_HEADER}<PubmedArticleSet>{''.join(records)}</PubmedArticleSet>".encode()))


def _rows(*records: str, pmids: list[str]) -> list[dict[str, Any]]:
    return LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(
        _efetch(*records), expected_pmids=pmids
    )


# --- official citation export ---------------------------------------------------


async def _export(body: str, citation_format: str, pmids: list[str]) -> Any:
    exporter = NCBICitationExporter()
    exporter._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=body.encode()))
    )
    try:
        return await exporter.export_citations(pmids, citation_format)  # type: ignore[arg-type]
    finally:
        await exporter.close()


@pytest.mark.parametrize("newline", ["\r\n", "\n"])
@pytest.mark.parametrize(
    ("citation_format", "lines"),
    [
        ("ris", ["TY  - JOUR", "DB  - PubMed", "AU  - Page, Matthew J", "CY  - England", "ER  - ", ""]),
        ("medline", ["PMID- 33782057", "OWN - NLM", "STAT- MEDLINE", "SO  - BMJ. 2021 Mar 29;372:n71.", ""]),
    ],
)
async def test_official_export_accepts_crlf_and_lf_text(citation_format: str, lines: list[str], newline: str) -> None:
    result = await _export(newline.join(lines), citation_format, ["33782057"])

    assert (result.success, result.pmid_count, result.error) == (True, 1, None)
    assert result.content == "\n".join(lines)


async def test_csl_export_returns_a_list_for_one_or_many_pmids() -> None:
    record = {"source": "PubMed", "id": "pmid:33782057", "title": "Hróbjartsson", "type": "article-journal"}

    one = await _export(json.dumps(record, indent=4), "csl", ["33782057"])
    two = await _export(json.dumps([record, record], indent=4), "csl", ["33782057", "25577942"])
    untyped = await _export(json.dumps({"detail": "unavailable"}), "csl", ["33782057"])

    assert one.success and one.pmid_count == 1
    assert json.loads(one.content) == [record]
    assert "Hróbjartsson" in one.content
    assert two.success and two.pmid_count == 2
    assert not untyped.success


# --- title markup ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("of <i>Terminalia spinosa</i> Engl.", "of Terminalia spinosa Engl."),
        ("Q factor to 8.28 × 10<sup>9</sup> for", "Q factor to 8.28 × 10^9 for"),
        ("CO<sub><i>n</i></sub> uptake", "COn uptake"),
        # Europe PMC escapes the same tags.
        ("of &lt;i&gt;Terminalia spinosa&lt;/i&gt; Engl.", "of Terminalia spinosa Engl."),
        ("Mortality in patients aged <65 & >80 years", "Mortality in patients aged <65 & >80 years"),
        (None, ""),
    ],
)
def test_plain_title_removes_only_inline_markup(raw: str | None, expected: str) -> None:
    assert plain_title(raw) == expected


def test_marked_up_and_plain_titles_share_one_identity() -> None:
    marked = "Properties of <i>Terminalia spinosa</i> with CO<sub>2</sub>"

    assert normalize_article_title(marked) == normalize_article_title("Properties of Terminalia spinosa with CO2")
    assert title_tokens(marked) == title_tokens("Properties of Terminalia spinosa with CO(2)")


def test_a_correct_citation_of_a_marked_up_title_is_verified() -> None:
    title = (
        "Medicinal Applications, Phytochemistry and Pharmacological Properties of Terminalia spinosa Engl.: "
        "A Comprehensive Review."
    )
    row = _rows(TERMINALIA, pmids=["41618674"])[0]
    assert row["title"] == title

    parsed = ParsedReference(index=1, raw_text=title, cleaned_text=title, title=title)
    cached_row = {**row, "title": title.replace("Terminalia spinosa", "<i>Terminalia spinosa</i>")}
    assert build_comparison(parsed, row)["title"] is True
    assert build_comparison(parsed, cached_row)["title"] is True


# --- books ----------------------------------------------------------------------


def test_book_records_are_parsed_in_request_order_with_articles() -> None:
    rows = _rows(
        TERMINALIA, GENEREVIEWS, STATPEARLS, WHOLE_BOOK, pmids=["25577942", "41618674", "20301295", "30137847"]
    )

    assert [row["pmid"] for row in rows] == ["25577942", "41618674", "20301295", "30137847"]
    chapter, _article, book, study_guide = rows
    assert chapter["title"] == "C9orf72 Frontotemporal Dementia and/or Amyotrophic Lateral Sclerosis"
    assert chapter["journal"] == "GeneReviews"
    assert chapter["authors"] == ["Gossye Helena"]  # editors are not chapter authors
    # The chapter's own date, not the 1993 start of GeneReviews.
    assert (chapter["year"], chapter["pub_date"]) == ("2015", "2015/1/8")
    assert chapter["publication_types"] == ["Review"]
    assert chapter["keywords"] == ["C9orf72-FTD/ALS"]
    assert chapter["abstract"] == "MANAGEMENT: Care is multidisciplinary."
    assert chapter["book_accession"] == "NBK268647"
    assert (book["title"], book["year"]) == ("GeneReviews", "1993")
    assert article_from_pubmed(study_guide).article_type == ArticleType.BOOK_CHAPTER
    # Shown as a book, so that nobody counts it as a journal; citations use the bare title.
    assert [record_values(row)["journal"] for row in rows] == [
        "book: GeneReviews",
        "Pak J Biol Sci",
        "book",
        "book: StatPearls",
    ]
    assert (article_from_pubmed(chapter).container, article_from_pubmed(chapter).journal) == (
        "book: GeneReviews",
        "GeneReviews",
    )
    assert "Journal: book: GeneReviews (2015)" in format_search_results([chapter])


async def test_search_page_returns_books_and_names_ids_without_a_record() -> None:
    searcher = LiteratureSearcher(email="test@example.invalid")
    listed = ["25577942", "30137847"]
    with (
        patch.object(searcher, "_search_ids", AsyncMock(return_value=(listed, 1173, "", ""))),
        patch.object(searcher, "_fetch_articles", AsyncMock(return_value=_efetch(GENEREVIEWS))),
    ):
        page = await searcher.search_page("statpearls[book] AND pain", limit=2)

    assert [item["pmid"] for item in page.items] == ["25577942"]
    assert page.warnings == ["PubMed listed these PMIDs but returned no record for them: 30137847"]


async def test_history_batches_include_books_and_plain_titles() -> None:
    searcher = LiteratureSearcher(email="test@example.invalid")
    with (
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.efetch", return_value=MagicMock()),
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.read", return_value=_efetch(TERMINALIA, STATPEARLS)),
    ):
        rows = await searcher.fetch_batch_from_history("WEB", "1", 0, 2)

    assert "<i>" not in rows[0]["title"]
    assert rows[1] == {
        "pmid": "30137847",
        "title": "Atlantoaxial Instability",
        "authors": ["Bajaj Jitin"],
        "journal": "StatPearls",
        "year": "2026",
    }


# --- retraction vocabulary ------------------------------------------------------


@pytest.mark.parametrize("name", ["Retraction Notice", "Retraction of Publication"])
def test_current_and_former_retraction_notice_types_mark_a_notice(name: str) -> None:
    types = ["Journal Article", name]

    integrity = assess_integrity([("pubmed", {"publication_types": types, "comments_corrections": []})])

    assert integrity.is_notice is True
    assert integrity.badge == "[NOTICE RECORD]"
    assert classify_study_design(types).key == "notice"


def _linked_article(pmid: str, ref_type: str, linked_pmid: str) -> str:
    links = (
        f'<CommentsCorrectionsList><CommentsCorrections RefType="{ref_type}"><RefSource>JAMA Netw Open. 2026</RefSource>'
        f'<PMID Version="1">{linked_pmid}</PMID></CommentsCorrections></CommentsCorrectionsList></MedlineCitation>'
    )
    return TERMINALIA.replace("41618674", pmid).replace("</MedlineCitation>", links)


def test_the_history_gives_the_day_a_record_entered_pubmed_and_its_entry_date() -> None:
    # 39832842, 2026-12-25: CRDT 2025/01/20 and EDAT 2025/01/21 in PubMed's own format.
    dates = {"accepted": (2024, 12, 20), "medline": (2025, 1, 21), "pubmed": (2025, 1, 21), "entrez": (2025, 1, 20)}
    history = "".join(
        f'<PubMedPubDate PubStatus="{status}"><Year>{year}</Year><Month>{month}</Month><Day>{day}</Day></PubMedPubDate>'
        for status, (year, month, day) in dates.items()
    )
    article = TERMINALIA.replace(
        "</PubmedArticle>", f"<PubmedData><History>{history}</History></PubmedData></PubmedArticle>"
    )
    book = GENEREVIEWS.replace("<PubmedBookData>", f"<PubmedBookData><History>{history}</History>")

    rows = _rows(article, book, STATPEARLS, pmids=["41618674", "25577942", "30137847"])

    assert [(row["crdt"], row["edat"]) for row in rows] == [("2025-01-20", "2025-01-21")] * 2 + [("", "")]


def test_a_book_or_chapter_has_no_issue_date() -> None:
    # ContributionDate is the last revision or the first version, and PubMed's DP is another date again.
    rows = _rows(GENEREVIEWS, STATPEARLS, WHOLE_BOOK, CHAPTER, pmids=["25577942", "30137847", "20301295", "36315677"])
    assert [(row["year"], row["issue_date"]) for row in rows] == [
        ("2015", ""),
        ("2026", ""),
        ("1993", ""),
        ("2021", ""),
    ]
    assert [record_values(row)["issue_date"] for row in rows] == [None] * 4


def test_retracted_and_republished_links_name_the_other_version() -> None:
    retracted, replacement = _rows(
        _linked_article("42848399", "RetractedandRepublishedIn", "42084873"),
        _linked_article("39466236", "RetractedandRepublishedFrom", "40314950"),
        pmids=["42848399", "39466236"],
    )

    withdrawn = assess_integrity([("pubmed", retracted)])
    current = assess_integrity([("pubmed", replacement)])

    assert (withdrawn.status, withdrawn.caution) == ("retracted", True)
    assert withdrawn.badge == "[RETRACTED: retracted and republished in PMID 42084873]"
    # The replacement is a normal, citable article, not a notice record.
    assert (current.status, current.caution, current.is_notice) == ("updated", False, False)
    assert current.badge == "[UPDATED: republished from PMID 40314950]"


def test_counter_evidence_notices_arm_uses_the_indexed_type_name() -> None:
    notices = next(arm for arm in recipe("counter", "cancer[ti]") if arm.name == "notices")

    assert '"retraction notice"[pt]' in notices.query
    assert "retraction of publication" not in notices.query


# --- query suggestions ----------------------------------------------------------


@pytest.mark.parametrize(
    ("topic", "terms"),
    [
        ("remimazolam delirium elderly", ["remimazolam", "delirium", "elderly"]),
        ("Treatment of sepsis", ["Treatment", "sepsis"]),
        ("postoperative nausea and vomiting", ["postoperative", "nausea", "vomiting"]),
        ("propofol vs. remimazolam", ["propofol", "remimazolam"]),
        ("heart AND lung", None),
        ("heart or lung", None),
        ('"heart failure" outcomes', None),
        ("asthma[tiab]", None),
        ("of the", None),
    ],
)
def test_topic_terms(topic: str, terms: list[str] | None) -> None:
    assert topic_terms(topic) == terms


async def test_suggested_title_queries_tag_every_term() -> None:
    generator = SearchStrategyGenerator(email="test@example.invalid")

    async def queries(topic: str, strategy: str = "comprehensive") -> list[str]:
        result = await generator.generate_strategies(
            topic, strategy=strategy, use_mesh=False, check_spelling=False, analyze_queries=False
        )
        return [item["query"] for item in result["suggested_queries"]]

    assert (await queries("treatment of sepsis", "exploratory"))[:4] == [
        "treatment[ti] AND sepsis[ti]",
        "treatment[tiab] AND sepsis[tiab]",
        "(treatment AND sepsis)",
        "treatment[ti] AND (sepsis)",
    ]
    boolean = await queries("heart AND lung")
    assert boolean[0] == "heart AND lung"
    assert not any("[ti" in query for query in boolean)


def test_fallback_title_queries_tag_every_term() -> None:
    materials = build_fallback_query_materials(
        "treatment of sepsis", strategy="focused", include_suggestions=True, fallback_reason="test"
    )

    assert [item["query"] for item in materials["suggested_queries"]] == [
        "treatment[ti] AND sepsis[ti]",
        "treatment[tiab] AND sepsis[tiab]",
        "(treatment AND sepsis)",
        "(treatment of sepsis)[MeSH Terms]",
    ]


# --- journal abbreviation -------------------------------------------------------


def test_journal_abbreviation_comes_from_the_record_not_the_provider_code() -> None:
    pubmed = article_from_pubmed(_rows(TERMINALIA, pmids=["41618674"])[0])
    assert pubmed.journal_abbrev == "Pak J Biol Sci"
    assert "Pak J Biol Sci. 2025;28(12)" in pubmed.cite_vancouver()
    # ESummary-style rows still name the journal abbreviation "source".
    assert article_from_pubmed({"pmid": "1", "title": "T", "source": "BMJ"}).journal_abbrev == "BMJ"

    row = {
        "pmid": "41618674",
        "title": "Properties of &lt;i&gt;Terminalia spinosa&lt;/i&gt; Engl.",
        "journal": "Pakistan journal of biological sciences : PJBS",
        "journal_abbrev": "",
        "source": "MED",
        "year": "2025",
    }
    europe_pmc = article_from_europe_pmc(row)
    assert europe_pmc.journal_abbrev is None
    assert europe_pmc.title == "Properties of Terminalia spinosa Engl."
    assert "MED" not in europe_pmc.cite_vancouver()
    assert article_from_europe_pmc({**row, "journal_abbrev": "Pak J Biol Sci"}).journal_abbrev == "Pak J Biol Sci"

    europe_pmc.merge_from(pubmed)
    assert europe_pmc.journal_abbrev == "Pak J Biol Sci"


# --- EInfo and ESummary ---------------------------------------------------------

EINFO = b"""<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE eInfoResult PUBLIC "-//NLM//DTD einfo 20190110//EN" \
"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20190110/einfo.dtd">
<eInfoResult><DbInfo><DbName>pubmed</DbName><MenuName>PubMed</MenuName>
<Description>PubMed bibliographic record</Description><DbBuild>Build-2026.12.23.12.04</DbBuild>
<Count>41630558</Count><LastUpdate>2026/12/23 12:04</LastUpdate><FieldList><Field><Name>ALL</Name>
<FullName>All Fields</FullName><Description>All terms from all searchable fields</Description>
<TermCount>1</TermCount><IsDate>N</IsDate><IsNumerical>N</IsNumerical><SingleToken>N</SingleToken>
<Hierarchy>N</Hierarchy><IsHidden>N</IsHidden></Field></FieldList></DbInfo></eInfoResult>"""

ESUMMARY = b"""<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE eSummaryResult PUBLIC "-//NLM//DTD esummary v1 20041029//EN" \
"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20041029/esummary-v1.dtd">
<eSummaryResult><DocSum><Id>33782057</Id><Item Name="PubDate" Type="Date">2021 Mar 29</Item>
<Item Name="Source" Type="String">BMJ</Item>
<Item Name="AuthorList" Type="List"><Item Name="Author" Type="String">Page MJ</Item></Item>
<Item Name="Title" Type="String">The PRISMA 2020 statement</Item><Item Name="DOI" Type="String">10.1136/bmj.n71</Item>
<Item Name="ArticleIds" Type="List"><Item Name="pubmed" Type="String">33782057</Item>
<Item Name="pmc" Type="String">PMC8005924</Item><Item Name="pmcid" Type="String">pmc-id: PMC8005924;</Item>
</Item></DocSum></eSummaryResult>"""


async def test_database_info_reads_the_repeated_dbinfo_of_the_2019_dtd() -> None:
    searcher = LiteratureSearcher(email="test@example.invalid")
    with patch("pubmed_search.infrastructure.ncbi.utils.Entrez.einfo", return_value=io.BytesIO(EINFO)):
        info = await searcher.get_database_info()

    assert (info["name"], info["count"], info["last_update"]) == ("pubmed", "41630558", "2026/12/23 12:04")
    assert info["fields"][0]["full_name"] == "All Fields"


async def test_summary_rows_take_the_pmcid_from_article_ids() -> None:
    searcher = LiteratureSearcher(email="test@example.invalid")
    with patch("pubmed_search.infrastructure.ncbi.utils.Entrez.esummary", return_value=io.BytesIO(ESUMMARY)):
        rows = await searcher.quick_fetch_summary(["33782057"])

    assert rows[0]["pmc_id"] == "PMC8005924"


def test_a_book_chapter_has_its_page_range() -> None:
    chapter, whole = _rows(CHAPTER, WHOLE_BOOK, pmids=["36315677", "20301295"])
    assert (chapter["pages"], chapter["year"]) == ("85-102", "2021")
    assert whole["pages"] == ""


def test_only_a_chapter_with_a_date_of_its_own_is_dated_by_its_revision() -> None:
    rows = _rows(GENEREVIEWS, STATPEARLS, CHAPTER, WHOLE_BOOK, pmids=["25577942", "30137847", "36315677", "20301295"])
    assert [row["year_of_revision"] for row in rows] == [True, True, False, False]
