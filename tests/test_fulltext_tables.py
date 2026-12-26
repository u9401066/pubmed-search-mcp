"""What a table row, a mark or one of two versions of a table needs so that it cannot be misread."""

from __future__ import annotations

import pytest

from pubmed_search.application.fulltext.explain import no_figures
from pubmed_search.application.fulltext.sections import (
    find_sections,
    find_tables,
    search_pattern,
    search_sections,
    select_sections,
)
from pubmed_search.application.fulltext.table_context import HEADING_ROW, TableContext, column_headings
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from tests.fixtures.pmc_table_shapes import (
    ADVERSE_EVENTS_TABLE,
    BLANK_LABELS_TABLE,
    GROUPS_WITH_P_VALUES_TABLES,
    MARKED_CELLS,
    NO_HEADINGS_TABLE,
    SIBLING_ROWS_TABLE,
    STRAY_SPACE_TABLE,
    TWO_VERSIONS,
)

#: What is said of a row above when the source indents nothing.
GAP = "last labelled row above with cells empty that this one fills: "


def _parse(body: str, kind: str = "research-article"):
    return parse_jats_article(f'<article article-type="{kind}"><body>{body}</body></article>', source="PMC")


def test_a_matching_row_says_which_part_and_which_groups_it_belongs_to() -> None:
    outline = select_sections(_parse(ADVERSE_EVENTS_TABLE), None).outline

    found = [passage.to_dict() for passage in search_sections(search_pattern(r"^Serious \|", literal=False), outline)]
    assert [(row["where"].partition(", ")[2], row["text"]) for row in found] == [
        ("row 6, indented under Adverse event", "Serious | 8 (2.0) | 8 (8.0)"),
        ("row 8, indented under Infections", "Serious | 1 (0.2) | 1 (1.0)"),
        ("row 14, indented under Adverse event", "Serious | 13 (11.7) | 17 (7.6)"),
        ("row 16, indented under Infections", "Serious | 2 (1.8) | 2 (0.9)"),
    ]
    first = "Treatment-emergent AE > Treatment"
    assert found[0]["columns"] == (
        f"{first} | Risankizumab (n = 407) | Placebo (n = 100) [all values: No. (%) of Patients]"
    )
    assert found[2]["columns"] == (
        f"{first} | Risankizumab/risankizumab (n = 111) | Risankizumab/placebo (n = 225) "
        "[all values: No. (%) of Patients]"
    )


@pytest.mark.parametrize(
    ("table", "pattern", "where"),
    [
        (BLANK_LABELS_TABLE, "Colorectal", "Table 1, row 4, below Cancer type"),
        (STRAY_SPACE_TABLE, "Yes", f"Table 1, row 6, {GAP}Physical impairment (n, %)"),
        (SIBLING_ROWS_TABLE, "External", "Table 2, row 3"),
        (NO_HEADINGS_TABLE, "Caucasian", "Table 1, row 3, indented under Race, n"),
    ],
)
def test_a_blank_label_or_one_stray_space_makes_no_row_the_parent_of_another(
    table: str, pattern: str, where: str
) -> None:
    outline = select_sections(_parse(table), None).outline
    (row,) = search_sections(search_pattern(pattern), outline)
    assert row.where.rpartition(" > ")[2] == where


def test_a_row_of_values_is_never_given_as_the_headings_of_another() -> None:
    outline = select_sections(_parse(NO_HEADINGS_TABLE), None).outline
    (row,) = search_sections(search_pattern("waist"), outline)
    assert row.to_dict()["columns"] == "(the source marks no heading row)"


def _places(rows: list[list[str]], levels: list[float] | None = None) -> list[str]:
    """The place of each row below the first, which holds the headings."""
    table = TableContext(rows, [HEADING_ROW, *(levels or [0] * (len(rows) - 1))])
    return [table.place(index) for index in range(1, len(rows))]


