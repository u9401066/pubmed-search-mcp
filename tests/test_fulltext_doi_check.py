"""A DOI that only Europe PMC gives must be the article's own before anything is read by it.

The records are those of Europe PMC, PubMed and Crossref on 2026-12-26.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pubmed_search.application.fulltext import FulltextRequest, FulltextService
from pubmed_search.application.fulltext.doi_check import DoiCheck, is_same_article
from pubmed_search.application.fulltext.explain import why_no_text
from pubmed_search.application.fulltext.racing import FulltextDeadline
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.fulltext_download import FulltextResult, PDFLinkDiscoveryResult
from pubmed_search.presentation.cli.fulltext import _why_not

UKPDS = {
    "pmid": "9742976",
    "doi": "10.1159/000444053",
    "title": "Intensive blood-glucose control with sulphonylureas or insulin compared with conventional treatment.",
    "volume": "352",
    "pages": "837-853",
    "year": "1998",
    "source": "MED",
    "abstract": "UKPDS abstract",
}
KARGER = {
    "title": "Dietary Advanced Glycation End Products and Their Potential Role in Cardiometabolic Disease in Children",
    "volume": "85",
    "pages": "291-300",
    "year": 2016,
    "type": "journal-article",
}
OXYCODONE = {
    "pmid": "10080625",
    "doi": "10.1200/jco.1999.17.2.730d",
    "title": "Efficacy of controlled-release oxycodone.",
    "volume": "17",
    "pages": "738",
    "year": "1999",
    "source": "MED",
}
OXYCODONE_REGISTERED = {
    "title": "Efficacy of Controlled-Release Oxycodone",
    "volume": "17",
    "pages": "730d-730d",
    "year": 1999,
    "type": "journal-article",
}


def _registered(title: str, volume: str | None, year: int, kind: str = "journal-article") -> dict[str, Any]:
    return {"title": title, "volume": volume, "year": year, "type": kind, "pages": None}


@pytest.mark.parametrize(
    ("title", "volume", "pages", "year", "registered", "same"),
    [
        # PMID 9742976: another journal.
        (UKPDS["title"], "352", "837-853", "1998", KARGER, False),
        # PMID 8068402, 10207351, 10914861, 14694665: the same title, and another text.
        ("Treating acute asthma.", "44", "377", "1994", _registered("Treating Acute Asthma", "543", 1986), False),
        (
            "Adverse drug reaction reporting--1998.",
            "160",
            "1051, 1055",
            "1999",
            _registered("Adverse Drug Reaction Reporting", None, 2008, "other"),
            False,
        ),
        (
            "Articular cartilage is more susceptible to blood induced damage at young than at old age.",
            "27",
            "1740-1744",
            "2000",
            _registered(
                "Articular Cartilage Is More Susceptible to Blood-Induced Damage at Young than at Old Age",
                None,
                2001,
                "book-chapter",
            ),
            False,
        ),
        (
            "Bilingual young people's experiences of interpreting in primary care: a qualitative study.",
            "53",
            "530-535",
            "2003",
            _registered("Bilingual young people’s experiences of interpreting in primary care", "13", 2003),
            False,
        ),
        # PMID 11099279: the same page of the same journal, on which several texts stand.
        (
            "Hospital acquired infections kill 5000 patients a year in England.",
            "321",
            "1370",
            "2000",
            {**_registered("Data collection system needed for gun injuries", "321", 2000), "pages": "1370-1370"},
            False,
        ),
        # PMID 10080625 and 10376614: right ones, the second without authors in either record.
        (OXYCODONE["title"], "17", "738", "1999", OXYCODONE_REGISTERED, True),
        (
            "Effect of metoprolol CR/XL in chronic heart failure: Trial in Congestive Heart Failure (MERIT-HF).",
            "353",
            "2001-2007",
            "1999",
            _registered(
                "Effect of metoprolol CR/XL in chronic heart failure: Trial in-Congestive Heart Failure (MERIT-HF)",
                "353",
                1999,
            ),
            True,
        ),
        # A title that PubMed translates cannot be compared; the place can.
        (
            "[Treatment of hypertension].",
            "12 Suppl 1",
            "45-9",
            "1995",
            {**_registered("Behandlung der Hypertonie", "12", 1995), "pages": "45-49"},
            True,
        ),
        (
            "[Treatment of hypertension].",
            "12",
            "45-9",
            "1995",
            {**_registered("Asthma", "12", 1995), "pages": "50"},
            False,
        ),
        # Online first: neither has a volume yet.
        ("A new trial.", "", "", "2026", _registered("A new trial", None, 2025), True),
    ],
)
def test_a_doi_is_of_the_article_when_title_volume_and_year_fit(
    title: str, volume: str, pages: str, year: str, registered: dict[str, Any], same: bool
) -> None:
    record = {"title": title, "volume": volume, "pages": pages, "year": year}
    assert is_same_article(record, registered) is same


def _names(*surnames: str) -> dict[str, Any]:
    """The authors of a PubMed record."""
    return {"authors_full": [{"last_name": name} for name in surnames]}


HEADING = {**_registered("Integrated medicine", "322", 2001), "pages": "1484", "authors": ["Carr"]}
VULVA = {"title": "[Epidermoid carcinoma of the vulva].", "volume": "14", "pages": "70", "year": "2013"}
VULVA_REGISTERED = _registered("Carcinome \u00e9pidermo\u00efde de la vulve", "14", 2013)


@pytest.mark.parametrize(
    ("record", "registered", "same"),
    [
        # PMID 11430358 and 11430356: letters under one heading, of which the DOI is of the second.
        (
            {"title": "Integrated medicine. Finding the time is most important.", **_names("Read", "Czauderna")},
            {},
            False,
        ),
        ({"title": "Integrated medicine. Many surgeons do not think of patients.", **_names("Carr")}, {}, True),
        # As a search result has the authors.
        ({"title": "Integrated medicine. Many surgeons do not think of patients.", "authors": ["Carr A"]}, {}, True),
        # Crossref has no author for most of these letters, and then does not tell.
        ({"title": "Integrated medicine. Finding the time.", **_names("Read")}, {"authors": []}, None),
        ({"title": "Integrated medicine.", **_names("Read")}, {"authors": []}, True),
    ],
)
def test_the_doi_of_another_letter_under_the_same_heading_is_refused(
    record: dict[str, Any], registered: dict[str, Any], same: bool | None
) -> None:
    letter = {"volume": "322", "pages": "1484-1485", "year": "2001", **record}
    assert is_same_article(letter, {**HEADING, **registered}) is same


@pytest.mark.parametrize(
    ("record", "registered", "same"),
    [
        # Crossref has no pages for the Pan African Medical Journal, and for some articles a wrong volume.
        ({**VULVA, **_names("Idi", "Muteya")}, {**VULVA_REGISTERED, "authors": ["IDI", "Muteya"]}, True),
        ({**VULVA, **_names("Idi")}, {**VULVA_REGISTERED, "volume": "2", "authors": ["Idi"]}, None),
        ({**VULVA, **_names("Idi")}, {**VULVA_REGISTERED, "authors": ["Carr"]}, None),
        ({**VULVA, **_names("Idi")}, {**VULVA_REGISTERED, "volume": "2", "authors": ["Carr"]}, False),
        # PMID 11140983: Europe PMC and Crossref count the volumes of the supplement differently.
        (
            {"title": "Brain activities.", "volume": "185", "pages": "12-14", "year": "2000", **_names("Fujiki")},
            {**_registered("Brain Activities", "109", 2000), "authors": ["Fujiki"]},
            None,
        ),
        # PMID 9578005.
        (
            {"title": "Review of new drugs", "volume": "39", "pages": "233-234", "year": "1998", **_names("Cramer")},
            {**_registered("REPLY", "39", 1998), "authors": ["Cramer"]},
            None,
        ),
        # PMID 17007705: the DOI of another paper by the same author.
        (
            {"title": "Features of prostate cancer", "volume": "56", "year": "2006", **_names("Hamilton")},
            {**_registered("Features of colorectal cancer", "93", 2005), "authors": ["Hamilton"]},
            False,
        ),
    ],
)
def test_records_that_differ_in_what_a_registry_gets_wrong_do_not_make_the_doi_foreign(
    record: dict[str, Any], registered: dict[str, Any], same: bool | None
) -> None:
    assert is_same_article(record, registered) is same


def _service(
    record: dict[str, Any],
    registered: dict[str, Any] | Exception | None,
    *,
    ncbi: dict[str, Any] | None = None,
    xml: dict[str, dict[str, Any]] | None = None,
    records_by_doi: list[dict[str, Any]] | None = None,
    pubmed: AsyncMock | None = None,
) -> tuple[FulltextService, AsyncMock, AsyncMock]:
    europe_pmc = MagicMock()
    europe_pmc.get_article = AsyncMock(return_value=record)
    europe_pmc.search = AsyncMock(return_value={"results": records_by_doi or []})
    europe_pmc.get_fulltext_xml = AsyncMock(side_effect=lambda pmcid: pmcid if pmcid in (xml or {}) else None)
    europe_pmc.parse_fulltext_xml = lambda pmcid: (xml or {})[pmcid]
    ncbi_pmc = MagicMock()
    ncbi_pmc.resolve_article_ids = AsyncMock(return_value=ncbi or {})
    ncbi_pmc.find_article_ids = AsyncMock(return_value=ncbi)
    ncbi_pmc.get_article_xml = AsyncMock(return_value=None)
    core = MagicMock()
    work = {
        "title": KARGER["title"],
        "full_text": "text behind the DOI",
        "download_url": "https://karger.example/444053.pdf",
    }
    core.search = AsyncMock(return_value={"results": [work]})
    downloader = MagicMock()
    downloader.get_fulltext = AsyncMock(return_value=FulltextResult(link_discovery=PDFLinkDiscoveryResult()))
    downloader.close = AsyncMock()
    look_up = AsyncMock(side_effect=registered if isinstance(registered, Exception) else [registered] * 3)
    service = FulltextService(
        europe_pmc_client_factory=lambda: europe_pmc,
        unpaywall_client_factory=lambda: MagicMock(get_oa_status=AsyncMock(return_value=None)),
        core_client_factory=lambda: core,
        downloader_factory=lambda: downloader,
        ncbi_pmc_client_factory=lambda: ncbi_pmc,
        registered_doi=look_up,
        record_reader=pubmed,
        deadline_seconds=20.0,
    )
    return service, core.search, look_up


async def test_a_foreign_doi_brings_neither_text_nor_title_nor_links() -> None:
    service, core, _ = _service(UKPDS, KARGER)

    result = await service.retrieve(FulltextRequest(pmid="9742976"))

    core.assert_not_awaited()
    assert not result.has_retrieved_text
    assert (result.doi, result.title, result.pdf_links) == (None, UKPDS["title"], [])
    assert result.abstract == "UKPDS abstract"


async def test_a_right_doi_that_only_europe_pmc_has_is_used() -> None:
    service, core, _ = _service(OXYCODONE, OXYCODONE_REGISTERED)

    result = await service.retrieve(FulltextRequest(pmid="10080625"))

    core.assert_awaited_once_with('doi:"10.1200/jco.1999.17.2.730d"', limit=1)
    assert result.has_retrieved_text
    assert result.doi == "10.1200/jco.1999.17.2.730d"


async def test_the_doi_of_pubmed_needs_no_check_and_goes_before_that_of_europe_pmc() -> None:
    service, core, look_up = _service(UKPDS, KARGER, ncbi={"doi": "10.1016/S0140-6736(98)07019-6"})

    result = await service.retrieve(FulltextRequest(pmid="9742976"))

    look_up.assert_not_awaited()
    core.assert_awaited_once_with('doi:"10.1016/s0140-6736(98)07019-6"', limit=1)
    assert result.doi == "10.1016/s0140-6736(98)07019-6"


async def test_without_an_answer_of_the_registry_the_doi_is_not_used_and_the_reader_is_told() -> None:
    service, core, _ = _service(UKPDS, TimeoutError())

    result = await service.retrieve(FulltextRequest(pmid="9742976"))

    core.assert_not_awaited()
    assert result.doi is None
    assert [error.source for error in result.source_errors] == ["crossref"]
    reason, *others = why_no_text(result)
    assert "10.1159/000444053 is only Europe PMC's and could not be checked (Crossref did not answer)" in reason
    assert "crossref" not in " ".join(others)


async def test_a_text_that_was_read_is_not_kept_back_for_a_slow_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pubmed_search.application.fulltext.service._DOI_OF_TEXT_SECONDS", 0.01)
    service, _, look_up = _service(ASTHMA, NEWS_ITEM, xml={"PMC1238960": _parsed(pmid="8068402")})
    asked = asyncio.Event()

    async def silent(_doi: str) -> None:
        asked.set()
        await asyncio.sleep(5)

    look_up.side_effect = silent

    result = await asyncio.wait_for(service.retrieve(FulltextRequest(pmid="8068402", include_pdf_links=False)), 2)

    assert asked.is_set()
    assert result.has_retrieved_text
    assert result.doi is None


async def test_two_records_with_a_foreign_doi_are_both_left_out() -> None:
    twin = {**ASTHMA, "pmid": "8068403"}
    service, _, _ = _service({}, NEWS_ITEM, xml={"PMC1238960": _parsed()}, records_by_doi=[ASTHMA, twin])

    result = await asyncio.wait_for(service.retrieve(FulltextRequest(doi="10.1007/bf03299379")), 5)

    assert (result.pmid, result.doi) == (None, "10.1007/bf03299379")


def _parsed(**ids: str) -> dict[str, Any]:
    sections = [{"title": "Body", "content": "text of the article in PMC"}]
    return {"title": "Treating acute asthma", "sections": sections, "references": [], "article_ids": ids}


ASTHMA = {
    "pmid": "8068402",
    "pmc_id": "PMC1238960",
    "doi": "10.1007/bf03299379",
    "title": "Treating acute asthma.",
    "volume": "44",
    "pages": "377",
    "year": "1994",
    "source": "MED",
}
NEWS_ITEM = _registered("Treating Acute Asthma", "543", 1986)


async def test_the_doi_in_the_text_of_the_article_goes_before_that_of_europe_pmc() -> None:
    service, _, look_up = _service(
        ASTHMA, NEWS_ITEM, xml={"PMC1238960": _parsed(pmid="8068402", doi="10.3399/bjgp.44.377")}
    )

    result = await service.retrieve(FulltextRequest(pmid="8068402"))

    look_up.assert_not_awaited()
    assert result.has_retrieved_text
    assert result.doi == "10.3399/bjgp.44.377"


@pytest.mark.parametrize("registered", [NEWS_ITEM, APIRequestError("timed out")])
async def test_the_doi_in_the_text_counts_also_when_the_registry_answered_first(registered: Any) -> None:
    check = DoiCheck(ASTHMA["doi"], ASTHMA, AsyncMock(side_effect=[registered]), FulltextDeadline(20.0))
    assert await check.own_doi() is None

    check.declared("10.3399/bjgp.44.377")

    assert await check.own_doi() == "10.3399/bjgp.44.377"
    assert check.is_declared and not check.is_foreign


async def test_a_slow_text_that_names_its_doi_is_given_it(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, look_up = _service(
        ASTHMA, NEWS_ITEM, xml={"PMC1238960": _parsed(pmid="8068402", doi="10.3399/bjgp.44.377")}
    )
    checked = asyncio.Event()
    own_doi = DoiCheck.own_doi

    async def noted(self: DoiCheck, *args: Any) -> str | None:
        try:
            return await own_doi(self, *args)
        finally:
            checked.set()

    async def slow_xml(pmcid: str) -> str:
        await asyncio.wait_for(checked.wait(), 15)
        return pmcid

    monkeypatch.setattr(DoiCheck, "own_doi", noted)
    monkeypatch.setattr(service._europe_pmc_client_factory(), "get_fulltext_xml", slow_xml)

    result = await service.retrieve(FulltextRequest(pmid="8068402"))

    look_up.assert_awaited_once()
    assert result.has_retrieved_text
    assert result.doi == "10.3399/bjgp.44.377"
    assert result.unchecked_doi is None


async def test_the_doi_of_a_copy_without_text_is_known_before_the_sources_that_go_by_it_are_asked() -> None:
    front = _parsed(pmid="8068402", doi="10.3399/bjgp.44.377") | {"sections": []}
    service, core_search, look_up = _service(ASTHMA, APIRequestError("timed out"), xml={"PMC1238960": front})

    async def slow_page(*_: Any, **__: Any) -> None:
        await asyncio.sleep(1)

    service._article_page_fetcher = slow_page
    result = await service.retrieve(FulltextRequest(pmid="8068402", explicit_article_read=True))

    look_up.assert_not_awaited()
    assert "10.3399/bjgp.44.377" in str(core_search.await_args_list)
    assert (result.doi, result.unchecked_doi) == ("10.3399/bjgp.44.377", None)


async def test_sources_asked_before_the_doi_was_known_are_named_when_no_text_was_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    front = _parsed(pmid="8068402", doi="10.3399/bjgp.44.377") | {"sections": []}
    service, _, look_up = _service(ASTHMA, APIRequestError("timed out"), xml={"PMC1238960": front})
    checked = asyncio.Event()

    async def failed(_: str) -> None:
        checked.set()
        raise APIRequestError("timed out")

    async def slow_xml(pmcid: str) -> str:
        await asyncio.wait_for(checked.wait(), 15)
        await asyncio.sleep(0.1)
        return pmcid

    look_up.side_effect = failed
    monkeypatch.setattr(service._europe_pmc_client_factory(), "get_fulltext_xml", slow_xml)
    result = await service.retrieve(FulltextRequest(pmid="8068402"))

    assert not result.has_retrieved_text
    assert "sources that go by DOI were not asked; retry" in " ".join(why_no_text(result))


async def test_a_text_that_names_no_doi_is_not_given_a_foreign_one() -> None:
    service, _, _ = _service(ASTHMA, NEWS_ITEM, xml={"PMC1238960": _parsed(pmid="8068402")})

    result = await service.retrieve(FulltextRequest(pmid="8068402"))

    assert result.has_retrieved_text
    assert result.doi is None


async def test_a_doi_that_the_caller_gives_does_not_bring_the_article_that_has_it_by_mistake() -> None:
    service, core, _ = _service({}, NEWS_ITEM, xml={"PMC1238960": _parsed(pmid="8068402")}, records_by_doi=[ASTHMA])

    result = await service.retrieve(FulltextRequest(doi="10.1007/bf03299379"))

    core.assert_awaited_once()
    assert result.fulltext_content is not None
    assert "text behind the DOI" in result.fulltext_content
    assert (result.pmid, result.pmcid, result.doi) == (None, None, "10.1007/bf03299379")


async def test_a_doi_that_the_caller_gives_is_not_looked_up_when_the_text_names_it() -> None:
    record = {**OXYCODONE, "pmc_id": "PMC1"}
    service, _, look_up = _service(
        {}, OXYCODONE_REGISTERED, xml={"PMC1": _parsed(doi=OXYCODONE["doi"])}, records_by_doi=[record]
    )

    result = await service.retrieve(FulltextRequest(doi=OXYCODONE["doi"]))

    look_up.assert_not_awaited()
    assert (result.pmid, result.pmcid) == ("10080625", "PMC1")


@pytest.mark.parametrize(
    ("request_", "record", "registered"),
    [
        (FulltextRequest(pmid="9742976"), UKPDS, KARGER),
        (FulltextRequest(doi="10.1007/bf03299379"), {}, NEWS_ITEM),
    ],
)
async def test_text_registered_for_the_other_article_is_not_served(
    request_: FulltextRequest, record: dict[str, Any], registered: dict[str, Any]
) -> None:
    service, _, _ = _service(record, registered, records_by_doi=[ASTHMA])
    foreign = MagicMock(has_body=True)
    others = {("doi", UKPDS["doi"]), ("pmid", ASTHMA["pmid"]), ("pmcid", ASTHMA["pmc_id"])}
    service._supplied_lookup = AsyncMock(side_effect=lambda pairs: foreign if others.intersection(pairs) else None)

    result = await service.retrieve(request_)

    assert "registered_fulltext" not in result.sources_tried


# PMID 26903338, of which PMC has only the page.
SEPSIS = {
    "pmid": "26903338",
    "pmc_id": "PMC4968574",
    "doi": "10.1001/jama.2016.0287",
    "title": "The Third International Consensus Definitions for Sepsis and Septic Shock (Sepsis-3).",
    "volume": "315",
    "pages": "801-810",
    "year": "2016",
    "source": "MED",
}


def _rate_limited(service: str) -> APIRequestError:
    return APIRequestError(service, status_code=429)


def _with_pubmed(record: Any, registered: Any) -> tuple[FulltextService, AsyncMock, AsyncMock]:
    """A service whose client for PMC is rate limited, in all that it asks, and PubMed's *record* of the article."""
    service, core, look_up = _service(SEPSIS, registered, pubmed=AsyncMock(side_effect=[record] * 3))
    assert service._ncbi_pmc_client_factory is not None
    client = service._ncbi_pmc_client_factory()
    client.get_article_xml.side_effect = _rate_limited("ncbi_pmc")
    client.resolve_article_ids.side_effect = _rate_limited("ncbi_pmc")
    return service, core, look_up


