"""References whose title or year several PubMed records share: parts of a series, copies, and a paper of every year.

``alike_records.json`` holds the PubMed records as EFetch returned them, without abstracts, affiliations and the authors
behind the twelfth; those from 28098591 to 27570871 also without the notices about them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import (
    reference_findings,
    reference_verdict,
    repeated_works,
)
from pubmed_search.application.search.source_models import SourceSearchPage

EMPTY = {"volume": "", "issue": "", "pages": "", "doi": "", "publication_types": [], "comments_corrections": []}
RECORDS: dict[str, dict[str, Any]] = {
    record["pmid"]: EMPTY | record
    for record in json.loads(
        (Path(__file__).parent / "fixtures" / "reference_styles" / "alike_records.json").read_text(encoding="utf-8")
    )
}
TOOTH_WEAR = (
    "Mehta SB, Banerji S, Millar BJ, Suarez-Feito JM. Current concepts on the management of tooth wear. Br Dent J."
)
HOUGHTON = "Houghton T. Assessment and accountability. Nurs Stand. 2016;30."
DATABASE = (
    "NCBI Resource Coordinators. Database resources of the National Center for Biotechnology Information. "
    "Nucleic Acids Res."
)
ACUTE = "Acute pancreatitis. World J Gastroenterol. 2014;20"


class FieldPubMed:
    """A PubMed that searches its records by title word, journal, first author, date, volume and page, newest first."""

    def __init__(self, records: list[dict[str, Any]], *, fails_on: str = "") -> None:
        self.records = sorted(records, key=lambda record: record["year"], reverse=True)
        self.fails_on = fails_on

    async def find_by_citation(self, **_fields: str) -> str | None:
        return None

    async def fetch_details(self, ids: list[str]) -> list[dict[str, Any]]:
        return [dict(record) for record in self.records if record["pmid"] in ids]

    async def search_page(self, query: str, limit: int = 5, **_: Any) -> SourceSearchPage[dict[str, Any]]:
        if self.fails_on and self.fails_on in query:
            raise RuntimeError("PubMed did not answer")
        found = [dict(record) for record in self.records if self._matches(record, query)]
        return SourceSearchPage(source="pubmed", items=found[:limit], total=len(found), query=query)

    @staticmethod
    def _matches(record: dict[str, Any], query: str) -> bool:
        # A group is no first author: PubMed has it under another tag.
        first_author = str((record["authors_full"] or [{}])[0].get("last_name", "")).casefold()

        def holds(term: re.Match[str]) -> str:
            value = term["value"].strip('" ').casefold()
            if term["tag"] == "dp":
                return str(bool({record["year"], record.get("epub_date", "")[:4]} & set(_years(value))))
            fields = {
                "ti": re.findall(r"\w+", record["title"].casefold()),
                "ta": [record["journal"].casefold(), record["journal_abbrev"].casefold()],
                "1au": [first_author],
                # ``39 Suppl 1`` is also found by its number.
                "vi": [record["volume"].casefold(), record["volume"].partition(" ")[0].casefold()],
                "pg": [record["pages"].split("-")[0].casefold()],
            }
            return str(value in fields.get(term["tag"], []))

        word = r'(?<![^\s(])(?!(?:AND|OR) )[^\s()\[\]"]+'
        logic = re.sub(rf'(?P<value>"[^"]*"|{word}(?: {word})*)\[(?P<tag>\w+)\]', holds, query)
        if not re.fullmatch(r"(?:(?:True|False|AND|OR)\b|[\s()])+", logic):
            return False
        return bool(eval(logic.replace("AND", "and").replace("OR", "or")))  # noqa: S307 - only the words above


def _years(value: str) -> list[str]:
    first, _, last = value.partition(":")
    return [str(year) for year in range(int(first), int(last or first) + 1)]


async def _row(text: str, records: list[dict[str, Any]] | None = None, **options: Any) -> dict[str, Any]:
    pubmed = FieldPubMed(list(RECORDS.values()) if records is None else records, **options)
    return await ReferenceVerificationService(pubmed).verify_reference(text, index=1)


def _summary(row: dict[str, Any]) -> tuple[str, str, str]:
    pmid = (row["matched_article"] or {}).get("pmid", "")
    return reference_verdict(row), pmid, " | ".join(reference_findings(row))


# --- a series in parts -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "pmids"),
    [
        (f"{TOOTH_WEAR} 2012;212.", {"22240686", "22281629", "22322760", "22361546"}),
        (f"{TOOTH_WEAR} 2012.", {"22240686", "22281629", "22322760", "22361546"}),
        (HOUGHTON, {"27191451", "27286625", "27484567"}),
        (HOUGHTON.replace("2016;30", "2016"), {"27191451", "27286625", "27484567"}),
        # The parts of a year that is cited wrongly are as alike.
        (HOUGHTON.replace("2016;30", "2015;30"), {"27191451", "27286625", "27484567"}),
    ],
)
async def test_the_title_of_a_series_fits_every_part_of_it(text: str, pmids: set[str]) -> None:
    row = await _row(text)
    verdict, pmid, findings = _summary(row)
    assert verdict == "UNSURE" and "several PubMed records match about equally well" in findings
    assert pmid in pmids and all(other in findings for other in pmids - {pmid})
    # What sets the parts apart is printed with each one.
    assert findings.casefold().count('"part ') == len(pmids)
    assert not row["corrections"]
    # Two such references need not cite the same part.
    assert repeated_works([row, row]) == {}


@pytest.mark.parametrize(
    "place", ["2012;212(4):169-77.", "2012;212:169.", "2012;212(4).", "2012. doi: 10.1038/sj.bdj.2012.137."]
)
async def test_the_place_or_the_doi_says_which_part_is_cited(place: str) -> None:
    verdict, pmid, findings = _summary(await _row(f"{TOOTH_WEAR} {place}"))
    assert (verdict, pmid) == ("OK", "22361546") and 'subtitle left out: "part 4.' in findings


async def test_a_title_without_its_subtitle_that_no_other_record_has() -> None:
    verdict, pmid, _ = _summary(await _row(HOUGHTON, [RECORDS["27191451"]]))
    assert (verdict, pmid) == ("OK", "27191451")


async def test_what_could_not_be_searched_for_is_not_taken_for_absent() -> None:
    verdict, _, findings = _summary(await _row(HOUGHTON, [RECORDS["27191451"]], fails_on='"Nurs Stand"[ta] AND 2016'))
    assert verdict == "UNSURE" and "they could not all be compared" in findings


@pytest.mark.parametrize("place", ["2020.", "2020;396."])
async def test_a_paper_of_another_year_with_the_bare_title_is_only_named(place: str) -> None:
    text = f"Livingston G, Huntley J, Sommerlad A, et al. Dementia prevention, intervention, and care. Lancet. {place}"
    verdict, pmid, findings = _summary(await _row(text, _in_order("28735855", "32738937")))
    assert (verdict, pmid) == ("CORRECTED", "32738937")
    assert 'subtitle left out: "2020 report of the Lancet Commission."' in findings
    assert "same or nearly the same title: PMID 28735855 (2017)" in findings


async def test_no_year_is_corrected_on_a_title_without_its_subtitle_while_another_has_the_whole_title() -> None:
    text = "Soar J, Nolan JP, Bottiger BW, et al. Adult advanced life support. Resuscitation. 2010."
    pubmed = FieldPubMed([])
    pubmed.records = _in_order("33099419", "34121923")
    row = await ReferenceVerificationService(pubmed).verify_reference(text, index=1)
    verdict, pmid, findings = _summary(row)
    assert (verdict, pmid) == ("UNSURE", "33099419") and not row["corrections"]
    assert "same or nearly the same title: PMID 34121923 (2021)" in findings


# --- short titles --------------------------------------------------------------------------------------


@pytest.mark.parametrize("authors", ["Zhang L", "Binker MG, Zhang L", "Binker K"])
async def test_two_words_do_not_make_another_paper_the_cited_one(authors: str) -> None:
    row = await _row(f"{authors}. {ACUTE}.")
    assert _summary(row)[:2] == ("NOT_FOUND", "") and not row["corrections"]
    assert "24914340" in _summary(row)[2]


async def test_two_words_with_the_authors_or_the_place_are_the_paper() -> None:
    assert _summary(await _row(f"Binker MG, Cosen-Binker LI. {ACUTE}."))[:2] == ("OK", "24914340")
    verdict, pmid, findings = _summary(await _row(f"Zhang L. {ACUTE}:5801-7."))
    assert (verdict, pmid) != ("OK", "24914340") and "first author Zhang -> Binker" in findings


# --- a paper of every year ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "pmid"),
    [
        ("2013.", "23193264"),
        # The issue of the cited year comes before the one that was online in that year.
        ("2014.", "24259429"),
        ("2014;42(Database issue).", "24259429"),
        ("2015.", "25398906"),
        ("2016.", "26615191"),
        # With its place, the online year is that of the later issue.
        ("2014;43(Database issue):D6-17.", "25398906"),
        ("2014;43.", "25398906"),
        # Ahead of print, there was only the online date.
        ("2014 [Epub ahead of print].", "25398906"),
        ("2015 Nov 28. [Epub ahead of print]", "26615191"),
        ("2015. Epub ahead of print 28 November 2015.", "26615191"),
    ],
)
async def test_the_issue_of_a_yearly_paper(place: str, pmid: str) -> None:
    verdict, found, _ = _summary(await _row(f"{DATABASE} {place}"))
    assert (verdict, found) == ("OK", pmid)


async def test_the_right_issue_is_found_among_more_records_than_one_search_returns() -> None:
    later = [
        RECORDS["26615191"] | {"pmid": str(year), "year": str(year), "epub_date": f"{year - 1}-11-20", "volume": ""}
        for year in range(2017, 2027)
    ]
    verdict, pmid, _ = _summary(await _row(f"{DATABASE} 2014.", [*RECORDS.values(), *later]))
    assert (verdict, pmid) == ("OK", "24259429")


async def test_an_online_year_is_enough_when_no_other_issue_has_it() -> None:
    verdict, pmid, findings = _summary(await _row(f"{DATABASE} 2014.", [RECORDS["25398906"], RECORDS["26615191"]]))
    assert (verdict, pmid) == ("OK", "25398906") and "2014 is the year of the online publication" in findings


async def test_the_issue_of_the_cited_year_by_other_authors_is_named() -> None:
    verdict, pmid, findings = _summary(await _row(f"{DATABASE} 2012."))
    # The group did not sign the paper of 2012; its paper in the issue of 2013 was online in 2012.
    assert (verdict, pmid) == ("OK", "23193264")
    assert "2012 is the year of the online publication, the issue is of 2013" in findings
    assert "same or nearly the same title: PMID 22140104 (2012)" in findings


GENBANK = "Benson DA, Cavanaugh M, Clark K, et al. GenBank. Nucleic Acids Res."
DIABETES = "American Diabetes Association. Diagnosis and classification of diabetes mellitus. Diabetes Care."


@pytest.mark.parametrize(
    ("text", "pmid", "of_cited_year"),
    [
        (f"{GENBANK} 2014;41(D1):D36-D42.", "23193287", "24217914"),
        (f"{GENBANK} 2014;41:D36-42.", "23193287", "24217914"),
        # The issue of the cited year has the same pages.
        (f"{DIABETES} 2011;33(Suppl 1):S62-S69.", "20042775", "21193628"),
        (f"{DATABASE} 2016;42:D7-17.", "24259429", "26615191"),
    ],
)
async def test_volume_and_first_page_decide_over_the_year(text: str, pmid: str, of_cited_year: str) -> None:
    row = await _row(text)
    assert _summary(row)[:2] == ("FIX", pmid) and [item["field"] for item in row["corrections"]] == ["year"]
    assert f"same or nearly the same title: PMID {of_cited_year}" in _summary(row)[2]


async def test_a_volume_without_a_page_is_no_better_than_the_year() -> None:
    row = await _row(f"{GENBANK.replace(' Cavanaugh M,', '')} 2014;41.")
    verdict, pmid, findings = _summary(row)
    assert verdict == "UNSURE" and not row["corrections"]
    assert {pmid, *re.findall(r"PMID (\d+) \(", findings)} == {"23193287", "24217914"}


async def test_no_other_place_is_proposed_while_the_cited_one_could_not_be_searched() -> None:
    row = await _row(f"{GENBANK} 2014;41:D36-42.", _in_order("24217914"), fails_on='"D36"[pg]')
    assert _summary(row)[:2] == ("UNSURE", "24217914") and not row["corrections"]
    # An answer without a record leaves the paper of the cited year.
    row = await _row(f"{GENBANK} 2014;42:D99-100.", _in_order("24217914"))
    assert _summary(row)[:2] == ("FIX", "24217914")


# --- the versions of a Cochrane review ---------------------------------------------------------------------
# All have the same page, and PubMed often has no volume for one before 2016: references give the issue as the volume.

WOUNDS = (
    "Dumville JC, Hinchliffe RJ, Cullum N, Game F, Stubbs N, Sweeting M, et al. Negative pressure wound therapy for "
    "treating foot wounds in people with diabetes mellitus. Cochrane Database Syst Rev."
)
ASPERGILLOSIS = (
    "Jat KR, Walia DK, Khairwa A. Anti-IgE therapy for allergic bronchopulmonary aspergillosis in people with cystic "
    "fibrosis. Cochrane Database Syst Rev."
)
GOUT = (
    "van Echteld I, Wechalekar MD, Schlesinger N, Buchbinder R, Aletaha D. Colchicine for acute gout. "
    "Cochrane Database Syst Rev."
)
MANNITOL = "Nolan SJ, Thornton J, Murray CS, Dwyer T. Inhaled mannitol for cystic fibrosis. Cochrane Database Syst Rev."


@pytest.mark.parametrize("newest_first", [True, False])
@pytest.mark.parametrize(
    ("text", "pmid", "other"),
    [
        (f"{WOUNDS} 2013;10:CD010318.", "24132761", "30328611"),
        (f"{ASPERGILLOSIS} 2013;9:CD010288.", "24043500", "34550603"),
        # The later version has also the cited page and volume, and another first author.
        (f"{GOUT} 2014;8:CD006190.", "25123076", "34438469"),
        (f"{MANNITOL} 2015;2(10):CD008649.", "26451533", "29424930"),
    ],
)
async def test_a_version_that_contradicts_nothing_is_the_cited_one(
    text: str, pmid: str, other: str, newest_first: bool
) -> None:
    pubmed = FieldPubMed([])
    pubmed.records = _in_order(other, pmid) if newest_first else _in_order(pmid, other)
    row = await ReferenceVerificationService(pubmed).verify_reference(text, index=1)
    verdict, found, findings = _summary(row)
    assert found == pmid and verdict != "FIX" and not row["corrections"]
    assert f"PMID {other}" in findings


async def test_a_wrong_year_is_that_of_the_nearest_version_without_a_volume() -> None:
    row = await _row(f"{ASPERGILLOSIS} 2012;9:CD010288.", _in_order("34550603", "24043500"))
    assert _summary(row)[:2] == ("FIX", "24043500") and "PMID 34550603 (2021)" in _summary(row)[2]


async def test_the_place_of_a_version_excuses_a_wrong_year_only() -> None:
    text = (
        "Davies AN, Thompson J. Parasympathomimetic drugs for the treatment of salivary gland dysfunction due to "
        "radiotherapy. Cochrane Database Syst Rev. 2007;2015(10):CD003782."
    )
    row = await _row(text, _in_order("17636736", "26436597"))
    assert _summary(row)[:2] == ("FIX", "26436597") and [item["field"] for item in row["corrections"]] == ["year"]
    # With another first author, the version of the cited year is the likelier one, whose volume is another.
    dated = RECORDS["24132761"] | {"volume": "2013", "issue": "9"}
    row = await _row(f"{WOUNDS} 2013;10:CD010318.", [dated, RECORDS["30328611"]])
    assert _summary(row)[:2] == ("FIX", "24132761") and [item["field"] for item in row["corrections"]] == ["volume"]


# --- a journal that counts its issues by the year ------------------------------------------------------------
# PubMed has the year as the volume of such a journal, or none, and of the Cochrane Database also the issue.

PROVIDERS = (
    "Pitt V, Lowe D, Hill S, et al. Consumer-providers of care for adult clients of statutory mental health services. "
    "Cochrane Database Syst Rev."
)
LACTOFERRIN = (
    "Pammi M, Suresh G. Enteral lactoferrin supplementation for prevention of sepsis and necrotizing enterocolitis in "
    "preterm infants. Cochrane Database Syst Rev."
)
FISH_OIL = (
    "Lim AK, Manley KJ, Roberts MA, Fraenkel MB. Fish oil for kidney transplant recipients. Cochrane Database Syst Rev."
)
HYPOTHERMIA = "Sydenham E, Roberts I, Alderson P. Hypothermia for traumatic head injury. Cochrane Database Syst Rev."
BCG = (
    "Kanno AI, Trentini MM, Pereira S, et al. BCG Confers Nonspecific Protection Against Extraintestinal Pathogenic "
    "Escherichia coli Sepsis. J Immunol Res."
)
PANCREATIC = "Chen F, Roberts NJ, Klein AP. Inherited pancreatic cancer"


@pytest.mark.parametrize(
    ("text", "pmid", "finding"),
    [
        (f"{PROVIDERS} 2013;3:CD004807.", "23543537", "volume 3 is the issue: PubMed has 2013;2013(3):CD004807"),
        (f"{PROVIDERS} 2013;3(3):CD004807.", "23543537", "volume 3 is the issue: PubMed has 2013;2013(3):CD004807"),
        (f"{PROVIDERS} 2013;3.", "23543537", "volume 3 is the issue: PubMed has 2013;2013(3):CD004807"),
        (f"{BCG} 2026;1:4415768.", "43162260", "volume 1 is the issue: PubMed has 2026;2026(1)"),
        (f"{LACTOFERRIN} 2017;2017:CD007137.", "28658720", "volume 2017 is the year: PubMed has 2017;6(6):CD007137"),
        (f"{LACTOFERRIN} 2017;2017(6):CD007137.", "28658720", "volume 2017 is the year: PubMed has 2017;6(6):CD007137"),
    ],
)
async def test_the_issue_or_the_year_as_the_volume_is_no_wrong_field(text: str, pmid: str, finding: str) -> None:
    row = await _row(text)
    verdict, found, findings = _summary(row)
    assert (verdict, found) == ("OK", pmid) and finding in findings
    assert not row["mismatched_fields"] and "not checked: volume" not in findings


async def test_a_volume_as_pubmed_has_it_is_not_explained() -> None:
    assert _summary(await _row(f"{PROVIDERS} 2013;2013(3):CD004807.")) == ("OK", "23543537", "")


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        (f"{PROVIDERS} 2013;4:CD004807.", {"volume"}),
        (f"{PROVIDERS} 2013;5(3):CD004807.", {"volume"}),
        (f"{PROVIDERS} 2013;3(5):CD004807.", {"volume", "issue"}),
        (f"{LACTOFERRIN} 2017;7:CD007137.", {"volume"}),
        (f"{LACTOFERRIN} 2017;2017(7):CD007137.", {"issue"}),
        (f"{FISH_OIL} 2007;3:CD005282.", {"issue"}),
        # Another journal has volumes of its own, also when one has the number of the issue.
        (f"{PANCREATIC}. Chin Clin Oncol. 2017;2017:58.", {"volume"}),
    ],
)
async def test_a_volume_that_is_another_number_stays_wrong(text: str, wrong: set[str]) -> None:
    row = await _row(text)
    assert _summary(row)[0] == "FIX" and {item["field"] for item in row["corrections"]} == wrong


async def test_with_the_issue_as_the_volume_only_the_year_is_wrong() -> None:
    row = await _row(
        "Sandercock PA, Counsell C, Tseng MC, Cecconi E. Oral antiplatelet therapy for acute ischaemic stroke. "
        "Cochrane Database Syst Rev. 2013;3:CD000029."
    )
    assert _summary(row)[:2] == ("FIX", "24668137") and [item["field"] for item in row["corrections"]] == ["year"]
    assert "volume 3 is the issue: PubMed has 2014;2014(3):CD000029" in _summary(row)[2]


async def test_the_year_as_the_volume_is_not_taken_for_a_wrong_issue() -> None:
    row = await _row(f"{FISH_OIL} 2007;2007:CD005282.")
    verdict, pmid, findings = _summary(row)
    assert (verdict, pmid) == ("UNSURE", "17443580") and not row["corrections"] and not row["mismatched_fields"]
    assert "not checked: volume (none in PubMed), issue" in findings


@pytest.mark.parametrize("volumes", [("", ""), ("1", "2")])
async def test_the_year_as_the_volume_tells_no_versions_of_one_year_apart(volumes: tuple[str, str]) -> None:
    first, second = (RECORDS[pmid] | {"volume": volumes[at]} for at, pmid in enumerate(("19160187", "19370561")))
    text = f"{HYPOTHERMIA} 2009;2009:CD001048."
    verdict, pmid, findings = _summary(await _row(text, [first, second]))
    assert verdict == "UNSURE" and "several PubMed records match about equally well" in findings
    assert {pmid, *re.findall(r"PMID (\d+) \(", findings)} == {"19160187", "19370561"}
    # Without an answer about the other versions the match stays open.
    verdict, _, findings = _summary(await _row(text, [first], fails_on='"Cochrane Database Syst Rev"[ta] AND 2009'))
    assert verdict == "UNSURE" and "they could not all be compared" in findings


@pytest.mark.parametrize("volumes", [("2009", "2009"), ("", "2009"), ("2009", "")])
@pytest.mark.parametrize(("place", "pmid"), [("2009;1", "19160187"), ("2009;2", "19370561")])
async def test_the_issue_as_the_volume_says_which_version_of_a_year_is_cited(
    place: str, pmid: str, volumes: tuple[str, str]
) -> None:
    versions = [RECORDS[key] | {"volume": volumes[at]} for at, key in enumerate(("19160187", "19370561"))]
    assert _summary(await _row(f"{HYPOTHERMIA} {place}:CD001048.", versions))[:2] == ("OK", pmid)


TREADMILL = (
    "Mehrholz J, Kugler J, Storch A, et al. Treadmill training for patients with Parkinson's disease. "
    "Cochrane Database Syst Rev."
)
FATIGUE = (
    "Larun L, Brurberg KG, Odgaard-Jensen J, Price JR. Exercise therapy for chronic fatigue syndrome. "
    "Cochrane Database Syst Rev."
)
LOW_VISION = (
    "Bittner AK, Wykstra SL, Yoshinaga PD, Li T. Telerehabilitation for people with low vision. "
    "Cochrane Database Syst Rev."
)
RECRUITMENT = (
    "Treweek S, Pitkethly M, Cook J, et al. Strategies to improve recruitment to randomised controlled trials. "
    "Cochrane Database Syst Rev."
)
FLAT_FEET = (
    "Evans AM, Rome K, Carroll M, Hawke F. Foot orthoses for treating paediatric flat feet. Cochrane Database Syst Rev."
)


@pytest.mark.parametrize(
    ("text", "pmids"),
    [
        # PubMed has 2016;12(12), 2016;(6) and 2016;2.
        (f"{FATIGUE} 2016;2016.", {"27995604", "27339435", "26852189"}),
        (f"{FATIGUE} 2016;2016:CD003200.", {"27995604", "27339435", "26852189"}),
        # 2015;2015(9) and 2015;(8): that one of them has the year as its volume says nothing.
        (f"{TREADMILL} 2015;2015:CD007830.", {"26363646", "26297797"}),
        (f"{TREADMILL} 2015;2015.", {"26363646", "26297797"}),
        (f"{TREADMILL} 2015;2015(10):CD007830.", {"26363646", "26297797"}),
        (f"{RECRUITMENT} 2010;2010.", {"20393971", "20091668"}),
        # 2010;(4) and 2010;(1): a volume that PubMed does not have says nothing either.
        (f"{RECRUITMENT} 2010;5(5):MR000013.", {"20393971", "20091668"}),
        (f"{RECRUITMENT} Vol. 5, no. 5, p. MR000013, 2010.", {"20393971", "20091668"}),
        # Both are 2022;1(1).
        (f"{FLAT_FEET} 2022;2022(1):CD006311.", {"35080267", "35029841"}),
    ],
)
async def test_versions_that_fit_as_well_are_all_named(text: str, pmids: set[str]) -> None:
    row = await _row(text)
    verdict, pmid, findings = _summary(row)
    assert verdict == "UNSURE" and "several PubMed records match about equally well" in findings
    assert {pmid, *(other["pmid"] for other in row["same_title_records"])} == pmids
    assert not row["corrections"]


@pytest.mark.parametrize(
    ("text", "pmid", "verdict"),
    [
        (f"{TREADMILL} 2015;2015(8):CD007830.", "26297797", "UNSURE"),
        (f"{TREADMILL} 2015;2015(9):CD007830.", "26363646", "OK"),
        (f"{TREADMILL} 2015;8:CD007830.", "26297797", "OK"),
        (f"{RECRUITMENT} 2010;4.", "20393971", "OK"),
        (f"{RECRUITMENT} 2010;1:.", "20091668", "OK"),
        (f"{RECRUITMENT} 2010;(4):.", "20393971", "OK"),
        (f"{RECRUITMENT} 2010;(1):MR000013.", "20091668", "OK"),
        (f"{RECRUITMENT} 2010;4(4).", "20393971", "UNSURE"),
        (f"{FATIGUE} 2016;2016(2):CD003200.", "26852189", "OK"),
        (f"{FATIGUE} 2016;6.", "27339435", "OK"),
    ],
)
async def test_the_cited_issue_finds_its_version(text: str, pmid: str, verdict: str) -> None:
    row = await _row(text)
    assert _summary(row)[:2] == (verdict, pmid) and not row["mismatched_fields"]
    assert "match about equally well" not in _summary(row)[2]


@pytest.mark.parametrize("place", ["2015;2015(8):CD011019", "2015;2015:CD011019", "2015;2015"])
async def test_the_year_as_the_volume_when_pubmed_has_only_the_issue_there(place: str) -> None:
    row = await _row(f"{LOW_VISION} {place}.")
    verdict, pmid, findings = _summary(row)
    assert (verdict, pmid) == ("OK", "26329308") and not row["mismatched_fields"]
    assert "volume 2015 is the year: PubMed has 2015;8:CD011019" in findings


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        (f"{LOW_VISION} 2015;2015(7):CD011019.", "volume"),
        (f"{FISH_OIL} 2007;3.", "issue"),
        (f"{FISH_OIL} 2007;(3).", "issue"),
        (f"{FISH_OIL} 2007;2007(3):CD005282.", "issue"),
        # What is marked as a page is one.
        (f"{FISH_OIL} 2007: p. 2.", "first_page"),
    ],
)
async def test_another_issue_stays_the_wrong_field(text: str, wrong: str) -> None:
    row = await _row(text)
    assert _summary(row)[0] == "FIX" and [item["field"] for item in row["corrections"]] == [wrong]


@pytest.mark.parametrize(
    ("text", "findings"),
    [
        # PubMed has 2007;(2), 2013;2013(3), 2015;8 and 2017;6(6).
        (f"{FISH_OIL} 2007;2(CD005282).", ""),
        (f"{PROVIDERS} 2013;3(CD004807).", "volume 3 is the issue: PubMed has 2013;2013(3):CD004807"),
        (f"{LOW_VISION} 2015;8(CD011019).", ""),
        (f"{LACTOFERRIN} 2017;6(CD007137).", "not checked: issue"),
        (f"{PANCREATIC}. Chin Clin Oncol. 2017;6(58).", "not checked: issue"),
        ("Chen, F., Roberts, N. J., & Klein, A. P. (2017). Inherited pancreatic cancer. Chin Clin Oncol, 6(58).", ""),
    ],
)
async def test_the_first_page_in_brackets_behind_the_volume_is_no_wrong_issue(text: str, findings: str) -> None:
    row = await _row(text)
    assert _summary(row)[0] == "OK" and findings in _summary(row)[2]
    assert "first_page" in row["matched_fields"] and not row["mismatched_fields"]


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        (f"{LOW_VISION} 2015;8(CD011018).", "first_page"),
        (f"{FISH_OIL} 2007;2(CD005283).", "first_page"),
        (f"{FISH_OIL} 2007;3(CD005282).", "issue"),
        # A number that is not the page is the issue.
        (f"{PANCREATIC}. Chin Clin Oncol. 2017;6(5).", "issue"),
    ],
)
async def test_another_number_in_brackets_is_a_wrong_page_or_issue(text: str, wrong: str) -> None:
    row = await _row(text)
    assert _summary(row)[0] == "FIX" and [item["field"] for item in row["corrections"]] == [wrong]


async def test_a_number_in_brackets_that_is_the_issue_and_the_page_is_the_issue() -> None:
    record = RECORDS["17443580"] | {"issue": "1", "pages": "1-14"}
    row = await _row(f"{FISH_OIL} 2007;4(1).", [record])
    assert _summary(row)[0] == "UNSURE" and not row["corrections"]
    assert "not checked: volume (none in PubMed)" in _summary(row)[2]


IEEE = FISH_OIL.replace("Fish", '"Fish').replace(". Cochrane Database Syst Rev.", ',"')
PLACES_WITH_A_VOLUME = [
    f"{IEEE} Cochrane Database of Systematic Reviews, vol. 2007, no. {{issue}}, p. CD005282, 2007.",
    f"{IEEE} Cochrane Database of Systematic Reviews, vol. 2007, no. {{issue}}, 2007, p. CD005282.",
    f"{IEEE} The Cochrane database of systematic reviews vol. {{issue}},{{issue}} CD005282. 18 Apr. 2007",
    f"{IEEE} The Cochrane database of systematic reviews vol. 2007,{{issue}} CD005282. 18 Apr. 2007",
    f"{IEEE} Cochrane Database of Systematic Reviews 2007, no. {{issue}} (2007): CD005282.",
    f"{FISH_OIL} 2007, Volume 2007, Issue {{issue}}, CD005282.",
    f"{FISH_OIL} 2007;2007,{{issue}}:CD005282.",
    f"{FISH_OIL} 2007, {{issue}}, CD005282 (2007).",
    f"{FISH_OIL} 2007/{{issue}}, CD005282 (2007).",
]


@pytest.mark.parametrize("text", PLACES_WITH_A_VOLUME)
async def test_a_volume_that_pubmed_does_not_have_is_no_part_of_a_wrong_issue(text: str) -> None:
    row = await _row(text.format(issue="2"))
    assert _summary(row)[:2] == ("UNSURE", "17443580") and not row["corrections"]
    assert "not checked: volume (none in PubMed)" in _summary(row)[2]
    assert {"issue", "first_page"} <= set(row["matched_fields"]) and not row["mismatched_fields"]
    # Another issue is wrong all the same, and named without the volume.
    row = await _row(text.format(issue="3"))
    assert _summary(row)[0] == "FIX" and "issue 3 -> 2" in _summary(row)[2]
    assert [item["field"] for item in row["corrections"]] == ["issue"]


async def test_a_lone_volume_that_pubmed_does_not_have_is_no_wrong_issue() -> None:
    row = await _row(f"{IEEE} Cochrane Database of Systematic Reviews, vol. 2007, p. CD005282, 2007.")
    assert _summary(row)[0] == "UNSURE" and not row["mismatched_fields"]
    assert "not checked: volume (none in PubMed), issue" in _summary(row)[2]


async def test_a_version_of_another_year_raises_no_doubt_about_a_wrong_issue() -> None:
    cited = RECORDS["17443580"]
    later = cited | {"pmid": "27535773", "year": "2010", "epub_date": "", "issue": "3"}
    row = await _row(f"{FISH_OIL} 2007;(3):CD005282.", [cited, later])
    assert _summary(row)[:2] == ("FIX", "17443580") and [item["field"] for item in row["corrections"]] == ["issue"]


# --- the label on the cover page of a Cochrane review ----------------------------------------------------------

APNOEA = "Lim J, McKean MC. Adenotonsillectomy for obstructive sleep apnoea in children"


@pytest.mark.parametrize(
    "text",
    [
        f"{APNOEA} (Review). Cochrane Database Syst Rev 2009;(2):CD003136.",
        f"{APNOEA} ( Review ). Cochrane Database Syst Rev. 2009;(2):CD003136.",
        f"{APNOEA} (review). Cochrane Database of Systematic Reviews 2009, Issue 2. Art. No.: CD003136.",
        f"{APNOEA}. (Review). Cochrane Database Syst Rev. 2009;(2):CD003136. doi: 10.1002/14651858.CD003136.pub2.",
        'Lim J, McKean MC. "Adenotonsillectomy for obstructive sleep apnoea in children (Review)." '
        "Cochrane Database Syst Rev. 2009;(2):CD003136.",
    ],
)
async def test_the_label_of_a_cochrane_review_is_no_part_of_its_title(text: str) -> None:
    row = await _row(text)
    assert _summary(row) == (
        "OK",
        "19370581",
        _summary(await _row(re.sub(r"(?i) \( ?review ?\)", "", text)))[2],
    )
    assert "title" in row["matched_fields"]


@pytest.mark.parametrize(
    "text",
    [
        f"{APNOEA} (Protocol). Cochrane Database Syst Rev 2009;(2):CD003136.",
        f"{APNOEA} (a review). Cochrane Database Syst Rev 2009;(2):CD003136.",
        f"{APNOEA.replace(' for', ' (Review) for')}. Cochrane Database Syst Rev 2009;(2):CD003136.",
        f"{APNOEA.replace('Adenotonsillectomy', 'Tonsillectomy')} (Review). Cochrane Database Syst Rev 2009;(2):CD003136.",
        f"{PANCREATIC} (Review). Chin Clin Oncol. 2017;6(6):58.",
    ],
)
async def test_other_words_and_other_journals_keep_a_wrong_title(text: str) -> None:
    row = await _row(text)
    assert _summary(row)[0] == "FIX" and [item["field"] for item in row["corrections"]] == ["title"]


async def test_the_label_does_not_lead_to_a_short_version_in_another_journal() -> None:
    row = await _row(
        "Lapitan MC, Cody JD, Grant A. Open retropubic colposuspension for urinary incontinence in women (Review). "
        "Cochrane Database of Systematic Reviews 2009, Issue 2. Art. No.: CD002912."
    )
    assert _summary(row)[:2] == ("OK", "19370577") and not row["mismatched_fields"]


# --- an erratum with the title of its paper ------------------------------------------------------------------

SARCOMA = "Casali PG, Abecassis N, Aro HT, et al. Gastrointestinal stromal tumours"
WHOLE_SARCOMA = f"{SARCOMA}: ESMO-EURACAN Clinical Practice Guidelines for diagnosis, treatment and follow-up"


@pytest.mark.parametrize("found", [("29846513", "30188977"), ("30188977", "29846513")])
@pytest.mark.parametrize("text", [f"{SARCOMA}. Ann Oncol. 2018;29.", f"{WHOLE_SARCOMA}. Ann Oncol. 2018."])
async def test_an_erratum_is_no_rival_of_its_paper(text: str, found: tuple[str, str]) -> None:
    row = await _row(text, _in_order(*found))
    assert _summary(row)[:2] == ("CORRECTED", "29846513") and "same_title_records" not in row
    assert "corrected: 30188977" in _summary(row)[2]


async def test_an_erratum_with_its_own_place_is_the_cited_work() -> None:
    row = await _row(f"{WHOLE_SARCOMA}. Ann Oncol. 2018;29:iv267.", _in_order("29846513", "30188977"))
    assert _summary(row)[:2] == ("UNSURE", "30188977") and "NOTICE RECORD" in _summary(row)[2]


async def test_an_erratum_with_a_title_of_its_own_is_the_cited_work() -> None:
    notice = RECORDS["30188977"] | {"title": "Department of Error."}

    class Both(FieldPubMed):
        """Returns the paper with its erratum, whatever is searched for."""

        @staticmethod
        def _matches(record: dict[str, Any], query: str) -> bool:
            return True

    pubmed = Both([RECORDS["29846513"], notice])
    text = "Casali PG, Abecassis N, Aro HT, et al. Department of Error. Ann Oncol. 2018."
    row = await ReferenceVerificationService(pubmed).verify_reference(text, index=1)
    assert _summary(row)[:2] == ("UNSURE", "30188977") and "NOTICE RECORD" in _summary(row)[2]


# --- translated titles --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "words"), [("2018", 'subtitle left out: "Physical and physiological basics."'), ("2017", "basics.")]
)
async def test_the_brackets_of_a_translated_title_are_not_quoted(year: str, words: str) -> None:
    row = await _row(f"Bach M, Rohrschneider K. Cut-off filter. Ophthalmologe. {year};115(11):922-927.")
    findings = _summary(row)[2]
    assert words in findings and "]" not in findings


# --- copies in two journals ---------------------------------------------------------------------------------

SEPSIS = "Rhodes A, Evans LE, Alhazzani W, et al. Surviving Sepsis Campaign."
SEPSIS_COPIES = ["28098591", "28101605"]


def _in_order(*pmids: str) -> list[dict[str, Any]]:
    """The records alone; PubMed returns those of one year in this order."""
    return [RECORDS[pmid] for pmid in pmids]


@pytest.mark.parametrize("copies", [SEPSIS_COPIES, SEPSIS_COPIES[::-1]])
@pytest.mark.parametrize(
    ("place", "pmid"),
    [
        ("Crit Care Med. 2017;45.", "28098591"),
        ("Crit Care Med. 2017.", "28098591"),
        ("Critical Care Medicine. 2017.", "28098591"),
        ("Intensive Care Med. 2017;43.", "28101605"),
    ],
)
async def test_the_copy_in_the_cited_journal_is_the_cited_one(place: str, pmid: str, copies: list[str]) -> None:
    verdict, found, _ = _summary(await _row(f"{SEPSIS} {place}", _in_order(*copies)))
    assert (verdict, found) == ("OK", pmid)


async def test_a_copy_that_the_first_search_does_not_return_is_searched_for_in_the_cited_journal() -> None:
    class ShortPages(FieldPubMed):
        """Returns only the copy in the other journal unless the search names the cited one."""

        async def search_page(self, query: str, limit: int = 5, **options: Any) -> SourceSearchPage[dict[str, Any]]:
            page = await super().search_page(query, limit, **options)
            if "crit care med" not in query.casefold():
                page.items[:] = [item for item in page.items if item["pmid"] == "28101605"]
            return page

    pubmed = ShortPages(_in_order(*SEPSIS_COPIES))
    row = await ReferenceVerificationService(pubmed).verify_reference(f"{SEPSIS} Crit Care Med. 2017;45.", index=1)
    verdict, pmid, findings = _summary(row)
    assert (verdict, pmid) == ("OK", "28098591")
    assert "same or nearly the same title: PMID 28101605 (2017" in findings
    # The year on the title page is that of the guideline, not that of the issue.
    row = await ReferenceVerificationService(pubmed).verify_reference(f"{SEPSIS} Crit Care Med. 2016.", index=1)
    assert _summary(row)[:2] == ("FIX", "28098591") and [item["field"] for item in row["corrections"]] == ["year"]


@pytest.mark.parametrize(
    ("fails_on", "reason"),
    [
        ("", "the title of PMID 28101605 agrees in part only, and its place is not the cited one"),
        ('"Crit Care Med"[ta]', "they could not all be compared"),
    ],
)
async def test_no_other_journal_is_proposed_for_a_title_without_its_subtitle(fails_on: str, reason: str) -> None:
    text = f"{SEPSIS} Crit Care Med. 2017;45."
    row = await _row(text, _in_order("28101605"), fails_on=fails_on)
    verdict, pmid, findings = _summary(row)
    assert (verdict, pmid) == ("UNSURE", "28101605") and not row["corrections"]
    assert reason in findings


async def test_a_long_title_without_its_end_is_enough_to_correct_the_journal() -> None:
    text = f"{SEPSIS[:-1]}: International Guidelines for Management of Sepsis. Crit Care Med. 2017;43."
    row = await _row(text, _in_order("28101605"))
    assert _summary(row)[:2] == ("FIX", "28101605")
    # Unless the search of the cited journal failed.
    row = await _row(text, _in_order("28101605"), fails_on='"Crit Care Med"[ta]')
    assert _summary(row)[:2] == ("UNSURE", "28101605") and not row["corrections"]


async def test_a_wrong_journal_is_still_corrected_for_the_whole_title() -> None:
    title = RECORDS["28101605"]["title"]
    text = f"Rhodes A, Evans LE, Alhazzani W, et al. {title} Crit Care Med. 2017;43."
    row = await _row(text, _in_order("28101605"))
    assert _summary(row)[:2] == ("FIX", "28101605")
    assert [item["field"] for item in row["corrections"]] == ["journal"]


@pytest.mark.parametrize("found", [("20870100", "27156434"), ("27156434", "20870100")])
async def test_a_paper_of_the_cited_author_comes_before_a_namesake_by_others(found: tuple[str, str]) -> None:
    for authors in ("Smolen JS, Aletaha D, McInnes IB", "Smolen JS"):
        row = await _row(f"{authors}. Rheumatoid arthritis. Lancet. 2010.", _in_order(*found))
        assert _summary(row)[:2] == ("FIX", "27156434") and [item["field"] for item in row["corrections"]] == ["year"]
    # A news item of that year whose title only opens with the cited one raises a doubt, and the paper still leads.
    news = RECORDS["20870100"] | {"pmid": "20728737", "title": "Rheumatoid arthritis: new guidelines open new doors."}
    news |= {"authors": [], "authors_full": [], "volume": "376", "issue": "9741", "pages": "566"}
    row = await _row("Smolen JS. Rheumatoid arthritis. Lancet. 2010.", [*_in_order(*found), news])
    assert _summary(row)[:2] == ("UNSURE", "27156434") and "20728737" in _summary(row)[2]
    # With two wrong fields by each, neither is the one that is meant.
    row = await _row("Smolen JS. Rheumatoid arthritis. Lancet. 2010;376.", _in_order(*found))
    verdict, pmid, findings = _summary(row)
    assert verdict == "UNSURE" and {pmid, *re.findall(r"PMID (\d+) \(", findings)} == set(found)


# --- a paper of every year that has a slightly different title --------------------------------------------------

STANDARDS = "American Diabetes Association. 2. Classification and diagnosis of diabetes. Diabetes Care."


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        (f"{STANDARDS} 2016;39(Suppl 1).", ("OK", "26696675")),
        (f"{STANDARDS} 2016.", ("OK", "26696675")),
        (f"{STANDARDS} 2015;38.", ("OK", "25537714")),
        ("Siegel RL, Miller KD, Jemal A. Cancer statistics. CA Cancer J Clin. 2018.", ("FIX", "29313949")),
        ("Siegel RL, Miller KD, Jemal A. Cancer statistics. CA Cancer J Clin. 2019;69.", ("FIX", "30620402")),
        (
            "Inzucchi SE, Bergenstal RM, Buse JB, et al. Management of hyperglycemia in type 2 diabetes. "
            "Diabetes Care. 2012;35.",
            ("OK", "22517736"),
        ),
        ("UniProt Consortium. The Universal Protein Resource (UniProt). Nucleic Acids Res. 2010.", ("FIX", "19843607")),
        ("UniProt Consortium. The Universal Protein Resource (UniProt). Nucleic Acids Res. 2008.", ("OK", "18045787")),
    ],
)
async def test_the_paper_of_the_cited_year_comes_before_its_like(text: str, answer: tuple[str, str]) -> None:
    wrong_first = [RECORDS[pmid] for pmid in ("24357215", "25538310", "30620402", "18045787")]

    class Crowded(FieldPubMed):
        """Has the wrong records first on a page: a search that names neither journal nor year finds no other."""

        async def search_page(self, query: str, limit: int = 5, **options: Any) -> SourceSearchPage[dict[str, Any]]:
            page = await super().search_page(query, limit, **options)
            if "[ta]" not in query:
                found = [item for item in page.items if any(item["pmid"] == record["pmid"] for record in wrong_first)]
                page.items[:] = found or page.items
            return page

    row = await ReferenceVerificationService(Crowded(list(RECORDS.values()))).verify_reference(text, index=1)
    assert _summary(row)[:2] == answer
    # At most the words that the title goes on with are corrected.
    assert [item["field"] for item in row["corrections"]] == ["title"] * (answer[0] == "FIX")


async def test_a_record_that_differs_in_title_year_and_volume_is_no_correction() -> None:
    row = await _row(f"{STANDARDS} 2016;39(Suppl 1).", _in_order("24357215"))
    assert _summary(row)[:2] == ("UNSURE", "24357215") and not row["corrections"]
    # The page says that it is that paper.
    row = await _row(f"{STANDARDS} 2016;39:S81-90.", _in_order("24357215"))
    assert _summary(row)[:2] == ("FIX", "24357215")


FACTS = "Alzheimer's disease facts and figures"


@pytest.mark.parametrize(
    ("cited", "verdict", "pmid", "wrong"),
    [
        (f"{FACTS}. Alzheimers Dement. 2015;11.", "FIX", "25984581", ["title"]),
        (f"{FACTS}. Alzheimers Dement. 2016.", "FIX", "27570871", ["title"]),
        (f"2016 {FACTS}. Alzheimers Dement. 2016;12.", "OK", "27570871", []),
        (f"{FACTS}. Alzheimers Dement. 2017;12.", "FIX", "27570871", ["year", "title"]),
        # PubMed does not have the ones of 2018 and 2019, and they are no mistakes for another year.
        (f"{FACTS}. Alzheimers Dement. 2019.", "UNSURE", "27570871", []),
        (f"2018 {FACTS}. Alzheimers Dement. 2018;14.", "UNSURE", "27570871", []),
    ],
)
async def test_a_title_with_the_year_in_front(cited: str, verdict: str, pmid: str, wrong: list[str]) -> None:
    row = await _row(f"Alzheimer's Association. {cited}", _in_order("25984581", "27570871"))
    assert _summary(row)[:2] == (verdict, pmid), _summary(row)
    assert [item["field"] for item in row["corrections"]] == wrong


async def test_a_year_that_opens_the_title_is_not_read_as_the_date() -> None:
    row = await _row(f"Alzheimer's Association. 2018 {FACTS}. Alzheimers Dement. 2018;14.", _in_order("27570871"))
    assert {item["field"]: item["cited"] for item in row["differences"]} == {
        "year": "2018",
        "volume": "14",
        "title": f"2018 {FACTS}",
    }
