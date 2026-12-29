"""Retraction, expression-of-concern, erratum and update detection.

The PubMed path parses a real EFetch-shaped XML document through
``Entrez.read`` (no network), so a regression in how
``CommentsCorrections`` attributes are read fails here rather than in
production. The Wakefield 1998 Lancet record (PMID 9500320) and its
retraction notice (PMID 20137807) are real; the erratum link is illustrative.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

from pubmed_search.application.integrity_report import integrity_text, pubmed_integrity
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.unified.policies import mark_published_preprints
from pubmed_search.domain.entities.article import SourceMetadata, UnifiedArticle
from pubmed_search.domain.services.publication_integrity import (
    STATUS_CORRECTED,
    STATUS_EXPRESSION_OF_CONCERN,
    STATUS_NONE_FOUND,
    STATUS_RETRACTED,
    STATUS_UPDATED,
    assess_integrity,
)
from pubmed_search.infrastructure.ncbi.base import Entrez
from pubmed_search.infrastructure.ncbi.search import SearchMixin
from pubmed_search.presentation.mcp_server.tools.tool_response import format_search_results
from pubmed_search.presentation.mcp_server.tools.unified_formatting import _summary_article_payload
from tests.test_reference_verification_corrections import FakePubMed, _record

RETRACTED_XML = b"""<?xml version="1.0" ?>
<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" \
"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">
<PubmedArticleSet><PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM">
<PMID Version="1">9500320</PMID>
<Article PubModel="Print"><Journal><JournalIssue CitedMedium="Print"><Volume>351</Volume><Issue>9103</Issue>
<PubDate><Year>1998</Year><Month>Feb</Month><Day>28</Day></PubDate></JournalIssue>
<Title>Lancet (London, England)</Title><ISOAbbreviation>Lancet</ISOAbbreviation></Journal>
<ArticleTitle>Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder \
in children.</ArticleTitle>
<Pagination><MedlinePgn>637-41</MedlinePgn></Pagination>
<AuthorList><Author><LastName>Wakefield</LastName><ForeName>A J</ForeName><Initials>AJ</Initials></Author></AuthorList>
<Language>eng</Language>
<PublicationTypeList><PublicationType UI="D016428">Journal Article</PublicationType>
<PublicationType UI="D016441">Retracted Publication</PublicationType></PublicationTypeList></Article>
<CommentsCorrectionsList>
<CommentsCorrections RefType="CommentIn"><RefSource>Lancet. 1998;351(9103):611-2</RefSource>
<PMID Version="1">9500315</PMID></CommentsCorrections>
<CommentsCorrections RefType="RetractionIn"><RefSource>Lancet. 2010 Feb 6;375(9713):445</RefSource>
<PMID Version="1">20137807</PMID></CommentsCorrections>
<CommentsCorrections RefType="ErratumIn"><RefSource>Lancet. 2004;363(9411):750</RefSource>
<PMID Version="1">15016483</PMID></CommentsCorrections>
</CommentsCorrectionsList></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">9500320</ArticleId>
<ArticleId IdType="doi">10.1016/s0140-6736(97)11096-0</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle></PubmedArticleSet>"""


def _parsed_retracted_row() -> dict[str, Any]:
    record = Entrez.read(io.BytesIO(RETRACTED_XML))
    return SearchMixin()._parse_pubmed_article(record["PubmedArticle"][0])


def test_efetch_parse_keeps_only_integrity_links() -> None:
    row = _parsed_retracted_row()

    assert row["comments_corrections"] == [
        {"ref_type": "RetractionIn", "pmid": "20137807", "ref_source": "Lancet. 2010 Feb 6;375(9713):445"},
        {"ref_type": "ErratumIn", "pmid": "15016483", "ref_source": "Lancet. 2004;363(9411):750"},
    ]


def test_retraction_link_outranks_erratum_and_names_the_notice() -> None:
    integrity = assess_integrity([("pubmed", _parsed_retracted_row())])

    assert integrity.status == STATUS_RETRACTED
    assert integrity.caution is True
    assert integrity.badge == "[RETRACTED: notice PMID 20137807 / CORRECTED: notice PMID 15016483]"
    assert integrity.marks == ("retracted:20137807", "corrected:15016483")
    kinds = [notice.kind for notice in integrity.notices]
    # The linked notice supersedes the bare "Retracted Publication" type.
    assert kinds == ["RetractionIn", "ErratumIn"]
    assert integrity.to_dict()["checked_sources"] == ["pubmed"]


def test_a_notice_known_by_its_citation_only_is_the_notice() -> None:
    """27345798: PubMed names the notice by DOI, and "PubMed names none" stood beside it."""
    link = {"ref_type": "RetractionIn", "pmid": "", "ref_source": "10.1016/j.scr.2015.12.021"}
    record = {"publication_types": ["Journal Article", "Retracted Publication"], "comments_corrections": [link]}
    assert [notice.kind for notice in assess_integrity([("pubmed", record)]).notices] == ["RetractionIn"]
    bare = assess_integrity([("pubmed", {**record, "comments_corrections": []})])
    assert [notice.kind for notice in bare.notices] == ["publication_type:retracted publication"]


def test_clean_record_reports_none_found_without_validity_claim() -> None:
    integrity = assess_integrity([("pubmed", {"publication_types": ["Journal Article"], "comments_corrections": []})])

    assert integrity.status == STATUS_NONE_FOUND
    assert integrity.flagged is False
    assert integrity.badge is None
    assert "not a validity judgement" in integrity.to_dict()["note"]


def test_notice_record_is_not_reported_as_the_concern_itself() -> None:
    notice = {
        "publication_types": ["Expression of Concern"],
        "comments_corrections": [{"ref_type": "ExpressionOfConcernFor", "pmid": "111"}],
    }

    integrity = assess_integrity([("pubmed", notice)])

    assert integrity.status == STATUS_NONE_FOUND
    assert integrity.is_notice is True
    assert integrity.badge == "[NOTICE RECORD]"


@pytest.mark.parametrize(
    ("types", "links", "label", "notice_pmids", "marks"),
    [
        # PMID 28919201: retracted by 38552648, replaced by 38548406.
        (
            ["Retracted Publication"],
            [("RetractedandRepublishedIn", "38548406"), ("RetractionIn", "38552648")],
            "retracted",
            ("38552648",),
            ("retracted:38552648", "replaced_by:38548406"),
        ),
        # Without a notice in PubMed the replacement is still not one.
        (
            ["Retracted Publication"],
            [("RetractedandRepublishedIn", "2")],
            "retracted",
            (),
            ("retracted (PubMed names no notice)", "replaced_by:2"),
        ),
        # 34491352: the link alone is the notice for some journals, the replacement for others.
        ([], [("RetractedandRepublishedIn", "2")], "retracted", (), ("retracted", "retracted_and_republished_in:2")),
        # 38552648 and 26101093: the replacement is that of the article the notice is about.
        (
            ["Retraction Notice"],
            [("RetractionOf", "28919201"), ("RetractedandRepublishedIn", "38548406")],
            "notice_record",
            (),
            ("notice_record", "republished_article:38548406"),
        ),
        (
            ["Retraction Notice"],
            [("RetractedandRepublishedIn", "26297300")],
            "notice_record",
            (),
            ("notice_record", "republished_article:26297300"),
        ),
        # 42474065: "from" on a notice is the article it retracts.
        (
            ["Retraction Notice"],
            [("RetractedandRepublishedFrom", "38879739"), ("RetractionOf", "38879739")],
            "notice_record",
            (),
            ("notice_record",),
        ),
        # 30552098, 32950400: the corrected article itself, which PubMed types as an erratum too.
        (
            ["Published Erratum", "Corrected and Republished Article"],
            [("ErratumFor", "23959596"), ("RepublishedFrom", "23959596")],
            "updated",
            (),
            ("republished_from:23959596",),
        ),
        # 41910351: a corrigendum typed the same way, without the link.
        (
            ["Published Erratum", "Corrected and Republished Article"],
            [("ErratumFor", "39278848")],
            "notice_record",
            (),
            ("notice_record",),
        ),
        # An erratum that was retracted itself.
        (
            ["Published Erratum", "Retracted Publication"],
            [("ErratumFor", "1"), ("RetractionIn", "2")],
            "retracted",
            ("2",),
            ("retracted:2", "notice_record"),
        ),
        # PubMed files the notice under this type, never the article.
        (["Expression of Concern"], [], "notice_record", (), ("notice_record",)),
        # 41760287, 7955120: the most serious mark does not hide the others.
        (
            [],
            [("ErratumIn", "42888002"), ("ExpressionOfConcernIn", "42888002"), ("ErratumIn", "43126518")],
            "expression_of_concern",
            ("42888002",),
            ("expression_of_concern:42888002", "corrected:42888002", "corrected:43126518"),
        ),
        (
            ["Retracted Publication"],
            [("ErratumIn", ""), ("RetractionIn", "7767995")],
            "retracted",
            ("7767995",),
            ("retracted:7767995", "corrected (PubMed names no notice)"),
        ),
        # 24052967: "updated" is another version, not a notice.
        ([], [("RepublishedIn", "24037397")], "updated", (), ("republished_in:24037397",)),
        ([], [("UpdateIn", "5")], "updated", (), ("newer_version:5",)),
        ([], [], "none_found", (), ()),
    ],
)
def test_every_mark_is_named_and_a_replacement_is_no_notice(
    types: list[str], links: list[tuple[str, str]], label: str, notice_pmids: tuple[str, ...], marks: tuple[str, ...]
) -> None:
    row = {
        "publication_types": types,
        "comments_corrections": [{"ref_type": kind, "pmid": pmid} for kind, pmid in links],
    }

    integrity = assess_integrity([("pubmed", row)])

    assert (integrity.label, integrity.notice_pmids, integrity.marks) == (label, notice_pmids, marks)
    assert integrity.to_dict().get("marks", []) == list(marks)


def test_an_erratum_without_a_pmid_is_marked_with_pubmeds_citation() -> None:
    # 20739054: PubMed cites the erratum but has no record of it.
    cited = {"ref_type": "ErratumIn", "pmid": "", "ref_source": "Lancet. 2011 Jan 29;377(9763):382"}
    later = {"ref_type": "ErratumIn", "pmid": "42888002", "ref_source": "Lancet. 2012;379(1):1"}

    integrity = assess_integrity([("pubmed", {"comments_corrections": [cited, later]})])

    assert integrity.marks == ("corrected:42888002", "corrected (no PMID: Lancet. 2011 Jan 29;377(9763):382)")
    assert integrity.notice_pmids == integrity.linked_notices == ("42888002",)
    assert integrity.badge == (
        "[CORRECTED: notice PMID 42888002; notice without a PMID: Lancet. 2011 Jan 29;377(9763):382]"
    )


def test_a_notice_pubmed_gives_with_and_without_its_pmid_is_one_notice() -> None:
    # 24355639: the same page twice. 21518977: three errata, of which one has a record.
    place = "J Am Coll Cardiol. 2014 Feb 25;63(7):746"
    linked = {"ref_type": "ErratumIn", "pmid": "29986374", "ref_source": f"{place}. doi: 10.1016/j.jacc.2013.12.004."}
    bare = {"ref_type": "ErratumIn", "pmid": "", "ref_source": place}
    other = {"ref_type": "ErratumIn", "pmid": "", "ref_source": "Circulation. 2011 May 31;123(21):e616"}
    unread = {"ref_type": "ErratumIn", "pmid": "", "ref_source": "J Am Coll Cardiol. 2014 Feb 25"}
    concern = {"ref_type": "ExpressionOfConcernIn", "pmid": "", "ref_source": place}

    def marks(*links: dict[str, str]) -> tuple[str, ...]:
        return assess_integrity([("pubmed", {"comments_corrections": list(links)})]).marks

    assert marks(bare, linked) == ("corrected:29986374",)
    assert len(marks(linked, other)) == len(marks(linked, unread)) == len(marks(linked, concern)) == 2
    old = {**bare, "ref_source": "Lancet 1995 Oct 7;346(8980):980"}
    assert marks(old, {**linked, "ref_source": "Lancet. 1995 Oct 7;346(8980):980."}) == ("corrected:29986374",)


@pytest.mark.parametrize(
    ("row", "label", "marks"),
    [
        # 16339148: PubMed renamed the study itself; the link leads to its own DOI.
        (
            {"title": "Withdrawal: Factor X inhibits Y", "abstract": "Factor X is potent.", "source": "10.1000/OWN.1"},
            "retracted",
            ("retracted", "retracted_and_republished_in (no PMID: 10.1000/OWN.1)"),
        ),
        # 36961283: the abstract became the withdrawal statement, which names the record's own DOI.
        (
            {
                "title": "Withdrawal: Early detection in crops. A review.",
                "abstract": "Early detection (https://doi.org/10.1000/own.1) has been withdrawn.",
                "pmid": "2",
            },
            "retracted",
            ("retracted", "replaced_by:2"),
        ),
        # 36372952: the same under a notice's title.
        (
            {"title": "Withdrawal Notice.", "abstract": "Cancer Med. doi: 10.1000/own.1. The above", "pmid": "2"},
            "retracted",
            ("retracted", "replaced_by:2"),
        ),
        # 39172002: typed as a notice, and the withdrawn article's own record.
        (
            {"title": "WITHDRAWAL: Prediction", "types": ["Retraction Notice"], "source": "10.1000/own.1"},
            "retracted",
            ("retracted", "retracted_and_republished_in (no PMID: 10.1000/own.1)", "notice_record"),
        ),
        # 32572966: a notice about an article with another DOI.
        (
            {
                "title": "Withdrawal: Slow pathway ablation, by S A",
                "source": "Int J. doi: 10.1000/own.12.",
                "pmid": "2",
            },
            "notice_record",
            ("notice_record", "republished_article:2"),
        ),
    ],
)
def test_a_withdrawn_article_is_not_taken_for_the_notice_of_it(
    row: dict[str, Any], label: str, marks: tuple[str, ...]
) -> None:
    link = {
        "ref_type": "RetractedandRepublishedIn",
        "pmid": row.get("pmid", ""),
        "ref_source": row.get("source", ""),
    }
    record = {**row, "publication_types": row.get("types", []), "doi": "10.1000/Own.1", "comments_corrections": [link]}

    integrity = assess_integrity([("pubmed", record)])

    assert (integrity.label, integrity.marks) == (label, marks)


def test_a_notice_names_the_republished_article() -> None:
    links = [("RetractionOf", "23432189"), ("RepublishedIn", "29897866")]
    row = {
        "publication_types": ["Retraction Notice"],
        "comments_corrections": [{"ref_type": kind, "pmid": pmid} for kind, pmid in links],
    }

    assert assess_integrity([("pubmed", row)]).badge == "[NOTICE RECORD: republished article PMID 29897866]"
    report = pubmed_integrity(row)
    assert (report["status"], report["caution"]) == ("none_found", False)
    assert integrity_text(report).endswith("not a study; republished article 29897866")


def test_a_republication_without_a_pmid_is_named_by_its_citation() -> None:
    link = {"ref_type": "RetractedandRepublishedIn", "pmid": "", "ref_source": "10.1000/own.1"}
    row = {"doi": "10.1000/own.1", "comments_corrections": [link]}

    assert integrity_text(pubmed_integrity(row)) == "RETRACTED: retracted and republished in 10.1000/own.1"


def test_a_replacement_is_named_as_one_in_the_text_of_a_check() -> None:
    links = [("RetractedandRepublishedIn", "38548406"), ("RetractionIn", "2")]
    row = {"comments_corrections": [{"ref_type": kind, "pmid": pmid} for kind, pmid in links]}

    report = pubmed_integrity(row)

    assert report["notices"][0]["version"] == "replaced_by"
    assert integrity_text(report) == "RETRACTED: 2; replaced by 38548406"


@pytest.mark.parametrize(
    ("title", "kind", "label"),
    [
        # PubMed files these notices as plain articles (PMIDs 36809319, 32572966, 15914757, 35258574).
        ("Notice of Retraction and Replacement. Ellison-Barnes et al.", "RetractedandRepublishedIn", "notice_record"),
        ("Withdrawal: Empirical slow pathway ablation", "RetractedandRepublishedIn", "notice_record"),
        ("Correcting the literature--retraction and republication.", "RetractedandRepublishedIn", "notice_record"),
        ("Notice of Retraction and Replacement. Anderson et al.", "RetractedandRepublishedFrom", "notice_record"),
        # The articles: 28006987, 34491352, 37776867.
        ("WITHDRAWN: Poor feeding in a term infant.", "RetractedandRepublishedIn", "retracted"),
        ("Marijuana legalization and use", "RetractedandRepublishedIn", "retracted"),
        ("Retraction and replacement: Stripes in ball pythons", "RetractedandRepublishedFrom", "updated"),
        ("Alcohol withdrawal: a trial", "ErratumIn", "corrected"),
    ],
)
def test_a_notice_filed_as_an_article_is_known_by_its_title(title: str, kind: str, label: str) -> None:
    row = {"title": title, "comments_corrections": [{"ref_type": kind, "pmid": "2"}]}

    assert assess_integrity([("pubmed", row)]).label == label


def test_openalex_and_crossref_notices_are_merged() -> None:
    crossref = {
        "updated-by": [
            {
                "type": "expression_of_concern",
                "DOI": "10.1000/eoc",
                "source": "retraction-watch",
                "updated": {"date-parts": [[2024, 3, 5]]},
            },
            {"type": "correction", "DOI": "10.1000/corr", "source": "publisher"},
        ]
    }

    integrity = assess_integrity([("crossref", crossref), ("openalex", {"is_retracted": False})])

    assert integrity.status == STATUS_EXPRESSION_OF_CONCERN
    first = integrity.notices[0].to_dict()
    assert first == {
        "status": STATUS_EXPRESSION_OF_CONCERN,
        "source": "crossref:retraction-watch",
        "kind": "expression_of_concern",
        "doi": "10.1000/eoc",
        "date": "2024-03-05",
    }
    assert integrity.checked_sources == ("crossref", "openalex")

    retracted = assess_integrity([("openalex", {"is_retracted": True})])
    assert retracted.status == STATUS_RETRACTED


def test_unified_article_surfaces_integrity_in_full_and_summary_records() -> None:
    article = UnifiedArticle.from_pubmed(_parsed_retracted_row())

    assert article.to_dict()["integrity"]["status"] == STATUS_RETRACTED
    summary = _summary_article_payload(article, rank=1, include_rank_scores=False)
    assert summary["integrity"]["notices"][0]["pmid"] == "20137807"

    clean = UnifiedArticle(
        title="Clean",
        primary_source="pubmed",
        pmid="1",
        sources=[SourceMetadata(source="pubmed", raw_data={"comments_corrections": []})],
    )
    # Clean summary rows stay small: no integrity block at all.
    assert "integrity" not in _summary_article_payload(clean, rank=1, include_rank_scores=False)


def test_fetch_markdown_shows_integrity_line() -> None:
    text = format_search_results([_parsed_retracted_row()])

    assert "Integrity: ⛔ [RETRACTED: notice PMID 20137807 / CORRECTED: notice PMID 15016483]" in text


async def test_reference_list_raises_integrity_alerts() -> None:
    record = _record(
        "9500320",
        title="Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children.",
        authors=["Wakefield AJ"],
        journal="Lancet (London, England)",
        journal_abbrev="Lancet",
        year="1998",
        volume="351",
        issue="9103",
        pages="637-41",
    )
    record["publication_types"] = ["Journal Article", "Retracted Publication"]
    record["comments_corrections"] = [{"ref_type": "RetractionIn", "pmid": "20137807"}]
    corrected = _record(
        "7772368",
        title="The post-anesthesia recovery score revisited.",
        authors=["Aldrete JA"],
        journal="Journal of clinical anesthesia",
        journal_abbrev="J Clin Anesth",
        year="1995",
        volume="7",
        issue="1",
        pages="89-91",
    )
    corrected["comments_corrections"] = [{"ref_type": "ErratumIn", "pmid": "8000000"}]
    references = (
        "1. Wakefield AJ. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental "
        "disorder in children. Lancet. 1998;351(9103):637-41.\n"
        "2. Aldrete JA. The post-anesthesia recovery score revisited. J Clin Anesth. 1995;7(1):89-91.\n"
    )

    report = await ReferenceVerificationService(FakePubMed([record, corrected])).verify_reference_list(references)

    alerts = {alert["pmid"]: alert for alert in report["integrity_alerts"]}
    assert alerts["9500320"]["status"] == STATUS_RETRACTED
    assert alerts["7772368"]["status"] == STATUS_CORRECTED
    retracted_row = report["results"][0]
    assert retracted_row["status"] == "verified"
    assert retracted_row["notes"][0].startswith("Cited work is flagged retracted")


# ----------------------------------------------------------------------------
# Crossref update links (live /works records from 2026, trimmed)
# ----------------------------------------------------------------------------


def _link(doi: str, kind: str, source: str = "publisher") -> dict[str, Any]:
    return {
        "DOI": doi,
        "type": kind,
        "source": source,
        "updated": {"date-parts": [[2024, 1, 15]], "date-time": "2024-01-15T00:00:00Z", "timestamp": 1705276800000},
    }


def _crossref(doi: str, title: str, *, to: list[Any] | None = None, by: list[Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"DOI": doi, "title": [title]}
    if to is not None:
        record["update-to"] = to
    if by is not None:
        record["updated-by"] = by
    return record


def test_crossref_new_version_of_a_cochrane_review_is_not_a_notice() -> None:
    record = _crossref(
        "10.1002/14651858.cd013071.pub2",
        "Testosterone replacement in men with sexual dysfunction",
        to=[_link("10.1002/14651858.cd013071", "new_version")],
    )
    integrity = assess_integrity([("crossref", record)])
    assert (integrity.status, integrity.is_notice, integrity.badge) == (STATUS_NONE_FOUND, False, None)

    # The superseded version still says that a newer one exists.
    older = _crossref(
        "10.1002/14651858.cd013071", "Testosterone", by=[_link("10.1002/14651858.cd013071.pub2", "new_version")]
    )
    assert assess_integrity([("crossref", older)]).status == STATUS_UPDATED


def test_crossref_self_references_do_not_make_a_notice() -> None:
    doi = "10.1101/2020.01.30.927871"
    links = [_link(doi.upper(), "retraction", "retraction-watch")]
    withdrawn = assess_integrity([("crossref", _crossref(doi, "Uncanny similarity of inserts", to=links, by=links))])
    assert (withdrawn.status, withdrawn.is_notice) == (STATUS_RETRACTED, False)

    version = [_link("10.21203/rs.3.rs-1/v2", "new_version")]
    current = assess_integrity([("crossref", _crossref("10.21203/rs.3.rs-1/v2", "A preprint", to=version, by=version))])
    assert (current.status, current.is_notice) == (STATUS_NONE_FOUND, False)


@pytest.mark.parametrize(
    ("doi", "title", "to", "by"),
    [
        (
            "10.2166/ws.2026.139",
            "Retraction:\n                    <i>Water Supply</i>\n (2024) 24 (5), 1498–1514: Spatial distribution",
            [
                _link("10.2166/ws.2024.110", "retraction", "retraction-watch"),
                _link("10.2166/ws.2024.110", "retraction"),
            ],
            [_link("10.2166/ws.2024.110", "retraction")],
        ),
        (  # No Retraction Watch entry on either side.
            "10.2166/ws.2024.150",
            "Retraction: <i>Water Supply</i> 21 (4): 1514–1524: Evaluating the stormwater management model",
            [_link("10.2166/ws.2021.027", "retraction")],
            [_link("10.2166/ws.2021.027", "retraction")],
        ),
        (
            "10.1016/S0140-6736(20)31324-6",
            "Retraction—Hydroxychloroquine or chloroquine with or without a macrolide for treatment of COVID-19",
            [_link("10.1016/s0140-6736(20)31180-6", "retraction", "retraction-watch")],
            [_link("10.1016/s0140-6736(20)31180-6", "retraction")],
        ),
        (
            "10.2166/ws.2026.163",
            "Expression of Concerns: <i>Water Supply</i> (2025) 25 (4), 749–763",
            [_link("10.2166/ws.2025.036", "expression_of_concern")],
            [_link("10.2166/ws.2025.036", "expression_of_concern")],
        ),
        (
            "10.4103/0974-1208.165155",
            "Understanding implantation window, a crucial phenomenon: Retraction",
            [_link("10.4103/0974-1208.97777", "retraction")],
            [_link("10.4103/0974-1208.97777", "retraction")],
        ),
        (
            "10.2166/wrd.2026.025",
            "Erratum: Water Reuse, Quality assessment and microbial monitoring",
            [_link("10.2166/wrd.2026.095", "correction")],
            [_link("10.2166/wrd.2026.095", "correction")],
        ),
        (  # Placeholder for the DOI of the corrected article.
            "10.61186/phypha.28.4.494",
            'Corrigendum to "The evaluation of synergistic effects"',
            [_link("10.61186/phypha.28.4.1", "corrigendum")],
            [_link("10.61186/phypha.28.4.1", "corrigendum")],
        ),
    ],
)
def test_crossref_notice_with_links_in_both_directions_is_a_notice_not_a_retracted_article(
    doi: str, title: str, to: list[Any], by: list[Any]
) -> None:
    integrity = assess_integrity([("crossref", _crossref(doi, title, to=to, by=by))])

    assert (integrity.status, integrity.is_notice, integrity.badge) == (STATUS_NONE_FOUND, True, "[NOTICE RECORD]")


@pytest.mark.parametrize(
    ("doi", "title", "to_source", "by_source"),
    [
        # Retraction Watch sits on the wrong side of this genuinely retracted article.
        (
            "10.4103/jisppd.jisppd_160_20",
            "Relationship between dental fluorosis and I.Q of school going children",
            "retraction-watch",
            "publisher",
        ),
        ("10.2166/ws.2021.027", "Retracted: Evaluating the stormwater management model", "publisher", "publisher"),
        ("10.1016/x", "RETRACTED: Hydroxychloroquine or chloroquine", "publisher", "publisher"),
        # Article titles that merely start with a notice word.
        ("10.2166/ws.2020.001", "Removal of arsenic from drinking water", "publisher", "publisher"),
        ("10.1000/a", "Withdrawal of antihypertensive drugs in older people", "publisher", "publisher"),
        ("10.1000/b", "Retraction of the tympanic membrane in children", "publisher", "publisher"),
        # A notice title does not overrule Retraction Watch.
        ("10.1007/s00335-023-10003-6", "Retraction Note: MiR-519d-3p", "publisher", "retraction-watch"),
    ],
)
def test_crossref_retraction_is_never_cleared_when_the_direction_is_uncertain(
    doi: str, title: str, to_source: str, by_source: str
) -> None:
    other = "10.4103/0970-4388.322493"
    record = _crossref(
        doi, title, to=[_link(other, "retraction", to_source)], by=[_link(other, "retraction", by_source)]
    )

    integrity = assess_integrity([("crossref", record)])

    assert integrity.status == STATUS_RETRACTED
    assert integrity.is_notice is title.startswith("Retraction Note")
    assert integrity.badge == ("[RETRACTED / NOTICE RECORD]" if integrity.is_notice else "[RETRACTED]")


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("err", STATUS_CORRECTED),
        ("corrected", STATUS_CORRECTED),
        ("corrected-article", STATUS_CORRECTED),
        ("Erratum", STATUS_CORRECTED),
        ("publisher-note", STATUS_UPDATED),
        ("retration", STATUS_RETRACTED),
        ("comment", STATUS_NONE_FOUND),
        ("article", STATUS_NONE_FOUND),
    ],
)
def test_crossref_live_update_type_spellings(kind: str, status: str) -> None:
    record = _crossref("10.1016/j.jef.2016.03.002", "Korean diet", by=[_link("10.1016/j.jef.2016.04.001", kind)])
    assert assess_integrity([("crossref", record)]).status == status

    notice = _crossref("10.1016/j.jef.2016.04.001", "Erratum", to=[_link("10.1016/j.jef.2016.03.002", kind)])
    assert assess_integrity([("crossref", notice)]).is_notice is (status != STATUS_NONE_FOUND)


def test_a_preprint_points_at_its_published_version_in_the_same_list() -> None:
    link = {"ref_type": "UpdateOf", "pmid": "39802794", "ref_source": "medRxiv. 2025. doi: 10.1101/2024.12.31.1."}
    final = UnifiedArticle(
        title="Trial",
        primary_source="pubmed",
        pmid="40972137",
        sources=[SourceMetadata(source="pubmed", raw_data={"comments_corrections": [link]})],
    )
    indexed = UnifiedArticle(title="Trial (preprint)", primary_source="pubmed", pmid="39802794")
    server_copy = UnifiedArticle(title="Trial (preprint)", primary_source="europe_pmc", doi="10.1101/2024.12.31.1")
    other = UnifiedArticle(title="Other", primary_source="pubmed", pmid="1")

    mark_published_preprints([indexed, final, server_copy, other])

    assert "40972137" in str(indexed.published_as) and indexed.published_as == server_copy.published_as
    assert final.published_as is None and other.published_as is None
    assert "published_as" in _summary_article_payload(indexed, rank=1, include_rank_scores=False)
