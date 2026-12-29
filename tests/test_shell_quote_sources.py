"""``pubmed-search check-quotes`` for quotes without a PMID, over a Europe PMC that reads phrases as the real one does."""

# ruff: noqa: F811 - the imported fixtures are the arguments

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.quote_sources import phrases
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from tests.test_shell_command import library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from tests.test_shell_command import Library

#: Of the words that Europe PMC lets any word stand for (tried on 2026-12-29).
_STOP_WORDS = {"a", "an", "and", "are", "in", "is", "not", "of", "on", "the", "to", "was", "were", "with"}
_TRIAL = (
    "Delirium fell from 12.1% to 8.5% with the study drug (P = 0.03). Mortality at 28 days was not significantly "
    "different between the two groups. IL-6 rose in CD4+ T cells and TNF-α ≥ 5 pg/ml was common in older patients."
)


class EuropePMC:
    """Phrases in title and abstract, or anywhere; signs do not count and any word stands for a stop word.

    A word in *marked_up* is never matched there, as "Cmax" with a subscript or an italic P is not by the service.
    """

    def __init__(self, library: Library) -> None:
        self.library = library
        self.full_texts: dict[str, str] = {}
        #: What the search finds although the text cannot be had.
        self.unread: dict[str, str] = {}
        self.preprints: list[dict[str, Any]] = []
        self.queries: list[str] = []
        self.marked_up: set[str] = set()
        self.broken = False

    @staticmethod
    def _has(phrase: str, text: str) -> bool:
        words = [r"\w+" if word in _STOP_WORDS else word for word in re.findall(r"\w+", phrase.lower())]
        return bool(re.search(rf"\b{' '.join(words)}\b", " ".join(re.findall(r"\w+", text.lower()))))

    async def search(self, query: str, limit: int = 10, result_type: str = "lite") -> dict[str, Any]:
        self.queries.append(query)
        if self.broken:
            raise APIRequestError("Europe PMC", status_code=503)
        assert result_type == "core"
        records = [{**row, "pmc_id": f"PMC{pmid}"} for pmid, row in self.library.records.items()] + self.preprints
        found = []
        for row in records:
            text = " ".join(
                "<sub>" if word.strip("()") in self.marked_up else word
                for word in f"{row['title']} {row.get('abstract', '')}".split()
            )
            if "TITLE_ABS" not in query:
                text += f" {(self.full_texts | self.unread).get(row['pmc_id'], '')}"
            wanted = [re.findall(r'"([^"]+)"', part) for part in query.split(" OR ")]
            if hits := [part for part in wanted if all(self._has(phrase, text) for phrase in part)]:
                found.append((len(hits), {"source": "MED", "_epmc_id": "1", "doi": "", **row}))
        found.sort(key=lambda item: -item[0])
        return {"hit_count": len(found), "results": [row for _, row in found[:limit]]}


@pytest.fixture
def europe(library: Library, monkeypatch: pytest.MonkeyPatch) -> EuropePMC:
    found = EuropePMC(library)
    library.add("11", "A trial of a drug for delirium")
    library.records["11"]["abstract"] = _TRIAL
    library.add("12", "Another matter")
    library.records["12"]["abstract"] = "Costs of care rose by one half in ten years."

    async def text(pmcid: str) -> str | None:
        return found.full_texts.get(pmcid)

    monkeypatch.setattr("pubmed_search.presentation.cli.references.get_europe_pmc_client", lambda: found)
    monkeypatch.setattr("pubmed_search.presentation.cli.references._article_text", text)
    return found


def _rows(out: list[str]) -> list[list[str]]:
    return [line.split("\t") for line in out[1:]]


