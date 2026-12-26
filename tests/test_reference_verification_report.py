"""What a reader learns from ``verify_reference_list``: every wrong field, every notice, and the cited place.

Records are the live PubMed entries of the blind evaluators' six-reference task
(their frictions 5-10), trimmed to the fields the verifier reads.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import reference_findings, repeated_works
from pubmed_search.application.reference_verification.locators import last_page_token
from pubmed_search.application.reference_verification.matching import issue_key
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.unresolved import cited_place, place_neighbours
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.presentation.mcp_server.tools import reference_verification as tool_module
from pubmed_search.shared.async_utils import RetryableOperationError
from tests.test_reference_verification_corrections import FakePubMed, _record

POLACK: dict[str, Any] = {
    **_record(
        "33301246",
        title="Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine.",
        authors=["Polack FP", "Thomas SJ"],
        journal="The New England journal of medicine",
        journal_abbrev="N Engl J Med",
        year="2020",
        volume="383",
        issue="27",
        pages="2603-2615",
    ),
    "comments_corrections": [],
}
WAKEFIELD = {
    **_record(
        "9500320",
        title="Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children.",
        authors=["Wakefield AJ", "Murch SH"],
        journal="Lancet (London, England)",
        journal_abbrev="Lancet",
        year="1998",
        volume="351",
        issue="9103",
        pages="637-41",
    ),
    "comments_corrections": [
        {"ref_type": "RetractionIn", "pmid": "15016483", "ref_source": "Lancet. 2004 Mar 6;363(9411):750."},
        {"ref_type": "RetractionIn", "pmid": "20137807", "ref_source": "Lancet. 2010 Feb 6;375(9713):445."},
    ],
}


def _short(
    pmid: str, title: str, year: str, *, pages: str = "1", issue: str = "1", volume: str = "1"
) -> dict[str, Any]:
    return _record(
        pmid,
        title=title,
        authors=["Other A"],
        journal="Anesthesiology",
        journal_abbrev="Anesthesiology",
        year=year,
        volume=volume,
        issue=issue,
        pages=pages,
    )


NOTICES = [
    _short("15016483", "Retraction of an interpretation.", "2004"),
    _short("20137807", "Retraction--Ileal-lymphoid-nodular hyperplasia.", "2010"),
]
ANESTHESIOLOGY_138 = [
    _short("36724342", "Spinal Cord Stimulation.", "2023", pages="372-387", issue="4", volume="138"),
    _short("36637480", "Neurocognitive Disorder in Young Rats.", "2023", pages="388-402", issue="4", volume="138"),
    _short("36716430", "Mouse Model of Hypoperfusion.", "2023", pages="403-419", issue="4", volume="138"),
]
POLACK_TEXT = (
    "Polack FP, et al. Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine. N Engl J Med. 2020;383(27):2603-2615."
)
WAKEFIELD_TEXT = (
    "Wakefield AJ, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental "
    "disorder in children. Lancet. 1998;351(9103):637-641."
)
SMITHSON_TEXT = (
    "Smithson KL, et al. Remimazolam reduces mortality after hip fracture: the RHYME trial. "
    "Anesthesiology. 2023;138(4):401-412."
)


class FakeCrossref:
    def __init__(self, works: list[dict[str, Any]] | None) -> None:
        self.works = works

    async def search_by_title(self, title: str, limit: int = 5, **_: str) -> list[dict[str, Any]]:
        if self.works is None:
            raise RuntimeError("throttled")
        return self.works[:limit]


async def _row(records: list[dict[str, Any]], text: str, crossref: FakeCrossref | None = None) -> dict[str, Any]:
    return await ReferenceVerificationService(FakePubMed(records), crossref=crossref).verify_reference(text, index=1)


async def _tool(monkeypatch: pytest.MonkeyPatch, records: list[dict[str, Any]], text: str, **options: Any) -> str:
    monkeypatch.setattr("pubmed_search.infrastructure.sources.get_crossref_client", lambda: FakeCrossref([]))
    tools: dict[str, Any] = {}
    mcp = MagicMock()
    mcp.tool = lambda: lambda func: tools.setdefault(func.__name__, func)
    tool_module.register_reference_verification_tools(mcp, FakePubMed(records))  # type: ignore[arg-type]
    result: str = await tools["verify_reference_list"](reference_text=text, **options)
    return result


# --- every cited field is compared ----------------------------------------------


@pytest.mark.parametrize(
    ("pages", "last"),
    [("1368-77", "1377"), ("637-641", "641"), ("e310-8", "e318"), ("S12–S18", "S18"), ("e102", ""), ("", "")],
)
def test_last_page_is_read_in_full(pages: str, last: str) -> None:
    assert last_page_token(pages) == last


@pytest.mark.parametrize(
    ("cited", "record", "same"),
    [
        ("Suppl 1", "1 Suppl", True),
        ("S1", "Suppl 1", True),
        ("15_suppl", "15 Suppl", True),
        ("04", "4", True),
        ("12", "27", False),
        ("1", "1 Suppl", False),
        ("Pt 1", "6 Pt 1", False),
    ],
)
def test_issue_labels_compare_by_content(cited: str, record: str, same: bool) -> None:
    assert (issue_key(cited) == issue_key(record)) is same


def test_supplement_cited_with_the_volume_is_an_issue() -> None:
    parsed = parse_reference_text(
        "American Diabetes Association. Standards. Diabetes Care. 2018;41 Suppl 1:S1-S2.", index=1
    )
    assert (parsed.volume, parsed.issue, parsed.first_page, parsed.last_page) == ("41", "Suppl 1", "S1", "S2")


async def test_wrong_issue_and_last_page_are_corrections_not_verified() -> None:
    row = await _row([POLACK], POLACK_TEXT.replace("(27):2603-2615", "(12):2603-2699"))
    assert row["status"] == "partial_match"
    assert row["corrections"] == [
        {"field": "issue", "cited": "12", "pubmed": "27"},
        {"field": "last_page", "cited": "2699", "pubmed": "2615"},
    ]


async def test_retracted_marker_is_not_a_title_error() -> None:
    row = await _row([{**WAKEFIELD, "title": f"RETRACTED: {WAKEFIELD['title']}"}], WAKEFIELD_TEXT)
    assert row["status"] == "verified"
    assert row["integrity"]["status"] == "retracted"


async def test_the_numbers_of_the_list_and_repeated_works_are_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    text = await _tool(monkeypatch, [POLACK], f"1. {POLACK_TEXT}\n14. {POLACK_TEXT}")
    assert "Same work in several entries: entries 1, 2 PMID 33301246" in text
    assert "\n1. verified PMID 33301246" in text and "\n14 (entry 2). verified PMID 33301246" in text
    assert "Same work" not in await _tool(monkeypatch, [POLACK], POLACK_TEXT)


async def test_title_without_its_subtitle_names_only_the_missing_words(monkeypatch: pytest.MonkeyPatch) -> None:
    title = POLACK["title"].rstrip(".")
    record = {**POLACK, "title": f"{title}: Results of a Phase 3 Trial."}
    assert '1. verified PMID 33301246 (Polack 2020) | subtitle left out: "Results of a Phase 3 Trial."' in await _tool(
        monkeypatch, [record], POLACK_TEXT
    )
    # Where no mark says that a subtitle starts, the title is cut short.
    record = {**POLACK, "title": f"{title} in a Phase 3 Trial."}
    assert '1. partial_match PMID 33301246 (Polack 2020) | title omits "in a Phase 3 Trial."' in await _tool(
        monkeypatch, [record], POLACK_TEXT
    )


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        (
            "Altschul SF, Gish W. Basic local alignment search tool. J Mol Biol 215, 403-410 (1990).",
            ("Altschul", "J Mol Biol", "215", "", "403", "410"),
        ),
        (
            "Altschul, S. F., Gish, W. & Lipman, D. J. Basic local alignment search tool. "
            "J. Mol. Biol. 215(3), 403–410 (1990).",
            ("Altschul", "J. Mol. Biol", "215", "3", "403", "410"),
        ),
        (
            "Altschul, S. F. et al. Basic local alignment search tool. J Mol Biol 215, 403 (1990)",
            ("Altschul", "J Mol Biol", "215", "", "403", ""),
        ),
    ],
)
def test_nature_style_with_the_year_last(reference: str, expected: tuple[str, ...]) -> None:
    parsed = parse_reference_text(reference, index=1)
    fields = ("first_author", "journal", "volume", "issue", "first_page", "last_page")
    assert tuple(getattr(parsed, field) for field in fields) == expected
    assert (parsed.title, parsed.year) == ("Basic local alignment search tool", "1990")


async def test_abbreviated_page_range_and_full_journal_name_are_not_differences() -> None:
    text = POLACK_TEXT.replace("2603-2615", "2603-15").replace("N Engl J Med", "New England Journal of Medicine")
    assert (await _row([POLACK], text))["status"] == "verified"


async def test_fields_that_cannot_be_compared_are_listed() -> None:
    row = await _row([{**POLACK, "issue": ""}], POLACK_TEXT)
    assert row["fields_not_checked"] == {"issue": "PubMed has no value"}
    assert row["mismatched_fields"] == []
    assert row["status"] == "partial_match"  # A cited field PubMed cannot confirm is not verified.

    row = await _row([POLACK], POLACK_TEXT.replace("383(27):2603-2615", "383:2603"))
    assert row["fields_not_checked"] == dict.fromkeys(("issue", "last_page"), "not found in the cited text")
    assert row["status"] == "verified"


async def test_mistyped_pmid_in_the_same_volume_finds_the_cited_paper() -> None:
    neighbour = _record(
        "33301247",
        title="A different vaccine letter.",
        authors=["Zhang W"],
        journal="The New England journal of medicine",
        journal_abbrev="N Engl J Med",
        year="2020",
        volume="383",
        issue="27",
        pages="2700-2701",
    )
    row = await _row([neighbour, POLACK], f"{POLACK_TEXT} PMID: 33301247")
    assert row["matched_article"]["pmid"] == "33301246"
    assert row["corrections"] == [{"field": "pmid", "cited": "33301247", "pubmed": "33301246"}]
    assert row["identifier_assessment"]["assessment"] == "probably_wrong"


# --- unresolved rows -------------------------------------------------------------


def test_cited_page_inside_a_neighbouring_article() -> None:
    found = place_neighbours("401", ANESTHESIOLOGY_138, complete=True)
    assert found["starts_here"] == []
    assert [item["pages"] for item in found["inside"]] == ["388-402"]
    assert (found["before"]["pages"], found["after"]["pages"]) == ("372-387", "403-419")
    # With part of the page window unread, the nearest neighbours are unknown.
    assert place_neighbours("401", ANESTHESIOLOGY_138, complete=False)["complete"] is False
    assert "after" not in place_neighbours("401", ANESTHESIOLOGY_138, complete=False)


INVENTED_TEXT = "Olsson L. Ketamine lozenges for chronic pain in adults. {journal}. 2020;383(27):{page}."


@pytest.mark.parametrize("journal", ["New England Journal of Medicine", "New Eng J Med", "NEJM", "N Engl J Med"])
async def test_other_spellings_of_a_journal_reach_the_cited_place(journal: str) -> None:
    pubmed = FakePubMed([POLACK])
    pubmed.journal_mapping = dict.fromkeys(("new england journal of medicine", "new eng j med", "nejm"), "N Engl J Med")
    text = INVENTED_TEXT.format(journal=journal, page="2610-2620")
    place = (await ReferenceVerificationService(pubmed).verify_reference(text, index=1))["cited_place"]
    assert (place["status"], place["journal"]) == ("checked", "N Engl J Med")
    assert [item["pmid"] for item in place["inside"]] == ["33301246"]


async def test_a_journal_pubmed_does_not_know_is_not_an_empty_place(monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = await _tool(monkeypatch, [POLACK], INVENTED_TEXT.format(journal="Mach Learn", page="2610-2620"))
    assert 'cited place not checked: PubMed has no "Mach Learn" volume 383 under that name' in unknown
    assert "no article" not in unknown
    # The volume is there, so an empty page window is a finding; an article number has no neighbours.
    empty = await _tool(monkeypatch, [POLACK], INVENTED_TEXT.format(journal="N Engl J Med", page="9000-9010"))
    assert "PubMed has no article starting near N Engl J Med 383 p 9000" in empty
    number = await _tool(monkeypatch, [POLACK], INVENTED_TEXT.format(journal="N Engl J Med", page="e44"))
    assert "PubMed has no article at N Engl J Med 383 p e44" in number


@pytest.mark.parametrize(
    ("translation", "expected"),
    [
        ('"fake"[All Fields] AND "med"[Journal] AND "383"[Volume]', "no_such_volume"),
        ('("cancer"[Journal] OR "bmc cancer"[Journal]) AND "383"[Volume]', "not_checked"),
        ('"n engl j med"[Journal] AND "383"[Volume]', "checked"),
    ],
)
async def test_neighbours_come_only_from_the_journal_pubmed_read(translation: str, expected: str) -> None:
    async def search(query: str, limit: int) -> SourceSearchPage[dict[str, Any]]:
        items = [] if query.startswith('"') else [POLACK]
        diagnostics = {"query_diagnostics": {"query_translation": translation}}
        return SourceSearchPage(source="pubmed", items=items[:limit], total=len(items), metadata=diagnostics)

    parsed = parse_reference_text(INVENTED_TEXT.format(journal="Fake Med", page="2610-2620"), index=1)
    assert (await cited_place(parsed, search))["status"] == expected


async def test_unresolved_row_reports_the_place_crossref_and_queries_that_return_records() -> None:
    related = _short("40000001", "Remimazolam and fracture surgery.", "2022", volume="137")
    row = await _row([*ANESTHESIOLOGY_138, related], SMITHSON_TEXT, FakeCrossref([]))
    assert row["status"] == "unresolved"
    assert row["cited_place"]["inside"][0]["pmid"] == "36637480"
    assert row["crossref"] == {"status": "no_match"}
    assert row["integrity"]["status"] == "not_checked"
    assert row["retry_queries"] == [
        {"query": "remimazolam[ti] AND (mortality[ti] OR fracture[ti] OR rhyme[ti])", "hits": 1}
    ]


async def test_crossref_supplies_the_work_and_its_notices_when_pubmed_has_none() -> None:
    work = {
        "DOI": "10.1023/a:1010933404324",
        "title": ["Random Forests"],
        "author": [{"family": "Breiman", "given": "Leo"}],
        "container-title": ["Machine Learning"],
        "volume": "45",
        "issue": "1",
        "page": "5-32",
        "published": {"date-parts": [[2001, 10]]},
        "updated-by": [{"DOI": "10.1/notice", "type": "retraction"}],
    }
    namesake = {**work, "DOI": "10.1/other", "author": [{"family": "Singh"}], "container-title": ["Another Book"]}
    text = "Breiman L. Random Forests. Machine Learning. 2002;45(1):5-32."
    row = await _row([], text, FakeCrossref([namesake, work]))
    assert row["status"] == "unresolved"  # PubMed evidence decides the status.
    assert row["crossref"]["work"]["doi"] == "10.1023/a:1010933404324"
    assert row["crossref"]["differences"] == [{"field": "year", "cited": "2002", "crossref": "2001"}]
    assert row["integrity"]["status"] == "retracted"
    assert (await _row([], text, FakeCrossref([namesake])))["crossref"] == {"status": "no_match"}


async def test_crossref_evidence_quotes_the_subtitle_that_is_left_out() -> None:
    work = {
        "DOI": "10.1/part2",
        "title": ["Random Forests: Part 2, Applications"],
        "author": [{"family": "Breiman", "given": "Leo"}],
        "container-title": ["Machine Learning"],
        "volume": "45",
        "published": {"date-parts": [[2001, 10]]},
    }
    row = await _row([], "Breiman L. Random Forests. Machine Learning. 2001;45.", FakeCrossref([work]))
    assert 'subtitle left out: "Part 2, Applications"' in " | ".join(reference_findings(row))
    # Another reference to this title may mean another part.
    assert repeated_works([row, row]) == {}


async def test_failed_follow_up_is_disclosed_not_read_as_absence() -> None:
    pubmed = FakePubMed([])
    pubmed.fail_queries = (" OR 401[pg]",)
    text = "Remimazolam reduces mortality after hip fracture. Anesthesiology. 2023;138(4):401-412."
    report = await ReferenceVerificationService(pubmed, crossref=FakeCrossref(None)).verify_reference_list(text)
    row = report["results"][0]
    assert row["status"] == "unresolved"
    assert (row["cited_place"]["status"], row["crossref"]["status"]) == ("unavailable", "unavailable")
    assert report["degraded_sources"] == ["Crossref title search", "PubMed cited-place search"]

    row = await _row([], SMITHSON_TEXT, FakeCrossref(None))
    assert row["crossref"] == {"status": "unavailable", "reason": "lookup failed"}
    assert row["source_warnings"] == [{"source": "Crossref title search", "error": "upstream source unavailable"}]


async def test_rate_limited_crossref_is_named() -> None:
    class Throttled(FakeCrossref):
        async def search_by_title(self, title: str, limit: int = 5, **_: str) -> list[dict[str, Any]]:
            raise RetryableOperationError("CrossRef request failed", status_code=429)

    row = await _row([], SMITHSON_TEXT, Throttled([]))
    assert row["crossref"] == {"status": "unavailable", "reason": "rate limited"}
    assert row["source_warnings"]


async def test_follow_up_out_of_time_keeps_the_verdict() -> None:
    class Hanging:
        async def search_by_title(self, title: str, limit: int = 5, **_: str) -> list[dict[str, Any]]:
            await asyncio.sleep(30)
            return []

    service = ReferenceVerificationService(
        FakePubMed(ANESTHESIOLOGY_138), crossref=Hanging(), follow_up_timeout_seconds=0.3
    )
    started = asyncio.get_running_loop().time()
    report = await service.verify_reference_list(f"1. {SMITHSON_TEXT}\n2. {SMITHSON_TEXT}")
    # The reply never waits for the whole-call budget on optional evidence.
    assert asyncio.get_running_loop().time() - started < 5
    row = report["results"][0]
    assert row["status"] == "unresolved"
    assert row["cited_place"]["status"] == "checked"
    assert row["crossref"]["status"] == "not_checked"


# --- the default reply -----------------------------------------------------------


async def test_default_reply_is_one_line_per_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [POLACK, WAKEFIELD, *NOTICES, *ANESTHESIOLOGY_138]
    text = "\n".join(
        f"{number}. {reference}"
        for number, reference in enumerate(
            (
                POLACK_TEXT.replace("(27)", "(12)"),
                WAKEFIELD_TEXT,
                SMITHSON_TEXT.replace("Remimazolam", "Remi*mazolam*"),
            ),
            start=1,
        )
    )
    reply = await _tool(monkeypatch, records, text)
    lines = reply.splitlines()
    assert lines[0] == "3 references: 1 RETRACTED; 1 verified, 1 partial_match, 1 unresolved"
    assert "1. partial_match PMID 33301246 (Polack 2020) | issue 12 -> 27" in lines
    # The titles tell the 2004 partial retraction from the full one.
    assert (
        "2. RETRACTED; reference verified PMID 9500320 (Wakefield 1998) | every field compared matches | RETRACTED: 15016483 2004 "
        '"Retraction of an interpretation."; 20137807 2010 "Retraction--Ileal-lymphoid-nodular hyperplasia."'
    ) in lines
    unresolved = lines[-1]
    assert unresolved.startswith(
        "3. unresolved (Smithson 2023) | not found in PubMed | Anesthesiology 138 p 401 is inside"
    )
    assert "388-402 (issue 4, PMID 36637480); the next article is 403-419 (issue 4, PMID 36716430)" in unresolved
    assert "no matching work in Crossref" in unresolved
    assert "fabricated" not in unresolved
    assert len(reply) < 1200


async def test_json_reply_repeats_the_cited_text_once(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = await _tool(monkeypatch, [POLACK], POLACK_TEXT, output_format="json")
    assert reply.count(POLACK_TEXT) == 1
    assert json.loads(reply)["results"][0]["matched_article"]["pmid"] == "33301246"


async def test_long_replies_name_the_references_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "900")
    reply = await _tool(monkeypatch, [POLACK], "\n".join(f"{n}. {POLACK_TEXT}" for n in range(1, 31)))
    assert len(reply) <= 900
    assert "of 30 records shown" in reply
    assert "verify_reference_list on references" in reply


async def test_a_record_without_notice_data_is_not_reported_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    unlinked = {key: value for key, value in POLACK.items() if key != "comments_corrections"}
    assert "verified PMID 33301246 (Polack 2020) | integrity not checked" in await _tool(
        monkeypatch, [unlinked], POLACK_TEXT
    )


async def test_notice_titles_are_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    pubmed = FakePubMed([WAKEFIELD])
    original = pubmed.fetch_details

    async def fetch_details(ids: list[str]) -> list[dict[str, Any]]:
        if ids != ["9500320"]:
            raise RuntimeError("down")
        return await original(ids)

    monkeypatch.setattr(pubmed, "fetch_details", fetch_details)
    row = await ReferenceVerificationService(pubmed).verify_reference(WAKEFIELD_TEXT, index=1)
    assert row["integrity"]["status"] == "retracted"
    assert row["integrity"]["notices"][0]["citation"].startswith("Lancet. 2004")
