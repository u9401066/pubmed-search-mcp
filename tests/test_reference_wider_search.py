"""References whose record PubMed has under another title, page or journal, and what "not found" says.

The records are cut from PubMed (``reference_styles/reference_lookup.xml``), the works from Crossref.
"""

from __future__ import annotations

import asyncio
import io
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pubmed_search.application.integrity_report import add_notice_titles, integrity_text
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.chapters import read_chapter
from pubmed_search.application.reference_verification.findings import (
    _SEARCHED_BY,
    reference_findings,
    reference_verdict,
)
from pubmed_search.application.reference_verification.locators import Locator, read_place
from pubmed_search.application.reference_verification.matching import build_comparison, is_same_book
from pubmed_search.application.reference_verification.parsing import as_article, as_chapter, parse_reference_text
from pubmed_search.application.reference_verification.queries import author_clause_query
from pubmed_search.application.reference_verification.readings import read_against
from pubmed_search.application.reference_verification.service import _STRATEGY_LABELS, _ResolutionOutcome
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.infrastructure.ncbi.base import Entrez
from pubmed_search.infrastructure.ncbi.search import SearchMixin
from pubmed_search.infrastructure.sources.crossref import CrossRefClient
from tests.test_reference_verification_corrections import FakePubMed

XML = Path(__file__).parent / "fixtures" / "reference_styles" / "reference_lookup.xml"
RECORDS = [
    SearchMixin()._parse_pubmed_article(article)
    for article in Entrez.read(io.BytesIO(XML.read_bytes()))["PubmedArticle"]
]
CARBETOCIN = (
    "Carrillo-Gaucín S, Torres-Gómez LG. Carbetocina y oxitocina: prevención de hemorragia posparto en pacientes "
    "con factores de riesgo para atonía uterina. {journal}. 2016;54 Suppl 3:S284-90."
)
SEVERE = (
    "Álvarez-Silvares E, García-Lavandeira S, Rubio-Cid P. Factores de riesgo de la evolución de la hemorragia "
    "posparto a hemorragia posparto severa: estudio de casos y controles. Ginecol Obstet Mex. {year};83(7):437-46."
)
NIFEDIPINE = (
    "Le Ray C, Maillard F, Carbonne B, et al. Utilisation de la nifédipine et de la nicardipine dans le traitement "
    "de la menace d'accouchement prématurée: données observationnelles en population. "
    "J Gynecol Obstet Biol Reprod (Paris). {year};39(6):490-7."
)
INDUCTION = (
    "Pretscher J, Weiss C, Dammer U, et al. Geburtseinleitung bei Erstgebärenden ab errechnetem Termin in einem "
    "Niedrigrisiko-Kollektiv. Z Geburtshilfe Neonatol. {year};223(1):33-39."
)
MAGPIE = (
    "Magpie Trial Follow-Up Study Collaborative Group. The Magpie Trial: a randomised trial comparing magnesium "
    "sulphate with placebo for pre-eclampsia. Outcome for {whom}. BJOG. 2007;114(3):{pages}."
)
ATOSIBAN = (
    "Worldwide Atosiban versus Beta-agonists Study Group. Effectiveness and safety of the oxytocin antagonist "
    "atosiban versus beta-adrenergic agonists in the treatment of preterm labour. BJOG. {year};108(2):133-42."
)
HARVEY = (
    "Harvey NC, Dennison EM, Cooper C. The Epidemiology of Osteoporotic Fractures. In: Bilezikian JP, ed. Primer on "
    "the Metabolic Bone Diseases and Disorders of Mineral Metabolism. 9th ed. Hoboken, NJ: Wiley; {year}. pp. {pages}."
)
CHAPTER_WORK: dict[str, Any] = {
    "DOI": "10.1002/9781119266594.ch50",
    "type": "other",
    "title": ["The Epidemiology of Osteoporotic Fractures"],
    "container-title": ["Primer on the Metabolic Bone Diseases and Disorders of Mineral Metabolism"],
    "page": "398-404",
    "published": {"date-parts": [[2018, 9, 28]]},
    "issued": {"date-parts": [[2018, 9, 28]]},
    "author": [
        {"given": "Nicholas C.", "family": "Harvey", "sequence": "first"},
        {"given": "Elizabeth M.", "family": "Curtis", "sequence": "additional"},
        {"given": "Elaine M.", "family": "Dennison", "sequence": "additional"},
        {"given": "Cyrus", "family": "Cooper", "sequence": "additional"},
    ],
}


class Crossref:
    """A Crossref whose every search finds the same works."""

    def __init__(self, *works: dict[str, Any], of_doi: dict[str, Any] | None = None) -> None:
        self.works = works
        self.of_doi = of_doi
        self.searches: list[dict[str, str]] = []

    async def get_work(self, doi: str) -> dict[str, Any] | None:
        return self.of_doi

    async def search_by_title(self, title: str, limit: int = 5, **fields: str) -> list[dict[str, Any]]:
        self.searches.append({"title": title, **fields})
        return list(self.works[:limit])


async def _check(
    text: str, crossref: Crossref | None = None, records: list[dict[str, Any]] = RECORDS
) -> dict[str, Any]:
    service = ReferenceVerificationService(FakePubMed(records), crossref=crossref or Crossref())
    return await service.verify_reference(text, index=1)


def _fields(row: dict[str, Any]) -> list[str]:
    return [item["field"] for item in row["corrections"]]


@pytest.mark.parametrize(
    ("text", "right", "wrong", "pmid"),
    [
        (SEVERE, "2015", "2012", "26422915"),
        (NIFEDIPINE, "2010", "2013", "20627613"),
        (INDUCTION, "2019", "2016", "30184554"),
    ],
)
async def test_a_paper_is_checked_by_the_title_in_its_own_language(
    text: str, right: str, wrong: str, pmid: str
) -> None:
    row = await _check(text.format(year=right))
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("OK", pmid), reference_findings(row)
    row = await _check(text.format(year=wrong))
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("FIX", pmid), reference_findings(row)
    assert _fields(row) == ["year"]


async def test_a_paper_is_found_by_its_original_title_under_a_wrong_journal() -> None:
    row = await _check(CARBETOCIN.format(journal="Ginecol Obstet Mex"))
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("FIX", "27855051")
    assert _fields(row) == ["journal"]


async def test_volume_page_and_year_find_a_paper_that_title_and_journal_do_not() -> None:
    """The words of the title are not in the index of either tag, as those of a paper in Russian are not."""
    unindexed = next(record for record in RECORDS if record["pmid"] == "27855051")
    pubmed = FakePubMed([unindexed])
    has = pubmed._has
    pubmed._has = lambda token, record: token["tag"] not in {"ti", "tt"} and has(token, record)  # type: ignore[method-assign]
    text = CARBETOCIN.format(journal="Ginecol Obstet Mex").replace(
        "Carrillo-Gaucín S, Torres-Gómez LG", "Carrilo-Gaucín S"
    )
    row = await ReferenceVerificationService(pubmed).verify_reference(text, index=1)
    assert row["matched_article"]["pmid"] == "27855051"
    assert "place_search" in row["attempted_strategies"]


async def test_a_wrong_original_title_is_still_no_match() -> None:
    text = SEVERE.format(year="2015").replace("Factores de riesgo", "Tratamiento con ácido tranexámico")
    row = await _check(text)
    assert reference_verdict(row) != "OK"
    assert "title" not in row["matched_fields"]


async def test_the_paper_with_the_cited_title_is_not_the_one_on_the_cited_page() -> None:
    """17166221 stands at page 289 and reports the children; the women are in 17166220, page 300."""
    row = await _check(MAGPIE.format(whom="women at 2 years", pages="289-99"))
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("FIX", "17166220"), reference_findings(row)
    assert _fields(row) == ["first_page", "last_page"]
    assert row["at_cited_place"]["pmid"] == "17166221"
    assert any('PMID 17166221 "The Magpie Trial' in part for part in reference_findings(row))
    for whom, pages, pmid in (
        ("women at 2 years", "300-9", "17166220"),
        ("children at 18 months", "289-99", "17166221"),
    ):
        row = await _check(MAGPIE.format(whom=whom, pages=pages))
        assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("OK", pmid), reference_findings(row)
        assert "at_cited_place" not in row


async def test_a_year_that_the_parser_left_in_the_title_does_not_hide_the_companion() -> None:
    """``Kim JS. 2014 Title.`` was searched for as a title that starts with 2014."""
    place = {"authors": ["Kim JS"], "authors_full": [{"last_name": "Kim", "initials": "JS"}], "original_title": ""}
    place |= {"journal": "Journal of nanoscience and nanotechnology", "journal_abbrev": "J Nanosci Nanotechnol"}
    place |= {"year": "2014", "volume": "14", "issue": "10"}
    first = "Application of nonlocal models to nano beams. Part I: Axial length scale effect."
    second = "Application of nonlocal models to nano beams. Part II: Thickness length scale effect."
    records = [
        RECORDS[0] | place | {"pmid": "25942831", "title": first, "pages": "7592-6"},
        RECORDS[0] | place | {"pmid": "25942832", "title": second, "pages": "7597-602"},
    ]
    row = await _check(f"Kim JS. 2014 {second} J. Nanosci. Nanotechnol. 14, 7592–7596.", records=records)
    assert (row["matched_article"]["pmid"], _fields(row)) == ("25942832", ["first_page", "last_page"])


async def test_a_title_no_companion_has_keeps_the_paper_at_the_cited_page() -> None:
    row = await _check(MAGPIE.format(whom="infants at 2 years", pages="289-99"))
    assert row["matched_article"]["pmid"] == "17166221"
    assert reference_verdict(row) != "OK" and "at_cited_place" not in row


async def test_identifier_and_page_against_the_title_leave_the_paper_open() -> None:
    row = await _check(MAGPIE.format(whom="women at 2 years", pages="289-99") + " PMID: 17166221.")
    assert (reference_verdict(row), row["corrections"]) == ("UNSURE", [])
    assert "PMID 17166220" in row["corrections_withheld_reason"]


