"""Shared JATS parser against the payload shapes Europe PMC and NCBI serve today."""

from __future__ import annotations

from typing import Any

import pytest

from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.infrastructure.sources.table_text import MERGED_CELLS_NOTICE, TableCell, table_row_lines
from tests.fixtures.pmc_live_shapes import (
    EFETCH_FORMULA_ALTERNATIVES,
    EFETCH_MERGED_HEADER_TABLE,
    EFETCH_TABLE_IN_PARAGRAPH,
    EUROPE_PMC_CONVERTED,
    EUROPE_PMC_FLOATS_GROUP,
    JAMA_ABSTRACTS,
)


def _parse(xml: str) -> dict[str, Any]:
    return parse_jats_article(xml, source="fixture")


def _content(parsed: dict[str, Any], title: str) -> str:
    return next(section["content"] for section in parsed["sections"] if section["title"] == title)


def _license(statement: str) -> dict[str, str] | None:
    xml = (
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta><permissions><license>'
        f"<license-p>{statement}</license-p></license></permissions></article-meta></front></article>"
    )
    return _parse(xml)["license"]


def test_table_inside_a_paragraph_keeps_rows_cells_and_empty_columns() -> None:
    assert _content(_parse(EFETCH_TABLE_IN_PARAGRAPH), "Study Results").split("\n") == [
        "There were no significant differences (Table 1).",
        "Table 1",
        "Demographic and Clinical Characteristic",
        "Characteristics | Group Propofol (n=97) | Group Remimazolam (n=99) | P value",
        "Height, mean (SD), cm | 162.22±8.17 | 162.76±8.31 | 0.646",
        "ASA(II/III), n (%) | | |",
    ]


def test_table_directly_under_a_section_is_kept_in_document_order() -> None:
    parsed = _parse(EUROPE_PMC_CONVERTED)

    blocks = _content(parsed, "Study selection and characteristics").split("\n\n")
    assert blocks[0] == "Flumazenil was used in four trials."
    assert blocks[1].split("\n") == [
        "Table 1",
        "Baseline characteristics of included randomised controlled trials",
        "Ref. | Patients, n Remi vs. Pro | Age (years) Remi vs. Pro | ASA status",
        "Zhang et al.24 | 30 vs. 29 | 74.3 ± 10.6 vs. 75.0 ± 9.9 a | II - III",
        "a Mean ± standard deviation.",
    ]
    assert blocks[2] == "The risk of bias assessment is shown in SDC 2."


def test_merged_header_cells_are_repeated_over_their_columns_and_rows() -> None:
    parsed = _parse(f"<article><body><sec><title>Results</title>{EFETCH_MERGED_HEADER_TABLE}</sec></body></article>")

    # Each value stands under its own arm and statistic.
    assert _content(parsed, "Results").split("\n") == [
        "Table 2.",
        "Outcomes by Intervention Arm, All Participants",
        "Primary outcomes | Intervention (n = 24 657) | Intervention (n = 24 657) | Comparison (n = 24 674) | "
        "Comparison (n = 24 674) | HR (95% CI)a | P valuea",
        "Primary outcomes | Patients with events, No. | Annualized, % | Patients with events, No. | "
        "Annualized, % | HR (95% CI)a | P valuea",
        "CVD (MI, stroke, CVD death) | 5231 | 2.88 | 5324 | 2.92 | 0.99 (0.95-1.02) | .49",
    ]


def _table_lines(*groups: str) -> list[str]:
    table = "".join(f"<tbody>{group}</tbody>" for group in groups)
    parsed = _parse(
        f"<article><body><sec><title>R</title><table-wrap><table>{table}</table></table-wrap></sec></body></article>"
    )
    return _content(parsed, "R").split("\n")


def test_body_rowspans_are_carried_down_and_end_with_their_row_group() -> None:
    assert _table_lines(
        '<tr><td rowspan="3">Death</td><td>30 d</td><td>1</td></tr><tr><td>90 d</td><td>4</td></tr>',
        "<tr><td>Stroke</td><td>30 d</td><td>7</td></tr>",
    ) == ["Death | 30 d | 1", "Death | 90 d | 4", "Stroke | 30 d | 7"]
    # rowspan="0" covers the rest of the group, and an interior span shifts the cells after it.
    assert _table_lines(
        '<tr><td>A</td><td rowspan="0">.03</td><td>1</td></tr><tr><td>B</td><td>2</td></tr><tr><td>C</td><td>3</td></tr>'
    ) == ["A | .03 | 1", "B | .03 | 2", "C | .03 | 3"]


def test_a_sub_heading_across_the_table_is_written_once() -> None:
    assert _table_lines(
        '<tr><td colspan="3" rowspan="1">Safety outcomes</td></tr><tr><td colspan="100%">All</td></tr>'
        "<tr><td>Fall</td><td>1</td><td>2</td></tr>"
    ) == ["Safety outcomes", "All", "Fall | 1 | 2"]


