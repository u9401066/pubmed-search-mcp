"""Every common citation style gets the same verdict for the same paper.

``pubmed_records.json`` holds PubMed records recorded from a random sample and
chosen for what makes a reference hard to divide: question marks, colons,
quotations and periods inside the title, a translated or two-word title, and
journal names that go on after the cited name. No test uses the network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.locators import read_place
from pubmed_search.application.reference_verification.matching import build_comparison
from pubmed_search.application.reference_verification.parsing import parse_reference_text
from tests.test_reference_verification_corrections import FakePubMed

RECORDS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "reference_styles" / "pubmed_records.json").read_text(encoding="utf-8")
)
STYLES = ("vancouver", "apa", "harvard", "harvard_unquoted", "mla", "chicago", "chicago_author_date", "nature")
FIELDS = ("year", "volume", "first_page", "journal", "first_author")


def _cited(record: dict[str, Any]) -> dict[str, Any]:
    """The parts of a reference as an author would write them."""
    first, last = [*re.split("-", record["pages"], maxsplit=1), ""][:2]
    prefix = re.match(r"[A-Za-z]*", first)
    assert prefix
    if last and last.isdecimal():
        last = prefix[0] + first[len(prefix[0]) : len(first) - len(last)] + last
    title = record["title"].strip("[]")
    return {
        "title": title.removesuffix(".").removesuffix("]"),
        "authors": [(a["last_name"], a["initials"], a["fore_name"] or a["initials"]) for a in record["authors_full"]],
        "journal": re.split(r" : | = |\. ", record["journal"])[0].title().replace(" Of ", " of "),
        "abbreviation": record["journal_abbrev"],
        "year": record["year"],
        "volume": record["volume"],
        "issue": record["issue"],
        "first_page": first,
        "last_page": last,
    }


def _reference(style: str, cited: dict[str, Any]) -> str:
    sentence = cited["title"] if cited["title"][-1] in "?!" else cited["title"] + "."
    volume, issue, year = cited["volume"], cited["issue"], cited["year"]
    pages = "-".join(filter(None, (cited["first_page"], cited["last_page"])))
    parenthesis = f"({issue})" if issue else ""
    initials = [f"{last}, {' '.join(f'{letter}.' for letter in short)}" for last, short, _ in cited["authors"]]
    listed = initials[0] if len(initials) == 1 else f"{', '.join(initials[:-1])} & {initials[-1]}"
    lead = f"{cited['authors'][0][0]}, {cited['authors'][0][2]}"
    if style == "vancouver":
        names = ", ".join(f"{last} {short}" for last, short, _ in cited["authors"])
        return f"{names}. {sentence} {cited['abbreviation']}. {year};{volume}{parenthesis}:{pages}."
    if style == "apa":
        return f"{listed} ({year}). {sentence} {cited['journal']}, {volume}{parenthesis}, {pages.replace('-', '–')}."
    if style == "harvard":
        return f"{listed} ({year}) '{cited['title']}', {cited['journal']}, {volume}{parenthesis}, pp. {pages}."
    if style == "harvard_unquoted":
        return f"{listed}, {year}. {sentence} {cited['journal']}, {volume}{parenthesis}, pp. {pages}."
    if style == "mla":
        number = f", no. {issue}" if issue else ""
        return f"{lead}, et al. “{sentence}” {cited['journal']}, vol. {volume}{number}, {year}, pp. {pages}."
    if style == "chicago":
        number = f", no. {issue}" if issue else ""
        others = [f"{given} {last}" for last, _, given in cited["authors"][1:]]
        names = ", and ".join(filter(None, (", ".join([lead, *others[:-1]]), *others[-1:])))
        return f'{names}. "{sentence}" {cited["journal"]} {volume}{number} ({year}): {pages}.'
    if style == "chicago_author_date":
        return f'{lead}. {year}. "{sentence}" {cited["journal"]} {volume} {parenthesis}: {pages}.'.replace(" :", ":")
    dotted = " ".join(word if len(word) > 7 else f"{word}." for word in cited["abbreviation"].split())
    return f"{listed} {sentence} {dotted} {volume}, {pages.replace('-', '–')} ({year})."


async def _check(text: str, records: list[dict[str, Any]] = RECORDS) -> dict[str, Any]:
    return await ReferenceVerificationService(FakePubMed(records)).verify_reference(text, index=1)


def _explain(row: dict[str, Any]) -> str:
    return f"{row['input_reference']}\n{reference_findings(row)}\n{row['parsed_reference']}"


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("record", RECORDS, ids=lambda record: record["pmid"])
async def test_a_correct_reference_is_ok_in_every_style(style: str, record: dict[str, Any]) -> None:
    row = await _check(_reference(style, _cited(record)))
    assert (reference_verdict(row), row["corrections"]) == ("OK", []), _explain(row)
    assert row["matched_article"]["pmid"] == record["pmid"]


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("field", FIELDS)
async def test_one_wrong_field_is_named_in_every_style(style: str, field: str) -> None:
    for record in RECORDS[STYLES.index(style) % 3 :: 3]:
        cited = _cited(record)
        if field == "journal":
            cited |= {"journal": "Annals of Improbable Research", "abbreviation": "Ann Improbable Res"}
        elif field == "first_author":
            cited["authors"] = [("Quux", "Z", "Zoe"), *cited["authors"][1:]]
        elif field == "first_page":
            cited["first_page"] = re.sub(r"\d+", lambda digits: str(int(digits[0]) - 1), cited["first_page"])
        else:
            cited[field] = str(int(re.sub(r"\D.*", "", cited[field])) - 3)
        row = await _check(_reference(style, cited))
        assert reference_verdict(row) == "FIX", _explain(row)
        assert [item["field"] for item in row["corrections"]] == [field], _explain(row)


@pytest.mark.parametrize("style", STYLES)
async def test_an_invented_reference_is_not_found_in_any_style(style: str) -> None:
    cited = _cited(RECORDS[0]) | {
        "title": "Do lunar tides predict adherence to statins? A registry study of coastal clinics",
        "authors": [("Quux", "Z", "Zoe"), ("Grault", "B", "Ben")],
        "volume": "31",
        "first_page": "411",
        "last_page": "419",
    }
    row = await _check(_reference(style, cited))
    assert reference_verdict(row) == "NOT_FOUND", _explain(row)
    assert "locator_search" in row["attempted_strategies"] and "text_search" in row["attempted_strategies"]


async def test_a_paper_is_found_although_its_title_and_journal_are_not_told_apart() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "6063533")
    text = "Rachman S - Studies in desensitization. IV. Optimum degree of anxiety-reduction / Behav Res Ther 1967 / 5 / 249"
    row = await _check(text)
    assert row["matched_article"]["pmid"] == record["pmid"], _explain(row)
    assert reference_verdict(row) != "NOT_FOUND"


async def test_a_reference_that_cannot_be_read_is_not_called_not_found() -> None:
    row = await _check("Quux Z, personal notes on tidal medicine, available on request")
    assert row["status"] == "unresolved" and row["parsed_reference"]["unread_fields"]
    assert reference_verdict(row) == "UNSURE"
    assert any("could be read in this text" in finding for finding in reference_findings(row))


@pytest.mark.parametrize("wrong", ["volume", "first_author"])
async def test_a_paper_is_told_from_more_namesakes_than_one_search_returns(wrong: str) -> None:
    record = next(item for item in RECORDS if item["pmid"] == "23439748") | {"title": "Readers' forum."}
    author = {"last_name": "Kim", "fore_name": "Ann", "initials": "A"}
    others = [
        record
        | {
            "pmid": str(number),
            "volume": str(number),
            "pages": str(number),
            "authors": ["Kim A"],
            "authors_full": [author],
        }
        for number in range(40, 55)
    ]
    cited = _cited(record) | ({"volume": "99"} if wrong == "volume" else {"authors": [("Quux", "Z", "Zoe")]})
    row = await _check(_reference("harvard", cited), [*others, record])
    assert row["matched_article"]["pmid"] == record["pmid"], _explain(row)
    assert (reference_verdict(row), [item["field"] for item in row["corrections"]]) == ("FIX", [wrong]), _explain(row)


async def test_another_paper_at_the_cited_place_is_not_the_cited_work() -> None:
    # ECitMatch answers with whatever stands at journal, year, volume and page.
    class Lenient(FakePubMed):
        async def find_by_citation(self, *args: Any, **fields: str) -> str | None:
            return "17686908"

    text = "Quux Z. Lunar tides and adherence to statins in coastal clinics. J Neurophysiol. 2007;98(4):2168-81."
    row = await ReferenceVerificationService(Lenient(RECORDS)).verify_reference(text, index=1)
    assert reference_verdict(row) == "NOT_FOUND", _explain(row)
    assert row["cited_place"]["starts_here"][0]["pmid"] == "17686908"


async def test_a_wrong_page_that_belongs_to_another_paper_of_the_author_is_corrected() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "17686908")
    other = record | {"pmid": "99", "title": "Another paper of the same group.", "pages": "2200-9"}

    class AtPlace(FakePubMed):
        async def find_by_citation(self, *args: Any, **fields: str) -> str | None:
            return "99"

    text = _reference("vancouver", _cited(record) | {"first_page": "2200", "last_page": "2209"})
    row = await ReferenceVerificationService(AtPlace([other, record])).verify_reference(text, index=1)
    assert row["matched_article"]["pmid"] == record["pmid"], _explain(row)
    assert {item["field"] for item in row["corrections"]} == {"first_page", "last_page"}


async def test_a_title_word_that_pubmed_reads_as_an_operator_is_not_searched() -> None:
    record = next(item for item in RECORDS if item["pmid"] == "23439748")
    pubmed = FakePubMed([record])
    cited = _cited(record) | {"journal": "Annals of Improbable Research"}
    await ReferenceVerificationService(pubmed).verify_reference(_reference("harvard", cited), index=1)
    queries = [query for query, _ in pubmed.search_calls]
    assert queries and not any("or[ti]" in query.replace("(", "").split(" ") for query in queries)


@pytest.mark.parametrize(
    ("cited", "title", "abbreviation", "same"),
    [
        (
            "European spine journal",
            "European spine journal : official publication of the European Spine Society",
            "Eur Spine J",
            True,
        ),
        (
            "Radiotherapy & Oncology",
            "Radiotherapy and oncology : journal of the European Society for Therapeutic Radiology and Oncology",
            "Radiother Oncol",
            True,
        ),
        ("Science", "Science (New York, N.Y.)", "Science", True),
        ("Chinese Journal of Plastic Surgery", "Zhonghua zheng xing = Chinese journal of plastic surgery", "ZZX", True),
        ("Physical Review E", "Physical review. E, Statistical physics, plasmas, fluids", "Phys Rev E", True),
        (
            "Proc. Natl Acad. Sci. USA",
            "Proceedings of the National Academy of Sciences of the United States of America",
            "Proc Natl Acad Sci U S A",
            True,
        ),
        (
            "PNAS",
            "Proceedings of the National Academy of Sciences of the United States of America",
            "Proc Natl Acad Sci U S A",
            True,
        ),
        ("NEJM", "The New England journal of medicine", "N Engl J Med", True),
        # The beginning of a longer name is another journal.
        ("Circulation", "Circulation. Heart failure", "Circ Heart Fail", False),
        ("Brain", "Brain, behavior, and immunity", "Brain Behav Immun", False),
        ("Journal of Biochemistry", "Journal of biochemistry and molecular biology", "J Biochem Mol Biol", False),
        ("Nature", "Nature medicine", "Nat Med", False),
    ],
)
def test_the_names_of_one_journal(cited: str, title: str, abbreviation: str, same: bool) -> None:
    parsed = parse_reference_text(f'Smith, John. "A Title." {cited}, vol. 3, 1999, pp. 1-9.', index=1)
    comparison = build_comparison(parsed, {"journal": title, "journal_abbrev": abbreviation})
    assert (parsed.journal.rstrip("."), comparison["journal"]) == (cited, same)


@pytest.mark.parametrize(
    ("text", "name", "place"),
    [
        ("Gut, vol. 32, no. 1, 1983, pp. 20-23.", "Gut", ("32", "1", "20", "23", "1983")),
        ("Gut 32, no. 1 (January 1983): 20–23", "Gut", ("32", "1", "20", "23", "1983")),
        ("Gut 32, no. 1 (1983): 1873", "Gut", ("32", "1", "1873", "", "1983")),
        ("Gut. 1983 Jan 5;32(1):20-3", "Gut", ("32", "1", "20", "23", "1983")),
        ("J. Mol. Biol. 215, 403–410 (1990)", "J. Mol. Biol", ("215", "", "403", "410", "1990")),
        ("Gut 32 Suppl 1, S5-S9 (1983)", "Gut", ("32", "Suppl 1", "S5", "S9", "1983")),
        ("Cancers (Basel) 11 (2019)", "Cancers (Basel)", ("11", "", "", "", "2019")),
        ("No Shinkei Geka 11, 1-5 (1983)", "No Shinkei Geka", ("11", "", "1", "5", "1983")),
        ("J Bone Joint Surg. American volume 31A, no. 4, 1949, p. 889", "J Bone Joint Surg. American volume", None),
        ("Gut, vol. 32, 1983, pp. 57-62, vi", "Gut", ("32", "", "57", "62", "1983")),
        ("Gut, 32, 1, 20-23", "Gut", ("32", "1", "20", "23", "")),
        ("A title that ends without a place", "A title that ends without a place", ("", "", "", "", "")),
    ],
)
def test_the_place_is_read_from_the_end(text: str, name: str, place: tuple[str, ...] | None) -> None:
    found = read_place(text)
    assert text[: found.start] == name
    if place:
        locator = found.locator
        assert (locator.volume, locator.issue, locator.first_page, locator.last_page, found.year) == place


def test_authors_written_out_in_full_are_read_by_surname() -> None:
    text = 'Van den Berg, Jan P., Mary Ann O\'Neill, and Li Wei. "A Title." Gut 3 (1999): 1.'
    assert parse_reference_text(text, index=1).authors == ("Van den Berg", "O'Neill", "Wei")
    assert parse_reference_text("Smith JR Jr, Kaplun SIa. A title. Gut. 1999;3:1.", index=1).authors == (
        "Smith",
        "Kaplun",
    )


@pytest.mark.parametrize(
    ("cited", "recorded"),
    [
        ("Muller", "Müller"),
        ("Mueller", "Müller"),
        ("Müller", "Mueller"),
        ("Ostergaard", "Østergaard"),
        ("Weiß", "Weiss"),
    ],
)
def test_a_surname_may_be_transcribed(cited: str, recorded: str) -> None:
    parsed = parse_reference_text(f"{cited}, K. (1985) 'A title', Gut, 3(1), pp. 1-4.", index=1)
    article = {"title": "A title.", "authors_full": [{"last_name": recorded, "initials": "K"}]}
    assert build_comparison(parsed, article)["first_author"] is True