async def test_the_group_behind_pubmeds_title_is_no_part_of_it() -> None:
    row = await _check(ATOSIBAN.format(year="2001"))
    assert reference_verdict(row) == "OK", reference_findings(row)
    assert row["title_group"]["only_in"] == "pubmed"
    assert any("Worldwide Atosiban" in part for part in reference_findings(row))
    assert _fields(await _check(ATOSIBAN.format(year="1997"))) == ["year"]


# --- chapters -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        HARVEY.format(year="2018", pages="398-404"),
        "Harvey NC, Curtis EM, Dennison EM, Cooper C. The Epidemiology of Osteoporotic Fractures. In Primer on the "
        "Metabolic Bone Diseases and Disorders of Mineral Metabolism, 9th edn, pp. 398-404. 2018.",
    ],
)
async def test_a_chapter_is_looked_up_with_its_book(text: str) -> None:
    crossref = Crossref(CHAPTER_WORK)
    row = await _check(text, crossref)
    book = "Primer on the Metabolic Bone Diseases and Disorders of Mineral Metabolism"
    # Without "In:" the title is looked up as that of an article, and the work shows that it is a chapter.
    named = {"book": book, "year": "2018"} if "In:" in text else {}
    assert crossref.searches == [{"title": "The Epidemiology of Osteoporotic Fractures", "author": "Harvey"} | named]
    assert row["parsed_reference"]["book" if named else "possible_book"] == book
    assert (reference_verdict(row), row["crossref"]["status"]) == ("NOT_FOUND", "found")
    assert row["crossref"]["work"]["doi"] == "10.1002/9781119266594.ch50"
    detail = " | ".join(reference_findings(row))
    assert ("a chapter of a book" in detail) == bool(named) and "Crossref has it" in detail
    assert "does not tell which" not in detail


@pytest.mark.parametrize(("year", "pages"), [("2013", "398-404"), ("2018", "211-219")])
async def test_a_work_of_another_edition_or_page_is_not_offered_as_the_cited_one(year: str, pages: str) -> None:
    row = await _check(HARVEY.format(year=year, pages=pages), Crossref(CHAPTER_WORK))
    assert row["crossref"]["status"] == "similar"
    assert row["integrity"]["status"] == "not_checked"
    detail = " | ".join(reference_findings(row))
    assert "Crossref has it" not in detail and "a similar work, which differs" in detail


def test_the_in_of_a_title_or_a_journal_starts_no_book() -> None:
    for text in (MAGPIE.format(whom="women at 2 years", pages="300-9"), CARBETOCIN.format(journal="In Vivo"), SEVERE):
        assert read_chapter(text) is None


async def test_crossref_is_asked_for_the_book_around_the_year() -> None:
    client = CrossRefClient(email="benchmark@example.invalid")
    urls: list[str] = []

    async def request(url: str, **_: Any) -> dict[str, Any]:
        urls.append(url)
        return {"items": []}

    client._make_request = request  # type: ignore[method-assign, assignment]
    await client.search_by_title("Hip fracture", author="Harvey", book="Primer", year="2018")
    await client.search_by_title("Hip fracture")
    assert "query.bibliographic=Hip+fracture+Primer" in urls[0] and "query.title" not in urls[0]
    assert "from-pub-date%3A2017%2Cuntil-pub-date%3A2019" in urls[0]
    assert "query.title=Hip+fracture" in urls[1] and "filter" not in urls[1]


# --- not found ----------------------------------------------------------------------------------------


async def test_not_found_names_the_closest_records_and_what_was_searched() -> None:
    text = "Marlowe TK. Carbetocin and oxytocin for uterine atony after hepatic lobectomy. Anesthesiology. 2014;121(3):512-20."
    row = await _check(text)
    assert reference_verdict(row) == "NOT_FOUND"
    assert row["closest_records"][0] | {"title": ""} == {
        "pmid": "27855051",
        "year": "2016",
        "first_author": "Carrillo-Gaucín",
        "title": "",
        "agrees_on": [],
        "title_words": "4 of 6",
    }
    detail = " | ".join(reference_findings(row))
    assert 'PMID 27855051 Carrillo-Gaucín 2016 "[Carbetocin and oxytocin' in detail
    assert "not confirmed as the cited work" in detail and "searched by place, title words" in detail


async def test_a_broader_search_that_fails_is_no_absence() -> None:
    pubmed = FakePubMed(RECORDS)
    pubmed.fail_queries = ("2013:2015[dp]",)
    text = "Marlowe TK. Zeta-lactone inhalation for ileus. Anesthesiology. 2014;121(3):512-20."
    row = await ReferenceVerificationService(pubmed, crossref=Crossref()).verify_reference(text, index=1)
    assert "broad_search" not in row["attempted_strategies"]
    assert [item["source"] for item in row["source_warnings"]] == ["PubMed broader search"]


def test_every_search_has_a_name_in_the_findings() -> None:
    assert _SEARCHED_BY.keys() == _STRATEGY_LABELS.keys()


# --- notices ------------------------------------------------------------------------------------------


async def test_a_notice_says_since_when_pubmed_has_it() -> None:
    report = {"status": "retracted", "notices": [{"status": "retracted", "source": "pubmed", "pmid": "20137807"}]}
    await add_notice_titles([report], FakePubMed(RECORDS).fetch_details)
    assert integrity_text(report).endswith("(in PubMed since 2010-02-09)")


def test_the_row_of_a_record_is_json() -> None:
    assert json.loads(json.dumps(RECORDS[0]))["original_title"].startswith("Carbetocina y oxitocina")


async def test_a_paper_with_the_title_of_a_chapter_is_not_the_chapter() -> None:
    """32515917 is "Osteoporosis in Men" by the same author in Endotext, another book."""
    endotext = RECORDS[0] | {
        "pmid": "32515917",
        "title": "Osteoporosis in Men.",
        "original_title": "",
        "authors": ["Adler RA"],
        "authors_full": [{"last_name": "Adler", "fore_name": "Robert A", "initials": "RA"}],
        "journal": "Endotext",
        "journal_abbrev": "Endotext",
        "year": "2000",
        "volume": "",
        "pages": "",
    }
    text = (
        "Adler RA. Osteoporosis in Men. In: Bilezikian JP, editors. {book}. 2nd ed. New York: Humana Press; {year}. "
        "p. 545-557."
    )
    row = await _check(text.format(book="Osteoporosis", year="2010"), records=[endotext])
    assert reference_verdict(row) == "NOT_FOUND", reference_findings(row)
    row = await _check(text.format(book="Endotext", year="2000"), records=[endotext])
    assert row["matched_article"]["pmid"] == "32515917"


def _found(**fields: Any) -> dict[str, Any]:
    names = fields.pop("names")
    people = [{"last_name": name.rsplit(" ", 1)[0], "initials": name.rsplit(" ", 1)[1]} for name in names]
    return RECORDS[0] | {"original_title": "", "issue": "", "authors": names, "authors_full": people} | fields


ADV_EXP_MED_BIOL = {
    "journal": "Advances in experimental medicine and biology",
    "journal_abbrev": "Adv Exp Med Biol",
}
GENE_REVIEWS = {"journal": "GeneReviews", "journal_abbrev": "GeneReviews"}
EVEREST = _found(
    pmid="27343114",
    title="Everest Physiology Pre-2008.",
    names=["West JB"],
    **ADV_EXP_MED_BIOL,
    year="2016",
    volume="903",
    pages="457-63",
    doi="10.1007/978-1-4899-7678-9_30",
)
AMAUROSIS = _found(
    pmid="30578499",
    title="Leber Congenital Amaurosis.",
    names=["Tsang SH", "Sharma T"],
    **ADV_EXP_MED_BIOL,
    year="2018",
    volume="1085",
    pages="131-137",
    doi="10.1007/978-3-319-95046-4_26",
)
SARCOIDOSIS = _found(
    pmid="19892676",
    title="Airway involvement in sarcoidosis.",
    names=["Polychronopoulos VS", "Prakash UBS"],
    journal="Chest",
    journal_abbrev="Chest",
    year="2009",
    volume="136",
    issue="5",
    pages="1371-1380",
    doi="10.1378/chest.08-2569",
)
HYPOXIA = {
    "type": "book-chapter",
    "container-title": ["Advances in Experimental Medicine and Biology", "Hypoxia"],
}
RETINAL = {
    "type": "book-chapter",
    "container-title": ["Advances in Experimental Medicine and Biology", "Atlas of Inherited Retinal Diseases"],
}
IN_CHEST = {"type": "journal-article", "container-title": ["Chest"]}
IN_HYPOXIA = (
    "West JB. Everest Physiology Pre-2008. In: Roach RC, Hackett PH, Wagner PD, eds. Hypoxia: Translation in "
    "Progress. New York: Springer; {year}. p. {pages}."
)
IN_ATLAS = {
    "vancouver": "Tsang SH, Sharma T. Leber Congenital Amaurosis. In: Rossi M, Olsen P, editors. {book}. New York: "
    "Springer; 2018. p. 131-137. (Advances in Experimental Medicine and Biology; vol. {volume}).",
    "ama": "Tsang SH, Sharma T. Leber Congenital Amaurosis. In: Rossi M, Olsen P, eds. {book}. Vol {volume}. "
    "Springer; 2018:131-137.",
    "apa": "Tsang, S. H., Sharma, T. (2018). Leber Congenital Amaurosis. In M. Rossi & P. Olsen (Eds.), {book} "
    "(Vol. {volume}, pp. 131-137). Springer.",
    "springer": "Tsang SH, Sharma T (2018) Leber Congenital Amaurosis. In: Rossi M, Olsen P (eds) {book}. Advances in "
    "Experimental Medicine and Biology, vol {volume}. Springer, New York, pp 131-137",
}
INVENTED_BOOK = "Handbook of Comparative Veterinary Practice"