@pytest.mark.parametrize(
    "rows",
    [
        '<tr><td colspan="two">Arm</td><td>P</td></tr>',
        '<tr><td colspan="100000">Arm</td><td>P</td></tr>',
        # The second cell runs into the column that "P" still covers.
        '<tr><td>Arm</td><td rowspan="2">P</td></tr><tr><td colspan="2">x</td><td>y</td></tr>',
    ],
    ids=["not-a-number", "absurd", "overlap"],
)
def test_a_table_that_cannot_be_expanded_says_so(rows: str) -> None:
    lines = _table_lines(rows)

    assert lines[0] == MERGED_CELLS_NOTICE
    assert lines[1] == "Arm | P"


def test_empty_spanning_cells_count_towards_the_expansion_limit() -> None:
    rows = [[TableCell("", "100", "0"), TableCell("x")] for _ in range(800)]

    assert table_row_lines(rows) == [MERGED_CELLS_NOTICE, *["| x"] * 800]


def test_tables_outside_the_body_are_kept_in_their_own_section() -> None:
    parsed = _parse(EUROPE_PMC_FLOATS_GROUP)

    assert [section["title"] for section in parsed["sections"]] == ["1. Introduction", "Tables"]
    assert _content(parsed, "Tables").split("\n") == [
        "Table 1",
        "Examples of cereal recommendations.",
        "Country | Wording",
        "France | 0–4 months: no cereal intake",
        "France | 5–6 months: cereals without gluten",
    ]
    assert [figure["label"] for figure in parsed["figures"]] == ["Figure 1"]


def test_a_floating_table_already_in_the_body_or_without_a_body_adds_no_section() -> None:
    table = '<table-wrap id="t1"><label>Table 1</label></table-wrap>'
    repeated = _parse(
        f"<article><body><sec><title>Results</title>{table}</sec></body><floats-group>{table}</floats-group></article>"
    )
    front_matter_only = _parse(f"<article><front/><floats-group>{table}</floats-group></article>")

    assert [section["title"] for section in repeated["sections"]] == ["Results"]
    assert front_matter_only["sections"] == []


def test_lists_and_boxed_text_are_kept_once() -> None:
    parsed = _parse(EUROPE_PMC_CONVERTED)

    assert _content(parsed, "KEY POINTS").split("\n") == [
        "- First meta-analysis to assess remimazolam for general anaesthesia in the elderly.",
        "- Compared with propofol, remimazolam decreased the risk of hypotension and bradycardia.",
    ]
    assert _content(parsed, "Body") == "This article accompanies the editorial: Hansen, Tom G."


def test_definition_lists_under_a_section_are_kept() -> None:
    parsed = _parse(
        "<article><body><sec><title>Abbreviations</title><def-list><def-item><term>NMA</term>"
        "<def><p>Network meta-analysis</p></def></def-item></def-list></sec></body></article>"
    )

    assert _content(parsed, "Abbreviations") == "NMA: Network meta-analysis"


def test_converted_back_matter_is_not_body_text() -> None:
    parsed = _parse(EUROPE_PMC_CONVERTED)

    assert [section["title"] for section in parsed["sections"]] == [
        "Body",
        "KEY POINTS",
        "Results",
        "Study selection and characteristics",
        "Hypotension",
    ]


def test_publisher_sections_that_only_resemble_back_matter_stay() -> None:
    parsed = _parse(
        '<article><body><sec sec-type="data-availability"><title>Data availability</title><p>On request.</p></sec>'
        '<sec sec-type="supplementary-material"><title>Supplementary material</title><p>See online.</p></sec>'
        "</body></article>"
    )

    assert [section["title"] for section in parsed["sections"]] == ["Data availability", "Supplementary material"]


def test_abstract_headings_are_separated_and_the_generic_title_is_dropped() -> None:
    assert _parse(EUROPE_PMC_CONVERTED)["abstract"].split("\n") == [
        "BACKGROUND",
        "Elderly patients comprise an increasing proportion.",
        "OBJECTIVES",
        "To compare hypotension.",
    ]


def test_full_abstract_wins_over_teaser_and_key_points() -> None:
    assert _parse(JAMA_ABSTRACTS)["abstract"] == "Importance\nPhysical inactivity and sedentary behavior."


def test_a_short_abstract_is_returned_when_it_is_the_only_one() -> None:
    # PMC7092803 declares only abstract-type="summary".
    parsed = _parse(
        '<article><front><article-meta><abstract abstract-type="summary"><title>Summary</title>'
        "<p>In December 2019, a cluster.</p></abstract></article-meta></front></article>"
    )

    assert parsed["abstract"] == "Summary\nIn December 2019, a cluster."


def test_converted_references_take_identifiers_from_ext_links() -> None:
    assert _parse(EUROPE_PMC_CONVERTED)["references"] == [
        {
            "label": "3.",
            "text": "Yang R, Wolfson M, Lewis MC. Unique aspects of the elderly surgical population. "
            "Geriatr Orthop Surg Rehabil 2011; 2:56–64.",
            "pmid": "23569671",
            "doi": "10.1177/2151458510394606",
        }
    ]