@pytest.mark.parametrize(
    "quote",
    [
        "Delirium fell from 12.1% to 8.5% with the study drug (P = 0.03).",
        "IL-6 rose in CD4+ T cells and TNF-α ≥ 5 pg/ml was common in older patients",
        # Two sentences, and the ways to leave something out.
        "with the study drug (P = 0.03). Mortality at 28 days was not significantly different",
        "Delirium fell from 12.1% ... with the study drug",
        "Delirium fell from 12.1% […] different between the two groups",
        "A trial of a drug for delirium",
    ],
)
def test_the_source_of_a_quote_is_found_and_checked_word_for_word(europe: EuropePMC, shell: Any, quote: str) -> None:
    for line in (f"\t{quote}", quote):
        code, out, err = shell("check-quotes", "-", stdin=line)
        assert [row[:3] for row in _rows(out)] == [["1", "FOUND", "11"]], err
        assert code == 0


@pytest.mark.parametrize(
    "quote",
    [
        "Delirium fell from 12.1% to 9.5% with the study drug (P = 0.03).",
        # Europe PMC finds this one: for it any word stands for "not".
        "Mortality at 28 days was very significantly different between the two groups.",
        "Mortality at 28 days was not significantly different between the three groups.",
    ],
)
def test_an_altered_quote_is_close_and_never_found(europe: EuropePMC, shell: Any, quote: str) -> None:
    code, out, _ = shell("check-quotes", "-", stdin=quote)
    [row] = _rows(out)
    assert (code, row[1], row[2]) == (1, "CLOSE", "11")
    assert "not verbatim" in row[3] and "closest there" in row[3]


def test_several_records_with_the_quote_are_all_named(europe: EuropePMC, library: Library, shell: Any) -> None:
    library.add("13", "Its second report", "Retracted Publication")
    library.records["13"]["abstract"] = _TRIAL
    code, out, _ = shell("check-quotes", "-", stdin="Delirium fell from 12.1% to 8.5% with the study drug")
    [row] = _rows(out)
    assert (code, row[1], row[2]) == (1, "SEVERAL", "11|13") and "13 is RETRACTED" in row[3]
    # A record that a retraction is known of is not simply found.
    del library.records["11"]
    code, out, _ = shell("check-quotes", "-", stdin="Delirium fell from 12.1% to 8.5% with the study drug")
    [row] = _rows(out)
    assert (code, row[1], row[2]) == (1, "RETRACTED", "13") and "quote is verbatim" in row[3]


def test_a_source_that_pubmed_does_not_have_is_named(europe: EuropePMC, shell: Any) -> None:
    europe.preprints = [
        {"pmid": "", "pmc_id": "", "title": "A preprint", "abstract": "Bees prefer blue flowers in the late evening."}
        | {"source": "PPR", "_epmc_id": "PPR7", "doi": "10.1101/7"}
    ]
    code, out, _ = shell("check-quotes", "-", stdin="Bees prefer blue flowers in the late evening.")
    [row] = _rows(out)
    assert (code, row[1], row[2]) == (0, "FOUND", "")
    assert "not in PubMed" in row[3] and "10.1101/7" in row[3]


def test_a_full_text_gives_a_lead_that_says_how_far_it_was_compared(europe: EuropePMC, shell: Any) -> None:
    sentence = "Nurses were trained for two weeks before the first patient was enrolled."
    europe.full_texts["PMC12"] = f"Costs rose.[3] Staff.[4] {sentence}[5] Nothing else."
    code, out, _ = shell("check-quotes", "-", stdin=f"{sentence}\n{sentence.replace('was enrolled', 'not enrolled')}")
    same, other = _rows(out)
    assert (code, same[1], same[2]) == (1, "LEAD", "")
    assert "word for word in the full text of PMC12 (PMID 12)" in same[3]
    assert other[1] == "LEAD" and "only something like it" in other[3] and "word for word" not in other[3]


@pytest.mark.parametrize(
    "quote",
    [
        "The single-dose mean Cmax was higher in adolescents than in adults, and exposure was comparable in both groups.",
        "exposure was comparable in both groups in an unmatched comparison (P = 0.69) and with a matched cohort",
    ],
)
def test_a_word_with_markup_does_not_hide_the_source(
    europe: EuropePMC, library: Library, shell: Any, quote: str
) -> None:
    library.records["12"]["abstract"] = (
        "The single-dose mean Cmax was higher in adolescents than in adults, and exposure was comparable in both groups. "
        "Our exposure was comparable in both groups in an unmatched comparison (P = 0.69) and with a matched cohort."
    )
    europe.marked_up = {"Cmax", "P"}
    code, out, err = shell("check-quotes", "-", stdin=quote)
    assert [row[1:3] for row in _rows(out)] == [["FOUND", "12"]], err
    assert code == 0