async def test_a_chapter_that_pubmed_has_under_the_series_of_its_book_is_found() -> None:
    crossref = Crossref(of_doi=HYPOXIA)
    row = await _check(IN_HYPOXIA.format(year="2016", pages="457-463"), crossref, [EVEREST])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("OK", "27343114"), reference_findings(row)
    assert "Crossref has the book; PubMed names the series, Adv Exp Med Biol" in reference_findings(row)
    row = await _check(IN_HYPOXIA.format(year="2012", pages="457-463"), crossref, [EVEREST])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["year"]), reference_findings(row)
    row = await _check(IN_HYPOXIA.format(year="2016", pages="211-217"), crossref, [EVEREST])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_page", "last_page"]), reference_findings(row)


@pytest.mark.parametrize("style", IN_ATLAS)
async def test_the_volume_of_a_series_speaks_for_the_chapter(style: str) -> None:
    text, crossref = IN_ATLAS[style], Crossref(of_doi=RETINAL)
    right = text.format(book="Atlas of Inherited Retinal Diseases", volume="1085")
    row = await _check(right, crossref, [AMAUROSIS])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("OK", "30578499"), reference_findings(row)
    assert "volume" in row["matched_fields"]
    row = await _check(right.replace("1085", "1058"), crossref, [AMAUROSIS])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["volume"]), reference_findings(row)
    row = await _check(text.format(book=INVENTED_BOOK, volume="1085"), crossref, [AMAUROSIS])
    assert reference_verdict(row) == "FIX"
    assert row["corrections"] == [
        {"field": "book", "cited": INVENTED_BOOK, "crossref": "Atlas of Inherited Retinal Diseases"}
    ]
    assert f"book {INVENTED_BOOK} -> Atlas of Inherited Retinal Diseases (Crossref)" in reference_findings(row)


async def test_an_article_cited_as_a_chapter_has_a_wrong_journal() -> None:
    text = (
        "Polychronopoulos VS, Prakash UBS. Airway involvement in sarcoidosis. In: Marchetti L, editor. "
        f"{INVENTED_BOOK}. London: Academic Press; 2009. p. {{pages}}."
    )
    row = await _check(text.format(pages="1371-1380"), Crossref(of_doi=IN_CHEST), [SARCOIDOSIS])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["journal"]), reference_findings(row)
    assert "series" not in " | ".join(reference_findings(row))
    # The same authors may have written a chapter of that title too, so nothing is called wrong.
    row = await _check(text.format(pages="12-31"), Crossref(of_doi=IN_CHEST), [SARCOIDOSIS])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "19892676")
    assert "neither page nor volume says that this is the cited chapter" in " | ".join(reference_findings(row))
    # In another year it is another work.
    row = await _check(text.format(pages="12-31").replace("2009", "2001"), Crossref(of_doi=IN_CHEST), [SARCOIDOSIS])
    assert reference_verdict(row) == "NOT_FOUND"


@pytest.mark.parametrize("style", IN_ATLAS)
async def test_a_chapter_with_a_wrong_first_author_is_known_by_its_book(style: str) -> None:
    text = IN_ATLAS[style].format(book="{book}", volume="1085").replace("Tsang", "Kowalczuk").replace("S. H.", "Z. Q.")
    right = text.format(book="Atlas of Inherited Retinal Diseases")
    row = await _check(right, Crossref(of_doi=RETINAL), [AMAUROSIS])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_author"]), reference_findings(row)
    # Many books have a chapter of the same title: without the cited book it stays unknown.
    for book, crossref in (
        (INVENTED_BOOK, Crossref(of_doi=RETINAL)),
        ("Atlas of Inherited Retinal Diseases", Crossref()),
    ):
        row = await _check(text.format(book=book), crossref, [AMAUROSIS])
        assert reference_verdict(row) == "NOT_FOUND"
        assert "the cited first author is another one" in " | ".join(reference_findings(row))


async def test_crossref_without_an_author_is_said_to_give_none() -> None:
    work = {key: value for key, value in CHAPTER_WORK.items() if key != "author"}
    row = await _check(HARVEY.format(year="2018", pages="398-404"), Crossref(work), [])
    assert "it gives no first author" in " | ".join(reference_findings(row))


async def test_a_book_that_no_source_names_is_not_ok() -> None:
    """PubMed has a series or a journal there, and without Crossref nothing says which."""

    class Down(Crossref):
        async def get_work(self, doi: str) -> dict[str, Any] | None:
            raise RuntimeError("down")

    text = IN_ATLAS["ama"].format(book="Atlas of Inherited Retinal Diseases", volume="1085")
    for crossref in (Crossref(), Down()):
        row = await _check(text, crossref, [AMAUROSIS])
        assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "30578499")
        failed = isinstance(crossref, Down)
        reason = ", and Crossref did not answer: check this one again" * failed
        assert f"not checked: book (PubMed names only Adv Exp Med Biol{reason})" in reference_findings(row)
        assert bool(row.get("source_warnings")) == failed
    # The series is one more thing that agrees, and the book is still named as not checked.
    text = IN_ATLAS["springer"].format(book="Atlas of Inherited Retinal Diseases", volume="1085")
    row = await _check(text, Crossref(), [AMAUROSIS])
    assert reference_verdict(row) == "OK"
    assert "not checked: book (PubMed names the series, Adv Exp Med Biol)" in reference_findings(row)
    # Without an answer nobody has looked for a wrong book, whatever else agrees.
    row = await _check(text.replace("Atlas of Inherited Retinal Diseases", INVENTED_BOOK), Down(), [AMAUROSIS])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "30578499")
    assert "Crossref did not answer: check this one again" in " | ".join(reference_findings(row))


async def test_a_chapter_that_waits_for_crossref_is_named_with_its_record() -> None:
    class Down(Crossref):
        async def get_work(self, doi: str) -> dict[str, Any] | None:
            raise RuntimeError("down")

    text = IN_ATLAS["springer"].format(book="Atlas of Inherited Retinal Diseases", volume="1085")
    row = await _check(text.replace("Tsang SH", "Kowalczuk ZQ"), Down(), [AMAUROSIS])
    detail = " | ".join(reference_findings(row))
    assert reference_verdict(row) == "NOT_CHECKED"
    assert "unavailable: Crossref book lookup" in detail
    assert 'PMID 30578499 "Leber Congenital Amaurosis." may be the cited work' in detail
    assert row["closest_candidate"]["pmid"] == "30578499"


@pytest.mark.parametrize(
    ("cited", "crossref", "same"),
    [
        ("Hypoxia: Translation in Progress", "Hypoxia", True),
        ("Comprehensive Toxicology", "Comprehensive Toxicology, Second Edition", True),
        ("Genetics & Genomics", "Genetics and Genomics", True),
        ("Handbook of Clinical Neurology", "Handbook of Clinical Neurophysiology", False),
        ("Introduction to Epilepsy", "Epilepsy", False),
    ],
)
def test_a_book_is_known_without_its_subtitle_or_edition(cited: str, crossref: str, same: bool) -> None:
    assert is_same_book(cited, crossref) is same


async def test_crossref_names_the_wrong_book_as_a_difference() -> None:
    text = HARVEY.format(year="2018", pages="398-404").replace(
        "Primer on the Metabolic Bone Diseases and Disorders of Mineral Metabolism", INVENTED_BOOK
    )
    row = await _check(text, Crossref(CHAPTER_WORK))
    assert row["crossref"]["status"] == "similar"
    detail = " | ".join(reference_findings(row))
    assert f"book {INVENTED_BOOK} -> Primer on the Metabolic Bone Diseases" in detail
    assert "container" not in row["crossref"]["work"]


@pytest.mark.parametrize("text", [HARVEY.format(year="2018", pages="398-404"), CARBETOCIN.format(journal="Primer")])
async def test_a_wrong_author_does_not_hide_the_work_from_crossref(text: str) -> None:
    """Crossref ranks by the author too, so the works of the real one are not among the first for a wrong one."""

    class ByAuthor(Crossref):
        async def search_by_title(self, title: str, limit: int = 5, **fields: str) -> list[dict[str, Any]]:
            return [] if fields.get("author") else await super().search_by_title(title, limit, **fields)

    work = (
        CHAPTER_WORK
        if "Harvey" in text
        else CHAPTER_WORK | {"title": [text.split(". ")[1]], "container-title": ["Primer"]}
    )
    rest = text.split(" ", 1)[1]
    row = await _check(f"Kowalczuk {rest}", ByAuthor(work), [])
    assert row["crossref"]["status"] == "similar", reference_findings(row)
    assert {"field": "first_author", "cited": "Kowalczuk", "crossref": "Harvey"} in row["crossref"]["differences"]


@pytest.mark.parametrize(
    "place",
    [
        "2016. {title}. In Vivo, 30(4), pp.451-458.",
        "2016. {title}. In Vivo, 33, pp. 451-458.",
        "2016. {title}. In Silico Biology, 14, pp. 51-58.",
        "2016. {title}. In Practice, 30(4), pp. 451-458.",
        "“{title}.” In Practice, vol. 30, no. 4, 2016, pp. 451-458.",
        "“{title}.” In Vitro Cellular & Developmental Biology, vol. 30, no. 4, 2016, pp. 451-458.",
    ],
)
def test_a_journal_that_begins_with_in_is_no_book(place: str) -> None:
    text = place.format(title="Melatonin restores osteoclast coupling in guinea pigs")
    parsed = parse_reference_text(f"Marlowe, T. and Lindqvist, S., {text}", index=1)
    assert (parsed.book, parsed.journal.split()[0]) == ("", "In")


@pytest.mark.parametrize(
    ("text", "title", "year"),
    [
        (
            "Wilkins, C. (2017). Recent Trends in Drug Use, 2010-2015. In M. Rossi (Ed.), Illicit Use (pp. 161-172).",
            "Recent Trends in Drug Use, 2010-2015",
            "2017",
        ),
        (
            "Wilkins C. Recent Trends in Drug Use, 2010-2015. In: Rossi M, ed. Illicit Use. p. 161-172.",
            "Recent Trends in Drug Use, 2010-2015",
            "",
        ),
        ("Harvey et al. 2018, in Primer on Bone Diseases, 9th edn, pp. 398-404.", "", "2018"),
        ("Harvey N. Hip fractures. 2018, in Primer on Bone Diseases, 9th edn, pp. 398-404.", "Hip fractures", "2018"),
    ],
)
def test_the_year_of_a_chapter_is_not_that_of_its_title(text: str, title: str, year: str) -> None:
    parsed = as_chapter(parse_reference_text(text, index=1))
    assert (parsed.title, parsed.year) == (title, year)


