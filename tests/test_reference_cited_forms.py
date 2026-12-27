"""What people cite otherwise than PubMed prints it, and what a list as a whole shows.

``cited_forms.json`` holds the PubMed records as EFetch returned them, without abstracts and affiliations.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import (
    reference_findings,
    reference_verdict,
    repeated_works,
)
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.reference_list import listed_references
from tests.test_reference_corpus import OnePubMed

EMPTY = {"volume": "", "issue": "", "pages": "", "doi": "", "publication_types": [], "comments_corrections": []}
RECORDS: dict[str, dict[str, Any]] = {
    record["pmid"]: EMPTY | record
    for record in json.loads(
        (Path(__file__).parent / "fixtures" / "reference_styles" / "cited_forms.json").read_text(encoding="utf-8")
    )
}
CHENG = (
    "Cheng JW, Xi GL, Wei RL, Cai JP, Li Y. Efficacy and tolerability of nonpenetrating filtering surgery in the "
    "treatment of open-angle glaucoma: a meta-analysis"
)
ZHANG = (
    "Zhang P, Tian JH, Yang KH, Li J, Jia WQ, Sun SL, Ma B, Liu YL. Robot-assisted laparoscope fundoplication for "
    "gastroesophageal reflux disease: a systematic review of randomized controlled trials"
)
FEIN = "Fein M, Seyfried F. Is there a role for anything other than a Nissen's operation? J Gastrointest Surg."
NEUMAR = "Neumar RW, Nolan JP, Adrie C, et al. Post-cardiac arrest syndrome{}. Circulation. 2008;118(23):2452-83."
PRISMA = (
    "Moher D, Liberati A, Tetzlaff J, Altman DG. Preferred reporting items for systematic reviews and meta-analyses"
)
KETOROLAC = "Single-dose intravenous ketorolac for acute postoperative pain in adults"


class TwoPubMeds(OnePubMed):
    """The first record is at the cited place; a search for a title finds the second one."""

    def __init__(self, record: dict[str, Any], titled: dict[str, Any]) -> None:
        super().__init__(record)
        self.titled = titled

    async def fetch_details(self, ids: list[str]) -> list[dict[str, Any]]:
        return [dict(record) for record in (self.record, self.titled) if record["pmid"] in ids]

    async def find_by_citation(self, **_fields: str) -> str | None:
        return str(self.record["pmid"])

    async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> Any:
        return replace(await super().search_page(query, limit, **kwargs), items=[dict(self.titled)])


async def _check(text: str, pmid: str, **changes: Any) -> tuple[str, str]:
    row = await ReferenceVerificationService(OnePubMed(RECORDS[pmid] | changes)).verify_reference(text, index=1)
    return reference_verdict(row), " | ".join(reference_findings(row))


# --- the year of the online publication ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "pmid", "verdict", "detail"),
    [
        (f"{CHENG}. Ophthalmologica 2009;224:138-46.", "19738394", "OK", "2009 is the year of the online publication"),
        (f"{CHENG}. Ophthalmologica 2010;224:138-46.", "19738394", "OK", ""),
        (f"{CHENG}. Ophthalmologica 2008;224:138-46.", "19738394", "FIX", "year 2008 -> 2010"),
        (f"{CHENG}. Ophthalmologica 2011;224:138-46.", "19738394", "FIX", "year 2011 -> 2010"),
        (f"{CHENG}. Ophthalmologica 2009;225:138-46.", "19738394", "FIX", "volume 225 -> 224"),
    ],
)
async def test_the_year_of_the_online_publication(text: str, pmid: str, verdict: str, detail: str) -> None:
    found, findings = await _check(text, pmid)
    assert found == verdict and detail in findings
    assert ("online publication" in findings) == ("2009" in text)


async def test_an_old_paper_put_online_later_is_not_of_that_year() -> None:
    text = f"{CHENG}. Ophthalmologica 2009;224:138-46."
    verdict, findings = await _check(text, "19738394", year="1995", pub_date="1995")
    assert (verdict, "year 2009 -> 1995" in findings) == ("FIX", True)


@pytest.mark.parametrize(
    ("text", "pmid"),
    [
        (f"{ZHANG}. Digestion. 2009 Dec 23. [Epub ahead of print]", "20029202"),
        (f"{FEIN} 2009 [Epub ahead of print].", "20012380"),
        (f"{FEIN} 2009 Dec 10. doi: 10.1007/s11605-009-1020-6. Online ahead of print.", "20012380"),
    ],
)
async def test_a_paper_cited_ahead_of_print(text: str, pmid: str) -> None:
    verdict, findings = await _check(text, pmid)
    record = RECORDS[pmid]
    assert verdict == "OK"
    assert "the issue is of 2010" in findings
    # What the list leaves open is what the record now has.
    assert f"(PubMed has 2010;{record['volume']}" in findings and record["pages"] in findings


# --- titles ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "pmid", "verdict", "detail"),
    [
        (NEUMAR.format(""), "18948368", "OK", 'subtitle left out: "epidemiology, pathophysiology, treatment'),
        (
            NEUMAR.format(": epidemiology, pathophysiology, treatment, and prognostication"),
            "18948368",
            "OK",
            'subtitle left out: "A consensus statement',
        ),
        (NEUMAR.format(": epidemiology, pathophysiology"), "18948368", "FIX", 'title omits "treatment'),
        (f"{PRISMA}. Ann Intern Med. 2009;151(4):264-9.", "19622511", "OK", 'left out: "the PRISMA statement."'),
        (
            "Lampl C, Likar R. Metamizol. Schmerz. 2014;28(6):584-90.",
            "25199942",
            "OK",
            'left out: "Wirkmechanismen, Interaktionen und Agranulozytoserisiko."',
        ),
        (
            "Thoma R. Interdisziplinäre multimodale Schmerztherapie 2020. Schmerz. 2018;32(1):1-4.",
            "29417226",
            "OK",
            'left out: "Adäquate Strukturen und leistungsgerechte Vergütung."',
        ),
        (
            "Lampl C, Likar R. Metamizol: Wirkmechanismen, Interaktionen und Nephrotoxizität. Schmerz. "
            "2014;28(6):584-90.",
            "25199942",
            "FIX",
            "title Metamizol",
        ),
        ("Lampl C, Likar R. Metamizol. Schmerz. 2014;29(6):584-90.", "25199942", "FIX", "volume 29 -> 28"),
    ],
)
async def test_a_title_without_its_subtitle(text: str, pmid: str, verdict: str, detail: str) -> None:
    found, findings = await _check(text, pmid)
    assert found == verdict and detail in findings


@pytest.mark.parametrize("place", ["2018;8(8):CD012498.", "2018;8:CD012498. doi: 10.1002/14651858.CD012498.pub2."])
async def test_the_record_that_has_the_cited_title_is_named(place: str) -> None:
    pubmed = TwoPubMeds(RECORDS["30153336"], RECORDS["33998669"])
    text = f"McNicol ED, Ferguson MC, Schumann R. {KETOROLAC}. Cochrane Database Syst Rev. {place}"
    row = await ReferenceVerificationService(pubmed).verify_reference(text, index=1)
    findings = " | ".join(reference_findings(row))
    assert reference_verdict(row) == "UNSURE"
    assert "33998669" in findings and "30153336" in findings


# --- marks and forms of a style ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Cheng JW, Xi GL, Wei RL, et al. Efficacy and tolerability of nonpenetrating filtering surgery in the treatment "
        "of open-angle glaucoma: a meta-analysis[J]. Ophthalmologica, 2010, 224(3): 138-146.",
        "Cheng JW, Xi GL, Wei RL, et al. Efficacy and tolerability of nonpenetrating filtering surgery in the treatment "
        "of open-angle glaucoma: a meta-analysis [J/OL]. Ophthalmologica, 2010, 224(3): 138-146 [2020-01-01]. "
        "https://www.karger.com/Article/Abstract/236039. DOI: 10.1159/000236039.",
        f"{CHENG}. Ophthalmologica [Internet]. 2010 [cited 2020 Jan 1];224(3):138-46. Available from: "
        "https://www.karger.com/Article/Abstract/236039",
    ],
)
async def test_the_medium_and_the_date_of_access_are_no_part_of_a_field(text: str) -> None:
    assert await _check(text, "19738394") == ("OK", "")
    verdict, findings = await _check(text.replace("224(3)", "225(3)"), "19738394")
    assert verdict != "OK" and "volume 225 -> 224" in findings


def test_the_page_behind_a_doi_is_no_part_of_it() -> None:
    text = f"{CHENG}. Ophthalmologica [Internet]. 2010. Available from: https://doi.org/10.1159/000236039/full"
    assert parse_reference_text(text, index=1).doi == "10.1159/000236039"


@pytest.mark.parametrize(
    ("text", "pmid"),
    [("33739211", "33739211"), ("[4] 675060.", "675060"), ("2021", ""), ("0033739211", ""), ("12579 patients", "")],
)
def test_an_entry_that_is_only_a_number_is_a_pmid(text: str, pmid: str) -> None:
    assert parse_reference_text(text, index=1).pmid == pmid


async def test_a_bare_pmid_is_checked_like_one_that_says_what_it_is() -> None:
    assert await _check("19738394", "19738394") == await _check("PMID: 19738394", "19738394")
    assert (await _check("19738394", "19738394"))[0] == "OK"
    verdict, findings = await _check("19738395", "19738394")
    assert verdict == "UNSURE" and "PubMed has no record with PMID 19738395" in findings
    assert "says little" not in findings


MARINA = "Marina, N., Kasymov, V., Ackland, G. L., Kasparov, S., and Gourine, A. V. (2016). “Astrocytes and brain hypoxia,” in "


@pytest.mark.parametrize(
    ("text", "pmid"),
    [
        (
            f"{MARINA}Hypoxia: Translation in Progress, eds R. C. Roach, P. H. Hackett, and P. D. Wagner (New York, NY: "
            "Springer), 201–207.",
            "27343098",
        ),
        (f"{MARINA}Hypoxia, ed Roach R. C. (New York, NY: Springer; ), 201–207.", "27343098"),
        (
            "Hu, J., Bernardini, A., and Fandrey, J. (2016). “Optical analysis of hypoxia inducible factor (HIF)-1 "
            "complex assembly: imaging of cellular oxygen sensing,” in Advances in Experimental Medicine and Biology, "
            "Vol. 903, eds R. C. Roach and P. H. Hackett (Boston, MA: Springer), 247–258.",
            "27343101",
        ),
    ],
)
async def test_editors_named_behind_the_book(text: str, pmid: str) -> None:
    # PubMed names only the series; that the cited book is the right one, Crossref would have to say.
    book = "" if "Vol. 903" in text else "not checked: book (PubMed names only Adv Exp Med Biol), volume"
    assert await _check(text, pmid) == ("UNSURE" if book else "OK", book)
    verdict, findings = await _check(text.replace("201–", "211–").replace("247–", "241–"), pmid)
    assert verdict != "OK" and "first page" in findings


# --- the list as a whole ------------------------------------------------------------------------------

LIST = f"""12. {CHENG}. Ophthalmologica 2010;224:138-46.
14. {ZHANG}. Digestion 2010;81:1-9.
38. {CHENG}. Ophthalmologica 2009;224:138-46.
"""


def test_the_numbers_of_a_list_with_gaps() -> None:
    assert [entry.number for entry in listed_references(LIST)] == ["12", "14", "38"]
    assert [entry.number for entry in listed_references(f"{CHENG}. Ophthalmologica 2010;224:138-46.")] == [""]


async def test_a_work_that_is_listed_twice() -> None:
    service = ReferenceVerificationService(OnePubMed(RECORDS["19738394"]))
    report = await service.verify_reference_list(LIST)
    rows = report["results"]
    assert [row.get("number") for row in rows] == ["12", "14", "38"]
    assert repeated_works([rows[0], rows[2]]) == {"PMID 19738394": [1, 2]}
    assert repeated_works([rows[0]]) == {}
