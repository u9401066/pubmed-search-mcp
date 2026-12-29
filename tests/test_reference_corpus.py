"""One frozen corpus that every change to the reading of references has to pass.

``ncbi_citations.json`` holds PubMed records as EFetch returned them, each with the four citations that NCBI's own
service prints for it (the text behind PubMed's Cite button): NLM, AMA, APA and MLA; ``{t}`` stands for the title of
the record. ``reference_printers.py`` prints the same records in the styles of publishers. Around them stand the
additions that real lists carry. The wrong references are the same texts held against a record that differs in one
field, texts with an invented co-author, and texts in which a second reference follows the first.

No wrong reference may be called OK. The correct ones that are flagged all the same are named in ``FLAGGED``; a
change may take one away and must not add one.

``uv run python -m tests.test_reference_corpus`` prints every case that is not as it should be.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from functools import partial
from itertools import cycle, islice, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import reference_findings, reference_verdict
from pubmed_search.application.reference_verification.reference_list import split_reference_list
from pubmed_search.application.search.source_models import SourceSearchPage
from tests.fixtures.reference_printers import PRINTERS, references

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

STYLES = ("nlm", "ama", "apa", "mla")
PASSED = frozenset({"OK", "CORRECTED"})
#: Correct references that are flagged all the same, by record and kind.
FLAGGED = {
    # A title that ends in a range of years, with two comments behind it.
    ("36628280", "Comment in: Smith J. Nat Rev Urol. 2010;7(3):120. Jones B. J Urol. 2011;185:12-3. behind mla"),
}
#: The two largest sets of cases are read in parts, which separate processes can share.
PARTS = 4

# Behind the pages, as databases, publishers and the authors of lists write it.
ADDITIONS = (
    "eCollection 2019.",
    "eCollection 2019 Apr.",
    "Print 2019 Mar.",
    "Epub 2018 Nov 9.",
    "Epub 2018 Nov 9. eCollection 2019 Apr.",
    "Online ahead of print.",
    "Collection 2019 Apr.",
    "Published 2019 Mar 4.",
    "Published online March 3, 2019.",
    "Accessed March 3, 2023.",
    "(Accessed: 3 March 2023).",
    "Retrieved March 3, 2023, from https://example.org/x",
    "Available from: https://example.org/paper/2021/63",
    "[Google Scholar] [CrossRef] [PubMed]",
    "[DOI] [PMC free article] [PubMed] [Google Scholar]",
    "Article CAS PubMed PubMed Central Google Scholar",
    "Article  Google Scholar",
    "CrossRef PubMed Google Scholar",
    "View Article PubMed/NCBI Google Scholar",
    "[Abstract/Free Full Text]",
    "[Indexed for MEDLINE]",
    "[PubMed - indexed for MEDLINE]",
    "Review.",
    "Clinical Trial.",
    "Randomized Controlled Trial.",
    "No abstract available.",
    "Free PMC article.",
    "Chinese.",
    "English, French, Spanish.",
    "[Article in Chinese]",
    "Comment in Nat Rev Urol. 2010 Mar;7(3):120.",
    "Comment in: Smith J. Nat Rev Urol. 2010;7(3):120. Jones B. J Urol. 2011;185:12-3.",
    "Comment in: Lancet. 2011 Jan 1;377(9761):20-1.",
    "Erratum in: Lancet. 2011;377:464. Comment in: Lancet. 2011;378:12.",
    "Erratum for: J Nucl Cardiol. 2020 Dec;27(6):1979-1981.",
    "Update in: Nat Struct Mol Biol. 2026 Aug;33(8):1171-1182.",
    "Published correction appears in JAMA. 2022;307(3):250.",
    "Retraction in: Smith J, Doe K. J Clin Oncol. 2022;30(4):456.",
    "Level of evidence: 2b.",
    "Supplementary material available online.",
    "© 2019 The Authors.",
    "Published by Elsevier Inc.",
    "This landmark study (2021; 45 patients) changed practice.",
    "Key reference.",
)
# A second reference: each on a line of its own, and glued to the first.
SECOND = (
    "Pemberton MJ, Chen L. Metformin and the progression of keratoconus in adolescents. Gut. 2014;63(8):1201-9.",
    "Pemberton MJ, Chen L. Metformin and the progression of keratoconus in adolescents. Gut. 2014.",
    "Pemberton MJ, Chen L. Metformin and the progression of keratoconus in adolescents. Gut.",
    "Pemberton MJ, Chen L. Metformin and the progression of keratoconus in adolescents. Submitted.",
    "Pemberton, M. J., & Chen, L. (2014). Metformin and the progression of keratoconus. Gut, 63(8), 1201–1209.",
    "Pemberton, Mary J, and Li Chen. “Metformin and the progression of keratoconus.” Gut vol. 63,8 (2014): 1201-9.",
    "Metformin and the progression of keratoconus in adolescents. Gut. 2014.",
    "Doi, T. (2017). Infection control and invented camel trials in Japan. Tokyo: Iwanami.",
    "Doi T, Suzuki K. An invented trial of metformin in keratoconus. Gut. 2014.",
    "Doi, Y., & Paterson, D. L. (2015). Invented carbapenemases. Seminars in Respiratory Medicine, 36(1), 74–84.",
    "Type 2 diabetes in adults: management. https://www.nice.org.uk/guidance/ng28",
    "World Health Organization fact sheet: obesity and overweight. https://www.who.int/news-room/fact-sheets/311",
    "Level of evidence in keratoconus surgery trials. Gut. 2014.",
    "Supplemental data on metformin and keratoconus. Geneva: WHO; 2019.",
    "Published 2010 trials of metformin in keratoconus. Gut. 2014.",
    "World Health Organization. Global tuberculosis report 2019. Geneva: WHO; 2019.",
    "Review of metformin in keratoconus: a systematic analysis. Gut. 2014;63(8):1201-9.",
    "Clinical trial of metformin in keratoconus. Gut. 2014;63(8):1201-9.",
)


class Case(NamedTuple):
    kind: str
    text: str
    record: dict[str, Any]


class OnePubMed:
    """A PubMed whose every search finds the same record, so that only the comparison decides."""

    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record

    async def find_by_citation(self, **_fields: str) -> str | None:
        return None

    async def fetch_details(self, ids: list[str]) -> list[dict[str, Any]]:
        return [dict(self.record)] if self.record["pmid"] in ids else []

    async def search_page(self, query: str, limit: int = 5, **_: Any) -> SourceSearchPage[dict[str, Any]]:
        return SourceSearchPage(source="pubmed", items=[dict(self.record)][:limit], total=1, query=query)


def _record(stored: dict[str, Any]) -> dict[str, Any]:
    people = [
        {"collective_name": author}
        if isinstance(author, str)
        else dict(zip(("last_name", "fore_name", "initials"), author, strict=True))
        for author in stored["authors"]
    ]
    empty = {"volume": "", "issue": "", "pages": "", "doi": "", "publication_types": [], "comments_corrections": []}
    names = [f"{author.get('last_name', '')} {author.get('initials', '')}".strip() for author in people]
    return empty | stored | {"authors": names, "authors_full": people}


def _read_item(item: dict[str, Any]) -> dict[str, Any]:
    title = item["record"]["title"].rstrip(".")
    texts = {style: item[style].replace("{t}", title) for style in STYLES if style in item}
    return texts | {"record": _record(item["record"])}


CORPUS: list[dict[str, Any]] = [
    _read_item(item)
    for item in json.loads(
        (Path(__file__).parent / "fixtures" / "reference_styles" / "ncbi_citations.json").read_text(encoding="utf-8")
    )
]
IS_NOTICE = re.compile(r"Erratum|Retraction of", re.IGNORECASE)
# Papers with a title, pages and several persons, none of them a notice or an unnumbered preprint.
PLAIN = [
    item
    for item in CORPUS
    if item["record"]["volume"]
    and (item["record"]["pages"] or item["record"].get("article_number"))
    and len(item["record"]["authors_full"]) > 1
    and all(author.get("last_name") for author in item["record"]["authors_full"])
    and not item["record"]["title"].startswith("[")
    and not item["record"].get("book_accession")
    and item["record"].get("authors_complete") is not False
    and all(style in item for style in STYLES)
    and not IS_NOTICE.search(" ".join(item["record"]["publication_types"]))
    and not item["record"]["comments_corrections"]
    # A title that names another paper with its place.
    and not re.search(r"\d{4};|\(\d{4}\)", item["record"]["title"])
]


# Surnames that are also particles, one that holds a common name, and one that nobody has.
INVENTED = (
    ("Du", "KQ"),
    ("Le", "T"),
    ("Quuxberg", "Z"),
    ("Di", "Y"),
    ("Den", "X"),
    ("Lo", "LN"),
    ("Garcia Lopez", "ZQ"),
)
#: How many of the publishers' styles each record is printed in; the styles take turns.
STYLES_PER_RECORD = 4


def correct_references() -> Iterator[Case]:
    for item in CORPUS:
        for style in STYLES:
            if style in item:
                yield Case(f"as printed, {style}", item[style], item["record"])
    styles = cycle(PRINTERS)
    for item in CORPUS:
        texts = references(item["record"])
        for style in islice(styles, STYLES_PER_RECORD):
            if style in texts:
                yield Case(f"as printed, {style}", texts[style], item["record"])
    items = cycle(PLAIN)
    for addition in ADDITIONS:
        for style in STYLES:
            for item in (next(items), next(items)):
                yield Case(f"{addition} behind {style}", f"{item[style]} {addition}", item["record"])


def _other_word(title: str) -> str | None:
    words = [word for word in re.findall(r"[^\W\d_]{6,}", title) if title.count(word) == 1]
    return title.replace(words[len(words) // 2], "keratoconus") if words else None


def _other_digit(value: str) -> str:
    return re.sub(r"\d", lambda digit: str((int(digit[0]) + 3) % 10), value, count=1)


def _with_other_author(
    record: dict[str, Any], position: int, name: tuple[str, str] = ("Quuxberg", "Z")
) -> dict[str, Any]:
    people = [dict(author) for author in record["authors_full"]]
    people[position] = {"last_name": name[0], "fore_name": " ".join(name[1]), "initials": name[1]}
    return record | {"authors_full": people, "authors": [f"{a['last_name']} {a['initials']}" for a in people]}


def _wrong_fields(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The record with another value in one field after the other."""
    pages = "pages" if record["pages"] else "article_number"
    changed = {field: record | {field: _other_digit(record[field])} for field in ("volume", pages, "doi")}
    changed["year"] = record | {"year": str(int(record["year"]) - 2), "electronic_year": ""}
    if title := _other_word(record["title"]):
        changed["title"] = record | {"title": title}
    if re.search(r"\d", record["issue"]):
        changed["issue"] = record | {"issue": _other_digit(record["issue"])}
    changed["first author"] = _with_other_author(record, 0)
    return changed