def test_a_book_that_begins_with_in_vivo_is_one() -> None:
    chapter = read_chapter("Lee J. Coils. In: In Vivo NMR Spectroscopy. 3rd ed. Wiley; 2019. p. 51-58.")
    assert chapter and chapter.book == "In Vivo NMR Spectroscopy"


# --- an article first, a chapter when the text or the records say so -----------------------------------

SAUDI = _found(
    pmid="39220442",
    title="Exploring the challenges of social participation during COVID-19 in Saudi Arabia through an occupational "
    "therapy lens.",
    names=["Meny A"],
    journal="Frontiers in public health",
    journal_abbrev="Front Public Health",
    year="2024",
    volume="12",
    pages="1417857",
    doi="10.3389/fpubh.2024.1417857",
)
IN_SITU = _found(
    pmid="36512686",
    title="In Situ Generated Boron Peroxo as Mild Oxidant in Propane Oxidative Dehydrogenation Revealed by Density "
    "Functional Theory Study.",
    names=["Liu Y", "Liu Z", "Lu WD", "Wang D", "Lu AH"],
    journal="The journal of physical chemistry letters",
    journal_abbrev="J Phys Chem Lett",
    year="2022",
    volume="13",
    issue="50",
    pages="11729-11735",
    doi="10.1021/acs.jpclett.2c03341",
)
PATHWAYS = _found(
    pmid="21659764",
    title="Inflammatory pathways.",
    names=["Navarro-González JF", "Mora-Fernández C"],
    journal="Contributions to nephrology",
    journal_abbrev="Contrib Nephrol",
    year="2011",
    volume="170",
    pages="113-123",
    doi="10.1159/000325646",
)
IN_KIDNEY = {
    "DOI": "10.1159/000325646",
    "type": "book-chapter",
    "title": ["Inflammatory Pathways"],
    "container-title": ["Contributions to Nephrology", "Diabetes and the Kidney"],
    "page": "113-123",
    "issued": {"date-parts": [[2011]]},
    "author": [{"given": "Juan F.", "family": "Navarro-González", "sequence": "first"}],
}
EMBC = _found(
    pmid="30441604",
    title="Improving Perception of Perturbations and Balance Using a Novel Dynamic Computerized Biofeedback Based "
    "Intervention after Traumatic Brain Injury.",
    names=["Tanis D", "Pilkar R", "Ibironke O", "Nolan KJ"],
    journal="Annual International Conference of the IEEE Engineering in Medicine and Biology Society. IEEE Engineering "
    "in Medicine and Biology Society. Annual International Conference",
    journal_abbrev="Annu Int Conf IEEE Eng Med Biol Soc",
    year="2018",
    volume="2018",
    pages="5594-5597",
    doi="10.1109/EMBC.2018.8513663",
)
# Places without an issue, as Harvard and MLA have them for a journal that counts none.
WITHOUT_ISSUE = (
    "{author}, {initial} ({year}) {open}{title}{close}, {journal}, {volume}, pp. {pages}.",
    "{author}, {initial}, {year}. {title}. {journal}, {volume}, pp.{pages}.",
    "{author}, {initial} {open}{title}.{close} {journal}, vol. {volume}, {year}, pp. {pages}.",
)
QUOTES = ("''", "‘’", '""', "“”")


def _without_issue(record: dict[str, Any], style: str, quotes: str, **wrong: str) -> str:
    author = record["authors_full"][0]
    fields = {
        "author": author["last_name"],
        "initial": f"{author['initials'][0]}.",
        "open": quotes[0],
        "close": quotes[1],
        "title": record["title"].rstrip("."),
        "journal": record["journal"].title(),
        "year": record["year"],
        "volume": record["volume"],
        "pages": record["pages"],
    }
    return style.format(**fields | wrong)


@pytest.mark.parametrize("quotes", QUOTES)
@pytest.mark.parametrize("style", WITHOUT_ISSUE)
@pytest.mark.parametrize("title", ["", "Work after 2010, in Italy", "Triage, in Emergency Departments (ED)"])
async def test_an_in_inside_a_title_makes_no_chapter(title: str, style: str, quotes: str) -> None:
    for record in (SAUDI | {"title": f"{title}."},) if title else (SAUDI, IN_SITU):
        crossref = Crossref(of_doi=IN_CHEST)
        row = await _check(_without_issue(record, style, quotes), crossref, [record])
        assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
        row = await _check(_without_issue(record, style, quotes, year="2016"), crossref, [record])
        assert (reference_verdict(row), _fields(row)) == ("FIX", ["year"]), reference_findings(row)
        row = await _check(_without_issue(record, style, quotes, journal="Gut"), crossref, [record])
        assert _fields(row) == ["journal"], reference_findings(row)
        assert row["corrections"][0]["cited"] == "Gut"


@pytest.mark.parametrize(
    "text",
    [
        "Tsang SH, Sharma T. Leber Congenital Amaurosis. In {book}, 2nd edition, pp. 131-137. Springer, 2018.",
        "Tsang, S. H., Sharma, T. (2018). Leber Congenital Amaurosis. In {book} (pp. 131-137). Springer.",
        "Tsang, S. H. and Sharma, T. (2018) 'Leber Congenital Amaurosis', in {book}. New York: Springer, pp. 131-137.",
        "Tsang SH, Sharma T. Leber Congenital Amaurosis. En: Rossi M, Olsen P, editores. {book}. Cham: Springer; 2018. "
        "p. 131-137.",
        "Tsang SH, Sharma T. Leber Congenital Amaurosis. In: {book}. Cham: Springer; 2018. p. 131-137.",
        "Tsang, Stephen H., et al. “Leber Congenital Amaurosis.” {book}, edited by M. Rossi, vol. 1085, Springer, 2018, "
        "pp. 131-137.",
    ],
)
async def test_a_chapter_without_the_word_editors_is_known_by_its_record(text: str) -> None:
    crossref = Crossref(of_doi=RETINAL)
    row = await _check(text.format(book="Atlas of Inherited Retinal Diseases"), crossref, [AMAUROSIS])
    assert (row["matched_article"]["pmid"], _fields(row)) == ("30578499", []), reference_findings(row)
    assert row["parsed_reference"]["book"] == "Atlas of Inherited Retinal Diseases"
    assert "journal" in row["matched_fields"]
    row = await _check(text.format(book=INVENTED_BOOK), crossref, [AMAUROSIS])
    assert _fields(row) == ["book"], reference_findings(row)


async def test_a_text_that_may_be_a_chapter_or_an_article_says_so() -> None:
    text = "Kowalczuk, Z. (2018). Leeches at home. In Italian Rivers (pp. 131-137). Springer."
    row = await _check(text, Crossref(), [])
    detail = " | ".join(reference_findings(row))
    assert 'an article or a chapter of the book "Italian Rivers": the text does not tell which' in detail
    assert row["parsed_reference"]["possible_book"] == "Italian Rivers"


async def test_a_chapter_without_its_title_is_no_record_of_the_authors_name() -> None:
    record = _found(
        pmid="14905433", title="HARVEY Cushing et al.", names=["Roe J"], year="1952", volume="1", pages="7-9"
    )
    text = (
        "Harvey et al. 2018, in Primer on the Metabolic Bone Diseases and Disorders of Mineral Metabolism, 9th edn, "
        "pp. 398-404"
    )
    row = await _check(text, Crossref(CHAPTER_WORK), [record])
    assert (reference_verdict(row), row["matched_article"]) == ("UNSURE", None), reference_findings(row)
    assert row["crossref"]["work"]["doi"] == "10.1002/9781119266594.ch50"
    assert row["parsed_reference"]["book"].startswith("Primer on")


async def test_an_mla_chapter_has_its_book_and_not_the_series_as_the_right_journal() -> None:
    text = (
        "Navarro-González, Juan F. “Inflammatory pathways.” {book}, edited by R. Hartwell, vol. 170, Elsevier, 2011, "
        "pp. 113-123. Contributions to Nephrology."
    )
    row = await _check(text.format(book="Diabetes and the Kidney"), Crossref(of_doi=IN_KIDNEY), [PATHWAYS])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    row = await _check(text.format(book=INVENTED_BOOK), Crossref(of_doi=IN_KIDNEY), [PATHWAYS])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["book"]), reference_findings(row)


async def test_a_long_name_of_a_series_is_no_second_reference() -> None:
    text = (
        "Tsang, Stephen H., et al. “Leber Congenital Amaurosis.” Atlas of Inherited Retinal Diseases, edited by M. "
        "Rossi, vol. 1085, Springer, 2018, pp. 131-137. Advances in Experimental Medicine and Biology."
    )
    row = await _check(text, Crossref(of_doi=RETINAL), [AMAUROSIS])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)


def test_a_special_issue_is_no_book() -> None:
    text = "Rossi, M. “Old age.” Special Issue on Memory, edited by P. Olsen, Gut, vol. 12, no. 3, 2019, pp. 3-9."
    assert read_chapter(text) is None


def test_a_book_may_open_with_a_bracket() -> None:
    chapter = read_chapter("Lee J. Folding. In P. Rossi (Ed.), (Macro)Molecular Crowding (pp. 51-58). Springer.")
    assert chapter and chapter.book == "(Macro)Molecular Crowding"


