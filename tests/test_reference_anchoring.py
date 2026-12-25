"""The verdict on a reference rests on the record: what it explains is right in any format, what contradicts it is not.

The texts are printed references of journals that were once called wrong, forms that no style has, and the same texts
with one part in a wrong role. The records are those of the frozen corpus. No test uses the network.
"""

from __future__ import annotations

from typing import Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.authors import read_names
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.matching import is_journal_name, same_words
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.places import match_place
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from tests.test_reference_corpus import CORPUS, OnePubMed

ITEMS = {item["record"]["pmid"]: item for item in CORPUS}


async def _check(text: str, pmid: str, **changes: Any) -> tuple[str, str]:
    row = await ReferenceVerificationService(OnePubMed(ITEMS[pmid]["record"] | changes)).verify_reference(text, index=1)
    return reference_verdict(row), " | ".join(reference_findings(row))


@pytest.mark.parametrize(
    ("pmid", "text"),
    [
        # PNAS and Science, and the numbered form of Elsevier
        (
            "38976092",
            "X. Qu et al., Clinical performance of the ASAS health index in chinese patients with ankylosing "
            "spondylitis and its influencing factors. Clin. Rheumatol. 43, 2541–2550 (2024).",
        ),
        (
            "38976092",
            "X. Qu et al., Clinical performance of the ASAS health index in chinese patients with ankylosing "
            "spondylitis and its influencing factors, Clin. Rheumatol. 43 (2024) 2541–2550.",
        ),
        # Journal of Clinical Oncology
        (
            "35797463",
            "Döhner H, Wei AH, Appelbaum FR, et al: Diagnosis and management of AML in adults: 2022 recommendations "
            "from an international expert panel on behalf of the ELN. Blood 140:1345-1377, 2022",
        ),
        # Royal Society
        (
            "17261918",
            "Kuraku S, Kuratani S. 2006 Time scale for cyclostome evolution inferred with a phylogenetic diagnosis of "
            "hagfish and lamprey cDNA sequences. Zoolog. Sci. 23, 1053–1064. (doi:10.2108/zsj.23.1053)",
        ),
        (
            "36516129",
            "Lacombe P, Brocard S, Zuberbühler K, Dahl CD. 2022 Rationality and cognitive bias in captive gorillas’ "
            "and orang-utans’ economic decision-making. PLoS One 17, e0278150. (doi:10.1371/journal.pone.0278150)",
        ),
        # A journal without its country or language
        (
            "17179038",
            "Warren JJ, Forsberg LJ, Beese LS. 2006. The structural basis for the mutagenicity of O6-methyl-guanine "
            "lesions. Proc Natl Acad Sci 103: 19701–19706.",
        ),
        (
            "38169084",
            "Z.-F. Liu, Spontaneous symmetry breaking of achiral molecules leading to the formation of homochiral "
            "superstructures that exhibit mechanoluminescence. Angew. Chem. Int. Ed. 63, e202318856 (2024).",
        ),
        # The section heading of Science, a hyphen in a name, and an article number without its letter
        (
            "25999370",
            "Winter GE, Buckley DL, Paulk J, Roberts JM, Souza A, Dhe-Paganon S, Bradner JE. 2015. Phthalimide "
            "conjugation as a strategy for in vivo target protein degradation. Science 348: 1376–1381.",
        ),
        (
            "29636736",
            "Paniagua-Voirol LR, Frago E, Kaltenpoth M, Hilker M, Fatouros NE. Bacterial symbionts in Lepidoptera: "
            "their diversity, transmission, and impact on the host. Front Microbiol. 2018;9:556.",
        ),
        (
            "35023219",
            "S. Jiang, N. A. Kotov, Circular polarized light emission in chiral inorganic nanomaterials. Adv. Mater. "
            "35, 2108431 (2023).",
        ),
        # ``Jr`` behind the initials
        (
            "11405407",
            "Bray, M. A., Lin, S. F., Aliev, R. R., Roth, B. J., & Wikswo, J. P. Jr (2001). Experimental and "
            "theoretical analysis of phase singularity dynamics in cardiac tissue. Journal of Cardiovascular "
            "Electrophysiology, 12(6), 716–722.",
        ),
        (
            "40252783",
            "Roskoski R.Jr. (2025) Properties of FDA-approved small molecule protein kinase inhibitors: a 2025 update. "
            "Pharmacol. Res. 216, 107723",
        ),
        # A DOI that ends with a sign
        (
            "16756321",
            "Maeda, K.; Mochizuki, H.; Watanabe, M.; Yashima, E. Switching of macromolecular helicity of optically "
            "active poly(phenylacetylene)s bearing cyclodextrin pendants induced by various external stimuli. J. Am. "
            "Chem. Soc. 2006, 128, 7639–7650. https://doi.org/10.1021/ja060858+",
        ),
    ],
)
async def test_printed_references_that_the_record_explains(pmid: str, text: str) -> None:
    verdict, findings = await _check(text, pmid)
    assert (verdict, findings in {"", "not checked: issue"}) == ("OK", True), findings