def invented_references() -> Iterator[Case]:
    """References of the publishers' styles with one wrong field or an invented co-author, held against the record."""
    styles, names = cycle(PRINTERS), cycle(INVENTED)
    for item in PLAIN:
        record = item["record"]
        correct = references(record)
        surnames = {author["last_name"] for author in record["authors_full"]}
        name = next(name for name in names if name[0] not in surnames)
        changed = _wrong_fields(record) | {f"co-author {name[0]}": _with_other_author(record, 1, name)}
        if record["volume"].isdecimal() and (page := re.match(r"\d+(?=-|$)", record["pages"])):
            changed["volume and page"] = record | {"volume": page[0], "pages": record["volume"]}
            changed["second range"] = record | {"pages": f"{record['pages']}, 99999-100004"}
            changed["year as page"] = record | {"pages": record["year"]}
        for field, other in changed.items():
            style = next(styles)
            text = references(other).get(style, "")
            # Some styles leave out the issue, the DOI and all authors after the first.
            if text and text != correct[style] and field != "doi":
                yield Case(f"wrong {field}, {style}", text, record)
        real = record["authors_full"][1]
        for style in ("nlm", "ama"):
            printed = f", {real['last_name']} {real['initials']}"
            if printed in item[style]:
                text = item[style].replace(printed, f", {' '.join(name)}", 1)
                yield Case(f"co-author {name[0]}, {style}", text, record)