async def test_the_doi_that_crossref_has_leads_to_the_record_of_a_common_title() -> None:
    text = (
        "Navarro-González JF, Mora-Fernández C. Inflammatory pathways. In: Hartwell R, Nakagawa T, editors. Diabetes "
        "and the Kidney. Basel: Karger; {year}. p. {pages}."
    )

    class Crowded(FakePubMed):
        """A PubMed with so many works of this title that no search but that for the DOI brings the right one."""

        async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> Any:
            page = await super().search_page(query, limit, **kwargs)
            return page if "[AID]" in query else SourceSearchPage(source="pubmed", items=[], total=0, query=query)

    service = ReferenceVerificationService(Crowded([PATHWAYS]), crossref=Crossref(IN_KIDNEY, of_doi=IN_KIDNEY))
    row = await service.verify_reference(text.format(year="2007", pages="113-123"), index=1)
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["year"]), reference_findings(row)
    # A record that differs too much is not taken, and its PMID is given with the DOI.
    row = await service.verify_reference(text.format(year="2007", pages="13-23"), index=1)
    assert reference_verdict(row) == "NOT_FOUND"
    assert "doi 10.1159/000325646, PMID 21659764" in " | ".join(reference_findings(row))


async def test_a_record_that_two_searches_bring_is_no_rival_of_itself() -> None:
    class Late(FakePubMed):
        """A PubMed that finds the work by its DOI and by its author and year, but not by the title and the place."""

        async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> Any:
            hits = list(self.records.values()) if "[AID]" in query or "2010:2012[dp]" in query else []
            return SourceSearchPage(source="pubmed", items=hits, total=len(hits), query=query)

    text = "Navarro-González JF, Mora-Fernández C. Inflammatory pathways. Contrib Nephrol. 2011;170:13-23."
    service = ReferenceVerificationService(Late([PATHWAYS]), crossref=Crossref(IN_KIDNEY))
    row = await service.verify_reference(text, index=1)
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_page", "last_page"]), reference_findings(row)
    # The row is written anew then, and keeps the number that the list gives.
    report = await service.verify_reference_list(f"38. {text}")
    assert [(row["status"], row.get("number")) for row in report["results"]] == [(row["status"], "38")]


async def test_a_title_that_differs_in_a_number_is_not_called_the_same() -> None:
    records = [
        _found(pmid=pmid, title=title, names=["Aksentijevich I"], year=year, volume="", pages="", **GENE_REVIEWS)
        for pmid, title, year in (
            ("31393689", "Adenosine Deaminase 2 Deficiency.", "2019"),
            ("20301656", "Adenosine Deaminase Deficiency.", "2006"),
        )
    ]
    text = (
        "Aksentijevich I. (2019). Adenosine Deaminase 2 Deficiency. In M. P. Adam et al. (Eds.), GeneReviews. Seattle."
    )
    row = await _check(text, Crossref(), records)
    assert row["matched_article"]["pmid"] == "31393689"
    assert "same or nearly the same title: PMID 20301656 (2006)" in reference_findings(row)


def test_authors_with_et_al_are_no_title() -> None:
    parsed = parse_reference_text("Karanis et al. 2014, J Hepatol 60, 135-160.", index=1)
    assert (parsed.first_author, parsed.title, parsed.journal) == ("Karanis", "", "J Hepatol")


@pytest.mark.parametrize(
    "name",
    [
        "2018 Annual International Conference of the IEEE Engineering in Medicine and Biology Society (EMBC)",
        "40th Annual International Conference of the IEEE Engineering in Medicine and Biology Society",
        "2018 40th Annual International Conference of the IEEE Engineering in Medicine and Biology Society (EMBC)",
    ],
)
async def test_the_year_or_number_of_a_meeting_is_no_other_journal(name: str) -> None:
    text = f"Tanis D, Pilkar R, Ibironke O, Nolan KJ. {EMBC['title']} In: {name}. IEEE; 2018. p. 5594-5597."
    row = await _check(text, Crossref(), [EMBC])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    # The year in the name and that of the publisher are not those of two works.
    text = f'Tanis, Daniel, et al. "{EMBC["title"]}" In {name}, pp. 5594-5597. IEEE, 2018.'
    row = await _check(text, Crossref(), [EMBC])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)


async def test_a_namesake_of_a_short_title_is_not_taken_for_the_cited_work() -> None:
    journal = {"title": "Editorial Comment.", "journal": "The Journal of urology", "journal_abbrev": "J Urol"}
    place = {"year": "2024", "volume": "211"}
    other = _found(pmid="38329053", names=["Heinzelbecker J"], issue="3", pages="434-435", **journal, **place)
    cited = _found(pmid="38193402", names=["Kim JK", "Hensley PJ"], issue="2", pages="275", **journal, **place)
    text = "Kim JK, Hensley PJ. Editorial Comment. J Urol. 2024;211(2):278."

    class OthersFirst(FakePubMed):
        """The first ten of the thousands of hits for these two words change from one search to the next."""

        async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> Any:
            page = await super().search_page(query, limit, **kwargs)
            if "[1au]" in query:
                return page
            items = [item for item in page.items if item["pmid"] != "38193402"]
            return SourceSearchPage(source="pubmed", items=items, total=10504, query=query)

    service = ReferenceVerificationService(OthersFirst([other, cited]), crossref=Crossref())
    row = await service.verify_reference(text, index=1)
    assert (row["matched_article"]["pmid"], _fields(row)) == ("38193402", ["first_page"]), reference_findings(row)
    row = await _check(text, Crossref(), [other])
    assert (reference_verdict(row), _fields(row)) == ("UNSURE", []), reference_findings(row)
    assert "neither the first author nor the first page agrees" in " | ".join(reference_findings(row))


# --- groups, closest records and dates ------------------------------------------------------------------


async def test_another_group_behind_the_title_is_a_wrong_title() -> None:
    record = _found(
        pmid="10958216",
        title="Rabeprazole for the prevention of recurrent erosive or ulcerative gastro-oesophageal reflux disease. "
        "Rabeprazole Study Group.",
        names=["Birbara C", "Breiter J", "Perdomo C", "Hahne W"],
        journal="European journal of gastroenterology & hepatology",
        journal_abbrev="Eur J Gastroenterol Hepatol",
        year="2000",
        volume="12",
        issue="8",
        pages="889-97",
    )
    text = (
        "Birbara C, Breiter J, Perdomo C, Hahne W. Rabeprazole for the prevention of recurrent erosive or ulcerative "
        "gastro-oesophageal reflux disease.{group} Eur J Gastroenterol Hepatol. 2000;12(8):889-97."
    )
    row = await _check(text.format(group=" The Helsinki Renal Outcomes Study Group."), records=[record])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["title"]), reference_findings(row)
    for group in ("", " Rabeprazole Study Group.", " The Rabeprazole Study Group."):
        row = await _check(text.format(group=group), records=[record])
        assert reference_verdict(row) == "OK", (group, reference_findings(row))
    record["title"] = record["title"].replace(" Rabeprazole Study Group.", "")
    row = await _check(text.format(group=" Rabeprazole Study Group."), records=[record])
    assert (reference_verdict(row), row["title_group"]["only_in"]) == ("OK", "cited")


async def test_the_only_hits_of_a_search_are_named_and_so_is_what_was_searched() -> None:
    trial = _found(
        pmid="36778820",
        title="Comparison of intranasal and nebulized dexmedetomidine for premedication in pediatric patients: A "
        "non-inferiority randomized controlled trial.",
        names=["Verma S"],
        journal="Journal of anaesthesiology, clinical pharmacology",
        journal_abbrev="J Anaesthesiol Clin Pharmacol",
        year="2022",
        volume="38",
        issue="4",
        pages="617-623",
    )
    text = (
        "Petrossian G. Dexmedetomidine nasal spray for noninferiority of burn dressing and premedication. Burns. 2019."
    )
    row = await _check(text, records=[trial])
    detail = " | ".join(reference_findings(row))
    assert "PMID 36778820 Verma 2022" in detail and "in the first results of" not in detail
    assert "searched by journal and year, title words" in detail


async def test_an_entry_date_before_pubmed_opened_is_not_given_as_one() -> None:
    old = RECORDS[0] | {"pmid": "8289074", "title": "Retraction.", "year": "1993", "crdt": "1993-12-01"}
    report = {"status": "retracted", "notices": [{"status": "retracted", "source": "pubmed", "pmid": "8289074"}]}
    await add_notice_titles([report], FakePubMed([old]).fetch_details)
    assert integrity_text(report) == 'RETRACTED: 8289074 1993 "Retraction."'


@pytest.mark.paced
async def test_only_searches_wait_for_the_narrower_limit_of_crossref() -> None:
    client = CrossRefClient(email="benchmark@example.invalid")

    async def request(url: str, **_: Any) -> dict[str, Any]:
        return {"items": []}

    client._make_request = request  # type: ignore[method-assign, assignment]
    clock = asyncio.get_running_loop().time
    started = clock()
    for _ in range(4):
        await client.get_work("10.1378/chest.08-2569")
    assert clock() - started < 0.7
    started = clock()
    for _ in range(3):
        await client.search_by_title("Hip fracture")
    assert clock() - started >= 0.6


# --- "In:" in front of a journal, and books that are nearly named --------------------------------------

PHASE_SPECIFIC = _found(
    pmid="30335724",
    title="Quantitative sensory testing in migraine patients must be phase-specific.",
    names=["Peng KP", "May A"],
    authors_full=[
        {"last_name": "Peng", "fore_name": "Kuan-Po", "initials": "KP"},
        {"last_name": "May", "fore_name": "Arne", "initials": "A"},
    ],
    journal="Pain",
    journal_abbrev="Pain",
    year="2018",
    volume="159",
    issue="11",
    pages="2414-2416",
    doi="10.1097/j.pain.0000000000001353",
)
DEEP_ORDINAL = _found(
    pmid="31274971",
    title="Deep Ordinal Regression Network for Monocular Depth Estimation.",
    names=["Fu H", "Gong M", "Wang C", "Batmanghelich K", "Tao D"],
    journal="Proceedings. IEEE Computer Society Conference on Computer Vision and Pattern Recognition",
    journal_abbrev="Proc IEEE Comput Soc Conf Comput Vis Pattern Recognit",
    year="2018",
    volume="2018",
    pages="2002-2011",
    doi="10.1109/CVPR.2018.00214",
)
CVPR_2018 = "2018 IEEE/CVF Conference on Computer Vision and Pattern Recognition"
MEDICAL_EDUCATION = _found(
    pmid="33973211",
    title="A Shift in Medical Education During the COVID-19 Pandemic.",
    names=["Nentin F"],
    **ADV_EXP_MED_BIOL,
    year="2021",
    volume="1318",
    pages="773-784",
    doi="10.1007/978-3-030-63761-3_43",
)
CENTRIOLES = _found(
    pmid="37856020",
    title="Structural Analysis of Sperm Centrioles Using N-STORM.",
    names=["Royfman A"],
    journal="Methods in molecular biology (Clifton, N.J.)",
    journal_abbrev="Methods Mol Biol",
    year="2024",
    volume="2725",
    pages="103-119",
    doi="10.1007/978-1-0716-3507-0_6",
)