def test_an_indented_row_names_the_row_it_is_indented_under_and_no_older_one() -> None:
    """PMC7172606, and PMC9564758, where Age is no part of the stage."""
    rows = [["", "All"], ["Age"], ["Median", "79"], ["Admitted by surgery", "41"], ["Emergency", "24"], ["Smoker", "5"]]
    assert _places(rows, [0, 4, 0, 4, 0]) == [
        "",
        "indented under Age",
        f"{GAP}Age",
        "indented under Admitted by surgery",
        f"{GAP}Age",
    ]
    rows = [
        ["", "HR", "95% CI"],
        ["Age"],
        ["", "1.02", "1.01"],
        ["Stage"],
        ["IIIC", "Reference", ""],
        ["IV", "1.3", "1.2"],
    ]
    assert _places(rows, [0, 0, 0, 2.5, 2.5])[1:] == [
        "below Age",
        "",
        "indented under Stage",
        f"indented under Stage, {GAP}IIIC",
    ]


def test_a_row_between_two_steps_of_indentation_is_not_passed_over() -> None:
    """PMC9632666: 38 is the number of nurses, not of all frontline workers. PMC12853708: the side of a step length."""
    rows = [
        ["", "n", "%"],
        ["Frontline workers", "783", "82"],
        ["Nurses", "293", "31"],
        ["in United Kingdom", "38", "27"],
    ]
    assert _places(rows, [0, 2.5, 3.75]) == ["", "indented under Frontline workers", ""]
    rows = [["", "Mean"], ["Spatiotemporal parameters"], ["Step length (m)"], ["Affected side", "0.38"]]
    assert _places(rows, [0, 1, 2])[-1] == f"{GAP}Step length (m)"


def test_a_label_that_covers_several_rows_is_as_far_indented_in_each() -> None:
    """PMC3088807: the genotypes of −455T > C are not indented under the polymorphism before them."""
    label = '<tr><td rowspan="2"> {}</td><td>CC</td><td>1.0</td><td/></tr><tr><td>TT</td><td>1.7</td><td>0.03</td></tr>'
    body = '<tr><td colspan="4">BMI ≤ 26</td></tr>' + label.format("−482C > T") + label.format("−455T > C")
    table = f"<table-wrap><label>Table 2</label><table><tbody>{body}{body}</tbody></table></table-wrap>"
    (section,) = find_tables(["all"], select_sections(_parse(table), None).outline)[0]
    context = TableContext(section.rows, section.row_levels)
    assert [context.place(index) for index in range(1, 5)] == [
        "indented under BMI ≤ 26",
        f"indented under BMI ≤ 26, {GAP}−482C > T",
        "indented under BMI ≤ 26",
        f"indented under BMI ≤ 26, {GAP}−455T > C",
    ]


@pytest.mark.parametrize(
    ("rows", "levels", "row"),
    [
        # PMC9724423: a heading that is indented more than its rows.
        (
            [["Sex"], ["Male", "2035", "1.1", ""], ["FPG", "", "", "0.67"], ["< 6.1", "1854", "1.07", ""]],
            [0, 1, 1, 0],
            "FPG",
        ),
        # PMC12879154, PMC13128762 and PMC8061200: a dash, a test statistic, words.
        (
            [["Gender"], ["Male", "2", "1", "3"], ["Job", "", "0.082", "-"], ["Homemaker", "2.9", "0.049", "-"]],
            [],
            "Job",
        ),
        (
            [["Sleep"], ["Good", "2", "1"], ["Time", "", "Q = 3.0"], ["First 6 months", "13", "1.7"]],
            [0, 1, 0, 1],
            "Time",
        ),
        ([["Gender"], ["Male", "28", "69"], ["Relation", "", "(2 missing)"], ["Other", "28", "62"]], [], "Relation"),
        # PMC2551625: the number of all before the values of its groups.
        (
            [
                ["Gender", "", "", "0.37"],
                ["Male", "37", "6", ""],
                ["Site", "61", "", "0.75"],
                ["Distal", "33", "4", ""],
            ],
            [],
            "Site",
        ),
        # The reference group: which variable this row is of is not said.
        ([["BMI"], ["Normal", "1.00", ""], ["High", "0.86", "0.47"]], [], "Normal"),
    ],
)
def test_the_nearest_row_with_a_gap_is_named_whatever_else_it_holds(
    rows: list[list[str]], levels: list[float], row: str
) -> None:
    assert _places([["", "A", "B", "C"], *rows], levels or None)[-1] == GAP + row