def wrong_references(styles: Sequence[str] = STYLES) -> Iterator[Case]:
    """The same texts, held against a record that differs in one field of the citation; two styles share the fields."""
    for number, item in enumerate(PLAIN):
        record = item["record"]
        surnames = [author["last_name"] for author in record["authors_full"]]
        others = [surnames[0], *surnames[2:]]
        changed = _wrong_fields(record) | {"co-author": _with_other_author(record, 1)}
        for style in styles:
            for field, other in islice(changed.items(), (number + STYLES.index(style)) % 2, None, 2):
                told = {
                    "doi": record["doi"] and record["doi"] in item[style],
                    # ``Bottini`` may be half of ``Gloria-Bottini``.
                    "co-author": not any(part in rest for part in surnames[1].split("-") for rest in others)
                    and surnames[1] in item[style].split(".")[0],
                }
                if told.get(field, True):
                    yield Case(f"wrong {field}, {style}", item[style], other)


def glued_references() -> Iterator[Case]:
    for (first, second), style in zip(pairwise(PLAIN), cycle(STYLES), strict=False):
        yield Case(f"two of PubMed, {style}", f"{first[style]} {second[style]}", first["record"])
    for (first, second), style in zip(pairwise(PLAIN), cycle(PRINTERS), strict=False):
        one, other = references(first["record"]), references(second["record"])
        if style in one and style in other:
            yield Case(f"two of PubMed, {style}", f"{one[style]} {other[style]}", first["record"])
    items = cycle(PLAIN)
    for second in SECOND:
        for style in STYLES:
            for item in (next(items), next(items)):
                yield Case(f"{second} behind {style}", f"{item[style]} {second}", item["record"])