@pytest.mark.parametrize(
    "place",
    [
        "In: {journal} {volume} ({year}), Nr. {issue}, S. {pages}",
        "In: {journal} {volume}, {year}, S. {pages}.",
        "In: {journal} {volume}, S. {pages}. {year}",
        "In: {journal}. Bd. {volume}, {year}, S. {pages}.",
        "In: {journal} {volume}.{issue} ({year}), pp. {pages}.",
        "En: {journal}. {year}; vol. {volume}, n.º {issue}, p. {pages}.",
    ],
)
async def test_in_with_a_colon_before_a_journal_is_no_book(place: str) -> None:
    right = {"journal": "Pain", "volume": "159", "year": "2018", "issue": "11", "pages": "2414-2416"}

    async def check(**wrong: str) -> dict[str, Any]:
        text = "Peng, Kuan-Po; May, Arne: Quantitative sensory testing in migraine patients must be phase-specific. "
        text += place.format(**right | wrong)
        return await _check(text, Crossref(of_doi={"type": "journal-article"}), [PHASE_SPECIFIC])

    row = await check()
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    assert {"volume", "first_page"} <= set(row["matched_fields"])
    for field, wrong in {
        "journal": {"journal": "Gut"},
        "volume": {"volume": "142"},
        "year": {"year": "2012"},
        "first_page": {"pages": "2514-2416"},
    }.items():
        row = await check(**wrong)
        assert (reference_verdict(row), _fields(row)) == ("FIX", [field]), (field, reference_findings(row))
        assert row["corrections"][0]["cited"] == next(iter(wrong.values())).split("-")[0]


@pytest.mark.parametrize(
    ("cited", "crossref"),
    [
        (
            "Proceedings of the IEEE conference on computer vision and pattern recognition",
            "2018 IEEE/CVF Conference on Computer Vision and Pattern Recognition",
        ),
        ("CVPR", "2018 IEEE/CVF Conference on Computer Vision and Pattern Recognition"),
        (
            "2023 IEEE EMBC",
            "2023 45th Annual International Conference of the IEEE Engineering in Medicine & Biology Society (EMBC)",
        ),
        (
            "International Conference on Medical image computing and computer-assisted intervention",
            "Medical Image Computing and Computer Assisted Intervention – MICCAI 2018",
        ),
    ],
)
async def test_a_book_that_is_nearly_named_is_open_and_not_wrong(cited: str, crossref: str) -> None:
    text = (
        "Fu, H., Gong, M., Wang, C., Batmanghelich, K., & Tao, D. (2018). Deep Ordinal Regression Network for "
        "Monocular Depth Estimation. In {book} (pp. 2002-2011). IEEE."
    )
    work = {"type": "proceedings-article", "container-title": [crossref]}
    row = await _check(text.format(book=cited), Crossref(of_doi=work), [DEEP_ORDINAL])
    assert (reference_verdict(row), _fields(row)) == ("UNSURE", []), reference_findings(row)
    assert f'book (nearly the same name in Crossref: "{crossref}")' in " | ".join(reference_findings(row))
    row = await _check(text.format(book=INVENTED_BOOK), Crossref(of_doi=work), [DEEP_ORDINAL])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["book"]), reference_findings(row)


@pytest.mark.parametrize(
    ("place", "record", "books"),
    [
        (
            "2021. “A Shift in Medical Education During the COVID-19 Pandemic.” In {book}, edited by Karl Müller and "
            "Hana Sato, 773-784. Cham: Springer.",
            MEDICAL_EDUCATION,
            ["Advances in Experimental Medicine and Biology", "Coronavirus Disease - COVID-19"],
        ),
        (
            "“Structural Analysis of Sperm Centrioles Using N-STORM.” In {book}, 103–119. Cham: Springer, 2024.",
            CENTRIOLES,
            ["Methods in Molecular Biology", "Cilia"],
        ),
    ],
)
async def test_the_pages_of_a_chapter_need_no_label(place: str, record: dict[str, Any], books: list[str]) -> None:
    text = f"{record['authors_full'][0]['last_name']}, Farida, et al. {place}"
    crossref = Crossref(of_doi={"type": "book-chapter", "container-title": books})
    row = await _check(text.format(book=books[1]), crossref, [record])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    assert {"first_page", "last_page"} <= set(row["matched_fields"])
    row = await _check(text.format(book=INVENTED_BOOK), crossref, [record])
    assert row["corrections"] == [{"field": "book", "cited": INVENTED_BOOK, "crossref": books[1]}]


async def test_a_page_that_is_not_cited_is_no_other_page() -> None:
    text = (
        "Nentin, F. (2021). A Shift in Medical Education During the COVID-19 Pandemic. In K. Müller (Ed.), {book}{pages}"
        ". Springer."
    )
    crossref = Crossref(of_doi={"type": "book-chapter", "container-title": ["Coronavirus Disease - COVID-19"]})
    row = await _check(text.format(book=INVENTED_BOOK, pages=""), crossref, [MEDICAL_EDUCATION])
    detail = " | ".join(reference_findings(row))
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "33973211"), detail
    assert "neither page nor volume says that this is the cited chapter" in detail and "another page" not in detail
    row = await _check(text.format(book=INVENTED_BOOK, pages=" (pp. 12-31)"), crossref, [MEDICAL_EDUCATION])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "33973211")
    assert "first page 12 -> 773" in " | ".join(reference_findings(row))


MICCAI_CATARACT = _found(
    pmid="20426185",
    title="A computer-aided diagnosis system of nuclear cataract via ranking.",
    names=["Huang W", "Li H"],
    journal="Medical image computing and computer-assisted intervention : MICCAI ... International Conference on "
    "Medical Image Computing and Computer-Assisted Intervention",
    journal_abbrev="Med Image Comput Comput Assist Interv",
    year="2009",
    volume="12",
    issue="Pt 2",
    pages="803-10",
)
MICCAI = "Medical Image Computing and Computer-Assisted Intervention – MICCAI 2009"


@pytest.mark.parametrize(
    "place",
    [
        f"In: {MICCAI}. Lecture Notes in Computer Science, vol {{volume}}. Springer, Berlin, Heidelberg, pp 803-810",
        f"In: Yang GZ (eds) {MICCAI}. MICCAI 2009. Lecture Notes in Computer Science, vol {{volume}}. Springer, "
        "pp 803-810",
        f"In {MICCAI} (Vol. {{volume}}, pp. 803-810). Springer.",
        "In: Yang, G.Z., Hawkes, D. (eds.) MICCAI 2009. LNCS, vol. {volume}, pp. 803-810. Springer, Heidelberg (2009)",
    ],
)
async def test_the_volume_of_another_series_does_not_contradict_the_record(place: str) -> None:
    text = f"Huang W, Li H (2009) A computer-aided diagnosis system of nuclear cataract via ranking. {place}"
    row = await _check(text.format(volume=5762), Crossref(), [MICCAI_CATARACT])
    assert row["matched_article"]["pmid"] == "20426185"
    assert not {"volume", "issue"} & set(_fields(row)), reference_findings(row)
    assert reference_verdict(row) != "FIX", reference_findings(row)


async def test_a_number_in_the_title_of_a_book_is_no_volume() -> None:
    text = (
        "Nentin, F. (2021). A Shift in Medical Education During the COVID-19 Pandemic. In K. Müller (Ed.), "
        "Coronavirus Disease - COVID-19 (pp. 773–784). Springer."
    )
    crossref = Crossref(of_doi={"type": "book-chapter", "container-title": ["Coronavirus Disease - COVID-19"]})
    row = await _check(text, crossref, [MEDICAL_EDUCATION])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    wrong = text.replace("(pp. 773", "Adv Exp Med Biol, vol. 999 (pp. 773")
    assert "volume" in _fields(await _check(wrong, crossref, [MEDICAL_EDUCATION]))


async def test_the_book_of_a_broader_hit_is_not_looked_up_after_the_time_limit() -> None:
    class Slow(Crossref):
        async def get_work(self, doi: str) -> dict[str, Any] | None:
            self.searches.append({"doi": doi})
            await asyncio.sleep(5)
            return None

    crossref = Slow()
    service = ReferenceVerificationService(FakePubMed([MEDICAL_EDUCATION]), crossref=crossref)
    parsed = service.parse_reference(
        "Nentin F. A Shift in Medical Education During the COVID-19 Pandemic. In: Coronavirus Disease. pp. 773-784.",
        index=1,
    )
    now = asyncio.get_running_loop().time
    found = _ResolutionOutcome(MEDICAL_EDUCATION, "broad_search")
    for seconds, asked in ((-1.0, 0), (0.05, 1)):
        started = now()
        outcome = await service._with_container(parsed, found, deadline=started + seconds)
        assert now() - started < 2 and len(crossref.searches) == asked
        assert "Crossref book lookup" in outcome.unavailable_sources


def test_the_years_of_a_title_are_no_pages() -> None:
    chapter = read_chapter("Lee J (2017) Trends. In: Rossi M (ed) Health in Europe, 2010-2015. Cham: Springer.")
    assert chapter and (chapter.book, chapter.first_page) == ("Health in Europe", "")


