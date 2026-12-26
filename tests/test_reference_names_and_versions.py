"""Journals, groups and Cochrane reviews that a reference names nearly right, each from a record that was once misjudged."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.evidence_check import EvidenceCheckService, EvidenceItem
from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.authors import is_same_group
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.matching import may_be_another_journal, same_words
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.unresolved import cited_place
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.domain.services.publication_integrity import assess_integrity, newer_versions
from tests.test_reference_verification_corrections import FakePubMed

if TYPE_CHECKING:
    import re

_LISTED = {"j clin med", "pharm res", "pharmacol res", "lancet", "n engl j med", "cochrane database syst rev"}


class _PubMed(FakePubMed):
    """:class:`FakePubMed` that also searches by PMID, says which journal names it does not list, and may hang."""

    hangs_on = "no query"

    def _has(self, token: re.Match[str], record: dict[str, Any]) -> bool:
        if token["tag"] == "pmid":
            return token["words"].strip() == record["pmid"]
        if token["tag"] == "pg" and "article_number" in record:
            return token["words"].strip('" ') == record["article_number"]
        return super()._has(token, record)

    async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> SourceSearchPage[dict[str, Any]]:
        if self.hangs_on in query:
            await asyncio.sleep(30)
        page = await super().search_page(query, limit, **kwargs)
        names = [part.split('"')[-1] for part in query.split('"[ta]')[:-1]]
        unknown = [f'"{name}"[ta]' for name in names if name.casefold() not in _LISTED]
        translation = query.replace("[ta]", "[Journal]")
        diagnostics = {"query_translation": translation, "warning_list": {"quoted_phrases_not_found": unknown}}
        return SourceSearchPage(
            source="pubmed", items=page.items, total=page.total, metadata={"query_diagnostics": diagnostics}
        )


def _record(pmid: str, title: str, journal: str, place: str, authors: str | list[str], **more: Any) -> dict[str, Any]:
    year, volume, issue, pages = place.split("|")
    names = [authors] if isinstance(authors, str) else authors
    group = isinstance(authors, str)
    return {
        "pmid": pmid,
        "title": title,
        "journal": more.pop("full", journal),
        "journal_abbrev": journal,
        "year": year,
        "volume": volume,
        "issue": issue,
        "pages": pages,
        "doi": more.pop("doi", f"10.1000/{pmid}"),
        "authors": names,
        "authors_full": [{"collective_name" if group else "last_name": name} for name in names],
        "comments_corrections": more.pop("links", []),
        **more,
    }


STATS = _record(
    "30550953",
    "Targeting STATs in neuroinflammation: The road less traveled!",
    "Pharmacol Res",
    "2019|141||73-84",
    ["Nabavi", "Ahmed", "Nawaz"],
    full="Pharmacological research",
)
STATS_TEXT = (
    "Nabavi SM, Ahmed T, Nawaz M, et al. Targeting STATs in neuroinflammation: The road less traveled! "
    "{}. 2019;141:73-84."
)


async def _check(text: str, *records: dict[str, Any], pubmed: _PubMed | None = None) -> dict[str, Any]:
    service = ReferenceVerificationService(pubmed or _PubMed(list(records)), total_timeout_seconds=5)
    return (await service.verify_references([text]))["results"][0]


# --- another journal ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Pharm Res", "Pharm. Res."])
async def test_the_name_of_another_journal_is_a_wrong_journal(name: str) -> None:
    row = await _check(STATS_TEXT.format(name), STATS)
    assert reference_verdict(row) == "FIX"
    assert f"journal {name.rstrip('.')} -> Pharmacol Res ({name.rstrip('.')} is another journal)" in " ".join(
        reference_findings(row)
    )
    assert row["corrections"][0]["cited_is"] == "another journal"


@pytest.mark.parametrize("name", ["Pharmacol Res", "Pharmacological Research", "Pharmac Res", "Pharmacol. Res"])
async def test_a_short_form_that_is_no_other_journal_stays_right(name: str) -> None:
    pubmed = _PubMed([STATS])
    row = await _check(STATS_TEXT.format(name), pubmed=pubmed)
    assert reference_verdict(row) == "OK", reference_findings(row)
    # Only a name that is none of the record's own costs a request.
    assert sum("[pmid]" in query for query, _ in pubmed.search_calls) == (name == "Pharmac Res")


async def test_one_search_asks_for_the_names_of_the_whole_list() -> None:
    pubmed = _PubMed([STATS, STATS | {"pmid": "2", "title": "Another paper about signals.", "pages": "90-99"}])
    other = "Nabavi SM, Ahmed T. Another paper about signals. Pharmac Res. 2019;141:90-99."
    report = await ReferenceVerificationService(pubmed).verify_references([STATS_TEXT.format("Pharm Res"), other])
    assert list(map(reference_verdict, report["results"])) == ["FIX", "OK"]
    assert sum("[pmid]" in query for query, _ in pubmed.search_calls) == 1


async def test_a_slow_journal_lookup_keeps_the_verdict_and_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pubmed_search.application.reference_verification.service.LIST_SEARCH_MAX_SECONDS", 0.2)
    pubmed = _PubMed([STATS])
    pubmed.hangs_on = "[pmid]"
    started = asyncio.get_running_loop().time()
    report = await ReferenceVerificationService(pubmed).verify_references([STATS_TEXT.format("Pharm Res")])
    assert asyncio.get_running_loop().time() - started < 3
    assert reference_verdict(report["results"][0]) == "OK"
    assert report["degraded_sources"] == ["PubMed journal lookup"]


async def test_another_journal_is_added_to_a_wrong_page_without_another_search() -> None:
    pubmed = _PubMed([STATS])
    row = await _check(STATS_TEXT.format("Pharm Res").replace("141:73", "141:173"), pubmed=pubmed)
    assert reference_verdict(row) == "FIX", reference_findings(row)
    assert {"first_page", "journal"} <= {item["field"] for item in row["corrections"]}
    queries = [query for query, _ in pubmed.search_calls]
    lookup = next(place for place, query in enumerate(queries) if "[pmid]" in query)
    assert all("erratum[pt]" in query for query in queries[lookup + 1 :])


@pytest.mark.parametrize(
    ("cited", "title", "abbreviation", "expected"),
    [
        ("Mol Cell", "Molecules and cells", "Mol Cells", True),
        ("Journal of Orthopaedic Trauma", "Journal of orthopaedics and traumatology", "J Orthop Traumatol", True),
        ("Cancer", "Cancers", "Cancers (Basel)", True),
        ("Proc Natl Acad Sci", "Proceedings of the National Academy of Sciences", "Proc Natl Acad Sci U S A", False),
        ("PNAS", "Proceedings of the National Academy of Sciences", "Proc Natl Acad Sci U S A", False),
        # PubMed has "Soc Sci Med (1967)" and "J Pak Med Assoc (1951)" as journals of their own.
        ("Social Science Medicine", "Social science & medicine (1982)", "Soc Sci Med", False),
        (
            "Journal of the Pakistan Medical Association",
            "JPMA. The Journal of the Pakistan Medical Association",
            "J Pak Med Assoc",
            False,
        ),
        # The British J Biomed Eng is another journal, but this one has the name too.
        (
            "J Biomed Eng",
            "Sheng wu yi xue gong cheng xue za zhi = Journal of biomedical engineering",
            "Sheng Wu Yi Xue Gong Cheng Xue Za Zhi",
            False,
        ),
    ],
)
def test_only_a_name_that_fits_by_its_openings_is_asked_for(
    cited: str, title: str, abbreviation: str, expected: bool
) -> None:
    assert may_be_another_journal(cited, {"journal": title, "journal_abbrev": abbreviation}) is expected


# --- the versions of a Cochrane review -----------------------------------------------------------------


def _version(pmid: int, year: int, doi: str, title: str, *newer: tuple[int, str]) -> dict[str, Any]:
    links = [
        {"ref_type": "UpdateIn", "pmid": str(other), "ref_source": f"Cochrane Database Syst Rev. 2020;1:{review}."}
        for other, review in newer
    ]
    return _record(
        str(pmid),
        title,
        "Cochrane Database Syst Rev",
        f"{year}||4|{doi.split('.')[0]}",
        ["Hodson" if doi.startswith("CD003774") else "Sandall"],
        doi=f"10.1002/14651858.{doi}",
        links=links,
    )


_MIDWIVES = "Midwife-led versus other models of care for childbearing women."
_VIRUS = "Antiviral medications for preventing cytomegalovirus disease in solid organ transplant recipients."
# As PubMed has them: 27121907 lacks its link to 38597126, and 23450543 has it instead.
REVIEWS = [
    _version(18843666, 2008, "CD004667.pub2", _MIDWIVES, (27121907, "CD004667")),
    _version(27121907, 2016, "CD004667.pub5", _MIDWIVES),
    _version(38597126, 2024, "CD004667.pub6", "Midwife continuity of care models."),
    _version(23450543, 2013, "CD003774.pub4", _VIRUS, (38597126, "CD004667"), (38700045, "CD003774")),
    _version(38700045, 2024, "CD003774.pub5", _VIRUS),
]
MIDWIVES_TEXT = f"Sandall J. {_MIDWIVES} Cochrane Database Syst Rev. {{}};(4):CD004667."
VIRUS_TEXT = f"Hodson EM. {_VIRUS} Cochrane Database Syst Rev. 2013;(4):CD003774."


async def test_the_newest_version_of_a_review_is_found_by_its_number() -> None:
    pubmed = _PubMed(REVIEWS)
    texts = [MIDWIVES_TEXT.format(2008), MIDWIVES_TEXT.format(2016), VIRUS_TEXT]
    rows = (await ReferenceVerificationService(pubmed).verify_references(texts))["results"]
    old, unlinked, wrongly_linked = (integrity_text(row["integrity"]) for row in rows)
    assert old == 'updated: latest version 38597126 2024 "Midwife continuity of care models."'
    assert unlinked == 'updated: newer version 38597126 2024 "Midwife continuity of care models."'
    assert "38700045" in wrongly_linked and "38597126" not in wrongly_linked
    assert sum("CD004667[pg]" in query for query, _ in pubmed.search_calls) == 1


async def test_the_newest_version_itself_has_none() -> None:
    row = await _check("Sandall J. Midwife continuity of care models. Cochrane Database Syst Rev. 2024;(4):CD004667.")
    assert row["matched_article"] is None
    row = await _check(
        "Sandall J. Midwife continuity of care models. Cochrane Database Syst Rev. 2024;(4):CD004667.", *REVIEWS
    )
    assert row["matched_article"]["pmid"] == "38597126" and integrity_text(row["integrity"]) == ""


async def test_a_review_merged_into_another_keeps_its_link() -> None:
    merged = _version(5, 2010, "CD000005.pub2", "An early review of one thing.", (38597126, "CD004667"))
    assert newer_versions(merged) == ["38597126"]
    row = await _check(
        "Sandall J. An early review of one thing. Cochrane Database Syst Rev. 2010;(4):CD000005.", merged, *REVIEWS
    )
    assert "newer version 38597126" in integrity_text(row["integrity"])


@pytest.mark.parametrize("failure", ["fails", "hangs"])
async def test_without_the_search_the_last_link_is_not_called_the_latest(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pubmed_search.application.reference_verification.service.LIST_SEARCH_MAX_SECONDS", 0.2)
    pubmed = _PubMed([*REVIEWS, _version(27121908, 2017, "CD004667.pub5", _MIDWIVES)])
    pubmed.records["27121907"] = _version(27121907, 2016, "CD004667.pub5", _MIDWIVES, (27121908, "CD004667"))
    if failure == "fails":
        pubmed.fail_queries = ("CD004667[pg]",)
    else:
        pubmed.hangs_on = "CD004667[pg]"
    report = await ReferenceVerificationService(pubmed).verify_references([MIDWIVES_TEXT.format(2008)])
    text = integrity_text(report["results"][0]["integrity"])
    assert text == f'updated: latest linked version 27121908 2017 "{_MIDWIVES}" (there may be a later one)'
    assert "PubMed search for versions of Cochrane reviews" in report["degraded_sources"]


async def test_a_record_drops_the_link_to_another_review_beside_its_own() -> None:
    marks = assess_integrity([("pubmed", REVIEWS[3])]).to_dict()["notices"]
    assert [notice["pmid"] for notice in marks] == ["38700045"]


class _Quotes(_PubMed):
    async def fetch_details(self, id_list: list[str], **_: Any) -> list[dict[str, Any]]:
        return await super().fetch_details(id_list)


async def test_a_quote_from_an_outdated_review_names_the_newest() -> None:
    pubmed = _Quotes(REVIEWS)
    item = EvidenceItem("27121907", "other models of care")
    found = (await EvidenceCheckService(pubmed).check([item])).items[0]
    assert integrity_text(found.integrity) == (
        'updated: newer version 38597126 2024 "Midwife continuity of care models."'
    )
    pubmed.fail_queries = ("[pg]",)
    report = await EvidenceCheckService(pubmed).check([item])
    assert report.passed
    assert integrity_text(report.items[0].integrity) == "not checked for a newer version: PubMed did not answer"


# --- the cited place ---------------------------------------------------------------------------------


async def test_a_volume_is_known_although_pubmed_leaves_the_query_with_an_unknown_page_untranslated() -> None:
    async def search(query: str, limit: int) -> SourceSearchPage[dict[str, Any]]:
        known = "e099777" not in query
        read = '"BMJ"[Journal] AND "372"[Volume]' if known else query
        return SourceSearchPage(
            source="pubmed",
            items=[STATS][: limit if known else 0],
            total=692 if known else 0,
            metadata={"query_diagnostics": {"query_translation": read}},
        )

    text = "Smith J, Jones K. Kinesio taping for wrist tendinitis in accordion players. BMJ. 2021;372:e099777."
    place = await cited_place(parse_reference_text(text, index=1), search)
    assert (place["status"], place["starts_here"]) == ("checked", [])


@pytest.mark.parametrize(
    ("cited", "number", "said"),
    [
        ("E1010", "1010", "PubMed has J Clin Med 9, but no article with the number E1010; 1010 is {}"),
        ("E1010", "E1010", "J Clin Med 9 p E1010 is {}"),
        ("1010", "1010", "J Clin Med 9 p 1010 is {}"),
    ],
)
async def test_an_article_number_is_also_looked_up_without_its_letter(cited: str, number: str, said: str) -> None:
    record = _record("32260087", "A paper about something else.", "J Clin Med", "2020|9|4|", ["Doe"])
    record["article_number"] = number
    row = await _check(f"Smith J. Kinesio taping in accordion players. J Clin Med. 2020;9:{cited}.", record)
    assert said.format('"A paper about something else." (PMID 32260087)') in reference_findings(row)
    assert row["matched_article"] is None and "closest_records" not in row


VANGUARD = _record(
    "36868261",
    "Efficacy and safety of garadacimab, a factor XIIa inhibitor for hereditary angioedema prevention (VANGUARD).",
    "Lancet",
    "2023|401|10382|1079-1090",
    ["Craig", "Reshef", "Li"],
    links=[
        {
            "ref_type": "ErratumIn",
            "pmid": "37061268",
            "ref_source": "Lancet. 2023 Apr 15;401(10384):1266. doi: 10.1016/S0140-6736(23)00711-1.",
        }
    ],
)


async def test_the_place_of_the_erratum_is_named_as_such() -> None:
    text = f"Craig TJ, Reshef A, Li HH. {VANGUARD['title']} Lancet. 2023;401:{{}}."
    said = " (the cited place is that of its correction, PMID 37061268)"
    assert f"first page 1266 -> 1079{said}" in " | ".join(reference_findings(await _check(text.format(1266), VANGUARD)))
    for page in ("1079", "1200"):
        assert said not in " | ".join(reference_findings(await _check(text.format(page), VANGUARD)))


async def test_a_correction_without_a_pmid_is_named_by_its_place_alone() -> None:
    """PMID 19717844: PubMed lists the correction by its citation only."""
    title = "Dabigatran versus warfarin in patients with atrial fibrillation."
    correction = {"ref_type": "ErratumIn", "ref_source": "N Engl J Med. 2010 Nov 4;363(19):1877"}
    record = _record("19717844", title, "N Engl J Med", "2009|361|12|1139-51", ["Connolly"], links=[correction])
    row = await _check(f"Connolly SJ. {title} N Engl J Med. 2010;363:1877.", record)
    assert "first page 1877 -> 1139 (the cited place is that of its correction)" in " | ".join(reference_findings(row))


# --- right references that were called wrong -------------------------------------------------------------


@pytest.mark.parametrize(
    ("cited", "recorded", "expected"),
    [
        ("CRASH-2 Collaborators", "CRASH-2 trial collaborators", True),
        ("CRASH-3 Collaborators", "CRASH-2 trial collaborators", False),
        ("CRASH Collaborators", "CRASH-2 trial collaborators", False),
        ("ACCORD Study Group", "Action to Control Cardiovascular Risk in Diabetes Study Group", True),
        ("DCCT Research Group", "Diabetes Control and Complications Trial Research Group", True),
        (
            "SEARCH Collaborative Group",
            "Study of the Effectiveness of Additional Reductions in Cholesterol and Homocysteine (SEARCH) "
            "Collaborative Group",
            True,
        ),
        ("CAST Investigators", "Cardiac Arrhythmia Suppression Trial (CAST) Investigators", True),
        ("CAST-II Investigators", "Cardiac Arrhythmia Suppression Trial II Investigators", True),
        ("CAST Investigators", "Cardiac Arrhythmia Suppression Trial II Investigators", False),
        ("SPRINT Research Group", "Systolic Blood Pressure Intervention Trial Research Group", True),
        ("ALLHAT Group", "Antihypertensive and Lipid-Lowering Treatment to Prevent Heart Attack Trial Group", True),
        ("UKPDS Group", "UK Prospective Diabetes Study (UKPDS) Group", True),
        ("CDC Working Group", "Centers for Disease Control and Prevention", True),
        ("EASL Committee", "European Association for the Study of the Liver", True),
        ("EAS Task Force", "European Association for the Study of the Liver", False),
        ("ERS Task Force", "European Association for the Study of the Liver", False),
        ("ESHRE Group", "European Association for the Study of the Liver (EASL)", False),
        ("EACTS Task Force", "European Association for the Study of the Liver", False),
        ("ECT Group", "The EMPA-KIDNEY Collaborative Group", False),
        ("ACT Group", "American Thoracic Society", False),
        ("ADVANCE Collaborative Group", "Action to Control Cardiovascular Risk in Diabetes Study Group", False),
        ("STAR Group", "Study of the Effectiveness of Additional Reductions in Cholesterol Group", False),
        ("SPRINT Research Group", "SEARCH Collaborative Group", False),
        ("HIP Trial Investigators", "HIP ATTACK Investigators", False),
        ("American Heart Association", "American Diabetes Association", False),
        ("Writing Group Members", "Task Force Members", False),
    ],
)
def test_a_group_may_be_cited_by_its_acronym(cited: str, recorded: str, expected: bool) -> None:
    assert is_same_group(cited, {"authors_full": [{"collective_name": recorded}]}) is expected


async def test_a_wrong_group_is_shown_with_its_number() -> None:
    title = "Effects of tranexamic acid on death and transfusion in trauma patients: a randomised trial."
    record = _record("20554319", title, "Lancet", "2010|376|9734|23-32", "CRASH-2 trial collaborators")
    right = await _check(f"CRASH-2 Collaborators. {title} Lancet. 2010;376:23-32.", record)
    assert reference_verdict(right) == "OK"
    wrong = await _check(f"CRASH-3 Collaborators. {title} Lancet. 2010;376:23-32.", record)
    assert "first author CRASH-3 Collaborators -> CRASH-2 trial collaborators" in reference_findings(wrong)


@pytest.mark.parametrize("group", ["CRASH-2 trial collaborators", "RECOVERY Collaborative Group"])
async def test_an_invented_person_behind_a_group_is_found(group: str) -> None:
    title = "Effects of tranexamic acid on death and transfusion in trauma patients: a randomised trial."
    record = _record("20554319", title, "Lancet", "2010|376|9734|23-32", [group, "Shakur", "Roberts"])
    record["authors_full"][0] = {"collective_name": group}
    for people, expected in (("Shakur H, Roberts I", "OK"), ("Kowalski HB, Roberts I", "FIX")):
        row = await _check(f"{group}, {people}. {title} Lancet. 2010;376(9734):23-32.", record)
        assert reference_verdict(row) == expected, reference_findings(row)


async def test_a_number_in_the_first_half_of_a_group_counts() -> None:
    """PMID 33069326: the name is divided at its "and", and the first half has no word for a group."""
    title = "Global burden of 369 diseases and injuries in 204 countries and territories, 1990-2019."
    record = _record(
        "33069326", title, "Lancet", "2020|396|10258|1204-1222", "GBD 2019 Diseases and Injuries Collaborators"
    )
    for year, verdict in (("2019", "OK"), ("2017", "FIX"), ("2021", "FIX")):
        row = await _check(f"GBD {year} Diseases and Injuries Collaborators. {title} Lancet. 2020;396:1204-22.", record)
        assert reference_verdict(row) == verdict, year
    assert (
        parse_reference_text("Smith J1 and ABC Study Group. A trial of things. BMJ 2022;3:4.", index=1).authors[0]
        == "Smith"
    )


@pytest.mark.parametrize(("day", "date"), [("April 12", "April 12, 2022"), ("12 April", "12 April 2022")])
def test_the_day_of_an_online_publication_is_no_volume(day: str, date: str) -> None:
    parsed = parse_reference_text(
        f"Smith J, Doe A. A trial of things in people with asthma. BMJ 2022; published online {day}.", index=1
    )
    assert (parsed.journal, parsed.year, parsed.volume, parsed.first_page) == ("BMJ", "2022", "", "")
    dated = parse_reference_text(
        f"Smith J, Doe A. A trial of things in people with asthma. BMJ. Published online {date}.", index=1
    )
    assert (dated.journal, dated.year, dated.volume) == ("BMJ", "2022", "")


@pytest.mark.parametrize(
    "place",
    [
        " (published online March 29)",
        " [published online 29 March]",
        " (published online March 29; doi:10.1136/bmj.n71)",
        " (first published online March 29)",
        " (first published online: 29 March)",
        ". First published online March 29",
        " (e-published online March 29)",
        " (published online March 29; accessed April 2, 2021)",
    ],
)
async def test_nothing_is_said_of_a_day_behind_the_place(place: str) -> None:
    title = "The PRISMA 2020 statement: an updated guideline."
    record = _record("33782057", title, "BMJ", "2021|372||n71", ["Page", "McKenzie"], doi="10.1136/bmj.n71")
    row = await _check(f"Page MJ, McKenzie JE. {title} BMJ 2021;372:n71{place}. PMID: 33782057", record)
    assert (reference_verdict(row), reference_findings(row)) == ("OK", [])
    # Without a place the day is not read as one.
    parsed = parse_reference_text(f"Page MJ, McKenzie JE. {title} BMJ 2021{place}.", index=1)
    assert (parsed.journal, parsed.year, parsed.volume, parsed.issue) == ("BMJ", "2021", "", "")


def test_the_mark_of_a_retraction_is_no_part_of_the_title() -> None:
    title = "Population Volume Kinetics in Volunteers: Reply."
    for cited in (
        f"{title[:-1]} [RETRACTED].",
        f"{title[:-1]}-RETRACTED.",
        f"[Retracted] {title}",
        # As an entry is read, which begins with the authors.
        parse_reference_text(f"Hahn RG, Lyons G. [RETRACTED] {title} Anesthesiology. 2011;1:2.", index=1).title,
        parse_reference_text(f"Hahn RG, Lyons G. [Retracted Article] {title} Anesthesiology. 2011;1:2.", index=1).title,
        # PMID 19221391.
        parse_reference_text(f"Hahn RG, Lyons G. (Retracted) {title} Anesthesiology. 2011;1:2.", index=1).title,
        f"{title[:-1]} (Retracted).",
        f"RETRACTED: {title}",
    ):
        assert same_words(cited, title), cited
    assert not same_words("Papers that were later retracted", "Papers that were later")
    assert not same_words("Reply-retracted", "Reply")


@pytest.mark.parametrize("mark", ["[Retracted]", "(RETRACTED)", "[Retracted article]:"])
def test_the_mark_of_a_retraction_is_no_author(mark: str) -> None:
    parsed = parse_reference_text(f"3. {mark} Wansink B, Payne CR. The joy. Ann Intern Med. 2009;150:291.", index=1)
    assert (parsed.first_author, parsed.title) == ("Wansink", "The joy")


async def test_no_title_is_needed_with_the_whole_place() -> None:
    row = await _check("Nabavi SM. Pharmacol Res. 2019;141:73.", STATS)
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("OK", "30550953")