@pytest.mark.parametrize("separator", [". ", ", ", " / ", " | ", " – "])
async def test_the_order_and_the_marks_of_a_reference_do_not_matter(separator: str) -> None:
    title = "Circular Polarized Light Emission in Chiral Inorganic Nanomaterials"
    for names in ("Jiang S, Kotov NA", "S. Jiang and N. A. Kotov", "JIANG Shuang; KOTOV Nicholas A."):
        for place in ("2023;35(34):e2108431", "35/34 (2023) e2108431", "2023, Vol. 35, Heft 34, S. e2108431"):
            for journal in ("Adv Mater", "Advanced Materials"):
                text = separator.join((names, title, f"{journal} {place}"))
                assert await _check(text, "35023219") == ("OK", ""), text


NATIONAL_ACADEMY = "Proceedings of the National Academy of Sciences of the United States of America"
RADECKA = "Complications associated with percutaneous nephrostomies. A retrospective study"


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        (
            "Radecka E, Magnusson A: Complications Associated With Percutaneous Nephrostomies: A Study. Acta Radiol 45:184-188, 2004",
            "title Complications Associated",
        ),
        ("E. Radecka et al., {t}. Acta Radiol. 45, 184–184 (2004).", "last page 184 -> 188"),
        ("E. Radecka et al., {t}. Acta Radiol. 184:8 (2004).", "volume 184 -> 45"),
        ("Radecka E, Magnusson A. {t}. Acta Radiol. 2004;45(2):184-8, 999-1004.", "last page 1004 -> 188"),
        ("Radecka E, Magnusson A. {t}. Acta Radiol. 2004;45(2):184-8, 190-2.", "last page 192 -> 188"),
        ("Radecka, E., and Smith, J.: {t}, Acta Radiol., 45, 184–188, 2004.", "Smith (PubMed has Radecka"),
        ("E. Radecka, A. Magnusson, J. Smith, {t}. Acta Radiol. 45, 184–188 (2004).", "Smith (PubMed has Radecka"),
        ("Radecka E, Magnusson A: {t}. Acta Radiol 184:45-188, 2004", "volume 184 -> 45"),
        ("Radecka E, Magnusson A: {t}. Acta Radiol 45:2004, 2004", "first page 2004 -> 184"),
        ("Radecka E, Magnusson A. {t}. Acta Radiol. 2004;2(45):184-8.", "volume 2 -> 45; issue 45 -> 2"),
        ("E. Radecka et al., {t}. Acta Radiol. 45, 184–188 (2005).", "year 2005 -> 2004"),
        ("E. Radecka et al., {t}. Acta Oncol. 45, 184–188 (2004).", "journal Acta Oncol -> Acta Radiol"),
        ("E. Radecka et al., {t} of children. Acta Radiol. 45, 184–188 (2004).", "of children -> "),
        ("E. Radecka et al., Radiology. {t}. Acta Radiol. 45, 184–188 (2004).", "title Radiology. "),
    ],
)
async def test_a_part_in_a_wrong_role_is_still_named(text: str, finding: str) -> None:
    verdict, findings = await _check(text.format(t=RADECKA), "15191103")
    assert (verdict, finding in findings) == ("FIX", True), findings