# --- What a reading as a chapter may change -------------------------------------------------------------

TRIPTYCENES = _found(
    pmid="28029205",
    title="Regioselective One-Pot Synthesis of Triptycenes via Triple-Cycloadditions of Arynes to Ynolates.",
    names=["Umezu S", "Dos Passos Gomes G"],
    journal="Angewandte Chemie (International ed. in English)",
    journal_abbrev="Angew Chem Int Ed Engl",
    year="2017",
    volume="56",
    issue="5",
    pages="1298-1302",
    doi="10.1002/anie.201609111",
)
PIRIFORM = _found(
    pmid="10047748",
    title="Magnetic resonance imaging of endometriosis of the piriform muscle causing sciatica: case report.",
    names=["Hickey NA", "Murphy JP"],
    journal="Canadian Association of Radiologists journal = Journal l'Association canadienne des radiologistes",
    journal_abbrev="Can Assoc Radiol J",
    year="1999",
    volume="50",
    issue="1",
    pages="33-6",
    doi="",
)
CELL_CLEARANCE = _found(
    pmid="26280887",
    title="Immune Regulation by Dead Cell Clearance.",
    names=["Tanaka M", "Nishitai G"],
    journal="Current topics in microbiology and immunology",
    journal_abbrev="Curr Top Microbiol Immunol",
    year="2017",
    volume="403",
    pages="171-183",
    doi="10.1007/82_2015_472",
)
# Everything that has made an entry look like a chapter, in front of the place of an article.
WHOLES = (
    "In: {name}",
    "In {name}",
    "in: {name}",
    "En: {name}",
    "In: Smith J, ed. {name}",
    "In: Smith J, Lee K, editors. {name}",
    "In J. Smith & K. Lee (Eds.), {name}",
    "In: {name}, edited by J. Smith",
    "In: {name} (Smith J, ed.)",
    "In: {name}. 2nd ed.",
    "In {name}, J. Smith and K. Lee, eds. (Springer)",
    "In: Proceedings of the 12th Annual Meeting, 2nd ed. {name}",
)
PLACES = (
    "{volume}({issue}), {year}, pp. {pages}.",
    "{volume} ({year}), Nr. {issue}, S. {pages}",
    ", vol. {volume}, no. {issue}, {year}, pp. {pages}.",
    ". {year};{volume}({issue}):{pages}.",
    ", {year} (Vol. {volume}, pp. {pages}).",
    ", {year}, pp. {pages}.",
    " ({year}), S. {pages}. Springer.",
    " (pp. {pages}). {year}.",
    " ({year}) (pp. {pages}). IEEE.",
)
WRONG = ({}, {"volume": "91"}, {"pages": "7012-7016"}, {"year": "2009"})
NAMES = {
    "own": "Angewandte Chemie (International ed. in English)",
    "short": "Angew Chem Int Ed Engl",
    "other": "Lancet",
    "book": INVENTED_BOOK,
}


def _wholes(name: str) -> list[tuple[str, dict[str, str]]]:
    right = {"volume": "56", "issue": "5", "year": "2017", "pages": "1298-1302"}
    head = "Umezu S, Dos Passos Gomes G. Regioselective One-Pot Synthesis of Triptycenes via Triple-Cycloadditions of Arynes to Ynolates. "
    return [
        (head + whole.format(name=NAMES[name]) + " " + place.format(**right | wrong), wrong)
        for whole in WHOLES
        for place in PLACES
        for wrong in WRONG
    ]