def test_an_older_sub_heading_is_not_named_when_a_row_with_a_p_value_is_nearer() -> None:
    """The last row of the first table fills the p value that the row right above it leaves empty."""
    named = []
    for table in GROUPS_WITH_P_VALUES_TABLES:
        (section,) = find_tables(["all"], select_sections(_parse(table), None).outline)[0]
        context = TableContext(section.rows, section.row_levels)
        named.append([context.place(len(section.rows) - back) for back in (2, 1)])
    assert named == [
        [f"{GAP}Shoulder flexion", f"{GAP}Preoperative"],
        [f"{GAP}Obese (>30)", f"{GAP}Food intolerance, n (%)"],
        [f"{GAP}Low IL-6", f"{GAP}Delayed theme recall"],
    ]


def test_rows_above_other_headings_are_not_named_except_the_title_over_these() -> None:
    """PMC13898143 has a title over each part; PMC6667893 goes from one part to another without one."""
    rows = [
        ["Panel A. Scores"],
        ["Cohort", "N", "P"],
        ["HRS", "2142", ""],
        ["ELSA", "6224", "0.2"],
        ["Panel B. Categories"],
        ["Cohort", "Category", "N"],
        ["CHARLS", "1", "9336"],
        ["Other condition", "n (%)", "n (%)"],
        ["Thyroid disease", "67 (11)", "110 (18.5)"],
    ]
    levels = [0, HEADING_ROW, 0, 0, 0, HEADING_ROW, 0, HEADING_ROW, 0]
    table = TableContext(rows, levels)
    assert [table.place(index) for index in (2, 3, 6, 8)] == [
        f"{GAP}Panel A. Scores",
        f"{GAP}HRS",
        f"{GAP}Panel B. Categories",
        "",
    ]


def test_a_label_in_a_heading_cell_with_nothing_beside_it_heads_rows() -> None:
    """PMC13719601 and PMC13713687."""
    head = "<thead><tr><th>Variable</th><th>All</th><th/><th>p</th></tr></thead>"
    body = "".join(
        f"<tr><th>{name}</th><th/><th/><th>{p}</th></tr><tr><td>{first}</td><td>468</td><td>162</td><td/></tr>"
        for name, p, first in (("Age group", "0.001", "18\u201324"), ("Sex", "0.507", "Female"))
    )
    table = f"<table-wrap><label>Table 1</label><table>{head}<tbody>{body}</tbody></table></table-wrap>"
    (row,) = search_sections(search_pattern("Female"), select_sections(_parse(table), None).outline)
    assert row.where == f"Body > Table 1, row 5, {GAP}Sex"
    assert column_headings(row.columns) == "Variable | All |  | p"


def test_headings_that_the_source_does_not_align_with_the_cells_are_not_listed_beside_them() -> None:
    """PMC3409529, whose P values belong to the last three headings, and PMC2740339 with one heading too few."""
    rows = [["Markers", "n", "LRC", "DFS", "OS"], ["P value", "0.117", "0.019", "0.094"], ["p16+", "9", "8", "7", "6"]]
    table = TableContext(rows, [HEADING_ROW, 0, 0])
    assert [column_headings(table.columns(index)) for index in (1, 2)] == [
        "5 headings for 4 cells: not aligned in the source",
        "Markers | n | LRC | DFS | OS",
    ]


def test_a_heading_over_two_columns_and_a_label_over_two_rows_count_for_each_cell() -> None:
    """The cells are counted after the spans are resolved, and a row that is still short after that is named."""
    rows = [
        '<tr><td rowspan="2">Sex</td><td>Male</td><td>1</td><td>2</td></tr>',
        "<tr><td>Female</td><td>3</td><td>4</td></tr>",
        "<tr><td>P value</td><td>0.2</td><td>0.3</td></tr>",
    ]
    table = (
        '<table-wrap><label>Table 1</label><table><thead><tr><th>Variable</th><th>Group</th><th colspan="2">Rate</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></table-wrap>"
    )
    found = search_sections(search_pattern("Female|P value"), select_sections(_parse(table), None).outline)
    assert [(row.text, row.to_dict()["columns"]) for row in found] == [
        ("Sex | Female | 3 | 4", "Variable | Group | Rate | Rate"),
        ("P value | 0.2 | 0.3", "4 headings for 3 cells: not aligned in the source"),
    ]


