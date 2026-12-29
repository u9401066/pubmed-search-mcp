"""Shared JATS parser against the payload shapes Europe PMC and NCBI serve today."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import MagicMock

import pytest

from pubmed_search.application.fulltext.sections import _names, search_pattern, search_sections, select_sections
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.infrastructure.sources.pmc_html import parse_pmc_article_html
from pubmed_search.infrastructure.sources.table_text import MERGED_CELLS_NOTICE, TableCell, table_row_lines
from tests.fixtures.pmc_live_shapes import (
    EFETCH_ABSTRACT_COLLECTION,
    EFETCH_CONFERENCE_ABSTRACT,
    EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE,
    EFETCH_FLOATING_BOX,
    EFETCH_FORMULA_ALTERNATIVES,
    EFETCH_IMAGE_FORMULA,
    EFETCH_IMAGE_TABLE,
    EFETCH_LETTERS,
    EFETCH_MERGED_HEADER_TABLE,
    EFETCH_PANEL_TABLE,
    EFETCH_PDF_ONLY_ABBREVIATIONS,
    EFETCH_PDF_TEXT_BODY,
    EFETCH_TABLE_IN_PARAGRAPH,
    EFETCH_UNMARKED_PDF_NOTICE,
    EUROPE_PMC_CONVERTED,
    EUROPE_PMC_FLOATS_GROUP,
    EUROPE_PMC_PDF_ONLY,
    EUROPE_PMC_SCAN_BODY,
    JAMA_ABSTRACTS,
    NESTED_REVIEW,
    NESTED_SOLUTION,
    NESTED_TRANSLATION,
    PMC_PAGE_PDF_ONLY,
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
        "Zhang et al.[24] | 30 vs. 29 | 74.3 ± 10.6 vs. 75.0 ± 9.9 [a] | II - III",
        "[a] Mean ± standard deviation.",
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

    assert [figure["graphic_hrefs"] for figure in figures] == [["ejanet-41-738-g001.jpg"], ["ejanet-41-738-g002.jpg"]]
    assert figures[1]["caption_text"] == (
        "Forest plot and trial sequential analysis for the incidence of hypotension. "
        "(a) Remimazolam significantly decreased the risk of postinduction hypotension."
    )


def test_thumbnail_is_used_only_when_no_other_graphic_exists() -> None:
    def href(*types: str) -> list[str]:
        graphics = "".join(f'<graphic content-type="{kind}" href="{kind}.file"/>' for kind in types)
        xml = f'<article><body><fig id="f1"><alternatives>{graphics}</alternatives></fig></body></article>'
        return _parse(xml)["figures"][0]["graphic_hrefs"]

    assert href("thumb", "image") == ["image.file"]
    assert href("thumb", "web") == ["web.file"]
    assert href("thumb") == ["thumb.file"]


def test_formulas_are_rendered_once_without_latex_preamble() -> None:
    """The MathML has the symbols themselves; the LaTeX is for an article that has nothing else."""
    assert _content(_parse(EFETCH_FORMULA_ALTERNATIVES), "Methods") == (
        "Let the evidence base form a set T=t_1 of treatments.\n\ny=x (1)"
    )
    only_latex = re.sub(r"<mml:math.*?</mml:math>(?=<inline-graphic)", "", EFETCH_FORMULA_ALTERNATIVES)
    assert _content(_parse(only_latex), "Methods") == (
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


def _results(content: str) -> dict[str, Any]:
    return _parse(f"<article><body><sec><title>Results</title>{content}</sec></body></article>")


def test_a_row_that_only_starts_a_label_over_two_rows_is_left_out() -> None:
    """PMC7487005 Table 1: each label spans an empty row and the row with its values."""
    empty = '<td rowspan="1" colspan="1"/>'
    parsed = _results(
        f"""<table-wrap><label>Table 1.</label><table><thead><tr><th>Characteristic</th><th>All</th><th>p-value</th></tr></thead>