async def test_a_doi_that_pubmed_has_too_needs_no_registry() -> None:
    service, core, look_up = _with_pubmed({"doi": SEPSIS["doi"]}, _rate_limited("crossref"))

    result = await service.retrieve(FulltextRequest(pmid="26903338"))

    look_up.assert_not_awaited()
    core.assert_awaited_once_with('doi:"10.1001/jama.2016.0287"', limit=1)
    assert (result.doi, result.unchecked_doi) == ("10.1001/jama.2016.0287", None)


@pytest.mark.parametrize(
    ("record", "said"),
    [
        (
            _rate_limited("pubmed"),
            "DOI 10.1001/jama.2016.0287 could not be checked (PubMed is rate limited, Crossref is rate limited), ",
        ),
        (
            {"title": SEPSIS["title"]},
            "DOI 10.1001/jama.2016.0287 is only Europe PMC's and could not be checked (Crossref is rate limited), ",
        ),
    ],
)
async def test_a_doi_is_called_europe_pmcs_alone_only_after_pubmed_was_read(record: Any, said: str) -> None:
    service, core, _ = _with_pubmed(record, _rate_limited("crossref"))

    result = await service.retrieve(FulltextRequest(pmid="26903338"))

    core.assert_not_awaited()
    # What a second attempt cures comes first.
    assert why_no_text(result)[:2] == [
        "temporary failure, ask again: ncbi_pmc rate limited",
        said + "so sources that go by DOI were not asked; retry",
    ]
    assert "pubmed" not in " ".join(why_no_text(result)).split()
    line = _why_not(result)
    assert line.startswith("not read; temporary failure, ask again: ncbi_pmc rate limited; open https://pmc.")
    assert said in line