def test_a_row_after_a_finished_group_is_not_said_to_belong_to_it() -> None:
    rows = [["", "A", "B"], ["Sex", "", ""], ["Male", "1", "2"], ["Female", "3", "4"], ["Age", "50", "51"]]
    assert _places(rows) == ["", *[f"{GAP}Sex"] * 3]


def test_a_row_without_a_label_names_the_one_it_continues() -> None:
    rows = [["Outcome", "Time", "n"], ["Pain", "day 1", "4"], ["", "day 2", "3"]]
    assert TableContext(rows, [HEADING_ROW, 0, 0]).place(2) == "below Pain"


def test_a_heading_over_several_columns_stands_in_each_and_one_over_all_once() -> None:
    rows = [["", "Period 1", "\u2190", "Period 2"], ["", "Mean", "SD", "Mean"], ["LDL", "1", "2", "3"]]
    columns = TableContext(rows, [HEADING_ROW, HEADING_ROW, 0]).columns(2)
    assert column_headings(columns) == " | Period 1 > Mean | Period 1 > SD | Period 2 > Mean"
    assert column_headings(("", "% > A", "% > B")) == " | A | B [all values: %]"


def test_the_versions_of_a_table_in_a_correction_are_named_by_the_notice() -> None:
    parsed = _parse(TWO_VERSIONS, "correction")
    original, right = select_sections(parsed, "table 2").sections
    assert original.path[-1] == 'Table 2 (after "Originally Table 2 was published as:")'
    assert right.path[-1].startswith('Table 2 (after "The correct version of Table 2, with the corrected')
    assert [len(find_tables([name], [original, right])[0]) for name in ("2", "Table 2", original.path[-1])] == [2, 2, 1]
    # The same words before the table of a study say nothing about a version of it.
    assert [table.path[-1] for table in select_sections(_parse(TWO_VERSIONS), "table 2").sections] == ["Table 2"] * 2


@pytest.mark.parametrize(
    ("before", "between", "names"),
    [
        # PMC13886129 and PMC13884359.
        ("<p>The table 1, which previously read as", "<p>but table 1 should have read as", ["previously", "should"]),
        ("<p>Originally published Table 1:", "<p>Corrected Table 1:", ["Originally", "Corrected"]),
        # PMC10688276, PMC13499319 and PMC10765640: a heading of its own.
        ("<p>Incorrect Table 1</p><p>", "<p>Corrected Table 1</p><p>", ["Incorrect Table 1", "Corrected Table 1"]),
        ("<p><bold>Original Table 1</bold> </p><p>", "<p>Table 1, corrected</p><p>", ["Original", "corrected"]),
        # PMC13393091: the lead speaks of a passage, not of the table.
        ("<p>The incorrect passage reads: \u201cPolysaccharides change Alistipes.\u201d</p><p>", "<p>", ["", ""]),
        # Two values are wrong; which version is printed is not said.
        ("<p>Two values in Table 1 were incorrect:</p><p>", "<p>", ["", ""]),
        # PMC10674102, PMC9142497, PMC13871799, PMC12041184 and PMC7606889: the second lead does not name the table.
        ("<p>Table 1 should read:", "<p>instead of:", ["Table 1 should read:", "instead of:"]),
        (
            "<p>The correct version of Table 1 is shown here:",
            "<p>which replaces the previous incorrect version shown here.",
            ["correct version", "previous incorrect version shown here."],
        ),
        ("<p>From:</p><p>", "<p>To:</p><p>", ["From:", "To:"]),
        (
            "<p>Table 1 which previously appeared as",
            "<p>but should have appeared as shown below.",
            ["previous", "should"],
        ),
        ("<p>[Before]</p><p>", "<p>[After]</p><p>", ["[Before]", "[After]"]),
        # PMC5684158, and PMC12920328 with a line break of the markup within the heading.
        ("<p>Error</p><p>", "<p>Correct</p><p>", ["Error", "Correct"]),
        ("<p>Incorrect Table 1</p><p>", "<p>Corrected Table \n<bold>1</bold>\n", ["Incorrect", "Corrected Table 1"]),
        # PMC13284691: further up, only words that name the table and its version count.
        (
            "<p>The original Table 1 appears below.</p><p>Changes are bold.</p><p>",
            "<p>Two authors were incorrect.</p><p>Mean values</p><p>",
            ["The original Table 1 appears below.", ""],
        ),
        # PMC13690087: one corrected table is announced, and the erroneous one follows it without a word.
        ("<p>Errored data in Table 1 is corrected to read:", "<p>", ["Table 1 is corrected to read:", ""]),
        # PMC9927568: the words are about another item.
        ("<p>Page 10, Table 8: a value is wrong; it should appear as shown below.</p><p>", "<p>", ["", ""]),
        # PMC11250195: a sentence about a cell, whose quotation marks follow its colon.
        (
            "<p>In line \u201cx\u201d of the original should read: \u201c++++\u201d instead of: \u201c+++\u201d.",
            "<p>",
            ["", ""],
        ),
        # PMC12690372 has a sentence that is about something else.
        ("<p>The authors regret this.</p><p>", "<p>", ["", ""]),
    ],
)
def test_the_sentence_before_a_corrected_table_is_its_name(before: str, between: str, names: list[str]) -> None:
    table = "<table-wrap><label>Table 1</label><table><tr><td>Age</td><td>{}</td></tr></table></table-wrap></p>"
    parsed = _parse(f"{before}{table.format(1)}{between}{table.format(2)}", "correction")
    titles = [section.path[-1] for section in select_sections(parsed, "tables").sections]
    assert len(titles) == 2
    for title, name in zip(titles, names, strict=True):
        assert name in title and title.startswith("Table 1")
        assert ("(" in title) == bool(name)


