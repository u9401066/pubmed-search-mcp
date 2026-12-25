"""Shared JATS parser against the payload shapes Europe PMC and NCBI serve today."""

from __future__ import annotations

import re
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
        "Zhang et al.[24] | 30 vs. 29 | 74.3 ± 10.6 vs. 75.0 ± 9.9 a | II - III",
        "a Mean ± standard deviation.",
    ]
    assert blocks[2] == "The risk of bias assessment is shown in SDC 2."


def test_merged_header_cells_keep_every_value_under_its_own_heading() -> None:
    parsed = _parse(f"<article><body><sec><title>Results</title>{EFETCH_MERGED_HEADER_TABLE}</sec></body></article>")

    # Each value stands under its own arm and statistic.
    assert _content(parsed, "Results").split("\n") == [
        "Table 2.",
        "Outcomes by Intervention Arm, All Participants",
        "Primary outcomes | Intervention (n = 24 657) | \u2190 | Comparison (n = 24 674) | \u2190 | "
        "HR (95% CI)[a] | P value[a]",
        "Primary outcomes | Patients with events, No. | Annualized, % | Patients with events, No. | "
        "Annualized, % | HR (95% CI)[a] | P value[a]",
        "CVD (MI, stroke, CVD death) | 5231 | 2.88 | 5324 | 2.92 | 0.99 (0.95-1.02) | .49",
    ]


def test_a_unit_is_not_repeated_over_a_column_it_does_not_belong_to() -> None:
    table = (
        "<thead><tr><th>Outcome</th><th>Drug</th><th>Control</th><th>Risk Ratio</th></tr>"
        '<tr><td></td><td colspan="3" align="center"><italic>no./total no. (%)</italic></td></tr></thead>'
        '<tbody><tr><td>Death</td><td>1/9 (11)</td><td>2/9 (22)</td><td>0.5</td></tr><tr><td>Fall</td><td colspan="3">0</td></tr></tbody>'
    )
    parsed = _parse(
        f"<article><body><sec><title>R</title><table-wrap><table>{table}</table></table-wrap></sec></body></article>"
    )
    assert _content(parsed, "R").split("\n")[1:] == [
        "| no./total no. (%) | \u2190 | \u2190",
        "Death | 1/9 (11) | 2/9 (22) | 0.5",
        "Fall | 0 | 0 | 0",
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


def test_a_table_outside_the_body_belongs_to_the_section_that_cites_it() -> None:
    parsed = _parse(EUROPE_PMC_FLOATS_GROUP)

    [section] = parsed["sections"]
    assert section["title"] == "1. Introduction"
    [table] = section["tables"]
    assert table["text"] in section["content"]
    assert table["header"].split("\n")[-1] == "Country | Wording"
    assert table["text"].split("\n") == [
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
            "Geriatr Orthop Surg Rehabil 2011; 2:56–64. PMID 23569671 10.1177/2151458510394606 PMC3597305",
            "pmid": "23569671",
            "doi": "10.1177/2151458510394606",
        },
    ]


@pytest.mark.parametrize("named", ["PMID: ", "[PubMed: ", "PubMed PMID:"])
def test_a_pmid_the_citation_names_is_not_named_twice(named: str) -> None:
    parsed = _parse(
        f'<article><back><ref-list><ref><mixed-citation>Lee. {named}<pub-id pub-id-type="pmid">123</pub-id>'
        "</mixed-citation></ref></ref-list></back></article>"
    )
    assert parsed["references"][0]["text"] == f"Lee. {named}123"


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

    assert _content(parsed, "R") == "mg kg^–1 in n of H2O"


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


