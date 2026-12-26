"""What only Crossref can say of a right citation, and which version of a review is the last one.

The records and works are cut from PubMed and Crossref to the fields that are compared.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pubmed_search.application.integrity_report import add_notice_titles, integrity_text
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import (
    reference_findings,
    reference_verdict,
    summary_remarks,
    wrong_fields,
)
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from pubmed_search.application.reference_verification.preprints import NOT_IN_CROSSREF, NOT_LISTED
from pubmed_search.infrastructure.sources.crossref import CrossrefTitles
from tests.test_reference_verification_corrections import FakePubMed

EMPTY = {"volume": "", "issue": "", "pages": "", "doi": "", "epub_date": "", "comments_corrections": []}


def _authors(*names: str) -> list[dict[str, str]]:
    return [dict(zip(("last_name", "initials"), name.rsplit(" ", 1), strict=True)) for name in names]


SODIUM: dict[str, Any] = EMPTY | {
    "pmid": "20043162",
    "title": "Hypo- and hypernatraemia in surgical patients: is there room for improvement?",
    "journal": "World journal of surgery",
    "journal_abbrev": "World J Surg",
    "year": "2010",
    "volume": "34",
    "issue": "3",
    "pages": "495-9",
    "doi": "10.1007/s00268-009-0374-y",
    "crdt": "2010-01-01",
    "authors": ["Philip J Herrod"],
    "authors_full": _authors("Herrod PJ", "Awad S", "Redfern A", "Morgan L", "Lobo DN"),
}
SODIUM_WORK: dict[str, Any] = {
    "DOI": "10.1007/s00268-009-0374-y",
    "type": "journal-article",
    "title": ["Hypo- and Hypernatraemia in Surgical Patients: Is There Room for Improvement?"],
    "container-title": ["World Journal of Surgery"],
    "published-online": {"date-parts": [[2009, 12, 31]]},
    "published-print": {"date-parts": [[2010, 3]]},
    "published": {"date-parts": [[2009, 12, 31]]},
    "volume": "34",
    "issue": "3",
    "page": "495-499",
    "author": [{"family": "Herrod", "given": "Philip J. J."}, {"family": "Awad", "given": "Sherif"}],
}
SODIUM_TEXT = (
    "Herrod PJ, Awad S, Redfern A, Morgan L, Lobo DN. Hypo- and hypernatraemia in surgical patients: "
    "is there room for improvement? World J Surg. {}:495-499."
)

SHRINKAGE = (
    "Heavy-tailed prior distributions for sequence count data: removing the noise and preserving large differences"
)
ARTICLE: dict[str, Any] = EMPTY | {
    "pmid": "30395178",
    "title": f"{SHRINKAGE}.",
    "journal": "Bioinformatics (Oxford, England)",
    "journal_abbrev": "Bioinformatics",
    "year": "2019",
    "volume": "35",
    "issue": "12",
    "pages": "2084-2092",
    "doi": "10.1093/bioinformatics/bty895",
    "epub_date": "2018-11-03",
    "authors": ["Anqi Zhu"],
    "authors_full": _authors("Zhu A", "Ibrahim JG", "Love MI"),
}
PREPRINT: dict[str, Any] = {
    "DOI": "10.1101/303255",
    "type": "posted-content",
    "subtype": "preprint",
    "title": [SHRINKAGE],
    "institution": [{"name": "bioRxiv"}],
    "posted": {"date-parts": [[2018, 4, 17]]},
    "published": {"date-parts": [[2018, 4, 17]]},
    "author": [
        {"family": "Zhu", "given": "Anqi"},
        {"family": "Ibrahim", "given": "Joseph G."},
        {"family": "Love", "given": "Michael I."},
    ],
    "relation": {"is-preprint-of": [{"id-type": "doi", "id": "10.1093/bioinformatics/bty895"}]},
}
ARTICLE_WORK: dict[str, Any] = {
    "DOI": "10.1093/bioinformatics/bty895",
    "type": "journal-article",
    "title": [SHRINKAGE],
    "relation": {"has-preprint": [{"id-type": "doi", "id": "10.1101/303255"}]},
}
PREPRINT_TEXT = f"Zhu A, Ibrahim JG, Love MI. {SHRINKAGE}. {{}}"


class _Crossref:
    def __init__(self, *works: dict[str, Any], down: bool = False) -> None:
        self.works = {work["DOI"]: work for work in works}
        self.down = down
        self.asked: list[str] = []

    async def get_work(self, doi: str) -> dict[str, Any] | None:
        self.asked.append(doi)
        if self.down:
            raise ConnectionError
        return self.works.get(doi)

    async def search_by_title(self, title: str, *_: Any, **__: Any) -> list[dict[str, Any]]:
        return list(self.works.values())


async def _check(text: str, crossref: Any, *records: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    report = await ReferenceVerificationService(FakePubMed(list(records)), crossref=crossref).verify_references([text])
    return report["results"][0], report


# --- the year of the online publication ----------------------------------------------------------


async def test_crossref_has_the_online_year_that_pubmed_lacks() -> None:
    row, _ = await _check(SODIUM_TEXT.format("2009;34(3)"), _Crossref(SODIUM_WORK), SODIUM)
    assert (reference_verdict(row), wrong_fields(row)) == ("OK", [])
    assert "2009 is the year of the online publication (Crossref), the issue is of 2010" in reference_findings(row)


async def test_a_failed_lookup_of_the_online_year_is_said_and_confirms_nothing() -> None:
    row, report = await _check(SODIUM_TEXT.format("2009;34(3)"), _Crossref(down=True), SODIUM)
    assert (reference_verdict(row), wrong_fields(row)) == ("FIX", ["year"])
    assert "online year not checked: Crossref did not answer" in reference_findings(row)
    assert report["degraded_sources"]


@pytest.mark.parametrize(
    ("place", "record"),
    [
        ("2009;43(3)", SODIUM),
        ("2009;34(3)", SODIUM | {"epub_date": "2010-01-01"}),
        ("2009;34(3)", SODIUM | {"doi": ""}),
        ("2010;34(3)", SODIUM),
        ("2013;34(3)", SODIUM),
    ],
    ids=["another field is wrong", "pubmed has the date", "no doi", "nothing is wrong", "long behind the issue"],
)
async def test_crossref_is_not_asked_when_its_date_would_not_settle_it(place: str, record: dict[str, Any]) -> None:
    crossref = _Crossref(SODIUM_WORK)
    await _check(SODIUM_TEXT.format(place), crossref, record)
    assert not crossref.asked


async def test_crossref_answers_are_kept_and_failures_are_not(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Crossref(SODIUM_WORK, down=True)
    monkeypatch.setattr("pubmed_search.infrastructure.sources.get_crossref_client", lambda: client)
    titles = CrossrefTitles()
    with pytest.raises(ConnectionError):
        await titles.get_work(SODIUM_WORK["DOI"])
    client.down = False
    assert [await titles.get_work(SODIUM_WORK["DOI"]) for _ in range(3)] == [SODIUM_WORK] * 3
    assert [await titles.get_work("10.1/none") for _ in range(2)] == [None, None]
    assert client.asked == [SODIUM_WORK["DOI"]] * 2 + ["10.1/none"]


# --- preprints -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "place",
    [
        "bioRxiv [Preprint]. 2018. doi:10.1101/303255",
        "bioRxiv. 2018:303255. doi: https://doi.org/10.1101/303255",
        "bioRxiv 2018 Apr 17 [cited 2020 Jan 1]. Available from: https://www.biorxiv.org/content/10.1101/303255v2.full",
        "Preprint at https://doi.org/10.1101/303255 (2018).",
        "bioRxiv [Preprint]. 2018.",
    ],
)
async def test_a_preprint_is_compared_with_its_own_record(place: str) -> None:
    row, _ = await _check(PREPRINT_TEXT.format(place), _Crossref(PREPRINT, ARTICLE_WORK), ARTICLE)
    assert (reference_verdict(row), wrong_fields(row)) == ("OK", [])
    assert row["matched_article"]["pmid"] == "30395178"
    lead = "cites the preprint, bioRxiv 2018 (Crossref), published as PMID 30395178, Bioinformatics 2019"
    assert reference_findings(row)[0] == lead


@pytest.mark.parametrize(
    ("place", "verdict", "finding"),
    [
        ("bioRxiv [Preprint]. 2017. doi:10.1101/303255", "FIX", "year 2017 -> 2018 (Crossref)"),
        # A later version of the same DOI may be the cited one.
        (
            "bioRxiv [Preprint]. 2019. doi:10.1101/303255",
            "OK",
            "not checked: year (Crossref has that of the first version, 2018)",
        ),
        (
            "bioRxiv [Preprint]. 2018. doi:10.1101/999999",
            "UNSURE",
            f"confirm the match: {NOT_IN_CROSSREF}",
        ),
        # Nothing but the list of the article was looked at.
        ("arXiv:1804.01234. 2018.", "UNSURE", f"confirm the match: {NOT_LISTED}"),
    ],
)
async def test_what_is_wrong_with_a_preprint_is_never_read_from_the_article(
    place: str, verdict: str, finding: str
) -> None:
    row, _ = await _check(PREPRINT_TEXT.format(place), _Crossref(PREPRINT), ARTICLE)
    assert reference_verdict(row) == verdict and finding in reference_findings(row)
    assert "2019" not in "".join(str(item) for item in row["corrections"] or ())


async def test_a_preprint_that_crossref_did_not_answer_for_is_unsure() -> None:
    row, report = await _check(PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255"), _Crossref(down=True), ARTICLE)
    assert (reference_verdict(row), wrong_fields(row)) == ("UNSURE", [])
    assert any("Crossref, which may have it, did not answer" in finding for finding in reference_findings(row))
    assert report["degraded_sources"]


async def test_the_journal_article_with_the_doi_of_its_preprint_is_no_preprint() -> None:
    crossref = _Crossref(PREPRINT)
    row, _ = await _check(PREPRINT_TEXT.format("Bioinformatics. 2019. doi:10.1101/303255"), crossref, ARTICLE)
    assert (reference_verdict(row), wrong_fields(row)) == ("FIX", ["doi"])
    assert not crossref.asked


async def test_a_retracted_preprint_is_retracted_whatever_its_article_is() -> None:
    notice = {"type": "retraction", "DOI": "10.1101/303255", "updated": {"date-parts": [[2020, 2, 2]]}}
    crossref = _Crossref(PREPRINT | {"updated-by": [notice]})
    row, report = await _check(PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255"), crossref, ARTICLE)
    assert reference_verdict(row) == "RETRACTED"
    assert "RETRACTED: 10.1101/303255 2020-02-02" in reference_findings(row)
    # The notice is about the preprint, and not about the article that is named with it.
    assert report["integrity_alerts"] == [{"index": 1, "pmid": "", "doi": "10.1101/303255", "status": "retracted"}]
    assert "flagged retracted in Crossref" in row["notes"][0]


def _retracted_article() -> list[dict[str, Any]]:
    link = {"ref_type": "RetractionIn", "pmid": "32000000", "ref_source": "Bioinformatics. 2020;36(1):1"}
    notice = EMPTY | {"pmid": "32000000", "title": "Retraction.", "journal": "", "journal_abbrev": "", "year": "2020"}
    return [ARTICLE | {"comments_corrections": [link]}, notice | {"authors": []}]


async def test_a_notice_about_the_article_of_a_cited_preprint_names_the_article() -> None:
    text = PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255")
    row, report = await _check(text, _Crossref(PREPRINT), *_retracted_article())
    assert reference_verdict(row) == "RETRACTED"
    assert 'its journal article PMID 30395178 is RETRACTED: 32000000 2020 "Retraction."' in reference_findings(row)
    assert row["notes"][0].startswith("The journal article of the cited preprint is flagged retracted in PubMed")
    assert report["integrity_alerts"] == [{"index": 1, "pmid": "30395178", "status": "retracted"}]
    # Without an answer from Crossref it is not known to be the article of this preprint.
    row, _ = await _check(text, _Crossref(down=True), *_retracted_article())
    assert any(found.startswith("the journal article PMID 30395178 is RETRACTED") for found in reference_findings(row))


async def test_a_notice_about_another_article_than_the_publication_is_a_remark() -> None:
    elsewhere = PREPRINT | {"relation": {"is-preprint-of": [{"id-type": "doi", "id": "10.1234/other"}]}}
    text = PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255")
    row, report = await _check(text, _Crossref(elsewhere), *_retracted_article())
    assert (reference_verdict(row), row["integrity"]["status"]) == ("OK", "none_found")
    assert report["integrity_alerts"] == [] and "flagged" not in " ".join(row["notes"])
    remark = "PMID 30395178, which is not the publication of the cited preprint, is RETRACTED: 32000000 2020"
    assert any(found.startswith(remark) for found in reference_findings(row))


_DOI = "10.1093/bioinformatics/bty895"


@pytest.mark.parametrize(
    ("article_doi", "linked", "is_its_article"),
    [
        # eLife: ``10.7554/elife.92136.4`` in Crossref for ``10.7554/eLife.92136`` in PubMed
        ("10.7554/eLife.92136", ["10.7554/elife.92136.4"], True),
        ("10.7554/eLife.92136", ["10.7554/elife.92136.10"], True),
        ("10.12688/f1000research.12345.2", ["10.12688/f1000research.12345"], True),
        (_DOI, ["10.1234/other", _DOI], True),
        # No DOI, or one of two versions: whether it is the publication is not certain.
        ("", [_DOI], None),
        ("10.12688/f1000research.12345.2", ["10.12688/f1000research.12345.1"], None),
        ("10.1016/j.cell.2020.01.021", ["10.1016/j.cell.2020.01.022"], False),
    ],
)
async def test_a_notice_decides_unless_the_article_is_certainly_another_work(
    article_doi: str, linked: list[str], is_its_article: bool | None
) -> None:
    preprint = PREPRINT | {"relation": {"is-preprint-of": [{"id-type": "doi", "id": doi} for doi in linked]}}
    article, notice = _retracted_article()
    text = PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255")
    row, report = await _check(text, _Crossref(preprint), article | {"doi": article_doi}, notice)
    assert row["preprint"].get("match_is_its_article") is is_its_article
    assert reference_verdict(row) == ("OK" if is_its_article is False else "RETRACTED")
    assert len(report["integrity_alerts"]) == (is_its_article is not False)
    assert ("published as PMID 30395178" in " ".join(reference_findings(row))) is bool(is_its_article)


async def test_the_publication_is_looked_up_by_every_linked_doi() -> None:
    links = [{"id-type": "doi", "id": doi} for doi in ("10.1234/none", "10.1234/other")]
    publication = ARTICLE | {"pmid": "5", "title": "Another title.", "doi": "10.1234/other"}
    crossref = _Crossref(PREPRINT | {"relation": {"is-preprint-of": links}})
    row, _ = await _check(
        PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255"), crossref, *_retracted_article(), publication
    )
    assert (row["matched_article"]["pmid"], row["preprint"]["published_as"]) == ("5", "10.1234/other")
    assert reference_verdict(row) == "OK" and "article_integrity" not in row["preprint"]


async def test_the_preprint_that_crossref_lists_on_another_server_is_named() -> None:
    row, _ = await _check(PREPRINT_TEXT.format("medRxiv. 2018."), _Crossref(PREPRINT, ARTICLE_WORK), ARTICLE)
    reason = "it cites a preprint, and the one of this article that Crossref lists is on bioRxiv"
    assert (reference_verdict(row), row["corrections_withheld_reason"]) == ("UNSURE", reason)


@pytest.mark.parametrize(
    ("place", "finding"),
    [
        (
            "bioRxiv. 2018. doi:10.1101/303255",
            "cites the preprint, bioRxiv 2018 (Crossref); PMID 30395178, Bioinformatics 2019, has a similar title: ",
        ),
        ("bioRxiv. 2018.", "PMID 30395178, Bioinformatics 2019, is a journal article of a similar title"),
    ],
)
async def test_an_article_that_was_renamed_does_not_have_the_same_title(place: str, finding: str) -> None:
    title = SHRINKAGE.replace("removing the noise and preserving", "removing noise while preserving")
    unlinked = {key: value for key, value in PREPRINT.items() if key != "relation"}
    row, _ = await _check(PREPRINT_TEXT.format(place), _Crossref(unlinked), ARTICLE | {"title": f"{title}."})
    texts = reference_findings(row)
    assert finding in [text.partition('"')[0] for text in texts] and title in " ".join(texts)


ON_SERVER: dict[str, Any] = ARTICLE | {
    "pmid": "30000001",
    "journal": "medRxiv : the preprint server for health sciences",
    "journal_abbrev": "medRxiv",
    "year": "2020",
    "volume": "",
    "issue": "",
    "pages": "",
    "doi": "10.1101/2020.04.15.20067157",
    "epub_date": "",
}


@pytest.mark.parametrize(
    ("place", "wrong"),
    [
        ("Preprint at medRxiv https://doi.org/10.1101/2020.04.15.20067157 (2020).", []),
        ("Preprint at https://doi.org/10.1101/2020.04.15.20067157 (2020).", []),
        ("medRxiv. Preprint posted online April 17, 2020. doi:10.1101/2020.04.15.20067157", []),
        ("Preprint at bioRxiv https://doi.org/10.1101/2020.04.15.20067157 (2020).", ["journal"]),
        ("JMIR Preprints. 2020. doi:10.1101/2020.04.15.20067157", ["journal"]),
    ],
)
async def test_the_way_of_naming_a_server_is_no_wrong_journal(place: str, wrong: list[str]) -> None:
    row, _ = await _check(PREPRINT_TEXT.format(place), _Crossref(), ON_SERVER)
    assert (reference_verdict(row), wrong_fields(row)) == ("FIX" if wrong else "OK", wrong)
    assert "text_not_read" not in row


async def test_the_words_in_front_of_a_server_are_no_part_of_a_title_that_has_a_period() -> None:
    title = "Linguistic Relativity and Structural Multiplicity: English vs. Japanese"
    text = f"Zhu, A. {title}. Preprint at SSRN https://doi.org/10.2139/ssrn.6068568 (2018)."
    row, _ = await _check(text, _Crossref(_on("10.2139/ssrn.6068568", title=[title])), ARTICLE | {"title": title})
    assert (reference_verdict(row), wrong_fields(row)) == ("OK", [])


async def test_a_preprint_named_beside_a_journal_is_not_what_is_cited() -> None:
    entry = PREPRINT_TEXT.format("Viruses. 2020;14(3):5. Preprint: medRxiv 10.1101/2020.04.15.20067157")
    row, _ = await _check(entry, _Crossref(), ON_SERVER)
    assert reference_verdict(row) == "UNSURE"
    assert row["comparison"]["journal"] is not True


def _on(doi: str, **fields: Any) -> dict[str, Any]:
    """The preprint on a server that Crossref gives no institution for."""
    return {key: value for key, value in PREPRINT.items() if key != "institution"} | {"DOI": doi} | fields


@pytest.mark.parametrize(
    ("place", "work", "server"),
    [
        ("SSRN. 2018. doi:10.2139/ssrn.5276076", _on("10.2139/ssrn.5276076", **{"group-title": "SSRN"}), "SSRN"),
        ("SSRN Electronic Journal. 2018. doi:10.2139/ssrn.5276076", _on("10.2139/ssrn.5276076"), "SSRN"),
        (
            "PsyArXiv. 2018. doi:10.31234/osf.io/ab",
            _on("10.31234/osf.io/ab", **{"group-title": "PsyArXiv"}),
            "PsyArXiv",
        ),
        (
            "Preprints 2018, 2018050060. doi:10.20944/preprints201805.0060.v1",
            _on("10.20944/preprints201805.0060.v1", **{"group-title": "Engineering"}),
            "Preprints.org",
        ),
        (
            "Preprint at Preprints.org https://doi.org/10.20944/preprints201805.0060.v1 (2018).",
            _on("10.20944/preprints201805.0060.v1"),
            "Preprints.org",
        ),
        (
            "Research Square 2018:rs.3.rs-784784/v1. doi: 10.21203/rs.3.rs-784784/v1",
            _on("10.21203/rs.3.rs-784784/v1"),
            "Research Square",
        ),
        # No known server is named, and Crossref says that the DOI is that of a preprint.
        ("Authorea. 2018 Jul 29. doi:10.22541/au.17/v1", _on("10.22541/au.17/v1"), "Authorea"),
        ("Authorea Preprints. 2018. doi:10.22541/au.17/v1", _on("10.22541/au.17/v1"), "Authorea"),
        ("Qeios. 2018. doi:10.32388/AB", _on("10.32388/ab", institution=[{"name": "Qeios"}]), "Qeios"),
        # Crossref ends the title of the publisher's own preprints with the note.
        *(
            (place, _on("10.2196/preprints.58058", title=[f"{SHRINKAGE} (Preprint)"]), "JMIR Preprints")
            for place in (
                "JMIR Preprints. 2018. doi:10.2196/preprints.58058",
                "(Preprint). JMIR Preprints. 2018. doi:10.2196/preprints.58058",
                "JMIR Preprints. 04/03/2018:58058. DOI: 10.2196/preprints.58058",
                "Preprint at https://doi.org/10.2196/preprints.58058 (2018).",
            )
        ),
    ],
)
async def test_a_right_citation_is_right_on_every_server(place: str, work: dict[str, Any], server: str) -> None:
    text = PREPRINT_TEXT.format(place).replace(". (Preprint)", " (Preprint)")
    row, _ = await _check(text, _Crossref(work), ARTICLE)
    lead = f"cites the preprint, {server} 2018 (Crossref), published as PMID 30395178, Bioinformatics 2019"
    assert (reference_verdict(row), reference_findings(row)) == ("OK", [lead])


@pytest.mark.parametrize(
    ("doi", "place"),
    [
        ("10.31219/osf.io/ab", "OSF Preprints. 2018."),
        ("10.22541/essoar.17/v1", "Authorea. Preprint posted online July 31, 2018."),
    ],
)
async def test_a_server_that_crossref_does_not_name_is_left_out_and_said_to_be_unchecked(doi: str, place: str) -> None:
    row, _ = await _check(PREPRINT_TEXT.format(f"{place} doi:{doi}"), _Crossref(_on(doi)), ARTICLE)
    assert reference_verdict(row) == "OK"
    assert reference_findings(row) == [
        "cites the preprint, 2018 (Crossref), published as PMID 30395178, Bioinformatics 2019",
        "not checked: journal (none in Crossref)",
    ]


@pytest.mark.parametrize(
    ("place", "work", "wrong"),
    [
        ("SSRN. 2017. doi:10.2139/ssrn.5276076", _on("10.2139/ssrn.5276076"), ["year"]),
        ("ChemRxiv. 2018. doi:10.2139/ssrn.5276076", _on("10.2139/ssrn.5276076"), ["journal"]),
        # The DOI of a preprint does not make a preprint of an article in a journal.
        ("Nature. 2019. doi:10.22541/au.17/v1", _on("10.22541/au.17/v1"), ["journal", "doi"]),
        ("Nature. 2019. doi:10.1234/x", _on("10.1234/x", type="journal-article", subtype=None), ["journal", "doi"]),
        ("Authorea. 2019. doi:10.22541/au.17/v1", _on("10.22541/au.17/v1", title=["Else"]), ["journal", "doi"]),
    ],
)
async def test_what_is_wrong_on_such_a_server_stays_wrong(place: str, work: dict[str, Any], wrong: list[str]) -> None:
    row, _ = await _check(PREPRINT_TEXT.format(place), _Crossref(work), ARTICLE)
    assert (reference_verdict(row), wrong_fields(row)) == ("FIX", wrong)


async def test_the_type_of_a_cited_doi_that_crossref_did_not_answer_for_is_open() -> None:
    crossref = _Crossref(down=True)
    row, report = await _check(PREPRINT_TEXT.format("Authorea. 2018. doi:10.22541/au.17/v1"), crossref, ARTICLE)
    assert "not checked whether the cited DOI is that of a preprint: Crossref did not answer" in reference_findings(row)
    assert report["degraded_sources"]


@pytest.mark.parametrize(
    ("records", "published"),
    [
        # Published under another title, which no search for the preprint's finds.
        ([ARTICLE | {"title": "Shrunken estimates of fold change."}], "PMID 30395178, Bioinformatics 2019"),
        ([], "doi 10.1093/bioinformatics/bty895"),
    ],
)
async def test_a_preprint_that_is_not_found_leads_to_its_article(records: list[dict[str, Any]], published: str) -> None:
    row, _ = await _check(PREPRINT_TEXT.format("bioRxiv. 2018. doi:10.1101/303255"), _Crossref(PREPRINT), *records)
    assert reference_verdict(row) == "NOT_FOUND"
    assert any(finding.endswith(f", published as {published}") for finding in reference_findings(row))


@pytest.mark.parametrize("version", ["", "v1", "v2.full", "v3.full.pdf"])
def test_the_version_of_a_preprint_is_no_part_of_its_doi(version: str) -> None:
    parsed = parse_reference_text(
        PREPRINT_TEXT.format(f"bioRxiv. 2018. https://doi.org/10.1101/303255{version}"), index=1
    )
    assert parsed.doi == "10.1101/303255"


# --- trial registrations -------------------------------------------------------------------------


async def test_a_trial_registration_is_pointed_to_the_registry() -> None:
    text = (
        "National Heart, Lung, and Blood Institute. Prevention of Events with Angiotensin Converting Enzyme "
        "Inhibition (PEACE). ClinicalTrials.gov identifier: NCT00000558. Registered 1999."
    )
    row, _ = await _check(text, _Crossref(), ARTICLE)
    assert reference_verdict(row) == "NOT_FOUND"
    hint = "names a trial registration, which is no article: pubmed-search trials NCT00000558"
    assert reference_findings(row).count(hint) == 1


# --- the last version ----------------------------------------------------------------------------


def _version(pmid: int, newer: int | None) -> dict[str, Any]:
    links = [{"ref_type": "UpdateIn", "pmid": str(newer)}] if newer else []
    return {"pmid": str(pmid), "title": f"Review {pmid}.", "year": str(2000 + pmid), "comments_corrections": links}


async def _newest(records: list[dict[str, Any]], *, fail_after: int = 99) -> tuple[dict[str, Any], int]:
    calls = 0

    async def fetch(pmids: list[str]) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls > fail_after:
            raise ConnectionError
        return [record for record in records if record["pmid"] in pmids]

    notice = {"status": "updated", "version": "newer_version", "pmid": "2", "source": "pubmed"}
    report = {"status": "updated", "notices": [notice]}
    await add_notice_titles([report], fetch)
    return report, calls


async def test_the_last_version_is_named_not_the_next_one() -> None:
    report, calls = await _newest([_version(2, 3), _version(3, 4), _version(4, None)])
    assert 'latest version 4 2004 "Review 4."' in integrity_text(report) and calls == 3
    # The next one stays in the data.
    assert report["notices"][0]["pmid"] == "2"


async def test_every_branch_of_the_versions_is_followed() -> None:
    # 26130372 names two newer versions, and the one of the lower number has the last one.
    branching = _version(2, 3)
    branching["comments_corrections"] += _version(2, 4)["comments_corrections"]
    records = [branching, _version(3, 9), _version(4, None), _version(9, None)]
    report, _ = await _newest(records)
    assert 'latest version 9 2009 "Review 9."' in integrity_text(report)
    # Two of one year: neither is known to be the last.
    report, _ = await _newest([*records[:3], _version(9, None) | {"year": "2004"}])
    assert 'newer version 2 2002 "Review 2."' in integrity_text(report) and "latest" not in integrity_text(report)
    report, _ = await _newest(records[:3])
    assert "newer version 9 (not looked up: there may be a later one)" in integrity_text(report)


async def test_one_newer_version_reads_as_before() -> None:
    report, calls = await _newest([_version(2, None)])
    assert 'newer version 2 2002 "Review 2."' in integrity_text(report) and calls == 1


@pytest.mark.parametrize(
    ("records", "fail_after", "last"),
    [
        ([_version(2, 3), _version(3, 4)], 1, "3"),
        ([_version(2, 3)], 99, "3"),
        ([_version(number, number + 1) for number in range(2, 40)], 99, "13"),
    ],
    ids=["the lookup fails", "no record", "too many versions"],
)
async def test_an_unread_version_is_not_called_the_last(
    records: list[dict[str, Any]], fail_after: int, last: str
) -> None:
    report, calls = await _newest(records, fail_after=fail_after)
    text = integrity_text(report)
    assert f"newer version {last} (not looked up: there may be a later one)" in text and "latest" not in text
    assert calls <= 11


async def test_a_newer_version_that_was_not_read_may_have_a_later_one() -> None:
    for records, fail_after in (([_version(2, 3)], 0), ([], 99)):
        report, _ = await _newest(records, fail_after=fail_after)
        assert report["notices"][0]["latest_version"] == {"pmid": "2", "not_looked_up": True}
        report["notices"][0]["citation"] = "Review J. 2002."
        text = "updated: newer version 2 Review J. 2002. (not looked up: there may be a later one)"
        assert integrity_text(report) == text


async def test_a_newer_version_without_time_to_read_it_is_not_called_the_last(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakePubMed([SODIUM | {"comments_corrections": [{"ref_type": "UpdateIn", "pmid": "2", "ref_source": "J"}]}])
    fetch = fake.fetch_details

    async def fetch_details(ids: list[str]) -> list[dict[str, Any]]:
        await asyncio.sleep(30 if ids == ["2"] else 0)
        return await fetch(ids)

    monkeypatch.setattr(fake, "fetch_details", fetch_details)
    service = ReferenceVerificationService(fake, total_timeout_seconds=0.5)
    row = await service.verify_reference(SODIUM_TEXT.format("2010;34(3)"), index=1)
    assert "updated: newer version 2 J (not looked up: there may be a later one)" in reference_findings(row)


async def test_versions_that_name_each_other_end() -> None:
    report, calls = await _newest([_version(2, 3), _version(3, 2)])
    assert "latest version 3" in integrity_text(report) and calls == 2


# --- the closing line ----------------------------------------------------------------------------


def _row(status: str, notice: str, **extra: Any) -> dict[str, Any]:
    kinds = {"updated": {"version": "newer_version"}}
    notices = [{"status": notice, "pmid": "2", "source": "pubmed"} | kinds.get(notice, {})] if notice else []
    return {
        "status": status,
        "matched_article": {"pmid": "1"},
        "corrections": extra.get("corrections"),
        "integrity": {"status": notice or "none", "notices": notices},
    }


async def test_the_closing_line_counts_newer_versions_and_errata_of_rows_to_fix() -> None:
    fake = FakePubMed(
        [SODIUM | {"comments_corrections": [{"ref_type": "ErratumIn", "pmid": "2", "ref_source": "World J Surg"}]}]
    )
    report = await ReferenceVerificationService(fake).verify_references([SODIUM_TEXT.format("2010;43(3)")])
    row = report["results"][0]
    assert reference_verdict(row) == "FIX"
    assert any("1 " in remark and "erratum" in remark for remark in summary_remarks([row]))
    assert summary_remarks([_row("verified", "updated")]) == ["1 have a newer version"]
    assert summary_remarks([_row("verified", "")]) == []