@pytest.mark.parametrize("pages", ["184-8", "pdb.prot107852"])
@pytest.mark.parametrize("label", ["", "[CrossRef] [PubMed] "])
async def test_a_second_reference_is_not_explained_away(pages: str, label: str) -> None:
    second = "M. J. Pemberton, L. Chen, Metformin and keratoconus in adolescents. Gut 63, 1201–1209 (2014)."
    text = f"E. Radecka et al., {RADECKA}. Acta Radiol. 45, {pages} (2004). {label}{second}"
    verdict, findings = await _check(text, "15191103", pages=pages)
    assert verdict == "UNSURE"
    assert "holds more than one reference" in findings


async def test_words_that_fit_no_field_are_quoted_and_are_no_correction() -> None:
    verdict, findings = await _check(
        f"Radecka E, Magnusson A. {RADECKA}. Acta Radiol. Epidemiology of Kidneys. 2004;45(2):184-8.", "15191103"
    )
    assert verdict != "OK"
    assert "Epidemiology of Kidneys" in findings
    assert "volume" not in findings


async def test_a_second_title_with_a_number_is_not_taken_for_a_journal() -> None:
    text = f"Radecka E, Magnusson A. {RADECKA}. PET/TC 4D en el riñón: un estudio. Acta Radiol. 2004;45(2):184-8."
    verdict, findings = await _check(text, "15191103")
    assert verdict != "OK"
    assert "journal" not in findings


@pytest.mark.parametrize(
    ("cited", "recorded", "same"),
    [
        ("c.336T<G", "c.336T>G", False),
        ("c.336T>G", "c.336T>G", True),
        ("age ≥65", "age ≤65", False),
        ("T G", "T>G", True),
    ],
)
def test_a_changed_comparison_sign_is_another_title(cited: str, recorded: str, same: bool) -> None:
    assert same_words(f"An RHD allele with {cited}", f"An RHD allele with {recorded}") is same


async def test_a_doi_goes_as_far_as_the_one_of_the_record() -> None:
    doi = "10.1580/1080-6032(1996)007[0133:batotm]2.3.co;2"
    place = "Acta Radiol. 45(2), 184–188 (2004)."
    assert await _check(f"E. Radecka et al., {RADECKA}. {place} https://doi.org/{doi}", "15191103", doi=doi) == (
        "OK",
        "",
    )
    for wrong in (place.replace("45", "46"), place.replace("188", "189")):
        assert (await _check(f"E. Radecka et al., {RADECKA}. {wrong} https://doi.org/{doi}", "15191103", doi=doi))[
            0
        ] == "FIX"
    other = doi.replace("0133", "0144")
    assert (await _check(f"E. Radecka et al., {RADECKA}. {place} https://doi.org/{other}", "15191103", doi=doi))[
        0
    ] != "OK"


@pytest.mark.parametrize("label", ["ENEURO.0243-22.2023", "JNMDC-1-006", "ISCB Comm J-998"])
async def test_a_label_that_pubmed_does_not_have_as_pages(label: str) -> None:
    for place in (f"2004;45(2):{label}.", f"45, no. 2, {label} (2004).", f"2004;45(3):{label}."):
        verdict, findings = await _check(
            f"Radecka E, Magnusson A. {RADECKA}. Acta Radiol. {place}", "15191103", pages=""
        )
        if "(3)" in place:
            assert verdict != "OK", findings
        else:
            assert (verdict, findings) == ("OK", "not checked: first page (none in PubMed)")


def test_a_page_in_letters_is_found_without_a_record() -> None:
    parsed = parse_reference_text(
        "Wahlström L. För en jämlik och integrerad vård. Lakartidningen. 2018;115:E4AC. Published 2018 Sep 17.", index=1
    )
    assert (parsed.journal, parsed.volume, parsed.first_page) == ("Lakartidningen", "115", "E4AC")


@pytest.mark.parametrize("cited", [None, "10.1016/S0021-9258(19)77982-4"])
async def test_a_doi_that_pubmed_does_not_have_is_mentioned(cited: str | None) -> None:
    text = ITEMS["3123485"]["ama"] + (f" doi:{cited}" if cited else "")
    assert await _check(text, "3123485") == ("OK", "not checked: doi (none in PubMed)" if cited else "")
    # With another first page the DOI might be that of the cited paper.
    assert (await _check(text, "3123485", pages="99-104"))[0] != "OK"


