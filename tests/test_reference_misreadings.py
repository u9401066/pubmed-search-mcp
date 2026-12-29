"""References that were once read wrongly, each with the PubMed record it cites.

``misread_records.json`` holds PubMed records as recorded from EFetch, without
abstracts. A wrong reference must not pass as correct, and a correct one must
not be called wrong, so most tests here check both. No test uses the network.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.authors import check_co_authors
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.matching import build_comparison
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.reference_list import holds_several_works, split_reference_list
from pubmed_search.application.reference_verification.unresolved import cited_place
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import Entrez
from tests.test_reference_verification_corrections import FakePubMed

if TYPE_CHECKING:
    from collections.abc import Sequence

RECORDS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "reference_styles" / "misread_records.json").read_text(encoding="utf-8")
)

LUBIS = (
    "Lubis LD, Dina S, Khaidirman DK. Primary Bartholin Adenocarcinoma: a Rare Case and Radiotherapy as Definitive "
    "Treatment. Folia Med (Plovdiv). 2021;63(6):985-989."
)
EASMON = "Easmon CS, Ison CA. Gardnerella vaginalis. Lancet. 1983;2(8345):343-4."
CURTISS = "Curtiss LK, Tobias PS. Emerging role of Toll-like receptors in atherosclerosis. J Lipid Res. {place}."
LUBIS_APA = (
    "Lubis, L. D., Dina, S., & Khaidirman, D. K. (2021). Primary Bartholin adenocarcinoma: a rare case and "
    "radiotherapy as definitive treatment. Folia Medica, 63(6), 985–989."
)
LUBIS_HARVARD = (
    "Lubis, L.D., Dina, S. and Khaidirman, D.K. (2021) ‘Primary Bartholin adenocarcinoma: a rare case and "
    "radiotherapy as definitive treatment’, Folia Medica, 63(6), pp. 985–989."
)
LUBIS_NATURE = (
    "Lubis, L. D., Dina, S. & Khaidirman, D. K. Primary Bartholin adenocarcinoma: a rare case and radiotherapy as "
    "definitive treatment. Folia Med. 63, 985–989 (2021)."
)
INVENTED = (
    "Pemberton MJ, Chen L. Metformin and the progression of keratoconus in adolescents with obesity. "
    "Gut. 2014;63(8):1201-9."
)


async def _check(text: str, records: Sequence[dict[str, Any]] = RECORDS) -> dict[str, Any]:
    return await ReferenceVerificationService(FakePubMed(list(records))).verify_reference(text, index=1)


async def _verdict(text: str) -> tuple[str, dict[str, str]]:
    """The verdict and, for each corrected field, what the record has."""
    row = await _check(text)
    return reference_verdict(row), {item["field"]: item["pubmed"] for item in row["corrections"]}


# --- a reference without its number, and two references in one entry -------------------


@pytest.mark.parametrize("width", [1000, 60])
def test_a_reference_without_its_number_is_an_entry_of_its_own(width: int) -> None:
    import textwrap

    lines = [f"1. {LUBIS}", INVENTED, f"2. {EASMON}"]
    text = "\n".join("\n".join(textwrap.wrap(line, width, break_on_hyphens=False)) for line in lines)
    assert split_reference_list(text) == [LUBIS, INVENTED, EASMON]


def test_references_after_the_last_number_are_entries_without_their_heading() -> None:
    second = "Okonkwo C, Baker T. Ketamine versus propofol in camel surgery. Vet J. 2011;188(2):140-6."
    text = f"1. {LUBIS}\n2. {EASMON}\n\nSupplementary references\n\n{INVENTED}\n\n{second}\n"
    assert split_reference_list(text) == [LUBIS, EASMON, INVENTED, second]


@pytest.mark.parametrize(
    "rest",
    [
        "doi:10.3897/folmed.63.e58860",
        "Epub 2021 Dec 31.",
        "Retraction in: Folia Med (Plovdiv). 2022;64(1):1.",
        "Available from: https://example.org/paper/2021/63",
    ],
)
def test_what_belongs_to_a_reference_stays_with_it(rest: str) -> None:
    assert split_reference_list(f"1. {LUBIS}\n{rest}\n2. {EASMON}") == [f"{LUBIS} {rest}", EASMON]
    assert not holds_several_works(f"{LUBIS} {rest}")


@pytest.mark.parametrize(
    "line",
    [
        "World Health Organization. Global tuberculosis report 2019. Geneva: WHO; 2019.",
        "Maria Pemberton, Li Chen. Metformin and the progression of keratoconus in adolescents. Gut. 2014.",
        'M. J. Pemberton and L. Chen, "Metformin and keratoconus in adolescents," Gut, 2014.',
        "ClinicalTrials.gov. Metformin in keratoconus. NCT01234567. 2014.",
        "Centers for Disease Control and Prevention. National diabetes statistics report. "
        "https://www.cdc.gov/diabetes. Accessed March 3, 2023.",
        "Metformin and the progression of keratoconus in adolescents. Gut 2014.",
        "Free fatty acids and the progression of keratoconus in adolescents. Gut. 2014;63(8):1201-9.",
        "Correct dosing of metformin in adolescents. Gut. 2014;63(8):1201-9.",
        "Comment on metformin in adolescents with obesity. Gut. 2014;63(8):1201-9.",
        "Response to: metformin in adolescents with obesity. Gut. 2014;63(8):1201-9.",
        "This study shows that metformin works in keratoconus. Gut. 2014.",
        "5-HT receptors and metformin in adolescents. Gut. 2014;63(8):1201-9.",
        "12-month outcomes of metformin in adolescents. Gut. 2014;63(8):1201-9.",
        "p53 and metformin in keratoconus. Nature. 2001;411:1-9.",
        "World Health Organization. Global tuberculosis report. Geneva.",
    ],
)
@pytest.mark.parametrize("style", [LUBIS, LUBIS_APA, LUBIS_HARVARD, LUBIS_NATURE])
async def test_any_line_behind_a_finished_reference_is_a_row_or_a_warning(style: str, line: str) -> None:
    assert split_reference_list(f"1. {style}\n{line}\n2. {EASMON}") == [style, line, EASMON]
    assert split_reference_list(f"1. {EASMON}\n2. {style}\n\n{line}\n") == [EASMON, style, line]
    if any(map(str.isdigit, line)):
        # Without a year or a link it could be a remark; on a line of its own it is a row.
        assert (await _verdict(f"{style} {line}"))[0] == "UNSURE"


@pytest.mark.parametrize("mark", ["- ", "• ", "* ", "a) ", "2a. ", "S1. "])
def test_a_reference_with_another_mark_than_a_number_is_an_entry_without_the_mark(mark: str) -> None:
    assert split_reference_list(f"1. {LUBIS}\n{mark}{INVENTED}\n2. {EASMON}") == [LUBIS, INVENTED, EASMON]


@pytest.mark.parametrize("joint", ["", " | ", " / ", " • ", " - ", "; see also ", " 2. ", " https://doi.org/10.1/x "])
async def test_no_joint_hides_the_second_of_two_references(joint: str) -> None:
    for first in (LUBIS, LUBIS_APA, LUBIS_HARVARD, LUBIS_NATURE):
        assert (await _verdict(f"{first}{joint}{INVENTED}"))[0] == "UNSURE"


def test_a_journal_and_place_after_a_cited_title_are_no_line_of_their_own() -> None:
    text = (
        f"1. Peralta V. Corrigendum to 'A clinical staging model' Psychiatry Res. 2023; 322:115109.\n{{}}\n2. {EASMON}"
    )
    assert len(split_reference_list(text.format("Psychiatry Res. 2025;349:116530."))) == 2


def test_a_wrapped_supplement_number_is_no_item_number() -> None:
    first = "Walesby RK. Early experience with a bileaflet valve. J Cardiovasc Surg. 1994;35(6 Suppl"
    assert len(split_reference_list(f"1. {first}\n1):51-2.\n2. {EASMON}")) == 2


async def test_an_entry_with_two_references_is_never_ok() -> None:
    row = await _check(f"{LUBIS} {INVENTED}")
    assert (reference_verdict(row), row["corrections"]) == ("UNSURE", [])
    assert row["holds_several_references"] is True
    assert "holds more than one reference" in reference_findings(row)[0]


async def test_an_unknown_entry_with_two_references_is_not_called_not_found() -> None:
    row = await _check(f"{INVENTED} {LUBIS}", records=[])
    assert (row["status"], reference_verdict(row)) == ("unresolved", "UNSURE")
    assert "holds more than one reference" in reference_findings(row)[0]


def test_a_title_that_cites_another_paper_is_one_reference() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "23264296")
    text = f"Rizzo MR, Barbieri M, Marfella R, Paolisso G. {record['title']} Diabetes Care. 2013;36(1):e13."
    assert split_reference_list(f"1. {text}\n2. {EASMON}") == [text, EASMON]
    # Two places look like two references until a record confirms the title.
    assert holds_several_works(text)
    assert not holds_several_works(text, title=record["title"].rstrip("."))


@pytest.mark.parametrize(
    "addition",
    [
        "Accessed March 3, 2023.",
        "[Accessed 3 March 2023].",
        "(Accessed: 3 March 2023).",
        "Retrieved March 3, 2023, from https://example.org/x",
        "[Google Scholar] [CrossRef] [PubMed]",
        "[PubMed: 35851231]",
        "https://doi.org/10.3897/folmed.63.e57633. Published online March 3, 2021.",
        "Review.",
        "Free full text.",
        "Erratum in: J Clin Oncol. 2022;30(4):456. Comment in: Lancet. 2022;377:464-5.",
        "Retraction in: Smith J, Doe K. J Clin Oncol. 2022;30(4):456.",
        "Published correction appears in JAMA. 2022;307(3):250.",
        "This landmark study (2021; 45 patients) changed practice.",
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        LUBIS,
        LUBIS_APA,
        LUBIS_HARVARD,
        LUBIS_NATURE,
        "Lubis, Lokot Donna, et al. “Primary Bartholin Adenocarcinoma: a Rare Case and Radiotherapy as Definitive "
        "Treatment.” Folia Medica, vol. 63, no. 6, 2021, pp. 985–989.",
        "Lubis, Lokot Donna, Sarah Dina, and Derissa Khairina Khaidirman. “Primary Bartholin Adenocarcinoma: a Rare "
        "Case and Radiotherapy as Definitive Treatment.” Folia Medica 63, no. 6 (2021): 985–989.",
    ],
)
async def test_what_stands_behind_the_pages_is_no_part_of_them(text: str, addition: str) -> None:
    assert await _verdict(f"{text} {addition}") == ("OK", {})
    assert split_reference_list(f"1. {text}\n{addition}\n2. {EASMON}") == [f"{text} {addition}", EASMON]


def test_a_title_that_opens_like_an_addition_is_a_title() -> None:
    title = "Reply to: Tolerance, Decision-Making Processes and Medication Trials in Pregnancy"
    parsed = parse_reference_text(
        f"Quattrini, E., & Keelan, J. A. (2025). {title}. Journal of Obstetrics, 65(3), 423.", index=1
    )
    assert (parsed.title, parsed.volume, parsed.first_page) == (title, "65", "423")


# --- words added in front of the title -------------------------------------------------


@pytest.mark.parametrize("added", ["No benefit. ", "Erratum: ", "Letter: ", "Unrelated opinion by the press: "])
@pytest.mark.parametrize(
    "text",
    [
        "Marler P, Peters S, Ball GF, et al. {added}{title}. Nature. 1988;336(6201):770-2.",
        "Marler, P. et al. (1988) ‘{added}{title}’, Nature, 336(6201), pp. 770–772.",
        "Marler, P, et al. “{added}{title}.” Nature, vol. 336, no. 6201, 1988, pp. 770–772.",
        "Marler, P., Peters, S. & Ball, G. F. {added}{title}. Nature 336, 770–772 (1988).",
    ],
)
async def test_words_added_before_the_title_are_a_wrong_title(text: str, added: str) -> None:
    title = "The role of sex steroids in the acquisition and production of birdsong"
    assert await _verdict(text.format(added=added, title=title)) == ("FIX", {"title": f"{title}."})
    assert await _verdict(text.format(added="", title=title)) == ("OK", {})


# --- the authors after the first -------------------------------------------------------

LUBIS_TITLE = "Primary Bartholin Adenocarcinoma: a Rare Case and Radiotherapy as Definitive Treatment"


@pytest.mark.parametrize(
    "text",
    [
        "Lubis LD, Pemberton L, Okonkwo C. {title}. Folia Med (Plovdiv). 2021;63(6):985-989.",
        "Lubis LD, Pemberton L, Okonkwo C, et al. {title}. Folia Med (Plovdiv). 2021;63(6):985-989.",
        "Lubis, L. D., Pemberton, L., & Okonkwo, C. (2021). {title}. Folia Medica, 63(6), 985–989.",
        "Lubis, L.D., Pemberton, L. and Okonkwo, C. (2021) ‘{title}’, Folia Medica, 63(6), pp. 985–989.",
        "Lubis, Lokot Donna, Laura Pemberton, and Chidi Okonkwo. “{title}.” Folia Medica 63, no. 6 (2021): 985–989.",
        "Lubis, L D, Laura Pemberton, and Chidi Okonkwo. “{title}.” Folia Medica 63, no. 6 (2021): 985–989.",
        "Lubis, L. D., Pemberton, L. & Okonkwo, C. {title}. Folia Med. 63, 985–989 (2021).",
    ],
)
async def test_invented_co_authors_are_named_in_every_style(text: str) -> None:
    row = await _check(text.format(title=LUBIS_TITLE))
    assert (reference_verdict(row), [item["field"] for item in row["corrections"]]) == ("FIX", ["authors"])
    assert "Pemberton" in reference_findings(row)[0] and "Okonkwo" in reference_findings(row)[0]
    assert "PubMed has Lubis, Dina, Khaidirman" in reference_findings(row)[0]


@pytest.mark.parametrize(
    ("pmid", "authors"),
    [
        ("20512390", "Perez-Garcia V, Izquierdo MM"),
        ("20512390", "Pérez García V, Martínez MM"),
        ("36704086", "Heck, Laura, Vivian Weissheimer, Hungaro Duarte, and Marcus Vinicius Reis So"),
        ("36704086", "Heck L, Da Rosa RA, Duarte MAH, So MVR"),
        ("41258320", "Baqapuri HI, Terneusen A, Luehrs M, ... Linden D"),
        ("41258320", "Baqapuri HI, Linden D, Neuripides Study Group"),
        ("30959190", "Wotton CJ, Green J, Million Women Study"),
        ("35851231", "Lubis LD, et al"),
        ("35851231", "Lubis LD, Khaidirman DK"),
    ],
)
def test_other_spellings_and_shorter_lists_are_the_same_authors(pmid: str, authors: str) -> None:
    record = next(item for item in RECORDS if item["pmid"] == pmid)
    assert check_co_authors(authors, record).missing == ()


@pytest.mark.parametrize(
    ("pmid", "authors"),
    [
        ("32105699", "HOOGENKAMP MA, BRANDT BW, DE SOET JJ, CRIELAARD W"),
        ("32105699", "HOOGENKAMP MA, DE SOET J.J."),
        ("34279746", "Yue Qiang, Cai Mingfei, Xiao Bo, Zhan Qiong, Zeng Chang"),
    ],
)
def test_a_short_part_of_a_name_is_not_taken_for_the_name(pmid: str, authors: str) -> None:
    record = next(item for item in RECORDS if item["pmid"] == pmid)
    check = check_co_authors(authors, record)
    assert (check.missing, check.other_initials, check.agree) == ((), (), True)
    assert check_co_authors(f"{authors}, PEMBERTON M", record).missing == ("PEMBERTON",)


async def test_initials_that_fit_no_author_of_that_surname_are_mentioned() -> None:
    text = (
        "Wang X, {others}. Proportional scaling molecular dynamics simulations of the wetting experiments of water "
        "droplets on ink-patterned printing paper. RSC Adv. 2023;13(47):32852-32857."
    )
    row = await _check(text.format(others="Chen QK, Zhang RB, Zhang VT, Wu EO, Wang UM"))
    assert reference_verdict(row) == "OK"
    assert row["author_initials_differ"][0] == {"cited": "Chen QK", "pubmed": "Chen L"}
    assert reference_findings(row)[0].startswith("initials differ: Chen QK (PubMed Chen L); Zhang RB (PubMed Zhang C, ")
    row = await _check(text.format(others="Chen L, Zhang C, Zhang X, Wu Y, Wang B"))
    assert reference_verdict(row) == "OK"
    assert "author_initials_differ" not in row


async def test_words_of_a_title_are_no_author() -> None:
    title = (
        "Corrigendum to 'A clinical staging model of psychotic disorders based on a long-term follow-up of "
        "first-admission psychosis: A validation study' Psychiatry Res. 2023; 322:115109"
    )
    text = f"Peralta V, de Jalón EG, Moreno-Izco L, et al. {title}. Psychiatry Res. 2025;349:116530."
    without = [record for record in RECORDS if record["pmid"] != "40344937"]
    for records, verdict in ((RECORDS, "OK"), (without, "UNSURE")):
        row = await _check(text, records)
        assert reference_verdict(row) == verdict
        assert "authors" not in row["mismatched_fields"]
        assert "not among the authors" not in " ".join(reference_findings(row))
    record = next(item for item in RECORDS if item["pmid"] == "36841052")
    assert check_co_authors("Peralta V, de Jalón EG, Corrigendum to", record).missing == ()


def test_half_a_given_name_is_no_author() -> None:
    record = RECORDS[0] | {
        "authors_full": [{"last_name": "Kang", "fore_name": "Hye-Min"}, {"last_name": "Lee", "fore_name": "Jae-Seong"}]
    }
    assert check_co_authors("Kang HM, Seong MJ", record).missing == ("Seong",)
    assert check_co_authors("Kang, Hye-Min, and Min Jae Seong", record).missing == ("Min Jae Seong",)
    # Surname and given name are often taken for each other.
    assert check_co_authors("Kang HM, Jae-Seong L", record).agree is True


def test_a_shortened_list_or_a_list_of_editors_cannot_convict_an_author() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "35851231")
    invented = "Lubis LD, Pemberton L"
    assert check_co_authors(invented, record).agree is False
    assert check_co_authors(invented, record | {"authors_complete": False}).agree is None
    group = [{"collective_name": "American Diabetes Association"}]
    assert check_co_authors(invented, record | {"authors_full": group}).agree is None
    assert check_co_authors(f"{invented}, editors", record).agree is None


async def test_authors_that_cannot_be_judged_are_listed_as_not_checked() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "35851231") | {"authors_complete": False}
    row = await _check(LUBIS.replace("Dina S", "Pemberton L"), [record])
    assert reference_verdict(row) == "OK"
    assert "not checked: other authors" in reference_findings(row)


async def test_another_order_of_real_co_authors_is_mentioned_only() -> None:
    row = await _check(LUBIS.replace("Dina S, Khaidirman DK", "Khaidirman DK, Dina S"))
    assert (reference_verdict(row), row["author_order_differs"]) == ("OK", True)
    assert reference_findings(row)[0] == "co-authors in another order than in PubMed"


async def test_a_misspelled_co_author_is_corrected_to_the_nearest_name() -> None:
    assert await _verdict(LUBIS.replace("Khaidirman", "Khaldirmann")) == ("FIX", {"authors": "Khaidirman"})


AUTHOR = '<Author ValidYN="Y"><LastName>Name{n}</LastName><ForeName>Ann</ForeName><Initials>A</Initials></Author>'
ARTICLE = """<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">7858575</PMID>
<Article PubModel="Print"><Journal><JournalIssue CitedMedium="Print"><Volume>1</Volume>
<PubDate><Year>{year}</Year></PubDate></JournalIssue><Title>A journal</Title></Journal><ArticleTitle>A title.</ArticleTitle>
<AuthorList CompleteYN="{flag}">{authors}</AuthorList><Language>eng</Language></Article></MedlineCitation></PubmedArticle>"""
HEADER = (
    '<?xml version="1.0" ?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN" '
    '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
)


@pytest.mark.parametrize(
    ("year", "count", "flag", "whole"),
    [
        ("1994", 10, "N", False),
        ("1994", 10, "Y", False),
        ("1998", 25, "Y", False),
        ("1994", 9, "Y", True),
        ("2020", 10, "Y", True),
    ],
)
def test_a_record_says_when_its_author_list_was_cut(year: str, count: int, flag: str, whole: bool) -> None:
    article = ARTICLE.format(year=year, flag=flag, authors="".join(AUTHOR.format(n=n) for n in range(count)))
    parsed = Entrez.read(io.BytesIO(f"{HEADER}<PubmedArticleSet>{article}</PubmedArticleSet>".encode()))
    rows = LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(parsed, expected_pmids=["7858575"])
    assert rows[0].get("authors_complete", True) is whole


# --- numbers in a title ----------------------------------------------------------------


@pytest.mark.parametrize(("dose", "same"), [("2.5 mg", True), ("2.5mg", True), ("2·5 mg", True), ("25 mg", False)])
async def test_a_lost_decimal_point_is_a_wrong_title(dose: str, same: bool) -> None:
    text = (
        f"Chen LJ, Liu Y, Zhang L, et al. Sequential {dose} letrozole/FSH therapy is more effective for promoting "
        "pregnancy in infertile women with PCOS: a pragmatic randomized controlled trial. "
        "Front Endocrinol (Lausanne). 2023;14:1294339."
    )
    verdict, corrections = await _verdict(text)
    assert (verdict, list(corrections)) == (("OK", []) if same else ("FIX", ["title"]))


@pytest.mark.parametrize(
    ("cited", "recorded", "same"),
    [
        ("Ranibizumab 0.5 mg versus 10 mg", "Ranibizumab 0.5 mg versus 1.0 mg", False),
        ("Ranibizumab .5 mg for the retina", "Ranibizumab 0.5 mg for the retina", True),
        ("A cohort of 10 000 women in Norway", "A cohort of 10,000 women in Norway", True),
        ("Micro-RNA 21.8 in gastric cancer", "Micro-RNA 218 in gastric cancer", False),
        ("CD4+ T-cell counts and COVID19", "CD4 + T cell counts and COVID-19", True),
        ("A cohort of 12.500 women in Bonn", "A cohort of 12,500 women in Bonn", True),
        ("A cohort of 12.500 women in Bonn", "A cohort of 12500 women in Bonn", True),
        ("A dose of 12.50 g for women in Bonn", "A dose of 1250 g for women in Bonn", False),
        ("The 1/2 dose of the vaccine", "The ½ dose of the vaccine", True),
        ("The 1⁄2 dose of the vaccine", "The 1/2 dose of the vaccine", True),
        ("The 12 dose of the vaccine", "The ½ dose of the vaccine", False),
        ("Report (1990) 25 cases of asthma", "Report 1990: 25 cases of asthma", True),
        ("A 2×2 trial of β-blockers", "A 2 x 2 trial of beta-blockers", True),
    ],
)
def test_the_separator_inside_a_number_counts(cited: str, recorded: str, same: bool) -> None:
    record = RECORDS[0] | {"title": f"{recorded}."}
    parsed = parse_reference_text(f"Lubis LD. {cited}. Folia Med (Plovdiv). 2021;63(6):985-989.", index=1)
    assert build_comparison(parsed, record)["title"] is same


@pytest.mark.parametrize("hyphen", ["-", "–", "—", *"‐‑‒―−﹣－"])
async def test_the_kind_of_hyphen_is_no_difference(hyphen: str) -> None:
    text = (
        "Mackenzie RB. Epidemiology of Machupo virus infection. I. Pattern of human infection, San Joaquín, Bolivia, "
        f"1962{hyphen}{{end}}. Am J Trop Med Hyg. 1965;14(5):808{hyphen}13."
    )
    assert await _verdict(text.format(end="1964")) == ("OK", {})
    assert list((await _verdict(text.format(end="1965")))[1]) == ["title"]


# --- places ----------------------------------------------------------------------------


@pytest.mark.parametrize("place", ["2009;50 Suppl:S340-5", "2009;50(Suppl):S340-5", "2009;50 Suppl(Suppl):S340-5"])
async def test_a_supplement_recorded_twice_is_cited_once(place: str) -> None:
    assert await _verdict(CURTISS.format(place=place)) == ("OK", {})


@pytest.mark.parametrize(
    "text",
    [
        "American Diabetes Association. {title}. Diabetes Care. 2010;33 Suppl {number}:S62-9.",
        "American Diabetes Association. (2010). {title}. Diabetes Care, 33(Suppl {number}), S62–S69.",
    ],
)
async def test_another_supplement_is_corrected_to_the_recorded_one(text: str) -> None:
    title = "Diagnosis and classification of diabetes mellitus"
    assert await _verdict(text.format(title=title, number=1)) == ("OK", {})
    assert await _verdict(text.format(title=title, number=2)) == ("FIX", {"issue": "Suppl 1"})


APA = "Lubis, L. D., Dina, S., & Khaidirman, D. K. (2021). Primary Bartholin adenocarcinoma: a rare case and radiotherapy as definitive treatment. {place}, 985–989."


@pytest.mark.parametrize(
    "place",
    [
        "*Folia Medica*, *{volume}*(6)",
        "*Folia Medica, {volume}*(6)",
        "_Folia Medica_, _{volume}_(6)",
        "**Folia Medica**, **{volume}**(6)",
        "<i>Folia Medica</i>, <i>{volume}</i>(6)",
        "<em>Folia Medica</em>, <strong>{volume}</strong>(6)",
    ],
)
async def test_marks_of_italics_and_bold_are_no_part_of_a_field(place: str) -> None:
    assert await _verdict(APA.format(place=place.format(volume=63))) == ("OK", {})
    assert await _verdict(APA.format(place=place.format(volume=36))) == ("FIX", {"volume": "63"})


async def test_a_bold_volume_in_nature_style_is_read() -> None:
    text = (
        "Marler, P., Peters, S., Ball, G. F., Dufty, A. M. & Wingfield, J. C. The role of sex steroids in the "
        "acquisition and production of birdsong. *Nature* **336**, 770–772 (1988)."
    )
    assert await _verdict(text) == ("OK", {})


def test_a_lone_asterisk_and_a_doi_keep_their_marks() -> None:
    parsed = parse_reference_text(
        "Doe J. HLA-B*27 and HLA-B*51 in uveitis. Eye. 2020;34(1):1-9. doi:10.1007/978-3-030_12_3", index=1
    )
    assert parsed.title == "HLA-B*27 and HLA-B*51 in uveitis"
    assert parsed.doi == "10.1007/978-3-030_12_3"


@pytest.mark.parametrize(("year", "expected"), [("2003", ("OK", {})), ("2013", ("FIX", {"year": "2003"}))])
async def test_the_year_after_the_pages_is_no_page(year: str, expected: tuple[str, dict[str, str]]) -> None:
    text = (
        'H. R. Andersen et al., "A comparison of coronary angioplasty with fibrinolytic therapy in acute myocardial '
        f'infarction," N. Engl. J. Med., vol. 349, no. 8, pp. 733-742, {year}.'
    )
    assert await _verdict(text) == expected


@pytest.mark.parametrize("page", ["S62", "305ra145", "05LT01", "e479"])
def test_letters_inside_a_page_belong_to_it(page: str) -> None:
    parsed = parse_reference_text(
        f"Doe, J. (2017) ‘A title of some words’, Nanotechnology, 28(5), pp. {page}.", index=1
    )
    assert (parsed.journal, parsed.volume, parsed.issue, parsed.first_page) == ("Nanotechnology", "28", "5", page)


async def test_a_journal_name_pubmed_dropped_has_no_cited_place() -> None:
    async def search(query: str, limit: int) -> SourceSearchPage[dict[str, Any]]:
        diagnostics = {"query_diagnostics": {"query_translation": '"54"[Volume] AND "521"[Pagination]'}}
        return SourceSearchPage(source="pubmed", items=RECORDS[:limit], total=1, metadata=diagnostics)

    parsed = parse_reference_text("李明, 王芳. 二甲双胍对认知功能的影响. 中华内科杂志. 2015;54(6):521-525.", index=1)
    place = await cited_place(parsed, search)
    assert (place["status"], place["journal"]) == ("no_such_volume", "中华内科杂志")


# --- what databases, publishers and the authors of a list print behind the pages -------

EVERY_STYLE = [LUBIS, LUBIS_APA, LUBIS_HARVARD, LUBIS_NATURE]


@pytest.mark.parametrize("style", EVERY_STYLE)
@pytest.mark.parametrize(
    "rest",
    [
        "doi: 10.3897/folmed.63.e57633. eCollection 2021 Dec. PMID: 35851231; PMCID: PMC6502501.",
        "doi: 10.3897/folmed.63.e57633. Print 2021 Dec. PMID: 35851231",
        "Article CAS PubMed PubMed Central Google Scholar",
        "[Abstract/Free Full Text]",
        "PMID: 35851231 [Indexed for MEDLINE]",
        "Clinical Trial.",
        "No abstract available.",
        "Comment in Nat Rev Urol. 2010 Mar;7(3):120.",
        "Comment in: Smith J. Nat Rev Urol. 2010;7(3):120. Jones B. J Urol. 2011;185:12-3.",
        "Erratum for: J Nucl Cardiol. 2020 Dec;27(6):1979-1981.",
        # The DOI of the erratum is not the DOI of the paper.
        "Erratum in: JAMA. 2020;323(4):389. doi: 10.1001/jama.2020.1",
    ],
)
async def test_known_additions_change_no_field_and_are_no_second_reference(style: str, rest: str) -> None:
    row = await _check(f"{style} {rest}")
    assert reference_verdict(row) == "OK"
    assert "text_not_read" not in row


@pytest.mark.parametrize("style", EVERY_STYLE)
async def test_an_unknown_remark_is_quoted_and_a_long_one_is_unsure(style: str) -> None:
    row = await _check(f"{style} Key reference.")
    assert reference_verdict(row) == "OK"
    assert 'text not read: "Key reference"' in reference_findings(row)
    # Five words could be the title of another paper.
    title = "Unmet needs in obesity management: from guidelines to clinic"
    assert (await _verdict(f"{style} {title}"))[0] == "UNSURE"


@pytest.mark.parametrize(
    "line",
    [
        "Doi, T. (2017). Infection control and invented camel trials in Japan. Tokyo: Iwanami.",
        "Doi T, Suzuki K. An invented trial of metformin in keratoconus. Gut. 2014.",
        "Type 2 diabetes in adults: management. https://www.nice.org.uk/guidance/ng28",
        "When is a test for COVID-19 really a test? https://www.example.org/17184624",
        "Level of evidence in keratoconus surgery trials. Gut. 2014.",
        "Supplemental data on metformin and keratoconus. Geneva: WHO; 2019.",
    ],
)
@pytest.mark.parametrize("style", EVERY_STYLE)
async def test_a_line_that_only_opens_or_ends_like_an_addition_is_a_reference(style: str, line: str) -> None:
    assert split_reference_list(f"1. {style}\n{line}\n2. {EASMON}") == [style, line, EASMON]
    assert (await _verdict(f"{style} {line}"))[0] == "UNSURE"


@pytest.mark.parametrize("end", ["J Indian Med Assoc.", "Submitted.", "Forthcoming."])
@pytest.mark.parametrize("style", EVERY_STYLE)
async def test_a_joined_second_reference_needs_no_year(style: str, end: str) -> None:
    row = await _check(f"{style} Sanyal SN. An invented experimental study of enlarged prostate. {end}")
    assert (reference_verdict(row), row["holds_several_references"]) == ("UNSURE", True)


# --- what the Cite button of PubMed prints ---------------------------------------------

REACTION_TIME = (
    "Illarionov IuA, Kanishchiv PA, Kruglikov IT, Pedorenko GI. {title}. Vrach Delo. 1977;(1):11-14.",
    "Illarionov, I.uA., Kanishchiv, P. A., Kruglikov, I. T., & Pedorenko, G. I. (1977). {title}. "
    "Vrachebnoe delo, (1), 11–14.",
    "Illarionov, Iu A et al. “{title}.” Vrachebnoe delo ,1 (1977): 11-4.",
)
ORIGINAL_TITLE = "Vremia prostoĭ dvigatel'noĭ reaktsii u bol'nykh s gastro-duodenal'nymi zabolevaniiami"
ENGLISH_TITLE = "Simple motor reaction time in patients with gastroduodenal diseases"


@pytest.mark.parametrize("text", REACTION_TIME)
async def test_the_original_title_in_front_of_the_bracketed_english_one_is_no_error(text: str) -> None:
    row = await _check(text.format(title=f"{ORIGINAL_TITLE} [{ENGLISH_TITLE}]"))
    assert reference_verdict(row) == "OK"
    assert "original_title" in row["fields_not_checked"]
    wrong = ENGLISH_TITLE.replace("reaction time", "nerve conduction")
    assert (await _verdict(text.format(title=f"{ORIGINAL_TITLE} [{wrong}]")))[0] != "OK"


async def test_words_in_front_of_a_title_without_brackets_stay_an_error() -> None:
    text = LUBIS.replace("Primary Bartholin", "No benefit of chemotherapy [Primary Bartholin").replace(
        "nt. F", "nt]. F"
    )
    assert (await _verdict(text))[0] != "OK"


@pytest.mark.parametrize(
    ("place", "fields"),
    [
        ("Children today vol. 14,3 (1985): 8-12.", ("Children today", "14", "3", "8", "1985")),
        ("BJOG vol. 90,3-4 (1985): 8-12.", ("BJOG", "90", "3-4", "8", "1985")),
        (
            "Ethnicity & disease vol. 30,Suppl 1 185-192. 2 Apr. 2020",
            ("Ethnicity & disease", "30", "Suppl 1", "185", "2020"),
        ),
        (
            "PLoS genetics vol. 15,4 e1008097. 11 Apr. 2019, doi:10.1/x",
            ("PLoS genetics", "15", "4", "e1008097", "2019"),
        ),
        ("Proteins vol. 9 Pt 3 (1985): 8-12.", ("Proteins", "9", "Pt 3", "8", "1985")),
    ],
)
def test_the_place_of_the_mla_form_of_pubmed_is_read(place: str, fields: tuple[str, ...]) -> None:
    parsed = parse_reference_text(f"Lantz, B K. “Keeping troubled teens at home.” {place}", index=1)
    assert (parsed.journal, parsed.volume, parsed.issue, parsed.first_page, parsed.year) == fields


@pytest.mark.parametrize(
    "place", ["bioRxiv [Preprint]. 2024 Dec 12:2024.12.11.628068.", "Preprint. bioRxiv. 2024;2024.12.11.628068."]
)
def test_the_medium_of_a_preprint_is_no_part_of_its_journal(place: str) -> None:
    parsed = parse_reference_text(f"Huffine CA, Tay JW. Machine learning models. {place}", index=1)
    assert (parsed.journal, parsed.volume, parsed.first_page) == ("bioRxiv", "", "2024.12.11.628068")


# --- article numbers, initials and journals that are supplements -------------------------


@pytest.mark.parametrize(("number", "expected"), [("3479", ("OK", {})), ("9999", ("FIX", {"first_page": "3479"}))])
async def test_an_article_number_is_compared(number: str, expected: tuple[str, dict[str, str]]) -> None:
    text = (
        "Nitkiewicz S, Barański R, Galewski M, et al. Requirements for Supporting Diagnostic Equipment of Respiration "
        f"Process in Humans. Sensors (Basel). 2021;21(10):{number}."
    )
    assert await _verdict(text) == expected


@pytest.mark.parametrize(
    ("location", "status", "number"),
    [
        ("3479", "epublish", "3479"),
        ("bcr2016218959", "epublish", "bcr2016218959"),
        ("S0140-6736(10)62288-5", "ppublish", None),
        ("dyab123", "aheadofprint", None),
    ],
)
def test_a_record_without_pages_has_the_number_that_pubmed_prints(
    location: str, status: str, number: str | None
) -> None:
    article = ARTICLE.format(year="2021", flag="Y", authors=AUTHOR.format(n=1)).replace(
        "<AuthorList", f'<ELocationID EIdType="pii" ValidYN="Y">{location}</ELocationID><AuthorList'
    )
    article = article.replace(
        "</MedlineCitation>",
        f"</MedlineCitation><PubmedData><PublicationStatus>{status}</PublicationStatus></PubmedData>",
    )
    parsed = Entrez.read(io.BytesIO(f"{HEADER}<PubmedArticleSet>{article}</PubmedArticleSet>".encode()))
    rows = LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(parsed, expected_pmids=["7858575"])
    assert rows[0].get("article_number") == number


@pytest.mark.parametrize("initials", ["ED", "E"])
async def test_the_initials_ed_are_no_editor(initials: str) -> None:
    text = "Goley {0}, {1}. The ARP2/3 complex: an actin nucleator comes of age. Nat Rev Mol Cell Biol. 2006;7(10):713-726."
    assert (await _verdict(text.format(initials, "Welch MD")))[0] == "OK"
    verdict, wrong = await _verdict(text.format(initials, "Reyno LM"))
    assert (verdict, list(wrong)) == ("FIX", ["authors"])


@pytest.mark.parametrize(("number", "expected"), [("45", "OK"), ("46", "FIX")])
async def test_the_volume_of_a_journal_that_is_a_supplement(number: str, expected: str) -> None:
    text = (
        "Rubin Kelley, V, R D Bloom, M A Yui, C Martin, and D Price. “Pivotal role of colony stimulating factor-1 in "
        f"lupus nephritis.” Kidney International. Supplement {number} (1994): S83–5."
    )
    assert (await _verdict(text))[0] == expected