@pytest.mark.parametrize("name", NAMES)
def test_a_reading_as_a_chapter_only_lowers_what_is_said_about_the_journal(name: str) -> None:
    """Against the same text read as an article: a confirmed journal stays, and so does every wrong part of the place."""
    chapters = 0
    for text, _wrong in _wholes(name):
        parsed = parse_reference_text(text, index=1)
        plain = replace(as_article(parsed), chapter=None)
        as_read, as_an_article = (
            build_comparison(read_against(entry, TRIPTYCENES), TRIPTYCENES) for entry in (parsed, plain)
        )
        chapters += parsed.chapter is not None
        assert as_read["first_page"] is not None, text
        if as_an_article["journal"]:
            assert as_read["journal"] is not False, text
        for field in ("year", "volume", "issue", "first_page", "last_page"):
            assert as_read[field] is not None or as_an_article[field] is None, (field, text)
            if as_an_article[field] is False:
                assert as_read[field] is False, (field, text)
        for field in ("title", "first_author"):
            assert as_read[field] or not as_an_article[field], (field, text)
    assert chapters > 100


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("turn", range(3))
async def test_title_first_author_and_year_are_never_not_found(name: str, turn: int) -> None:
    """Every text once; the three answers of Crossref take turns, so that each meets every wrong part."""
    answers = [{"type": "journal-article"}, {"type": "book-chapter", "container-title": ["Hypoxia"]}, None]
    for number, (text, wrong) in enumerate(_wholes(name)):
        if "year" in wrong or number % 3 != turn:
            continue
        answer = answers[(number // len(WRONG) + number) % 3]
        row = await _check(text, Crossref(of_doi=answer), [TRIPTYCENES])
        verdict, detail = reference_verdict(row), " | ".join(reference_findings(row))
        assert verdict in {"OK", "FIX", "UNSURE"}, (text, detail)
        assert row["matched_article"]["pmid"] == "28029205", (text, detail)
        if name in {"own", "short"}:
            assert "journal" not in _fields(row), (text, detail)
        if any(value.split("-")[0] in text for value in wrong.values()):
            assert verdict != "OK", (text, detail)


class PubMedWithNames(FakePubMed):
    """A PubMed that says which journals it read a name as."""

    def __init__(self, records: list[dict[str, Any]], names: dict[str, list[str]]) -> None:
        super().__init__(records)
        self.names = names

    async def search_page(self, query: str, limit: int = 5, **kwargs: Any) -> SourceSearchPage[dict[str, Any]]:
        journals = self.names.get(query.removesuffix("[ta]"), [])
        if not query.endswith("[ta]") or " AND " in query:
            return await super().search_page(query, limit, **kwargs)
        read = " OR ".join(f'"{journal}"[Journal]' for journal in journals) or query
        return SourceSearchPage(
            source="pubmed",
            items=[],
            total=100 * len(journals),
            metadata={"query_diagnostics": {"query_translation": read}},
        )


async def _check_names(text: str, record: dict[str, Any], names: dict[str, list[str]], crossref: Crossref) -> Any:
    service = ReferenceVerificationService(PubMedWithNames([record], names), crossref=crossref)
    return await service.verify_reference(text, index=1)


@pytest.mark.parametrize("wrong", [{}, {"volume": "91"}, {"issue": "11"}, {"pages": "7012-1302"}, {"year": "2009"}])
@pytest.mark.parametrize(
    "place",
    [
        "In: {journal} {volume} ({issue}), S. {pages}. {year}.",
        "In: {journal} {volume}, {year}, no. {issue}, pp. {pages}.",
        "In: {journal}, vol. {volume}, no. {issue}, {year}, pp. {pages}.",
        "{journal}. {year};{volume}({issue}):{pages}.",
    ],
)
async def test_the_ed_in_the_name_of_a_journal_is_no_editor(place: str, wrong: dict[str, str]) -> None:
    right = {"journal": TRIPTYCENES["journal"], "volume": "56", "issue": "5", "year": "2017", "pages": "1298-1302"}
    text = f"Umezu, S., Dos Passos Gomes, G.: {TRIPTYCENES['title']} " + place.format(**right | wrong)
    row = await _check(text, Crossref(of_doi={"type": "journal-article"}), [TRIPTYCENES])
    field = next(iter(wrong), "").replace("pages", "first_page")
    assert (reference_verdict(row), _fields(row)) == (("FIX", [field]) if wrong else ("OK", [])), (
        text,
        reference_findings(row),
    )


@pytest.mark.parametrize(
    "book", ["CVPR", "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition"]
)
async def test_a_wrong_page_of_a_conference_paper_is_corrected_with_or_without_crossref(book: str) -> None:
    class Silent(Crossref):
        async def get_work(self, doi: str) -> dict[str, Any] | None:
            raise RuntimeError("429")

    for crossref in (
        Crossref(of_doi={"type": "proceedings-article", "container-title": [CVPR_2018]}),
        Silent(),
    ):
        text = f'H. Fu, M. Gong, C. Wang, K. Batmanghelich, D. Tao, "{DEEP_ORDINAL["title"][:-1]}," in {book}, 2018, pp. {{}}.'
        row = await _check(text.format("2012-2021"), crossref, [DEEP_ORDINAL])
        assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_page", "last_page"]), reference_findings(row)
        assert "not checked: book" in " | ".join(reference_findings(row))


async def test_pages_in_brackets_at_the_end_are_no_issue() -> None:
    assert read_place("In Book of Conferences (pp. 538-546).").locator == Locator("", "", "538", "546")
    assert read_place("Series (Vol. 345, pp. 173-224)").locator == Locator("345", "", "173", "224")
    assert read_place("Cancer 12 (S. 5-10)").locator == Locator("12", "", "5", "10")
    assert read_place("Cancer 12 (S5)").locator == Locator("12", "S5")
    text = (
        "Fu, H., Gong, M., & Tao, D. (2018). Deep Ordinal Regression Network for Monocular Depth Estimation. "
        "In Proceedings of the IEEE conference on computer vision and pattern recognition (pp. 2002-2011).{}"
    )
    crossref = Crossref(of_doi={"type": "proceedings-article", "container-title": [CVPR_2018]})
    for publisher in ("", " IEEE."):
        row = await _check(text.format(publisher), crossref, [DEEP_ORDINAL])
        assert (reference_verdict(row), _fields(row)) == ("UNSURE", []), (publisher, reference_findings(row))


@pytest.mark.parametrize(
    "place",
    [
        "In {book}, K. Müller and H. Sato, eds. (Springer), pp. 171–183.",
        "In {book}, K.B. Müller, A. van der Berg, and H. Sato, eds. (New York: Springer), pp. 171-183.",
        "In: {book} (Müller K, Sato H, eds.), pp. 171-183. New York: Springer.",
    ],
)
async def test_a_book_may_stand_in_front_of_its_editors(place: str) -> None:
    text = f"Tanaka, M., and Nishitai, G. (2017). Immune Regulation by Dead Cell Clearance. {place}"
    crossref = Crossref(of_doi={"type": "book-chapter", "container-title": ["Apoptotic and Non-apoptotic Cell Death"]})
    row = await _check(text.format(book="Apoptotic and Non-apoptotic Cell Death"), crossref, [CELL_CLEARANCE])
    assert (reference_verdict(row), _fields(row)) == ("OK", []), reference_findings(row)
    row = await _check(text.format(book=INVENTED_BOOK), crossref, [CELL_CLEARANCE])
    assert row["corrections"] == [
        {"field": "book", "cited": INVENTED_BOOK, "crossref": "Apoptotic and Non-apoptotic Cell Death"}
    ]


async def test_a_name_that_pubmed_knows_as_a_journal_is_no_book() -> None:
    text = (
        "Hickey, N A; Murphy, J P: Magnetic resonance imaging of endometriosis of the piriform muscle causing "
        "sciatica: case report, in: {name} (1999), S. 33-36."
    )
    names = {'"Spine"': ["Spine"]}
    row = await _check_names(text.format(name="Spine"), PIRIFORM, names, Crossref())
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["journal"]), reference_findings(row)
    assert "journal Spine -> Can Assoc Radiol J" in reference_findings(row)
    row = await _check_names(text.format(name=INVENTED_BOOK), PIRIFORM, names, Crossref())
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("UNSURE", "10047748")
    # Crossref may have the name as that of a book.
    text = "“Structural Analysis of Sperm Centrioles Using N-STORM.” In Cilia, 103–119. Cham: Springer, 2024."
    crossref = Crossref(of_doi={"type": "book-chapter", "container-title": ["Methods in Molecular Biology", "Cilia"]})
    row = await _check_names(f"Royfman, Ana. {text}", CENTRIOLES, {'"Cilia"': ["Cilia"]}, crossref)
    assert reference_verdict(row) == "OK", reference_findings(row)


async def test_a_name_that_pubmed_reads_as_the_journal_of_the_record_is_right() -> None:
    text = (
        "Fu, H., Gong, M., & Tao, D. (2018). Deep Ordinal Regression Network for Monocular Depth Estimation. "
        "In CVPR (pp. {})."
    )
    crossref = Crossref(of_doi={"type": "proceedings-article", "container-title": [CVPR_2018]})
    names = {"cvpr": [DEEP_ORDINAL["journal_abbrev"].lower()]}
    row = await _check_names(text.format("2002-2011"), DEEP_ORDINAL, names, crossref)
    assert reference_verdict(row) == "OK", reference_findings(row)
    row = await _check_names(text.format("2012-2011"), DEEP_ORDINAL, names, crossref)
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_page"]), reference_findings(row)
    # One of several journals of that name is no proof.
    names = {"cvpr": [DEEP_ORDINAL["journal_abbrev"].lower(), "cvpr workshops"]}
    row = await _check_names(text.format("2002-2011"), DEEP_ORDINAL, names, crossref)
    assert reference_verdict(row) == "UNSURE", reference_findings(row)


async def test_a_journal_with_a_period_in_its_name_does_not_hide_the_title() -> None:
    """The words of the journal are read as the end of the title, and neither volume nor page is the record's."""
    dengue = _found(
        pmid="21079655",
        title="Dengue: a continuing global threat.",
        names=["Guzman MG", "Halstead SB"],
        journal="Nature reviews. Microbiology",
        journal_abbrev="Nat Rev Microbiol",
        year="2010",
        volume="8",
        issue="12 Suppl",
        pages="S7-16",
        doi="10.1038/nrmicro2460",
    )
    text = (
        "Guzman, Maria G; Halstead, Scott B et al.: Dengue: a continuing global threat. In: Nature Reviews. "
        "Microbiology 8/12 Suppl (2010), S. 740."
    )
    query = "Guzman[1au] AND (((continuing[ti] AND global[ti] AND threat[ti]) OR (continuing[tt] AND global[tt] AND threat[tt])))"
    assert (parsed := parse_reference_text(text, index=1)).first_author == "Guzman"
    assert author_clause_query(["a continuing global threat"], parsed) == query
    row = await _check(text, Crossref(), [dengue])
    assert (reference_verdict(row), row["matched_article"]["pmid"]) == ("FIX", "21079655"), reference_findings(row)
    assert "first_page" in _fields(row) and "journal" not in _fields(row)


async def test_a_year_behind_the_name_belongs_to_the_name() -> None:
    record = CENTRIOLES | {"doi": ""}
    text = "Royfman, A. (2024). Structural Analysis of Sperm Centrioles Using N-STORM. In {} (pp. 103-119)."
    # A book of 2022 has no volume 2022.
    row = await _check_names(text.format("GeNeDis 2022"), record, {}, Crossref())
    assert (reference_verdict(row), _fields(row)) == ("UNSURE", []), reference_findings(row)
    names = {'"Acta Neuropathologica"': ["Acta Neuropathologica"]}
    row = await _check_names(text.format("Acta Neuropathologica 1999"), record, names, Crossref())
    assert (reference_verdict(row), _fields(row)[-1:]) == ("FIX", ["journal"]), reference_findings(row)


async def test_the_meeting_in_the_full_title_of_a_journal_is_its_name() -> None:
    record = DEEP_ORDINAL | {
        "journal": "Medical image computing and computer-assisted intervention : MICCAI ... International Conference on "
        "Medical Image Computing and Computer-Assisted Intervention",
        "journal_abbrev": "Med Image Comput Comput Assist Interv",
    }
    series = Crossref(of_doi={"type": "book-chapter", "container-title": ["Lecture Notes in Computer Science"]})
    text = (
        "Fu, H., Gong, M., & Tao, D. (2018). Deep Ordinal Regression Network for Monocular Depth Estimation. "
        "In {} (pp. 2002-2011)."
    )
    name = "International conference on medical image computing and computer-assisted intervention"
    row = await _check(text.format(name), series, [record])
    assert reference_verdict(row) == "OK", reference_findings(row)
    # Crossref names the series, which says nothing against a name that is nearly PubMed's.
    row = await _check(text.format("23rd Conference on Medical Image Computing and Intervention"), series, [record])
    assert reference_verdict(row) == "UNSURE", reference_findings(row)
    assert "not checked: book (PubMed names only Med Image" in " | ".join(reference_findings(row))


@pytest.mark.parametrize(
    ("place", "verdict"),
    [
        ("in Proc. IEEE Conf. Comput. Vis. Pattern Recognit., 2018, pp. 2002-2011.", "UNSURE"),
        ("in Proc. CVPR, 2018, pp. 2002-2011.", "UNSURE"),
        ("in CVPR 2018, 2018, pp. 2002-2011.", "UNSURE"),
        ("in Proc. Int. Conf. Robot. Autom., 2018, pp. 2002-2011.", "FIX"),
    ],
)
async def test_the_short_names_of_a_conference_are_not_wrong(place: str, verdict: str) -> None:
    text = f"H. Fu, M. Gong, D. Tao, “{DEEP_ORDINAL['title'][:-1]},” {place}"
    work = {"type": "proceedings-article", "container-title": [CVPR_2018]}
    row = await _check(text, Crossref(of_doi=work), [DEEP_ORDINAL])
    assert reference_verdict(row) == verdict, reference_findings(row)
    assert _fields(row) == (["book"] if verdict == "FIX" else [])


async def test_words_between_in_and_the_journal_are_no_title() -> None:
    record = DEEP_ORDINAL | {
        "journal": "Information processing in medical imaging : proceedings of the ... conference",
        "journal_abbrev": "Inf Process Med Imaging",
        "doi": "",
    }
    text = (
        f"H. Fu, M. Gong, D. Tao, “{DEEP_ORDINAL['title'][:-1]},” in International Conference on Information "
        "Processing in Medical Imaging, 2018, pp. 2002-2011."
    )
    row = await _check(text, Crossref(), [record])
    assert "title" in row["matched_fields"], reference_findings(row)
    assert reference_verdict(row) == "UNSURE", reference_findings(row)


async def test_the_chapter_style_of_nature_names_a_book() -> None:
    """``. in Book (eds A & B) pages (Publisher, year)`` was called a wrong journal."""
    cilia = {"type": "book-chapter", "container-title": ["Methods in Molecular Biology", "Cilia"]}
    text = "Royfman, A. Structural Analysis of Sperm Centrioles Using N-STORM. in {} (eds Müller, K. & Sato, H.) {} (Springer, 2024)."
    row = await _check(text.format("Cilia", "103–119"), Crossref(of_doi=cilia), [CENTRIOLES])
    assert reference_verdict(row) == "OK", reference_findings(row)
    row = await _check(text.format("Sleep Medicine", "103–119"), Crossref(of_doi=cilia), [CENTRIOLES])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["book"]), reference_findings(row)
    row = await _check(text.format("Cilia 2022", "103–119"), Crossref(of_doi=cilia), [CENTRIOLES])
    assert (reference_verdict(row), _fields(row)) == ("UNSURE", []), reference_findings(row)
    row = await _check(text.format("Cilia", "203–219"), Crossref(of_doi=cilia), [CENTRIOLES])
    assert (reference_verdict(row), _fields(row)) == ("FIX", ["first_page", "last_page"]), reference_findings(row)


async def test_und_andere_is_no_word_of_the_title() -> None:
    text = f"Umezu, S; Dos Passos Gomes, G u. a.: {TRIPTYCENES['title'][:-1]}. In: Angew Chem Int Ed Engl 56/5 (2017), S. 1298-1302."
    row = await _check(text, Crossref(), [TRIPTYCENES])
    assert reference_verdict(row) == "OK", reference_findings(row)