@pytest.mark.parametrize(
    ("href", "doi"),
    [
        # PMC10719099: an old SICI DOI, in the canonical lower case of every normalized DOI.
        (
            "10.1002/(SICI)1096-9861(19991220)415:3&lt;285::AID-CNE1&gt;3.0.CO;2-0",
            "10.1002/(sici)1096-9861(19991220)415:3<285::aid-cne1>3.0.co;2-0",
        ),
        # The strict form has no square brackets.
        ("10.1890/0012-9658(2006)87[1:ABC]2.0.CO;2", "10.1890/0012-9658(2006)87[1:ABC]2.0.CO;2"),
        ("https://example.org/not-a-doi", ""),
        ("10.1002/two words<x>", ""),
    ],
)
def test_converted_references_keep_sici_dois(href: str, doi: str) -> None:
    parsed = _parse(
        '<article xmlns:xlink="http://www.w3.org/1999/xlink"><back><ref-list><ref><mixed-citation>Old study.'
        f'<ext-link ext-link-type="doi" xlink:href="{href.replace("<", "&lt;").replace(">", "&gt;")}"/>'
        "</mixed-citation></ref></ref-list></back></article>"
    )

    assert parsed["references"][0]["doi"] == doi


def test_efetch_references_are_readable_and_keep_pub_ids() -> None:
    assert _parse(EFETCH_TABLE_IN_PARAGRAPH)["references"] == [
        {
            "label": "1",
            "text": "Benson DA, Karsch-Mizrachi I, et al. GenBank. Nucleic Acids Res. 2012;40:D48-D53. PMC3245039.",
            "pmid": "22144687",
            "doi": "10.1093/nar/gkr1202",
        },
        {
            "label": "3",
            "text": "Yang R, Wolfson M. Unique aspects of the elderly surgical population. "
            "Geriatr Orthop Surg Rehabil 2011; 2:56–64. 23569671 10.1177/2151458510394606 PMC3597305",
            "pmid": "23569671",
            "doi": "10.1177/2151458510394606",
        },
    ]


def test_figures_in_alternatives_use_the_full_image_and_panel_text() -> None:
    figures = _parse(EUROPE_PMC_CONVERTED)["figures"]

    assert [figure["graphic_href"] for figure in figures] == ["ejanet-41-738-g001.jpg", "ejanet-41-738-g002.jpg"]
    assert figures[1]["caption_text"] == (
        "Forest plot and trial sequential analysis for the incidence of hypotension. "
        "(a) Remimazolam significantly decreased the risk of postinduction hypotension."
    )


def test_thumbnail_is_used_only_when_no_other_graphic_exists() -> None:
    def href(*types: str) -> str:
        graphics = "".join(f'<graphic content-type="{kind}" href="{kind}.file"/>' for kind in types)
        xml = f'<article><body><fig id="f1"><alternatives>{graphics}</alternatives></fig></body></article>'
        return _parse(xml)["figures"][0]["graphic_href"]

    assert href("thumb", "image") == "image.file"
    assert href("thumb", "web") == "web.file"
    assert href("thumb") == "thumb.file"


def test_formulas_are_rendered_once_without_latex_preamble() -> None:
    assert _content(_parse(EFETCH_FORMULA_ALTERNATIVES), "Methods") == (
        r"Let the evidence base form a set \mathbbm{T}=\left\{{t}_1,\dots, {t}_T\right\} of treatments."
        "\n\ny=x (1)"
    )


def test_inline_markup_keeps_its_original_spacing() -> None:
    parsed = _parse(
        "<article><body><sec><title>R</title><p>mg kg<sup>–1</sup> in\n    <italic><bold>n</bold> </italic>of H"
        "<sub>2</sub>O</p></sec></body></article>"
    )

    assert _content(parsed, "R") == "mg kg–1 in n of H2O"


def test_license_url_falls_back_to_the_linked_creative_commons_deed() -> None:
    license_info = _parse(EUROPE_PMC_CONVERTED)["license"]

    assert license_info is not None
    assert license_info["url"] == "https://creativecommons.org/licenses/by/4.0/"


@pytest.mark.parametrize(
    ("statement", "url"),
    [
        # PMC9275254 links the data waiver next to the article license.
        (
            '<ext-link xlink:href="http://creativecommons.org/publicdomain/zero/1.0/">z</ext-link>'
            '<ext-link xlink:href="https://creativecommons.org/licenses/by/4.0/">b</ext-link>',
            "https://creativecommons.org/licenses/by/4.0/",
        ),
        (
            '<ext-link xlink:href="http://creativecommons.org/publicdomain/zero/1.0/">z</ext-link>',
            "http://creativecommons.org/publicdomain/zero/1.0/",
        ),
        ('<ext-link xlink:href="https://www.dovepress.com/terms.php">terms</ext-link>', None),
        ('<ext-link xlink:href="https://example.org/creativecommons.org/licenses/by/4.0/">x</ext-link>', None),
    ],
    ids=["license-before-waiver", "waiver-only", "publisher-terms", "lookalike-host"],
)
def test_license_url_is_only_a_link_the_publisher_declared(statement: str, url: str | None) -> None:
    license_info = _license(statement)

    assert license_info is not None
    assert license_info.get("url") == url