<tbody><tr><td rowspan="2" colspan="1">Age: median years (range)</td>{empty * 2}</tr>
<tr style="border-top: hidden"><td>36 (18–65)</td><td>NS</td></tr>
<tr><td>Secondary outcomes</td>{empty * 2}</tr>
<tr><td rowspan="2">Dose</td><td>5 mg</td>{empty}</tr><tr><td>10 mg</td><td>NS</td></tr></tbody></table></table-wrap>"""
    )
    (table,) = parsed["sections"][0]["tables"]
    assert table["rows"] == [
        ["Characteristic", "All", "p-value"],
        ["Age: median years (range)", "36 (18–65)", "NS"],
        ["Secondary outcomes", "", ""],
        ["Dose", "5 mg", ""],
        ["Dose", "10 mg", "NS"],
    ]
    assert table["text"].count("Age: median years (range)") == 1
    assert not parsed.get("table_gaps")


def test_every_panel_of_a_table_is_printed_in_order() -> None:
    parsed = _results(EFETCH_PANEL_TABLE)
    (table,) = parsed["sections"][0]["tables"]

    lines = table["text"].split("\n")
    panels = ["C-peptide (nmol/l)", "Glucose (mmol/l)", "FT4 (pmol/l)"]
    assert [panel for line in lines for panel in panels if line.startswith(f"| {panel} | ")] == panels
    assert [line.split(" | ")[1] for line in lines if line.startswith("PUQE-24 at inclusion")] == [
        "–0·00",
        "–0·02",
        "–0·05",
    ]
    # The text and the cells hold the same rows: three heading rows and two data rows of each panel.
    assert len(table["rows"]) == 15
    assert [line for line in lines if " | " in line] == [" | ".join(row).strip() for row in table["rows"]]
    assert parsed["table_gaps"] == []


def test_a_part_of_a_panelled_table_has_the_headings_of_its_own_panel() -> None:
    selection = select_sections(_results(EFETCH_PANEL_TABLE), "tables", max_section_chars=1500)

    parts = [section.content for section in selection.sections]
    assert len(parts) == 3
    assert [part.count("PUQE-24 at inclusion") for part in parts] == [1, 1, 1]
    for part, panel in zip(parts, ("C-peptide (nmol", "Glucose (mmol", "FT4 (pmol"), strict=True):
        assert part.startswith("Table 3.\n")
        assert part.count("| Model 1") == 1
        assert panel in part


def test_the_same_table_in_two_markups_is_printed_once() -> None:
    row = "<tr><td>Age</td><td>61</td></tr>"
    same = f"<table><tbody>{row}</tbody></table><table frame='box'>{row.replace('><', '> <')}</table>"

    (section,) = _results(f"<table-wrap><label>Table 1</label><alternatives>{same}</alternatives></table-wrap>")[
        "sections"
    ]

    assert section["content"].split("\n") == ["Table 1", "Age | 61"]
    assert section["tables"][0]["rows"] == [["Age", "61"]]


def test_what_exists_only_as_an_image_leaves_a_mark() -> None:
    cell = (
        '<table-wrap><table><tr><td>Vaccinated</td><td><inline-graphic href="tick.jpg"/></td></tr></table></table-wrap>'
    )
    content = _results(EFETCH_IMAGE_TABLE + EFETCH_IMAGE_FORMULA + cell)["sections"][0]["content"]

    assert content.split("\n") == [
        "Table 1.",
        "Incidence of therapy-associated treatment-emergent adverse events of Interest.",
        "[The source has this table only as an image; its cells are not in this text.]",
        "",
        "An energy conversion of 7700 kcal per kg is assumed to convert energy deficit to weight loss as described by "
        "Equation 1:",
        "[image S2048679024000855_eqnu1.jpg]",
        "",
        "Vaccinated | [image tick.jpg]",
    ]


def test_an_image_beside_the_text_it_shows_is_not_mentioned() -> None:
    figure = '<fig id="f1"><label>Figure 1</label><caption><p>Flow.</p></caption><graphic href="f1.jpg"/></fig>'
    content = _results(f"<p>See {figure}</p>{EFETCH_PANEL_TABLE}")["sections"][0]["content"]

    assert "image" not in content


def test_floating_boxes_and_footnotes_of_a_section_are_not_lost() -> None:
    notes = "<fn-group><fn><p>Ethical approval: No. 20/2.</p></fn></fn-group>"
    parsed = _parse(
        f"<article><body><sec><title>Methods</title><p>Text.</p>{notes}</sec></body>"
        f"<floats-group>{EFETCH_FLOATING_BOX}</floats-group></article>"
    )

    assert _content(parsed, "Methods") == "Text.\n\nEthical approval: No. 20/2."
    assert _content(parsed, "Boxes").startswith("Importance:\nThe gut microbiome")


def test_rows_that_reach_no_text_are_counted() -> None:
    table = "<table-wrap><label>Table 4.</label><table><tr><td>Deaths</td><td>12</td></tr></table></table-wrap>"

    parsed = _results(f"<p>Deaths were rare.</p><question-wrap>{table}</question-wrap>")

    assert parsed["table_gaps"] == [{"table": "Table 4", "missing": 1, "rows": 1}]


def test_a_table_is_compared_with_its_own_rows_and_not_with_the_rest_of_the_text() -> None:
    """Short numbers and "No" are somewhere in every article; that does not show that the table is."""
    rows = "".join(f"<tr><td>{name}</td><td>{n}</td></tr>" for name, n in (("Yes", 1), ("No", 2), ("Yes", 1)))
    table = f"<table-wrap><label>Table 2</label><table>{rows}</table></table-wrap>"

    parsed = _results(f"<p>No event in 12 patients. Yes | 1</p><question-wrap>{table}</question-wrap>")
    assert parsed["table_gaps"] == [{"table": "Table 2", "missing": 3, "rows": 3}]
    assert _results(f"<p>None.</p>{table}")["table_gaps"] == []


def test_a_row_lost_from_a_printed_table_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = "".join(f"<tr><td>{name}</td><td>{n}</td></tr>" for name, n in (("Yes", 1), ("No", 2), ("Yes", 1)))
    lines = table_row_lines
    monkeypatch.setattr("pubmed_search.infrastructure.sources.jats.table_row_lines", lambda rows: lines(rows)[:-1])

    parsed = _results(f"<table-wrap><label>Table 2</label><table>{rows}</table></table-wrap>")

    assert parsed["table_gaps"] == [{"table": "Table 2", "missing": 1, "rows": 3}]


def test_a_conference_abstract_is_its_own_text() -> None:
    parsed = _parse(EFETCH_CONFERENCE_ABSTRACT)
    assert parsed["abstract_record"] is True

    selection = select_sections(parsed, "abstract")
    assert [section.title for section in selection.sections] == [
        "Abstract > Background",
        "Abstract > Methods",
        "Abstract > Results",
    ]
    (methods,) = select_sections(parsed, "methods").sections
    assert methods.content.startswith("A retrospective case series")
    (figure,) = select_sections(parsed, "figures").sections
    assert (figure.content, figure.images) == ("[no caption]", ("ofad500_2179_f1.jpg",))

    # The same front matter of another kind of article says nothing about a missing body.
    other = _parse(EFETCH_CONFERENCE_ABSTRACT.replace('article-type="abstract"', 'article-type="research-article"'))
    assert not other["sections"] and other["abstract"].startswith("Background")


def test_a_withheld_conference_abstract_is_not_taken_for_the_whole_text() -> None:
    from pubmed_search.infrastructure.sources.ncbi_pmc import NCBIPMCClient

    notice = "<!--The publisher of this article does not allow downloading of the full text in XML form.-->"
    parsed = NCBIPMCClient().parse_article_xml(EFETCH_CONFERENCE_ABSTRACT.replace("</front>", f"</front>{notice}"))

    assert parsed["access_restricted"] is True and not parsed["sections"]
    assert parsed["abstract"].startswith("Background")


def test_a_conference_abstract_with_only_a_figure_as_its_body_is_its_own_text() -> None:
    parsed = _parse(EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE)
    assert parsed["abstract_record"] is True and parsed["pdf_only"] is False
    outline = select_sections(parsed, None).outline
    assert [section.title for section in outline] == ["Abstract > Methods:", "Abstract > Results:", "Figures > Figure"]
    assert outline[-1].images == ("10.1177_2325967126S00113-img1.jpg",)
    assert len(search_sections(search_pattern("73.5%"), outline)) == 1

    # An abstract of which PMC has the text only as a PDF is not known to be all of it.
    declared = "<custom-meta><meta-name>pmc-prop-pdf-only</meta-name><meta-value>yes</meta-value></custom-meta>"
    source = EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE.replace("</article-meta>", f"{declared}</article-meta>")
    parsed = _parse(source)
    assert parsed["pdf_only"] is True and not parsed["sections"] and parsed["abstract"].startswith("Methods:")


def test_a_notice_that_there_is_only_a_pdf_is_no_text() -> None:
    pages = EUROPE_PMC_PDF_ONLY[: EUROPE_PMC_PDF_ONLY.index("<body>")] + EUROPE_PMC_SCAN_BODY + "</article>"
    for source in (EUROPE_PMC_PDF_ONLY, EFETCH_PDF_ONLY_ABBREVIATIONS, pages):
        parsed = _parse(source)
        assert parsed["pdf_only"] is True and parsed["sections"] == [] and parsed["abstract"]
        assert not select_sections(parsed, None).body_available
    assert len(_parse(EUROPE_PMC_PDF_ONLY)["references"]) == 1

    page = parse_pmc_article_html(PMC_PAGE_PDF_ONLY, pmcid="PMC5917486")
    assert page["pdf_only"] is True and page["sections"] == [] and page["abstract"]


def test_a_notice_without_a_mark_is_known_by_its_whole_wording() -> None:
    parsed = _parse(EFETCH_UNMARKED_PDF_NOTICE)
    assert parsed["pdf_only"] is True and parsed["sections"] == []
    page = PMC_PAGE_PDF_ONLY.replace(' class="pdf-only-notice"', "")
    assert parse_pmc_article_html(page, pmcid="PMC5917486")["sections"] == []


LICENCE_NOTICE = (
    "The license terms selected by the author(s) for this preprint version do not permit archiving in PMC. "
    "The full text is available from the preprint server."
)


def test_the_licence_notice_of_a_preprint_is_not_its_text() -> None:
    # PMC13618653 on 25 December 2026
    article = (
        '<article article-type="preprint"><front><article-meta><abstract><p>We found it.</p></abstract></article-meta>'
        '</front><body><sec id="sec2"><title>Full Text Availability</title><p>{text}</p></sec></body></article>'
    )
    parsed = _parse(article.format(text=LICENCE_NOTICE))
    assert parsed["licence_notice"] is True and parsed["sections"] == [] and parsed["abstract"] == "We found it."
    assert _parse(article.format(text=f"{LICENCE_NOTICE} We measured it twice."))["sections"]


def test_the_licence_notice_on_a_page_is_not_the_text_of_the_article() -> None:
    page = re.sub(
        r'<section[^>]*class="pdf-only-notice".*?</section>',
        f'<section id="s1"><h2>Full Text Availability</h2><p>{LICENCE_NOTICE}</p></section>',
        PMC_PAGE_PDF_ONLY,
        flags=re.DOTALL,
    )
    assert LICENCE_NOTICE in page
    parsed = parse_pmc_article_html(page, pmcid="PMC5917486")
    assert (parsed["licence_notice"], parsed["pdf_only"], parsed["sections"]) == (True, False, [])


def test_the_abstracts_of_a_meeting_are_read_below_their_titles() -> None:
    parsed = _parse(EFETCH_ABSTRACT_COLLECTION)
    assert parsed["abstract_record"] is False and parsed["left_out"] == []
    selection = select_sections(parsed, None)
    silicone = "Comparison of a novel silicone flexor tendon repair model to a porcine tendon repair model"
    assert [section.title for section in selection.outline] == [
        "Abstract",
        "Development of a Metric Score for a Digital Marker of Head Injury",
        silicone,
        f"{silicone} > Background",
        f"{silicone} > Methods",
        f"{silicone} > Results",
    ]
    first = selection.outline[1].content
    assert first.splitlines()[0] == "Development of a Metric Score for a Digital Marker of Head Injury"
    assert first.splitlines()[2].startswith("Groppell Samantha, Soto-Ruiz Karina; BrainCheck Inc., Houston, Texas, USA")
    assert [passage.where for passage in search_sections(search_pattern("mTBI"), selection.outline)] == [
        "Development of a Metric Score for a Digital Marker of Head Injury"
    ]
    assert [section.title for section in select_sections(parsed, "methods").sections] == [f"{silicone} > Methods"]
    assert select_sections(parsed, silicone).sections == selection.outline[2:]


def test_parts_without_a_title_are_named_by_their_kind_and_author() -> None:
    parsed = _parse(EFETCH_LETTERS)
    selection = select_sections(parsed, None)
    assert selection.body_available
    letter = "Letter (Buonsenso Danilo)"
    assert [section.title for section in selection.outline] == [letter, f"Back matter > {letter} > Footnotes"]
    assert "neurocognitive deficits" in selection.outline[0].content
    assert any("Pfizer and Roche" in section.content for section in selection.outline)
    assert [reference["pmid"] for reference in parsed["references"]] == ["38416429"]


@pytest.mark.parametrize(
    ("nested", "left_out", "absent"),
    [
        (NESTED_REVIEW, ['1 article-commentary "Decision letter"', '1 reply "Author response"'], "other metrics"),
        (NESTED_TRANSLATION, ["1 translation (es)"], "Estudio"),
        (NESTED_SOLUTION, ['1 reply "Soluci\u00f3n del caso:"'], "laparosc"),
    ],
)
def test_other_texts_beside_an_article_are_named_and_not_mixed_in(
    nested: str, left_out: list[str], absent: str
) -> None:
    parsed = _parse(f"<article><body><p>The case.</p></body>{nested}</article>")
    assert parsed["left_out"] == left_out
    assert [section["content"] for section in parsed["sections"]] == ["The case."]
    assert absent not in str(parsed)


def test_reviews_do_not_stand_in_for_a_text_that_is_missing() -> None:
    assert _parse(f"<article><front/>{NESTED_REVIEW}{NESTED_TRANSLATION}</article>")["sections"] == []
    pdf_only = EUROPE_PMC_PDF_ONLY.replace("</article>", f"{NESTED_SOLUTION}</article>")
    assert _parse(pdf_only)["sections"] == []


def test_a_part_that_has_only_a_title_is_reported() -> None:
    empty = '<sub-article article-type="abstract"><front-stub><title-group><article-title>P 12</article-title>'
    source = EFETCH_ABSTRACT_COLLECTION.replace(
        "</article></pmc", f"{empty}</title-group></front-stub></sub-article></article></pmc"
    )
    assert _parse(source)["left_out"] == ["the title of a part without text (P 12)"]


def test_the_names_of_thousands_of_sections_are_looked_up_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """PMC13070663 has 808 abstracts in 4,166 sections; comparing each with all others took minutes."""
    kinds = ("Background", "Methods", "Results", "Conclusions", "Disclosure")
    sections = [
        {"title": kind, "content": "Text.", "path": [f"Abstract {n}"], "part_of": 1}
        for n in range(800)
        for kind in kinds
    ]
    selection = select_sections({"sections": sections}, "methods")
    assert len(selection.sections) == 800
    names = MagicMock(side_effect=_names)
    monkeypatch.setattr("pubmed_search.application.fulltext.sections._names", names)
    assert len(set(selection.available)) == 4000
    assert names.call_count == 4000


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        # PMC11398195: the whole article.
        ("other", "<p>This article has been withdrawn due to a publisher error.</p>"),
        # Only a body that says nothing else is the notice of PMC.
        ("correction", "<p>The full text of this article is available as a PDF. Table 2 has been corrected.</p>"),
        # A list of definitions is the article when the source does not say that its text is elsewhere.
        ("other", "<def-list><def-item><term>HR</term><def><p>hazard ratio</p></def></def-item></def-list>"),
        ("abstract", "<p>Powerpoint presentation available at the congress site.</p>"),
    ],
)
def test_a_short_article_is_still_an_article(kind: str, body: str) -> None:
    parsed = _parse(f'<article article-type="{kind}"><body>{body}</body></article>')
    assert parsed["sections"] and "pdf_only" not in parsed and "abstract_record" not in parsed


def test_text_that_pmc_took_from_the_pdf_is_read_and_its_abstract_is_found_once() -> None:
    abstract = (
        "Recent studies indicated that p16 and p14 inactivation owing to promoter methylation was important for "
        "colorectal tumorigenesis. In this study, we examined the methylation status of these genes in 86 primary "
        "colorectal cancers."
    )
    start = EFETCH_PDF_ONLY_ABBREVIATIONS.index("<abstract>")
    stop = EFETCH_PDF_ONLY_ABBREVIATIONS.index("</abstract>")
    source = f"{EFETCH_PDF_ONLY_ABBREVIATIONS[:start]}<abstract><p>{abstract}</p>{EFETCH_PDF_ONLY_ABBREVIATIONS[stop:]}"
    source = source[: source.index("<body>")] + EFETCH_PDF_TEXT_BODY + "</article></pmc-articleset>"
    selection = select_sections(_parse(source), None)

    def places(wanted: str, *asked: str) -> list[str]:
        sections = select_sections(_parse(source), ",".join(asked) or None).sections
        return [passage.where for passage in search_sections(search_pattern(wanted), sections)]

    assert [section.title for section in selection.outline] == ["Abstract", "Body"]
    assert places("tumorigenesis") == places("86 primary") == ["Abstract"]
    assert places("methylation") == ["Abstract", "Abstract", "Body"]  # The key words are not in the abstract.
    assert places("august 2002") == ["Body"]
    # Alone, the printed pages are searched whole.
    assert places("tumorigenesis", "body") == ["Body"]


@pytest.mark.parametrize(
    ("pattern", "text"),
    [
        ("\u00b5g/mL", "5 \u03bcg/mL"),  # PMC12934426: the keyboard has the micro sign, the article the Greek letter.
        ("follow\u2010up", "The follow-up"),
        (r"a\–b", "a-b"),
        ("\u201cx\u201d", 'an "x"'),
        ("[\u2010-\u2015]free", "a-free"),
        ("[-\u2013]free", "a\u2011free"),
        ("[]\u2013]free", "a-free"),
        ("(?:\u00b5|m)g", "5 \u03bcg"),
        ("\ufb01nal", "final"),
        ("cafe\u0301", "caf\u00e9"),
    ],
)
def test_a_typographic_character_in_a_regular_expression_is_folded_like_the_text(pattern: str, text: str) -> None:
    assert (
        len(search_sections(search_pattern(pattern), select_sections(_results(f"<p>{text}</p>"), None).sections)) == 1
    )


def test_folding_a_regular_expression_keeps_what_it_excludes() -> None:
    selection = select_sections(_results("<p>a-b and a\u2013b.</p>"), None)
    assert not search_sections(search_pattern("a[^\u2013]b"), selection.sections)
    assert not search_sections(search_pattern("a\u2014b"), selection.sections)
    with pytest.raises(re.error):
        search_pattern("(\u00b5g")


def test_words_are_found_however_they_are_typeset() -> None:
    """PMC9291538 has U+2010 in "recurrence-free", PMC13638008 a soft hyphen in "intermediate"."""
    text = "The recurrence\u2010free survival was 84%. An inter\u00admediate in Crohn\u2019s disease (\u22122.6)."
    selection = select_sections(_results(f"<p>{text}</p>"), None)

    def found(wanted: str, *, literal: bool) -> list[str]:
        return [
            passage.text for passage in search_sections(search_pattern(wanted, literal=literal), selection.sections)
        ]

    for literal in (True, False):
        assert found("recurrence-free", literal=literal) == ["The recurrence\u2010free survival was 84%."]
        assert found("recurrence\u2010free", literal=literal) == ["The recurrence\u2010free survival was 84%."]
        for wanted in ("intermediate", "crohn's", "-2.6"):
            assert found(wanted, literal=literal) == ["An intermediate in Crohn\u2019s disease (\u22122.6)."]
        assert found("recurrence free", literal=literal) == []
    assert found("[\u2010-\u2015]free", literal=False) == ["The recurrence\u2010free survival was 84%."]
    assert found("inter\u00admediate", literal=True)


def _linked(*numbers: int) -> str:
    return ", ".join(f'<xref rid="b{number}" ref-type="bibr">[{number}]</xref>' for number in numbers)


@pytest.mark.parametrize(
    ("caption", "cell", "printed"),
    [
        ("Pain, median [interquartile range]", f"20 [{_linked(*range(15, 26))}]", "20 [15\u201325]"),
        ("Pain, median [interquartile range]", f"9.2 [{_linked(7, 8, 9, 10, 11)}] h", "9.2 [7\u201311] h"),
        # A count of studies with their references, a gap in the numbers, and a table without ranges.
        ("Age range of the studies", f"3 [{_linked(12, 13, 14)}]", "3 [[12], [13], [14]]"),
        ("Age range of the studies", f"16 [{_linked(9, 32, 33)}]", "16 [[9], [32], [33]]"),
        ("Included studies", f"4 [{_linked(3, 4, 5)}]", "4 [[3], [4], [5]]"),
    ],
    ids=["quartiles", "decimal value", "count of studies", "gap", "no ranges"],
)
def test_quartiles_tagged_as_references_are_printed_as_a_range(caption: str, cell: str, printed: str) -> None:
    article = parse_jats_article(
        "<article><front><article-meta><title-group><article-title>T</article-title></title-group></article-meta></front>"
        f"<body><sec><title>Results</title><p>Text.</p><table-wrap><caption><p>{caption}</p></caption><table><tbody>"
        f"<tr><td>Score</td><td>{cell}</td></tr></tbody></table></table-wrap></sec></body></article>",
        source="NCBI PMC",
    )
    (table,) = article["sections"][0]["tables"]
    assert table["rows"] == [["Score", printed]]


@pytest.mark.parametrize("text", ["COVID-19 [{}] cases", "type 2 [{}] diabetes", "phase 3 [{}] trials"])
def test_citations_in_a_sentence_stay_links_beside_a_range(text: str) -> None:
    links = _linked(1, 2, 3) if "type" in text else _linked(2, 3, 4) if "phase" in text else _linked(18, 19, 20)
    article = parse_jats_article(
        "<article><front><article-meta><title-group><article-title>T</article-title></title-group></article-meta></front>"
        f"<body><sec><title>Results</title><p>Aged 60 [55\u201370] years, {text.format(links)}.</p></sec></body></article>",
        source="NCBI PMC",
    )
    assert article["sections"][0]["content"].count("], [") == 2


def test_the_copy_of_ncbi_loses_nothing_that_the_copy_of_europe_pmc_shows() -> None:
    """Shapes of PMC12700254, PMC12607216 and PMC12729265, which Europe PMC writes out and NCBI only tags."""
    article = _parse(
        '<article xmlns:ali="http://www.niso.org/schemas/ali/1.0/"><front><article-meta>'
        "<permissions><license><ali:license_ref>https://creativecommons.org/licenses/by/4.0/</ali:license_ref>"
        "<license-p>Open access under CC BY 4.0.</license-p></license></permissions>"
        "<abstract><sec><title>Conclusion</title><p>It works.</p></sec></abstract>"
        '<kwd-group kwd-group-type="npg-subject"><kwd>Health sciences</kwd></kwd-group>'
        '<kwd-group kwd-group-type="author"><title>Keywords</title><kwd>COPD</kwd><kwd>coaching</kwd></kwd-group>'
        "</article-meta></front><body><sec><title>Results</title><p>Text.</p></sec></body><back>"
        "<notes><title>Consent for publication</title><p>Not applicable.</p></notes>"
        "<notes><title>Informed Consent Statement</title><p>Not applicable.</p></notes>"
        '<ref-list><ref id="r1"><mixed-citation publication-type="journal"><person-group><name><surname>Lee</surname>'
        "<given-names>IM</given-names></name></person-group> <article-title>Inactivity</article-title>"
        "<source>Lancet</source><year>2012</year><volume>380</volume><fpage>219</fpage><lpage>229</lpage>"
        '<pub-id pub-id-type="pmid">22818936</pub-id></mixed-citation></ref></ref-list></back></article>'
    )
    assert article["abstract"] == "Conclusion\nIt works.\nKeywords: COPD, coaching"
    assert [(row["title"], row["content"]) for row in article["back_matter"]] == [
        ("Consent for publication", "Not applicable."),
        ("Informed Consent Statement", "Not applicable."),
    ]
    [reference] = article["references"]
    assert reference["text"] == "Lee IM. Inactivity. Lancet. 2012;380:219-229."
    assert reference["pmid"] == "22818936"
    assert article["license"]["text"] == "Open access under CC BY 4.0."


def test_keywords_and_statements_that_are_written_twice_are_shown_once() -> None:
    """Europe PMC's dialect has the keywords in the abstract and repeats the back matter inside the body."""
    article = _parse(
        "<article><front><article-meta><abstract><p>It works.</p><p>Keywords: COPD</p></abstract>"
        "<kwd-group><kwd>COPD</kwd></kwd-group></article-meta></front>"
        '<body><sec><title>Results</title><p>Text.</p></sec><sec sec-type="notes"><title>Consent</title>'
        "<p>Not applicable.</p></sec></body>"
        "<back><notes><title>Consent for publication</title><p>Not applicable.</p></notes></back></article>"
    )
    assert article["abstract"].count("Keywords") == 1
    assert [row["title"] for row in article["back_matter"]] == ["Consent for publication"]