@pytest.mark.parametrize(
    ("formula", "text"),
    [
        # PMC13895390: without its bar and root the weight reads as the number 5921092.
        (
            "<msub><mi>w</mi><mrow><mn>2</mn></mrow></msub><mo>=</mo>"
            "<msqrt><mfrac><mn>592</mn><mn>1092</mn></mfrac></msqrt><mspace/><mtext>and</mtext><mspace/><mi>Z</mi>",
            "w_2=sqrt(592/1092) and Z",
        ),
        (
            "<mi>n</mi><mo>=</mo><mfrac><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow>"
            "<msup><mrow><mo>(</mo><mi>c</mi><mo>-</mo><mi>d</mi><mo>)</mo></mrow><mn>2</mn></msup></mfrac>",
            "n= (a+b)/((c-d)^2)",
        ),
        (
            "<mfrac><mrow><mi>a</mi><mi>b</mi></mrow><mrow><mn>2</mn><mi>c</mi></mrow></mfrac>",
            "(ab)/(2c)",
        ),
        ("<msup><mi>e</mi><mrow><mo>-</mo><mi>x</mi><mi>t</mi></mrow></msup>", "e^(-xt)"),
        ("<msup><mn>10</mn><mrow><mo>−</mo><mn>3</mn></mrow></msup>", "10^−3"),
        ("<mn>2</mn><mfrac><mn>1</mn><mn>2</mn></mfrac><mi>x</mi>", "2 1/2 x"),
        ("<mn>3</mn><msup><mn>10</mn><mrow><mo>−</mo><mn>6</mn></mrow></msup><mn>5</mn>", "3 10^−6 5"),
        ("<msubsup><mi>x</mi><mn>1</mn><mn>2</mn></msubsup><mfenced><mi>a</mi><mi>b</mi></mfenced>", "x_1^2 (a,b)"),
        ("<mover><mi>x</mi><mo>¯</mo></mover><mo>=</mo><msup><mn>37</mn><mo>∘</mo></msup>", "x¯=37∘"),
        ('<mfrac linethickness="0"><mi>n</mi><mi>k</mi></mfrac>', "n ; k"),
    ],
)
def test_a_formula_keeps_its_structure(formula: str, text: str) -> None:
    from pubmed_search.infrastructure.sources.pmc_html import _build_tree, _text

    parsed = parse_jats_article(
        '<article xmlns:mml="http://www.w3.org/1998/Math/MathML"><body><p><mml:math>'
        + re.sub(r"<(/?)(\w)", r"<\1mml:\2", formula)
        + "</mml:math></p></body></article>",
        source="test",
    )
    assert parsed["sections"][0]["content"] == text
    assert _text(_build_tree(f"<p><math>{formula}</math></p>")) == text


def test_every_work_of_every_reference_list_is_kept_once() -> None:
    first = "<ref-list><ref><label>1</label><mixed-citation>A</mixed-citation><mixed-citation>B</mixed-citation></ref></ref-list>"
    parsed = parse_jats_article(
        f"<article><body><p>x</p><sec sec-type='ref-list'>{first}</sec></body><back>{first}"
        "<ref-list><ref><label>2</label><mixed-citation>C</mixed-citation></ref></ref-list></back></article>",
        source="test",
    )
    assert [(row["label"], row["text"]) for row in parsed["references"]] == [("1", "A"), ("1", "B"), ("2", "C")]


def test_the_foot_of_a_table_stands_below_its_data_wherever_the_source_puts_it() -> None:
    """PMC11001591: ``thead``, ``tfoot``, ``tbody``."""
    parsed = _parse(
        "<article><body><sec><title>Results</title><table-wrap><label>Table 1</label><table>"
        "<thead><tr><th>Genotype</th><th>OR</th></tr></thead><tfoot><tr><td colspan='2'>Adjusted for age.</td></tr></tfoot>"
        "<tbody><tr><td>TG</td><td>1.29</td></tr></tbody></table></table-wrap></sec></body></article>"
    )
    lines = _content(parsed, "Results").split("\n")
    assert lines[1:3] == ["Genotype | OR", "TG | 1.29"]
    assert lines[3].startswith("Adjusted for age.")
