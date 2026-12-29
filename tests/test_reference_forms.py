"""Forms of references that were once called wrong or could not be read, and the wrong ones beside them.

The records are those of the frozen corpus (:mod:`tests.test_reference_corpus`). No test uses the network.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification import service as service_module
from pubmed_search.application.reference_verification.afterword import without_afterword
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.queries import author_title_query, metadata_query
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import Entrez
from tests.fixtures.reference_printers import references
from tests.test_reference_corpus import CORPUS, OnePubMed

ITEMS = {item["record"]["pmid"]: item for item in CORPUS}


async def _check(text: str, pmid: str, **changes: Any) -> tuple[str, str]:
    row = await ReferenceVerificationService(OnePubMed(ITEMS[pmid]["record"] | changes)).verify_reference(text, index=1)
    return reference_verdict(row), " | ".join(reference_findings(row))


CHAN = (
    "K.A. Chan, M. {}, Signal detection in pharmacovigilance: empirical evaluation of data mining tools, "
    "Pharmacoepidemiol. Drug Saf. {} (2005) 597–599."
)


@pytest.mark.parametrize(
    ("coauthor", "volume", "verdict", "detail"),
    [("Hauben", 14, "OK", ""), ("Hauben", 15, "FIX", "volume 15 -> 14"), ("Wu", 14, "FIX", "authors: Wu")],
)
async def test_initials_first_and_commas_between_all_parts(
    coauthor: str, volume: int, verdict: str, detail: str
) -> None:
    found, findings = await _check(CHAN.format(coauthor, volume), "16134080")
    assert found == verdict
    assert detail.replace("authors: ", "") in findings


@pytest.mark.parametrize("name", ["P. Van de Perre", "J. VAN DEN BOSCH", "M.S. al-Thebeiti", "L. O'Neil"])
def test_surnames_of_several_words_behind_initials(name: str) -> None:
    text = f"A.B. Smith, {name}, Title of the paper, with a comma, J. Clin. Invest. 14 (2005) 597–599."
    parsed = parse_reference_text(text, index=1)
    assert (parsed.title, parsed.journal, len(parsed.authors)) == (
        "Title of the paper, with a comma",
        "J. Clin. Invest",
        2,
    )


@pytest.mark.parametrize("pmid", ["34295496", "38078870", "35759282", "32490226"])
async def test_a_title_that_ends_with_a_number_and_a_type_of_article(pmid: str) -> None:
    texts = {"apa": ITEMS[pmid]["apa"]} | references(ITEMS[pmid]["record"])
    verdicts = {style: await _check(text, pmid) for style, text in texts.items()}
    assert {verdict for verdict, _ in verdicts.values()} == {"OK"}, verdicts


def test_a_type_of_article_is_an_addition_behind_a_place() -> None:
    entry = "Smith J (2021) Tailgut cyst: 2 case reports. Clin Case Rep 9(7):812"
    assert without_afterword(f"{entry}. Case Reports.") == entry + "."


@pytest.mark.parametrize(
    ("journal", "volume", "verdict"),
    [
        ("Eur. Heart J. Suppl.", 25, "OK"),
        ("Eur. Heart J. Supplement", 25, "OK"),
        ("Eur. Heart J. Suppl.", 24, "FIX"),
        ("Gut Suppl.", 25, "FIX"),
    ],
)
async def test_a_journal_whose_name_ends_with_supplement(journal: str, volume: int, verdict: str) -> None:
    text = f"Corrado, D., et al. (2023). Scarring/arrhythmogenic cardiomyopathy. {journal} {volume}, C144–C154."
    assert (await _check(text, "37125320"))[0] == verdict


def test_the_search_for_a_supplement_journal_has_its_volume() -> None:
    parsed = parse_reference_text("Kuro-O, M. Phosphate and Klotho. Kidney Int. Suppl. 79, S20–S23 (2011).", index=1)
    assert (parsed.journal, parsed.volume, parsed.first_page) == ("Kidney Int. Suppl", "79", "S20")
    query = metadata_query(parsed) or ""
    assert "Suppl" in query
    assert "79" in query


@pytest.mark.parametrize("pmid", ["10912961", "8048589", "2093226"])
async def test_an_issue_with_a_number_and_a_part(pmid: str) -> None:
    text = ITEMS[pmid]["mla"]
    assert await _check(text, pmid) == ("OK", "")
    verdict, findings = await _check(text.replace(" Pt ", " Pt 7"), pmid)
    assert (verdict, findings.startswith("issue ")) == ("FIX", True)


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("“A title.” BMC systems biology vol. 6 Suppl 3,Suppl 3 (2012): S1.", ("2012", "6", "Suppl 3", "S1")),
    ],
)
def test_a_supplement_as_volume_and_a_journal_with_a_year(text: str, place: tuple[str, ...]) -> None:
    parsed = parse_reference_text(f"Smith, John. {text}", index=1)
    assert (parsed.year, parsed.volume, parsed.issue, parsed.first_page) == place


@pytest.mark.parametrize("pmid", ["15733710", "23123900", "21139517", "8985462"])
async def test_the_date_of_a_double_issue(pmid: str) -> None:
    text = ITEMS[pmid]["nlm"]
    assert (await _check(text, pmid))[0] == "OK"
    year = ITEMS[pmid]["record"]["year"]
    assert (await _check(text, pmid, year=str(int(year) - 3)))[1].startswith(f"year {year} -> ")


@pytest.mark.parametrize("style", ["nlm", "ama", "apa", "mla"])
@pytest.mark.parametrize("pmid", ["675060", "4075990"])
async def test_an_original_title_of_one_word(pmid: str, style: str) -> None:
    text = ITEMS[pmid][style]
    assert await _check(text, pmid) == ("OK", "not checked: original title")
    assert (await _check(text, pmid, title="[Another paper about knees]."))[0] != "OK"


@pytest.mark.parametrize("style", ["nlm", "ama", "apa", "mla"])
async def test_the_number_of_an_arxiv_preprint_is_its_place(style: str) -> None:
    text = ITEMS["36945686"][style]
    assert await _check(text, "36945686") == ("OK", "")
    assert (await _check(text.replace("2303.03793", "2303.03794"), "36945686"))[0] == "FIX"


@pytest.mark.parametrize(
    "cited",
    [
        "Ng EY, {}, Sim LS. {}. J Med Eng Technol. 2001;25(6):253-63.",
        "E.Y. Ng, {2}, L.S. Sim, {1}, J. Med. Eng. Technol. 25 (2001) 253–263.",
        "Ng, E. Y., {3}, & Sim, L. S. (2001). {1}. J Med Eng Technol, 25(6), 253–263.",
    ],
)
@pytest.mark.parametrize(("surname", "initials"), [("Du", "KQ"), ("Le", "T"), ("Di", "Y"), ("Den", "X"), ("Lo", "LN")])
async def test_an_invented_coauthor_whose_surname_is_a_particle(cited: str, surname: str, initials: str) -> None:
    dotted = "".join(f"{letter}." for letter in initials)
    names = (
        f"{surname} {initials}",
        f"{dotted} {surname}",
        f"{surname}, {' '.join(dotted[i : i + 2] for i in range(0, len(dotted), 2))}",
    )
    title = "Statistical analysis of healthy and malignant breast thermography"
    text = cited.replace("{}. J", "{1}. J").replace("{}", "{0}").format(names[0], title, names[1], names[2])
    verdict, findings = await _check(text, "11780767")
    assert (verdict, f"not among the authors: {surname}" in findings) == ("FIX", True), findings


@pytest.mark.parametrize(
    ("cited", "verdict"),
    [("D'Costa A", "FIX"), ("Garcia Benavente ZQ", "FIX"), ("Costa A", "OK"), ("Benavente A", "OK"), ("Lee A", "FIX")],
)
async def test_part_of_a_double_surname(cited: str, verdict: str) -> None:
    people = [("Smith", "J"), ("Costa Benavente", "A"), ("Le", "B")]
    authors = [{"last_name": surname, "fore_name": initial, "initials": initial} for surname, initial in people]
    text = f"Smith J, {cited}. Phosphate and Klotho. Kidney Int Suppl. 2011;(121):S20-S23."
    changes = {
        "authors_full": authors,
        "authors": ["Smith J", "Costa Benavente A", "Le B"],
        "volume": "",
        "issue": "121",
    }
    assert (await _check(text, "21346722", **changes))[0] == verdict


@pytest.mark.parametrize("name", ["Garcia Lopez, Z. Q.", "Garcia Lopez ZQ"])
async def test_a_double_surname_is_not_that_of_a_namesake(name: str) -> None:
    title = "Phosphate and Klotho. Kidney Int Suppl. 2011;(121):S20-S23."
    people = [("Smith", "J"), ("Lopez", "A")]
    authors = [{"last_name": surname, "fore_name": initial, "initials": initial} for surname, initial in people]
    changes = {"authors_full": authors, "volume": "", "issue": "121"}
    assert (await _check(f"Smith, J., {name}. {title}", "21346722", **changes))[0] == "FIX"
    assert (await _check(f"Smith, J., {name.replace('Z', 'A')}. {title}", "21346722", **changes))[0] == "OK"


async def test_a_title_that_opens_with_a_quotation_mark() -> None:
    title = "'Take with meals'...or not? Part II."
    text = "Kuro-O, M., and {}, Z.Q. (2011). " + title + " Kidney Int. Suppl. 79, S20–S23."
    people = [("Kuro-O", "M"), ("Sangkachand", "ZQ")]
    authors = [{"last_name": surname, "fore_name": initials, "initials": initials} for surname, initials in people]
    changes = {"authors_full": authors, "title": title}
    assert (await _check(text.format("Sangkachand"), "21346722", **changes))[0] == "OK"
    assert (await _check(text.format("Quuxberg"), "21346722", **changes))[0] == "FIX"


async def test_the_initials_iv_are_no_generation() -> None:
    record = ITEMS["9865272"]
    text = record["ama"].replace("Turner D", "Wu ZQ")
    assert text != record["ama"]
    assert (await _check(text, "9865272"))[1].startswith("not among the authors: Wu ")


@pytest.mark.parametrize("pmid", ["9298388", "9605656", "7526138"])
async def test_the_last_page_of_the_discussion(pmid: str) -> None:
    text = ITEMS[pmid]["ama"]
    assert (await _check(text, pmid))[0] == "OK"
    last = parse_reference_text(text, index=1).last_page
    assert (await _check(text.replace(f"-{last}", f"-{int(last) + 7}"), pmid))[0] in {"FIX", "UNSURE"}


@pytest.mark.parametrize(
    ("place", "verdict"),
    [
        ("In: StatPearls. Treasure Island (FL): StatPearls Publishing; December 2, 2026.", "OK"),
        (
            "[Updated 2023 Aug 28]. In: StatPearls [Internet]. Treasure Island (FL): StatPearls Publishing; 2024 Jan-.",
            "OK",
        ),
        ("In: StatPearls [Internet]. Treasure Island (FL): StatPearls Publishing; 2031 Jan-.", "FIX"),
        ("In: Goodman's Book of Pharmacology. New York: McGraw-Hill; 2026.", "FIX"),
    ],
)
async def test_a_chapter_of_a_book_that_is_revised(place: str, verdict: str) -> None:
    found, findings = await _check(f"Singh H, Goldin J. SOAP Notes. {place}", "29489268")
    assert found == verdict, findings
    if "2024" in place:
        assert findings == "not checked: year"


async def test_an_earlier_year_is_an_error_when_the_record_has_a_date_of_publication() -> None:
    """A whole book, or a chapter that PubMed dates by its book, has a real year to compare with."""
    text = "Singh H, Goldin J. SOAP Notes. In: StatPearls. Treasure Island (FL): StatPearls Publishing; 1900."
    assert "year 1900 -> 2026" in (await _check(text, "29489268", year_of_revision=False))[1]


@pytest.mark.parametrize(
    ("pmid", "style"), [("18317635", "ama"), ("18317635", "apa"), ("17058987", "ama"), ("17058987", "apa")]
)
async def test_initials_with_a_link_word(pmid: str, style: str) -> None:
    text = ITEMS[pmid][style]
    assert (await _check(text, pmid))[0] == "OK"
    surname = ITEMS[pmid]["record"]["authors_full"][0]["last_name"]
    assert (await _check(text.replace(surname, "Quuxberg", 1), pmid))[0] == "FIX"


OLIGOCENE = "H.F. O, AN UPPER PLIOCENE CAVE, Science 17 (1903) {}–314, https://doi.org/10.1126/science.17.425.312."


async def test_a_surname_of_one_letter() -> None:
    assert (await _check(OLIGOCENE.format("312"), "17789352"))[0] == "OK"
    assert (await _check(OLIGOCENE.format("311"), "17789352"))[0] == "FIX"


async def test_an_error_of_the_program_is_no_failed_source(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any) -> None:
        raise IndexError

    monkeypatch.setattr(service_module, "read_against", fail)
    service = ReferenceVerificationService(OnePubMed(ITEMS["17789352"]["record"]))
    report = await service.verify_references([OLIGOCENE.format("312")])
    assert (report["status"], report["degraded_sources"]) == ("partial", [])
    row = report["results"][0]
    assert reference_verdict(row) == "NOT_CHECKED"
    text = " ".join((*reference_findings(row), *row["notes"])).lower()
    assert "error in this program" in text
    assert "retry" not in text
    assert "unavailable" not in text


@pytest.mark.parametrize("pmid", ["33519956", "38348234"])
async def test_the_year_an_article_came_out_before_or_after_its_collection(pmid: str) -> None:
    record = ITEMS[pmid]["record"]
    assert record["electronic_year"] != record["year"]
    for style in ("nlm", "ama", "apa", "mla"):
        assert (await _check(ITEMS[pmid][style], pmid))[0] == "OK"
    for style, text in references(record).items():
        assert (await _check(text, pmid))[0] == "OK", style
    assert (await _check(ITEMS[pmid]["apa"], pmid, electronic_year="2011", year="2012"))[0] == "FIX"


async def test_the_year_behind_the_authors_counts() -> None:
    text = "Kuro-O M. {}. Phosphate and Klotho. Kidney Int. Suppl. 2011:S20–S23."
    assert (await _check(text.format(2011), "21346722", volume="2011"))[0] == "OK"
    assert (await _check(text.format(2014), "21346722", volume="2011"))[1].startswith("year 2014 -> 2011")


@pytest.mark.parametrize(
    ("behind", "verdict"),
    [
        ("Key reference.", "OK"),
        ("Chiari Malformations. https://example.org/x", "UNSURE"),
        ("Atrial Fibrillation. N Engl J Med; 2021.", "UNSURE"),
        ("[CrossRef] [PubMed]", "OK"),
        ("[CrossRef] [PubMed] Child survival. Lancet; 2003.", "UNSURE"),
        ("Han MJ, Tsukruk VV. Synaptic Transistors. Submitted.", "UNSURE"),
    ],
)
async def test_a_short_reference_behind_another(behind: str, verdict: str) -> None:
    found, findings = await _check(f"{CHAN.format('Hauben', 14)} {behind}", "16134080")
    assert found == verdict
    assert ("holds more than one reference" in findings) is (verdict == "UNSURE")


ENTRY = """<?xml version="1.0"?><!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN"
"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd"><PubmedArticleSet><PubmedArticle>
<MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">36945686</PMID><Article PubModel="{model}">
<Journal><JournalIssue CitedMedium="Internet"><PubDate><Year>2021</Year></PubDate></JournalIssue>
<Title>ArXiv</Title></Journal><ArticleTitle>A title.</ArticleTitle>
<ELocationID EIdType="pii" ValidYN="Y">arXiv:2303.03793v1</ELocationID>
<ArticleDate DateType="Electronic"><Year>{year}</Year><Month>08</Month><Day>18</Day></ArticleDate></Article>
</MedlineCitation><PubmedData><PublicationStatus>epublish</PublicationStatus></PubmedData>
</PubmedArticle></PubmedArticleSet>"""


@pytest.mark.parametrize(
    ("model", "year", "expected"),
    [
        ("Electronic-eCollection", "2020", "2020"),
        ("Electronic-eCollection", "2021", None),
        ("Print-Electronic", "2020", None),
    ],
)
def test_what_a_record_keeps_of_its_electronic_edition(model: str, year: str, expected: str | None) -> None:
    parsed = Entrez.read(io.BytesIO(ENTRY.format(model=model, year=year).encode()))
    row = LiteratureSearcher(email="test@example.invalid")._parse_fetch_results(parsed, expected_pmids=["36945686"])[0]
    assert row["article_number"] == "arXiv:2303.03793v1"
    assert row.get("electronic_year") == expected


def test_a_reference_without_a_place_is_searched_by_author_and_title() -> None:
    parsed = parse_reference_text(
        "Singh H, Goldin J. SOAP Notes. In: StatPearls. Treasure Island (FL): StatPearls Publishing; December 2, 2026.",
        index=1,
    )
    query = author_title_query(parsed) or ""
    assert "Singh[1au]" in query
    assert "soap[ti] AND notes[ti]" in query
    assert author_title_query(parse_reference_text(CHAN.format("Hauben", 14), index=1)) is None