@pytest.mark.parametrize(
    ("before", "between", "caption"),
    [
        # PMC12904922, PMC13356090, PMC13197288 and PMC13090021.
        ("Incorrect Table 7", "Correct Table 7", "Table 7 Predictors of moderate perforations"),
        ("Incorrect version of Table 7:", "Correct version of Table 7:", "Table 7 Demographic characteristics"),
        ("Below is the incorrect Table 7.", "Below is the correct Table 7.", "Table 7. Comparison of stages"),
        (
            "[The corrected Table 7 is shown here:]",
            "[The originally published Table 7 is also shown for reference:]",
            "Table 7. Adverse events*",
        ),
        # PMC7834227: the words are in the caption.
        ("", "", "{} Table 7. Predicted epitopes with their score"),
    ],
)
def test_words_above_the_caption_of_a_table_tell_its_versions_apart(before: str, between: str, caption: str) -> None:
    table = "<p>{}</p><table-wrap><table><tr><td>Age</td><td>1</td></tr></table></table-wrap>"
    first, second = (table.format(caption.format(version)) for version in ("Incorrect", "Correct"))
    parsed = _parse(f"<p>{before}</p>{first}<p>{between}</p>{second}", "correction")
    titles = [section.path[-1] for section in select_sections(parsed, "tables").sections]
    assert titles == [
        f'Unnumbered table {number} (after "{" ".join(filter(None, [words, caption.format(version)]))}")'
        for number, words, version in ((1, before, "Incorrect"), (2, between, "Correct"))
    ]


def test_the_caption_below_one_image_is_not_the_name_of_the_next() -> None:
    """PMC13067939, whose second image is Fig. S3."""
    image = '<graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="u{}.jpg"/>'
    body = (
        f"<p>The corrected SI figures are shown below.{image.format(1)}</p><p>Fig. S1: FTIR spectra of AlTCAPc."
        f"{image.format(2)}</p><p>Fig. S3: Powder XRD analysis of AlTCAPc.</p>"
    )
    titles = [section.title for section in select_sections(_parse(body, "correction"), "figures").sections]
    assert titles == [
        'Figures > Image u1.jpg (after "The corrected SI figures are shown below.")',
        "Figures > Image u2.jpg",
    ]