@pytest.mark.parametrize(
    ("cited", "journal", "abbreviation", "same"),
    [
        ("Chem. Eur. J.", "Chemistry (Weinheim an der Bergstrasse, Germany)", "Chemistry", True),
        ("Proc. R. Soc. B", "Proceedings. Biological sciences", "Proc Biol Sci", True),
        ("Proc. R. Soc. A", "Proceedings. Biological sciences", "Proc Biol Sci", False),
        ("Zool. Sci.", "Zoological science", "Zoolog Sci", True),
        # The first words of a name are another journal's name, unless only the country is missing.
        ("Eur J Cancer", "European journal of cancer prevention", "Eur J Cancer Prev", False),
        ("Science", "Science translational medicine", "Sci Transl Med", False),
        ("N Eng J Med", "The New England journal of medicine", "N Engl J Med", True),
        # What stands behind the colon of PubMed's name is no word of it.
        ("Breast Cancer Res", "Breast cancer research : BCR", "Breast Cancer Res", True),
        ("Breast Cancer Res B", "Breast cancer research : BCR", "Breast Cancer Res", False),
        ("Cell Commun. Signal Commun.", "Cell communication and signaling : CCS", "Cell Commun Signal", False),
        ("EFSA Journal", "EFSA journal. European Food Safety Authority", "EFSA J", True),
        ("P. Natl. Acad. Sci. USA", NATIONAL_ACADEMY, "Proc Natl Acad Sci U S A", True),
        (
            "Proceedings of the Royal Society B: Biological Sciences",
            "Proceedings. Biological sciences",
            "Proc Biol Sci",
            True,
        ),
        (
            "Philosophical Transactions of the Royal Society B: Biological Sciences",
            "Philosophical transactions of the Royal Society of London. Series B, Biological sciences",
            "Philos Trans R Soc Lond B Biol Sci",
            True,
        ),
        (
            "Philosophical Transactions of the Royal Society A",
            "Philosophical transactions of the Royal Society of London. Series B, Biological sciences",
            "Philos Trans R Soc Lond B Biol Sci",
            False,
        ),
        (
            "MMWR Surveillance Summaries",
            "Morbidity and mortality weekly report. Surveillance summaries (Washington, D.C. : 2002)",
            "MMWR Surveill Summ",
            True,
        ),
        ("J. P.", "The Journal of pediatrics", "J Pediatr", False),
    ],
)
def test_names_of_a_journal(cited: str, journal: str, abbreviation: str, same: bool) -> None:
    assert is_journal_name(cited, {"journal": journal, "journal_abbrev": abbreviation}) is same


def test_every_number_of_a_place_counts_once_and_in_order() -> None:
    assert match_place("45(2):184-8.", "45", "2", "184-8") is not None
    for text in ("184(2):45.", "2(45):184-8.", "45(3):184-8.", "45(2):184-9."):
        place = match_place(text, "45", "2", "184-8")
        assert place is None or place.unread, text


def test_every_author_counts_once_and_with_fitting_initials() -> None:
    record = ITEMS["15191103"]["record"]
    text = "E. Radecka and A. Magnusson"
    assert read_names(text, record)[1] == len(text)
    assert read_names("Radecka E, Radecka E", record)[1] == len("Radecka E, ")
    assert read_names("Radecka E, Magnusson B", record)[1] < len("Radecka E, Magnusson B")


def test_the_original_title_stands_in_for_a_missing_translation() -> None:
    article = {
        "MedlineCitation": {
            "PMID": "30226635",
            "Article": {
                "ArticleTitle": "[Not Available].",
                "VernacularTitle": "För en jämlik och integrerad vård.",
                "Journal": {"Title": "Lakartidningen", "JournalIssue": {"PubDate": {"Year": "2018"}}},
            },
        }
    }
    searcher = LiteratureSearcher(email="test@example.invalid")
    assert searcher._parse_pubmed_article(article)["title"] == "För en jämlik och integrerad vård."
    del article["MedlineCitation"]["Article"]["VernacularTitle"]
    assert searcher._parse_pubmed_article(article)["title"] == "[Not Available]."