def test_an_abstract_that_only_the_full_text_search_finds_is_compared_too(
    europe: EuropePMC, library: Library, shell: Any
) -> None:
    sentence = "Costs of xylitol gum fell."
    library.records["12"]["abstract"] = sentence
    europe.marked_up = {"xylitol", "gum"}
    europe.full_texts["PMC12"] = sentence
    _, out, _ = shell("check-quotes", "-", stdin=sentence)
    assert [row[1:3] for row in _rows(out)] == [["FOUND", "12"]]


def test_the_number_of_a_common_sentence_is_searched_for(europe: EuropePMC, library: Library, shell: Any) -> None:
    for number in range(100, 140):
        library.add(str(number), "A study")
        library.records[str(number)]["abstract"] = f"A total of {number} eligible patients were included in this study."
    [row] = _rows(shell("check-quotes", "-", stdin="A total of 138 eligible patients were included in this study.")[1])
    assert row[1:3] == ["FOUND", "138"]
    # A number that no record has: the nearest record is no source, and most were not even compared.
    code, out, err = shell("check-quotes", "-", stdin="A total of 62 eligible patients were included in this study.")
    [row] = _rows(out)
    assert (code, row[1]) == (1, "CLOSE") and "40 records have words of it, 25 compared" in row[3]
    assert any("can be another study" in line for line in err)


def test_a_full_text_without_the_passage_is_not_called_unread(europe: EuropePMC, shell: Any) -> None:
    quote = "Bees prefer blue flowers ≥ late nurses count them daily ± winters differ in length"
    europe.full_texts["PMC12"] = (
        "Winters differ in length. We never saw that before in our own work here. In the wards, the late nurses count "
        "them daily, which many authors say. Of all insects that we know of, bees prefer blue flowers."
    )
    [row] = _rows(shell("check-quotes", "-", stdin=quote)[1])
    assert row[1] == "LEAD" and "no passage like it" in row[3] and "could not be read" not in row[3]
    del europe.full_texts["PMC12"]
    europe.unread["PMC12"] = quote
    [row] = _rows(shell("check-quotes", "-", stdin=quote)[1])
    assert row[1] == "LEAD" and "could not be read here" in row[3]


def test_no_source_is_not_called_invented_and_a_failure_is_no_answer(europe: EuropePMC, shell: Any) -> None:
    unknown = "Zebrafish raised on oat milk display enhanced schooling precision."
    code, out, err = shell("check-quotes", "-", stdin=f"{unknown}\np = 0.05\n")
    assert [row[1] for row in _rows(out)] == ["NO_SOURCE", "TOO_SHORT"]
    assert code == 1 and any("does not mean that they are invented" in line for line in err)

    europe.broken = True
    code, out, err = shell("check-quotes", "-", stdin=f"11\tDelirium fell from 12.1% to 8.5%\n\t{unknown}\n")
    cited, lost = _rows(out)
    assert cited[1] == "OK" and (lost[1], lost[2]) == ("NOT_CHECKED", "")
    assert "HTTP 503" in lost[3] and "nothing is known" in lost[3]
    assert code == 3 and err[-1].startswith("pubmed-search: INCOMPLETE")


def test_phrases_are_plain_words_of_one_sentence() -> None:
    assert phrases("lower final score (p < 0.05). Early treatment required more casts") == [
        "Early treatment required more casts",
        "lower final score",
    ]
    assert phrases("Hepatitis C virus was found in 1,204 of 17,596 patients") == [
        "Hepatitis C virus was found in 1,204 of 17,596 patients"
    ]
    assert phrases("The CD4+CD8α+ cells don’t divide in culture for days") == ["divide in culture for days"]
    assert phrases("5 of 10 patients") == ["5 of 10 patients"]
    assert not phrases("n = 12 ± 3")