def test_one_heading_names_the_version_of_several_tables() -> None:
    """PMC12528508, and PMC13285011 with a panel of a figure."""
    table = "<table-wrap><label>Table {}</label><table><tr><td>Age</td><td>1</td></tr></table></table-wrap>"
    both = table.format(1) + table.format(2)
    words = ("Incorrect versions of Tables 1 and 2.", "The correct versions of Tables 1 and 2.")
    body = f"<p>{words[0]}</p>{both}<p>{words[1]}</p>{both}"
    outline = select_sections(_parse(body, "correction"), "tables").sections
    assert [section.title for section in outline] == [
        f'Body > Table {number} (after "{text}") (part {part}/2)'
        for part, text in enumerate(words, 1)
        for number in (1, 2)
    ]
    figure = "<fig><label>Fig. 4</label><caption><p>Cells.</p></caption></fig>"
    body = f"<p>Incorrect Fig. 4a (right panel)</p>{figure}<p>Correct Fig. 4a (right panel)</p>{figure}"
    titles = [section.title for section in select_sections(_parse(body, "correction"), "figures").sections]
    assert titles == [
        'Figures > Fig. 4 (after "Incorrect Fig. 4a (right panel)") (part 1/2)',
        'Figures > Fig. 4 (after "Correct Fig. 4a (right panel)") (part 2/2)',
    ]


def test_two_tables_of_one_number_are_counted_when_only_one_has_words_before_it() -> None:
    """PMC13690087: the second one is wrong, and nothing at it says so."""
    table = "<table-wrap><label>Table 3.</label><table><tr><td>Mild</td><td>{}</td></tr></table></table-wrap>"
    body = f"<p>Errored data in Table 3 is corrected to read:</p>{table.format(382)}{table.format(398)}"
    outline = select_sections(_parse(body, "correction"), None).outline
    (found,) = search_sections(search_pattern("398"), outline)
    assert found.where == "Body > Table 3 (part 2/2), row 1"
    (found,) = search_sections(search_pattern("382"), outline)
    assert found.where == 'Body > Table 3 (after "Errored data in Table 3 is corrected to read:") (part 1/2), row 1'
    for section in outline[1:]:
        assert find_sections(section.title, outline) == [section]


def test_a_scanned_page_among_the_floating_items_is_an_image_of_the_source() -> None:
    """PMC5128162, an erratum of 1889."""
    href = 'xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href'
    parsed = parse_jats_article(
        '<article article-type="correction"><body><p>For "lessens" read "increases."</p></body><floats-group>'
        f'<graphic id="sp1" content-type="scanned-page" {href}="indmedgaz70531-0030.jpg"/></floats-group></article>',
        source="PMC",
    )
    outline = select_sections(parsed, None).outline
    assert [section.title for section in outline[1:]] == ["Figures > Image indmedgaz70531-0030.jpg"]
    assert no_figures(outline) == ""


def test_one_sentence_can_introduce_several_tables_that_it_names() -> None:
    """PMC13870546, and PMC12954072 with a list of numbers."""
    table = "<table-wrap><label>Table {}</label><table><tr><td>Age</td><td>1</td></tr></table></table-wrap>"
    for lead, named in (
        ("The corrected Tables 1\u20133 appear below.", "123"),
        ("The original Tables 1, 2, 3 and 4 appear below.", "1234"),
    ):
        body = f"<p>{lead}</p>" + "".join(map(table.format, "1234"))
        titles = [section.path[-1] for section in select_sections(_parse(body, "correction"), "tables").sections]
        assert titles == [f'Table {n} (after "{lead}")' if n in named else f"Table {n}" for n in "1234"]


def test_a_corrected_figure_that_is_a_bare_image_is_listed_with_the_words_before_it() -> None:
    """PMC5829663, PMC12865848 and PMC10427208; an image within a sentence is a symbol."""
    href = 'xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href'
    body = (
        f'<p>The corrected figure 2 is shown below:</p><graphic {href}="corr1f01.jpg"/>'
        f'<p>Figure 1 should read:</p><p> <inline-graphic {href}="f1a.jpg"/> </p>'
        "<p>[Before correction]</p><p>Table 1. Characteristics of the <italic>n</italic> = 9 patients</p>"
        f'<p><graphic {href}="g001.jpg"/></p><p>We write <inline-graphic {href}="i001.jpg"/> for uptake.</p>'
    )
    outline = select_sections(_parse(body, "correction"), None).outline
    figures = find_sections("figures", outline)
    assert [section.path[-1] for section in figures] == [
        'Image corr1f01.jpg (after "The corrected figure 2 is shown below:")',
        'Image f1a.jpg (after "Figure 1 should read:")',
        'Image g001.jpg (after "[Before correction] Table 1. Characteristics of the n = 9 patients")',
    ]
    assert [section.images for section in figures] == [("corr1f01.jpg",), ("f1a.jpg",), ("g001.jpg",)]
    assert no_figures(outline) == ""

    symbol = select_sections(_parse(f'<p>We write <inline-graphic {href}="i001.jpg"/> for uptake.</p>'), None).outline
    assert no_figures(symbol) == "no figures in the source, only images in the text, marked [image ...]"
    assert no_figures(select_sections(_parse("<p>We write x.</p>"), None).outline) == "no figures in the source"