LAYOUTS = (
    "Radecka E, Magnusson A. {t}. Acta Radiol. 2004;45(2):184-8.",
    "Radecka, E., & Magnusson, A. (2004). {t}. Acta Radiologica, 45(2), 184–188.",
    "Radecka, E. & Magnusson, A. {t}. Acta Radiol. 45, 184–188 (2004).",
    "Radecka E, Magnusson A (2004) {t}. Acta Radiol 45:184–188",
)


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(
    "ending",
    [": systematic review", ": meta-analysis", " (in women)", " [in vitro]", ", review", ": this trial in mice"],
)
async def test_words_behind_the_title_are_a_part_of_it(layout: str, ending: str) -> None:
    verdict, findings = await _check(layout.format(t=RADECKA + ending), "15191103")
    assert (verdict, f"{ending.rstrip('])')}" in findings) == ("FIX", True), findings


@pytest.mark.parametrize("note", [" [Article in Swedish]", " [Internet]", ". Review"])
async def test_a_note_between_title_and_journal_is_none(note: str) -> None:
    assert await _check(LAYOUTS[0].format(t=RADECKA + note), "15191103") == ("OK", "")


async def test_a_number_behind_the_volume_is_an_issue_only_when_it_is_marked_as_one() -> None:
    text = f"Radecka E, Magnusson A. {RADECKA}. Acta Radiol."
    for place in ("2004;45:2.", "2004;45:2-8.", "45:2, 2004", "2004;45(2):2."):
        verdict, findings = await _check(f"{text} {place}", "15191103")
        assert (verdict, "first page 2 -> 184" in findings) == ("FIX", True), findings
    for place in ("2004;45(2).", "vol. 45, no. 2, 2004."):
        assert await _check(f"{text} {place}", "15191103") == ("OK", "not checked: first page, last page"), place


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("Radecka E, Magnusson A. Kidney treatment, 2004. Acta Radiol. 2004;45(2):184-8.", "Kidney statistics, 2004."),
        ("Radecka E., Magnusson A. Ensembl 2004. Acta Radiol. 2004; 45:184–188.", "GENCODE 2004."),
        (
            "Radecka, E., and Magnusson, A.: A multi-year set on aerosol interactions, Acta Radiol., 45, 184–188, 2004.",
            "A multi-year data set on aerosol interactions.",
        ),
    ],
)
async def test_another_title_is_named_although_no_mark_divides_it_from_the_names(text: str, title: str) -> None:
    verdict, findings = await _check(text, "15191103", title=title)
    assert (verdict != "OK", title in findings) == (True, True), findings


async def test_an_invented_number_between_the_pages_is_not_passed_over() -> None:
    for pages in ("184, 11-188", "184, 9–88", "184, 39-188"):
        verdict, _ = await _check(LAYOUTS[0].format(t=RADECKA).replace("184-8", pages), "15191103")
        assert verdict != "OK", pages


async def test_an_issue_that_pubmed_calls_a_part() -> None:
    text = LAYOUTS[0].format(t=RADECKA)
    assert await _check(text, "15191103", issue="Pt 2") == ("OK", "")
    assert await _check(text.replace("(2)", "(Pt 2)"), "15191103", issue="Pt 2") == ("OK", "")
    assert await _check(text, "15191103", issue="Pt 3") == ("FIX", "issue 2 -> Pt 3")


@pytest.mark.parametrize(
    ("cited", "same"), [("IFN-Γ RELEASE", True), ("IFN-Γ release", True), ("IFN-gamma release", True), ("IFN-Α", False)]
)
def test_capital_greek_letters_are_the_same_letters(cited: str, same: bool) -> None:
    assert same_words(f"Prognostic value of {cited}", "Prognostic value of IFN-γ release") is same