def _keyword_lines(*groups: str) -> list[str]:
    xml = f"<article><front><article-meta><abstract><p>A.</p></abstract>{''.join(groups)}</article-meta></front></article>"
    return _parse(xml)["abstract"].split("\n")[1:]


def test_each_kind_of_keyword_group_is_named_for_what_it_is() -> None:
    """Shapes of PMC6205405, PMC12148311, PMC6015141, PMC11892385 and PMC13310839."""
    own = "<kwd-group><title>{}</title><kwd>Actigraph</kwd><kwd>Type 1 diabetes</kwd></kwd-group>".format
    abbreviations = (
        "<kwd-group><title>Abbreviations</title><kwd>GH, growth hormone</kwd><kwd>CH, other</kwd></kwd-group>"
    )
    mesh = "<kwd-group><title>KEYWORDS (MeSH terms):</title><kwd>Motor activity</kwd></kwd-group>"
    keywords = "Keywords: Actigraph, Type 1 diabetes"

    assert _keyword_lines(abbreviations, own("Keywords")) == ["Abbreviations: GH, growth hormone; CH, other", keywords]
    assert _keyword_lines(mesh, own("AUTHOR\u2019S KEYWORDS:")) == ["KEYWORDS (MeSH terms): Motor activity", keywords]
    translated = '<kwd-group xml:lang="en"><title>Keywords</title><kwd>Risk</kwd></kwd-group>'
    assert _keyword_lines(own("Mots cl\u00e9s"), translated) == [keywords]
    created = '<kwd-group kwd-group-type="{}"><kwd>GM(1, 1) model</kwd><kwd>Mortality</kwd></kwd-group>'.format
    assert _keyword_lines(created("author-created")) == ["Keywords: GM(1, 1) model; Mortality"]
    assert _keyword_lines(created("npg-subject")) == []


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        (
            "{author}<chapter-title>Central hypothyroidism</chapter-title>{editors}<source>The thyroid</source>",
            "Persani L. Central hypothyroidism. In: Braverman LE, Cooper DS, editors. The thyroid. 2013.",
        ),
        (
            "{author}{editors}<source>Usability</source>",
            "Persani L. Braverman LE, Cooper DS, editors. Usability. 2013.",
        ),
        ("{editors}<source>JBI Manual</source>", "Braverman LE, Cooper DS, editors. JBI Manual. 2013."),
        (
            "{author}<part-title>Growth</part-title>{editors}<series>Physiology of Fishes</series>",
            "Persani L. Growth. In: Braverman LE, Cooper DS, editors. Physiology of Fishes. 2013.",
        ),
    ],
)
def test_editors_of_a_book_are_not_listed_as_authors(fields: str, text: str) -> None:
    """Shapes of PMC6205405, PMC13824885, PMC13857725 and PMC11908558."""

    def group(role: str, *names: tuple[str, str]) -> str:
        people = "".join(f"<name><surname>{last}</surname><given-names>{g}</given-names></name>" for last, g in names)
        return f'<person-group person-group-type="{role}">{people}</person-group>'

    author = group("author", ("Persani", "L"))
    citation = fields.format(author=author, editors=group("editor", ("Braverman", "LE"), ("Cooper", "DS")))
    article = _parse(
        f'<article><back><ref-list><ref id="r1"><element-citation publication-type="book">{citation}'
        "<year>2013</year></element-citation></ref></ref-list></back></article>"
    )
    assert [reference["text"] for reference in article["references"]] == [text]


