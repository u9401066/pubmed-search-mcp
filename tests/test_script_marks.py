"""Superscripts and subscripts: how a title or abstract prints them, and which spellings of a quote match."""

from __future__ import annotations

from typing import Any

import pytest

from pubmed_search.application.evidence_check import EvidenceCheckService, EvidenceItem
from pubmed_search.application.reference_verification.matching import (
    build_comparison,
    is_strong_title_match,
    title_tokens,
)
from pubmed_search.application.reference_verification.parsing import ParsedReference
from pubmed_search.domain.services.article_mapper import plain_abstract_text
from pubmed_search.domain.services.quote_grounding import merged_number, number_in_text, quote_in_source
from pubmed_search.shared.article_identity import plain_title

SOURCE = (
    "CD8+ T cells and CD14+FCN1hi cells (TRM) got 5 × 10^5 cells/mL with 5 × 10^-3 M SO4^2- in 1,204 of 12.5 kg. "
    "Cucumarioside A2-2 and 18F-FDG: log10 2.5, I 2 = 50%, HR 0.5(95%CI 0.3-0.8)."
)


@pytest.mark.parametrize(
    ("markup", "printed"),
    [
        ("cucumarioside A<sub>2</sub>-2", "cucumarioside A2-2"),
        ("CD14<sup>+</sup>FCN1<sup>hi</sup> cells", "CD14+FCN1hi cells"),
        ("[<sup>18</sup>F]FDG at 5 mg kg<sup>-1</sup>", "[18F]FDG at 5 mg kg-1"),
        # Two numbers never run together.
        ("8.28 × 10<sup>9</sup> for 10<sup>-5</sup> M", "8.28 × 10^9 for 10^-5 M"),
        ("log<sub>10</sub>2.5 of IL-12<sub>70</sub>", "log10 2.5 of IL-12_70"),
        ("H<sub>2</sub><sup>18</sup>O", "H2^18O"),
    ],
)
def test_titles_and_abstracts_print_scripts_alike(markup: str, printed: str) -> None:
    assert plain_title(markup) == plain_abstract_text(markup) == printed


@pytest.mark.parametrize(
    "quote",
    [
        "CD8+ T cells",
        "CD8(+) T cells",
        "CD8^+ T cells",
        "CD8^{+} T cells",
        "CD8⁺ T cells",
        "CD8<sup>+</sup> T cells",
        "CD14(+)FCN1(hi) cells (T(RM))",
        "T_RM",
        "5 × 10(5) cells",
        "5 × 10^5 cells",
        "5 × 10^{5} cells",
        r"5 × 10\^5 cells",
        "5 × 10⁵ cells",
        "5 × 10<sup>5</sup> cells",
        "10(-3) M",
        "10⁻³ M",
        "10-3 M",
        "SO4(2-) in",
        "SO₄²⁻ in",
        "SO42- in",
        "A(2)-2 and (18)F-FDG",
        "A₂-2 and ¹⁸F-FDG",
        "log(10)2.5",
        "I (2) = 50%",
        # Brackets of the text itself, cut or whole.
        "(95%CI 0.3-0.8)",
        "HR 0.5(95%CI",
    ],
)
def test_every_spelling_a_reader_can_copy_is_verbatim(quote: str) -> None:
    assert quote_in_source(quote, SOURCE)


@pytest.mark.parametrize(
    "quote",
    [
        "5 × 10^6 cells",
        "5 × 10(6) cells",
        "5 × 10⁶ cells",
        "CD4+ T cells",
        "10^3 M",
        "SO43- in",
        "105 cells",
        "log102.5",
        # A number cut short is another number.
        "5 cells/mL",
        "in 1,204 of 12",
        "in 1",
        "204 of 12.5 kg",
        "5 kg",
    ],
)
def test_a_changed_number_is_refused(quote: str) -> None:
    assert not quote_in_source(quote, SOURCE)


def test_records_that_hold_the_older_spellings_match_too() -> None:
    assert quote_in_source("10^5 CD4+ cells", "gave 10(5) CD4(+) cells")
    assert quote_in_source("10^5 cells", "gave 10⁵ cells")
    assert not quote_in_source("105 cells", "gave 10⁵ cells")
    assert not quote_in_source("10⁵ cells", "gave 105 cells")


async def test_a_lost_superscript_is_named() -> None:
    class Searcher:
        async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
            return [{"pmid": pmid, "title": "T", "abstract": SOURCE} for pmid in pmids]

    quotes = ["got 5 × 105 cells/mL", "got 5 × 107 cells/mL"]
    report = await EvidenceCheckService(Searcher()).check([EvidenceItem("1", quote) for quote in quotes])
    assert [item.problems for item in report.items] == [
        ("quote has 105 where the PubMed record has 10^5",),
        (
            "quote is not verbatim in the PubMed title or abstract; "
            'closest there (80% of the words alike): "got 5 × 10^5 cells/mL"',
        ),
    ]
    assert merged_number("Delirium", "Delirium fell") is None


def test_a_base_or_exponent_is_no_number_of_its_own() -> None:
    assert not number_in_text(10, "a dose of 10^5 cells")
    assert not number_in_text(5, "a dose of 10(5) cells")
    assert number_in_text(8, "8 CD8+ cells")


def test_a_title_is_cited_in_any_spelling() -> None:
    assert title_tokens("CD8(+) cells and CO(2)") == title_tokens("CD8<sup>+</sup> cells and CO<sub>2</sub>")
    assert title_tokens("CD8⁺ cells and CO₂") == title_tokens("CD8+ cells and CO2")


@pytest.mark.parametrize(
    ("cited", "record", "same"),
    [
        # A pasted reference often lacks the space before a bracket; that is no citation error (29978541).
        ("Dementia with lateral sclerosis(ALS): insights", "Dementia with lateral sclerosis (ALS): insights", True),
        ("Anomaly(OHVIRA) and CO(2)", "Anomaly (OHVIRA) and CO<sub>2</sub>", True),
        (
            "Human T(reg) and CD14(+)FCN1(hi) cells",
            "Human T<sub>reg</sub> and CD14<sup>+</sup>FCN1<sup>hi</sup> cells",
            True,
        ),
        ("Q factor of 10(9)", "Q factor of 10<sup>9</sup>", True),
        ("Q factor of 10(8)", "Q factor of 10<sup>9</sup>", False),
        ("Dementia with lateral sclerosis(MS): insights", "Dementia with lateral sclerosis (ALS): insights", False),
    ],
)
def test_spacing_and_scripts_are_no_error_in_a_cited_title(cited: str, record: str, same: bool) -> None:
    parsed = ParsedReference(index=1, raw_text=cited, cleaned_text=cited, title=cited)

    assert build_comparison(parsed, {"title": record})["title"] is same
    assert not same or is_strong_title_match(cited, record)


def test_a_lost_space_and_a_wrong_word_still_leave_a_strong_match() -> None:
    record = "Cognitive decline in amyotrophic lateral sclerosis (ALS) and dementia"
    assert is_strong_title_match("Cognitive declines in amyotrophic lateral sclerosis(ALS) and dementia", record)


def test_hostile_text_is_not_slow() -> None:
    assert not quote_in_source("(1" * 1_000, "a(" * 100_000 + "1^" * 50_000)