@pytest.mark.parametrize(
    ("place", "changes", "finding"),
    [
        # Journals of the IUCr print no title and put the letter of the section in front of the volume.
        (
            "Radecka, E. & Magnusson, A. (2004). Acta Cryst. D45, 184–188.",
            {
                "journal": "Acta crystallographica. Section D, Structural biology",
                "journal_abbrev": "Acta Crystallogr D Struct Biol",
            },
            "not checked: issue, title",
        ),
        (
            f"Radecka E, Magnusson A. {RADECKA}. Cochrane Database of Systematic Reviews 2004, Issue 12. "
            "Art. No.: CD008367. DOI: 10.1002/14651858.CD008367.pub4.",
            {
                "journal": "The Cochrane database of systematic reviews",
                "journal_abbrev": "Cochrane Database Syst Rev",
                "volume": "12",
                "issue": "12",
                "pages": "CD008367",
                "doi": "10.1002/14651858.CD008367.pub4",
            },
            "not checked: volume",
        ),
        (
            f"Radecka E, Magnusson A. (2004). {RADECKA}. Acta Radiol. 45, 184–188, e18.",
            {"pages": "184-188.e18"},
            "not checked: issue",
        ),
    ],
)
async def test_printed_forms_of_the_place(place: str, changes: dict[str, str], finding: str) -> None:
    assert await _check(place, "15191103", **changes) == ("OK", finding)


@pytest.mark.parametrize(
    "text",
    [
        "Radecka E., {n} {t} // Acta Radiol. 2004. Vol. 45, No. 2. P. 184–188.",
        "Radecka E / {n} / Magnusson A / {t} / Acta Radiol / 2004 / 45(2) / 184-188",
        "RADECKA, E., {n} and A. MAGNUSSON. {t}. Acta Radiol. 2004, 45(2), 184–188.",
        "{t} / E. Radecka, {n}, A. Magnusson // Acta Radiol. – 2004. – Vol. 45, No. 2. – P. 184–188.",
    ],
)
@pytest.mark.parametrize("name", ["Quuxberg Z", "Okonkwo Z"])
async def test_an_invented_name_is_found_in_any_layout(text: str, name: str) -> None:
    verdict, findings = await _check(text.format(n=name, t=RADECKA), "15191103")
    assert (verdict != "OK", name.split()[0] in findings) == (True, True), findings


async def test_an_author_with_more_initials_than_pubmed_gives() -> None:
    people = [
        {"last_name": "Radecka", "fore_name": "Ewa", "initials": "E"},
        {"last_name": "Magnusson", "fore_name": "Alvin P L", "initials": "AP"},
    ]
    text = f"Ewa Radecka and Alvin P L Magnusson. 2004. {RADECKA}. Acta Radiol. 45, 2 (2004), 184–188."
    assert await _check(text, "15191103", authors_full=people) == ("OK", "")


def test_a_lone_year_behind_a_colon_is_a_page() -> None:
    parsed = parse_reference_text("Jensen C, Lied GA. Gut Microbiota. Microorganisms. 2022;10(10):1904.", index=1)
    assert (parsed.year, parsed.volume, parsed.issue, parsed.first_page) == ("2022", "10", "10", "1904")


@pytest.mark.parametrize("place", ["184, 184–188, 2004.", "2004;184:184-8."])
async def test_the_first_page_does_not_stand_in_for_the_volume_too(place: str) -> None:
    verdict, findings = await _check(f"Radecka E, Magnusson A. {RADECKA}. Acta Radiol. {place}", "15191103")
    assert (verdict, "volume 184 -> 45" in findings) == ("FIX", True), findings


async def test_a_single_author_is_compared_too() -> None:
    people = [{"last_name": "Radecka", "fore_name": "Ewa", "initials": "E"}]
    text = f"{{n}}. {RADECKA}. Acta Radiol. 2004;45(2):184-8."
    assert await _check(text.format(n="RADECKA, E."), "15191103", authors_full=people) == ("OK", "")
    for name in ("NG, Z.Q.", "LE, Z."):
        assert (await _check(text.format(n=name), "15191103", authors_full=people))[0] == "FIX", name
    assert await _check(text.format(n="Radecka Q"), "15191103", authors_full=people) == (
        "OK",
        "initials differ: Radecka Q (PubMed Radecka E)",
    )