@pytest.mark.parametrize(
    ("statement", "note", "expected"),
    [
        ("Funding: Capes, code 001.", "Funding: Capes, code 001.", [("Funding", "Funding: Capes, code 001.")]),
        ("Supported by CNPq.", "Thesis. Supported by CNPq.", [("Footnotes", "Thesis. Supported by CNPq.")]),
        ("None.", "None.", [("Footnotes", "None."), ("Funding", "None.")]),
    ],
)
def test_a_funding_statement_that_a_footnote_repeats_is_shown_once(
    statement: str, note: str, expected: list[tuple[str, str]]
) -> None:
    """Shapes of PMC10185309 and PMC12148309; "None." can be the answer to another question."""
    article = _parse(
        f"<article><front><article-meta><funding-group><funding-statement>{statement}</funding-statement></funding-group>"
        f"</article-meta></front><body><p>Text.</p></body><back><fn-group><fn><p>{note}</p></fn></fn-group></back></article>"
    )
    assert [(row["title"], row["content"]) for row in article["back_matter"]] == expected


def test_statements_that_a_journal_keeps_in_the_front_matter_are_read() -> None:
    """A search for the conflicts of interest of an article in JAMA or PLOS found nothing and called the text whole."""

    def back_matter(front: str, back: str = "") -> list[tuple[str, str]]:
        article = parse_jats_article(
            f"<article><front><article-meta>{front}</article-meta></front>"
            f"<body><sec><title>Methods</title><p>We measured.</p></sec></body><back>{back}</back></article>",
            source="x",
        )
        return [(row["title"], row["content"]) for row in article["back_matter"]]

    notes = """<author-notes><title>Article Information</title><p><bold>Accepted for Publication:</bold> May 1.</p>
        <corresp><bold>Corresponding Author:</bold> A. Bee</corresp>
        <p content-type="author-contributions"><bold>Author Contributions:</bold> Dr Bee had access.</p>
        <p><italic>Supervision:</italic> Bee.</p>
        <p content-type="COI-statement"><bold>Conflict of Interest Disclosures:</bold> None reported.</p></author-notes>"""
    assert back_matter(notes) == [
        ("Author Contributions", "Author Contributions: Dr Bee had access.\n\nSupervision: Bee."),
        ("Conflict of Interest Disclosures", "Conflict of Interest Disclosures: None reported."),
    ]
    by_type = """<author-notes><fn fn-type="conflict"><p>None declared.</p></fn><fn fn-type="equal"><p>Both alike.</p></fn>
        </author-notes><custom-meta-group><custom-meta><meta-name>pmc-status-live</meta-name><meta-value>yes</meta-value>
        </custom-meta><custom-meta><meta-name>Data Availability</meta-name><meta-value>On request.</meta-value></custom-meta>
        </custom-meta-group>"""
    assert back_matter(by_type) == [("Conflict of Interest", "None declared."), ("Data Availability", "On request.")]
    # What the back matter says too is said once.
    said = "<sec><title>Disclosures</title><p>None declared.</p></sec><sec><title>Data availability</title><p>Open.</p></sec>"
    assert [title for title, _ in back_matter(by_type, said)] == ["Disclosures", "Data availability"]