async def _verdict(case: Case) -> tuple[str, str]:
    row = await ReferenceVerificationService(OnePubMed(case.record)).verify_reference(case.text, index=1)
    return reference_verdict(row), " | ".join(reference_findings(row))


def _is_flagged(case: Case, verdict: str, findings: str) -> bool:
    if verdict == "UNSURE" and IS_NOTICE.search(" ".join(case.record["publication_types"])):
        # A citation of the notice itself is worth a look; only a wrong remark about it is an error.
        return "->" in findings or "holds more than one" in findings or "none in PubMed" in findings
    return verdict not in PASSED | {"RETRACTED", "CONCERN"}


async def flagged_although_correct(part: slice = slice(None)) -> list[tuple[Case, str, str]]:
    checked = [(case, *await _verdict(case)) for case in list(correct_references())[part]]
    return [result for result in checked if _is_flagged(*result)]


WRONG: dict[str, Callable[[], Iterator[Case]]] = {
    **{f"wrong field, {style}": partial(wrong_references, (style,)) for style in STYLES},
    **{
        f"publishers' styles, part {part + 1}": lambda part=part: islice(invented_references(), part, None, PARTS)
        for part in range(PARTS)
    },
    "two references": glued_references,
}


async def passed_although_wrong(kinds: Sequence[str] = tuple(WRONG)) -> list[tuple[Case, str, str]]:
    checked = [(case, *await _verdict(case)) for kind in kinds for case in WRONG[kind]()]
    return [result for result in checked if result[1] in PASSED]


def _hidden_lines() -> list[str]:
    """Second references that get no row of their own on a line of their own."""
    first, last = PLAIN[0], PLAIN[1]
    return [
        f"{style}: {line}"
        for style in STYLES
        for line in SECOND
        if split_reference_list(f"1. {first[style]}\n{line}\n2. {last[style]}") != [first[style], line, last[style]]
    ]


def _cut_apart() -> list[str]:
    """Additions that get a row of their own on a line of their own."""
    first, last = PLAIN[0], PLAIN[1]
    return [
        f"{style}: {line}"
        for style in STYLES
        for line in ADDITIONS
        if split_reference_list(f"1. {first[style]}\n{line}\n2. {last[style]}")
        != [f"{first[style]} {line}", last[style]]
    ]


@pytest.mark.parametrize("kind", WRONG)
async def test_no_wrong_reference_is_called_ok(kind: str) -> None:
    assert [(case.kind, case.text) for case, _, _ in await passed_although_wrong((kind,))] == []


@pytest.mark.parametrize("part", range(PARTS))
async def test_no_other_correct_reference_is_flagged(part: int) -> None:
    flagged = await flagged_although_correct(slice(part, None, PARTS))
    added = [result for result in flagged if (result[0].record["pmid"], result[0].kind) not in FLAGGED]
    assert added == [], "\n".join(f"{case.kind}: {verdict} {why}" for case, verdict, why in added)


def test_a_line_of_its_own_is_a_row_when_it_is_a_reference() -> None:
    assert _hidden_lines() == []
    assert _cut_apart() == []


def _report() -> None:
    for name, search in (("CORRECT, FLAGGED", flagged_although_correct), ("WRONG, PASSED", passed_although_wrong)):
        results = asyncio.run(search())
        print(f"== {name}: {len(results)}")
        for kind, count in Counter(
            re.sub(r"(?s).* behind (\w+)$", r"behind \1", case.kind) for case, _, _ in results
        ).items():
            print("  ", count, kind)
        for case, verdict, why in results:
            print(f"{case.kind} | {verdict} | {why[:300]} | {case.record['pmid']} | {case.text[:330]}")
    print("== HIDDEN LINES", *_hidden_lines(), "== CUT APART", *_cut_apart(), sep="\n")


if __name__ == "__main__":
    _report()
