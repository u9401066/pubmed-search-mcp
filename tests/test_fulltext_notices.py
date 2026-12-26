"""What PubMed says about an article that is read, and what its notices say in their own words."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from pubmed_search.application.fulltext import notices
from pubmed_search.application.fulltext.notices import notice_statement, read_status
from pubmed_search.infrastructure.sources import fulltext_discovery
from pubmed_search.shared.exceptions import NetworkError

# PMID 33549193 and its notice, 30866856 and 36630140 with theirs, as PubMed links them.
RECORDS: dict[str, dict[str, Any]] = {
    "33549193": {
        "comments_corrections": [
            {"ref_type": "ErratumIn", "pmid": "33610212", "ref_source": "Lancet. 2021 Feb 20;397(10275):670."}
        ]
    },
    "33610212": {
        "title": "Department of Error.",
        "doi": "10.1016/S0140-6736(21)00387-1",
        "publication_types": ["Published Erratum"],
        "comments_corrections": [
            {"ref_type": "ErratumFor", "pmid": "33549193", "ref_source": "Lancet. 2021 Feb 6;397(10273):487-498."}
        ],
    },
    "30866856": {"comments_corrections": [{"ref_type": "ErratumIn", "pmid": "31744458"}]},
    "31744458": {
        "title": "Correction to: Efficacy, tolerability and safety of darbepoetin alfa injection.",
        "abstract": "Following publication of the original article [1], the authors reported errors in Tables 2, 4 and 5.",
        "pmc_id": "PMC6864949",
    },
    "36630140": {"comments_corrections": [{"ref_type": "ErratumIn", "pmid": "37466974"}]},
    "37466974": {"title": "Errors in Figure 2 and Table 2 Footnotes.", "pmc_id": "PMC10357359"},
}


def _source(failures: int = 0) -> Any:
    left = [failures]

    async def fetch_details(pmids: list[str], **_: Any) -> list[dict[str, Any]]:
        if left[0]:
            left[0] -= 1
            raise NetworkError("no answer")
        return [RECORDS[pmid] | {"pmid": pmid} for pmid in pmids if pmid in RECORDS]

    return SimpleNamespace(fetch_details=fetch_details)


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notices, "_RETRY_PAUSES", (0.0, 0.0))


async def test_one_failed_request_does_not_lose_the_status() -> None:
    status = await read_status(_source(failures=2), "33549193")
    assert status.checked and status.notice.startswith("corrected: 33610212 Lancet. 2021")

    status = await read_status(_source(failures=9), "33549193")
    assert not status.checked and "PubMed did not answer" in status.notice


async def test_a_notice_is_quoted_or_the_place_to_read_it_is_named() -> None:
    assert (await read_status(_source(), "30866856")).notice.endswith(
        'notice 31744458 says: "Following publication of the original article [1], the authors reported errors in '
        'Tables 2, 4 and 5."; the whole notice is the full text of PMID 31744458'
    )
    unread = AsyncMock(return_value="")
    assert (await read_status(_source(), "33549193", unread)).notice.endswith(
        "what notice 33610212 changed is not quoted; see https://doi.org/10.1016/S0140-6736(21)00387-1"
    )
    unread.assert_not_awaited()  # It is not in PMC.
    assert (await read_status(_source(), "36630140", unread)).notice.endswith(
        'what notice 37466974 (titled "Errors in Figure 2 and Table 2 Footnotes.") changed is not quoted; '
        "see https://pmc.ncbi.nlm.nih.gov/articles/PMC10357359/, or try PMID 37466974 alone"
    )
    unread.assert_awaited_once_with("PMC10357359")
    text = AsyncMock(return_value="In the Original Investigation there were errors in Figure 2.")
    assert (
        '"In the Original Investigation there were errors in Figure 2."'
        in (await read_status(_source(), "36630140", text)).notice
    )


@pytest.mark.parametrize(
    ("text", "whole"),
    [
        ("The dose was given as 5 mg, which was wrong.", False),
        ("The authors reported errors: the tablets and the configuration were wrong.", False),
        ("The 95% CI in Table 2 was wrong.", True),
        ("The legend of Fig. 3 was wrong.", True),
        ("The sentence should read:", True),
        ("The error is " + "very " * 200 + "large.", True),
    ],
)
async def test_a_notice_quoted_in_part_says_where_it_goes_on(
    monkeypatch: pytest.MonkeyPatch, text: str, whole: bool
) -> None:
    notice = {"publication_types": ["Published Erratum"], "abstract": text}
    monkeypatch.setitem(RECORDS, "31744458", notice | {"pmc_id": "PMC6864949", "doi": "10.1000/x"})
    said = (await read_status(_source(), "30866856")).notice
    assert "notice 31744458 says: " in said
    assert said.endswith("; the whole notice is the full text of PMID 31744458") is whole
    assert said.count("whole notice") == whole

    monkeypatch.setitem(RECORDS, "31744458", notice | {"doi": "10.1000/x"})
    assert (await read_status(_source(), "30866856")).notice.endswith(
        "; the whole notice: https://doi.org/10.1000/x"
    ) is whole
    monkeypatch.setitem(RECORDS, "31744458", notice)
    assert "whole notice" not in (await read_status(_source(), "30866856")).notice


async def test_retractions_are_read_first_and_notices_not_read_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """PMID 32450107, whose PubMed record lists its correction and its expression of concern first."""
    links = {
        "32485145": "ErratumIn",
        "32504543": "ExpressionOfConcernIn",
        "32511943": "RetractionIn",
        "32653079": "RetractionIn",
    }
    record = {"comments_corrections": [{"ref_type": kind, "pmid": pmid} for pmid, kind in links.items()]}
    monkeypatch.setitem(RECORDS, "32450107", record)
    for pmid in links:
        monkeypatch.setitem(RECORDS, pmid, {"abstract": f"There was an error, says {pmid}."})
    assert (await read_status(_source(), "32450107")).notice.endswith(
        ' | notice 32511943 says: "There was an error, says 32511943." | notice 32653079 says: "There was an error, '
        'says 32653079." | not read: notices 32504543, 32485145'
    )


async def test_a_notice_about_several_articles_is_not_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    """PMID 37193052: the notice lists 12 articles, and one of their titles speaks of corrections."""
    about = [{"ref_type": "ErratumFor", "pmid": pmid} for pmid in ("37193052", "37192862", "37192861")]
    monkeypatch.setitem(RECORDS, "37193052", {"comments_corrections": [{"ref_type": "ErratumIn", "pmid": "39881711"}]})
    notice = {
        "title": "Erratum regarding missing statements in previously published articles.",
        "abstract": "Revisiting and corrections to the annotated SRSF3 (SRp20) gene structure. [Research article]",
        "pmc_id": "PMC11773201",
        "comments_corrections": about,
    }
    monkeypatch.setitem(RECORDS, "39881711", notice)
    unread = AsyncMock(return_value="")
    assert (await read_status(_source(), "37193052", unread)).notice.endswith(
        ' | what notice 39881711 (titled "Erratum regarding missing statements in previously published articles.", '
        "about 3 articles) changed is not quoted; see https://pmc.ncbi.nlm.nih.gov/articles/PMC11773201/, or try PMID "
        "39881711 alone"
    )
    unread.assert_not_awaited()


async def test_a_retraction_that_withdraws_a_concern_is_about_one_article(monkeypatch: pytest.MonkeyPatch) -> None:
    """PMID 42186337 retracts 32985371 and withdraws its expression of concern, 37489794."""
    article = {"comments_corrections": [{"ref_type": "RetractionIn", "pmid": "42186337"}]}
    concern = {"publication_types": ["Expression of Concern"], "comments_corrections": []}
    about = [{"ref_type": "RetractionOf", "pmid": pmid} for pmid in ("32985371", "37489794")]
    retraction = {"abstract": "The article is retracted because the data are wrong.", "comments_corrections": about}
    for pmid, record in (("32985371", article), ("37489794", concern), ("42186337", retraction)):
        monkeypatch.setitem(RECORDS, pmid, record)
    status = await read_status(_source(), "32985371")
    assert status.notice.endswith('notice 42186337 says: "The article is retracted because the data are wrong."')


async def test_a_notice_names_the_article_it_is_about() -> None:
    status = await read_status(_source(), "33610212")
    assert status.notice.startswith("NOTICE RECORD") and status.notice.endswith("it is about PMID 33549193")


@pytest.mark.parametrize(
    ("text", "statement"),
    [
        # PubMed's own line says only which article it is.
        ("[This corrects the article DOI: 10.1371/journal.pone.0234567.].", ""),
        ("Correction to: BMC Nephrol (2019) 20:90\nhttps://doi.org/10.1186/s12882-019-1209-1", ""),
        # PMIDs 28761598 and 26140254: the line stands there once for each article, and "p." ends no sentence.
        (
            "[This corrects the article on p. E142 in vol. 11, PMID: 28503229.][This corrects the article on p. E248 in "
            "vol. 11, PMID: 28503243.].",
            "",
        ),
        # PMC10908553, PMC13286255 and PMC12536338: a citation of the article comes first.
        (
            "This is a correction to: Robert L Fitzgerald, Driving Under the Influence of Cannabis: Impact of Combining "
            "Toxicology Testing, Clinical Chemistry, Volume 69, Issue 7, July 2023, Pages 724\u2013733, "
            "https://doi.org/10.1093/clinchem/hvad054\n\nUpon original publication, Supplemental Table 3 in this "
            "article contained errors.",
            "Upon original publication, Supplemental Table 3 in this article contained errors.",
        ),
        (
            "This is a correction to: Alcohol Res. 2025; 45(1):06. https://doi.org/10.35946/arcr.v45.1.06.\n\n"
            "An error appeared in Appendix 4.",
            "An error appeared in Appendix 4.",
        ),
        (
            "Correction for \u2018LC-MS/MS characterization of pirtobrutinib impurities\u2019 by Modachakanahally K. "
            "Pavithra et al., RSC Adv., 2024, 14, 34868\u201334882, https://doi.org/10.1039/D4RA06299J.\nThe authors "
            "regret an error in Table 4 in the original article.",
            "The authors regret an error in Table 4 in the original article.",
        ),
        # PMC13874903 and PMC13842386.
        ("Text Correction\nThere was an error in Table 5.", "There was an error in Table 5."),
        (
            "There was a mistake in Table 1 as published.\nThe numbers in one row were wrong.",
            "There was a mistake in Table 1 as published. The numbers in one row were wrong.",
        ),
        # PMID 40363394: PubMed stands in for a text that it does not have.
        ("There were errors in the original publication [...].", ""),
        # PMC13556164: an apology alone says nothing, and what is left out is marked.
        ("Work by others is presented without citation.\nWe apologize for this error.", ""),
        (
            "Work by others is presented without citation.\nThe reference list was corrected online.",
            "... The reference list was corrected online.",
        ),
        # PMC12374766 is the whole article again; its first words are not about a correction.
        ("Hemophilia is often misdiagnosed in older patients. " + "It is a rare disease. " * 200, ""),
    ],
)
def test_only_sentences_that_say_what_was_wrong_are_quoted(text: str, statement: str) -> None:
    assert notice_statement(text) == statement


def test_a_long_statement_is_cut_at_a_word() -> None:
    statement = notice_statement("There were errors in the tables. " * 40)
    assert len(statement) <= 303 and statement.endswith("...") and "  " not in statement


async def test_a_rate_limited_link_source_is_asked_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200)]
    fetch = AsyncMock(side_effect=[SimpleNamespace(response=answer) for answer in answers])
    monkeypatch.setattr(fulltext_discovery, "fetch_public_url", fetch)
    phase = fulltext_discovery.FulltextDiscoveryPhase(AsyncMock())
    assert (await phase._request_bounded("https://api.crossref.org/works/10.1/x")).status_code == 200

    fetch.side_effect = [SimpleNamespace(response=httpx.Response(429, headers={"Retry-After": "60"}))]
    assert (await phase._request_bounded("https://api.crossref.org/works/10.1/x")).status_code == 429