def test_the_versions_of_a_figure_are_named_by_the_headings_over_them() -> None:
    """PMC13741568, and PMC13188444, which speaks of "the original figure" before it prints the corrected one."""
    figure = '<p id="Par6"> <fig id="{}"><label>Fig. 3</label><caption><p>Cells.</p></caption></fig> </p>'
    link = '<xref rid="{0}" ref-type="fig"><bold>3</bold></xref><bold>k</bold>.</p>'
    body = (
        f"<p><bold>Current Fig. </bold>{link.format('Fig1')}{figure.format('Fig1')}"
        f"<p><bold>Correct Fig. </bold>{link.format('Fig2')}{figure.format('Fig2')}"
    )
    titles = [section.path[-1] for section in select_sections(_parse(body, "correction"), "figures").sections]
    assert [title.partition(" (")[2] for title in titles] == [
        'after "Current Fig. 3k.")',
        'after "Correct Fig. 3k.")',
    ]
    lead = (
        "<p>Importantly, the values corresponding to the number of cases were accurate in the original figure; only the "
        "year labels were presented incorrectly.</p>"
    )
    after = "<p>The corrected Figure 3 appears below.</p>"
    (only,) = select_sections(_parse(lead + figure.format("F1") + after, "correction"), "figures").sections
    assert only.path[-1] == "Fig. 3"


@pytest.mark.parametrize("versions", [("Corrected", "Original"), ("Incorrect", "Correct"), ("Former", "Corrected")])
def test_a_table_labelled_with_its_version_keeps_its_label(versions: tuple[str, str]) -> None:
    """PMC12636996, PMC12418638 and PMC12811133."""
    table = "<table-wrap><label>{} Table 1.</label><table><tr><td>Age</td><td>1</td></tr></table></table-wrap>"
    outline = select_sections(_parse("".join(map(table.format, versions))), None).outline
    labels = [section.path[-1] for section in find_tables(["1"], outline)[0]]
    assert labels == [f"{version} Table 1" for version in versions]


@pytest.mark.parametrize(("cell", "text"), MARKED_CELLS.items())
def test_a_raised_mark_is_not_part_of_the_word_and_an_exponent_stays_one(cell: str, text: str) -> None:
    foot = "<p><sup>b</sup>Body mass index.</p><p><sup>e</sup> Mixed models.</p>"
    parsed = _parse(
        f"<table-wrap><label>Table 1</label><table><tr><td>{cell}</td><td>1</td></tr></table>"
        f"<table-wrap-foot>{foot}</table-wrap-foot></table-wrap>"
    )
    assert parsed["sections"][0]["tables"][0]["rows"] == [[text, "1"]]


def test_a_raised_word_in_prose_is_found_as_people_type_it() -> None:
    """PMIDs 34394248, 33396954, 41846299 and 36381958: names, not marks of a note."""
    names = "BRAF<sup>V600E</sup>, Kras<sup>G12D/+</sup>, CD62L<sup>hi</sup> and anti-H-2K<sup>b</sup> mAbs"
    table = '<table-wrap><label>Table 1</label><table><tr><td>A<xref rid="n"><sup>b</sup></xref></td></tr></table></table-wrap>'
    outline = select_sections(_parse(f"<p>{names} at 10<sup>9</sup>/L{table}</p>"), None).outline
    for typed in ("BRAFV600E", "KrasG12D", "CD62Lhi", "anti-H-2Kb mAbs", "10^9/L"):
        assert len(search_sections(search_pattern(typed, literal=True), outline)) == 1
