"""Tables that the results cite, and where the source has them."""

from __future__ import annotations

from pubmed_search.application.fulltext.cited_items import tables_elsewhere, tables_left_out
from pubmed_search.application.fulltext.sections import select_sections, without_sections


def test_the_tables_of_the_results_are_found_behind_the_methods() -> None:
    parsed = {
        "sections": [
            {
                "title": "Statistics",
                "path": ["Methods"],
                "content": "We used R.\n\nTable 1. A\n\nTable 2. B",
                "tables": [{"text": "Table 1. A", "id": "T1"}, {"text": "Table 2. B", "id": "T2"}],
            },
            {"title": "Results", "content": "In Table 1, 2 deaths; costs rose (Table 2).", "links": ["T1", "T2", "R9"]},
            {"title": "Discussion", "content": "As Table 1 shows, deaths fell.", "links": ["T1"]},
        ]
    }

    def asked(sections: str) -> tuple[list[str], str]:
        selection = select_sections(parsed, sections)
        return tables_elsewhere(selection.sections, selection.outline)

    assert asked("results") == (
        ["1", "2"],
        "the text cites Tables 1, 2, which the source has under Methods > Statistics",
    )
    assert asked("results,table 2")[0] == ["1"]
    assert asked("discussion") == asked("results,methods") == ([], "")


def test_only_a_link_of_the_source_cites_a_table() -> None:
    """PMID 27160107: "As indicated in Table 1, 23 studies met our search criteria" cites no Table 23."""
    parsed = {
        "sections": [
            {"title": "Methods", "content": "Table 23. A", "tables": [{"text": "Table 23. A", "id": "T23"}]},
            {
                "title": "Results",
                "content": "As indicated in Table 1, 23 studies met our search criteria.",
                "links": [],
            },
        ]
    }
    selection = select_sections(parsed, "results")
    assert tables_elsewhere(selection.sections, selection.outline) == ([], "")


def test_every_table_that_went_with_a_skipped_section_is_named() -> None:
    """PMC7096724: both tables of the results stand under the discussion, and only one is cited in the results."""
    parsed = {
        "sections": [
            {"title": "Methods", "content": "Scores are provided in table 1.", "links": ["T1"]},
            {"title": "Results", "content": "Table 2 has the trials.", "links": ["T2"]},
            {
                "title": "Discussion",
                "content": "Table 1. A\n\nTable 2. B",
                "tables": [{"text": "Table 1. A", "id": "T1"}, {"text": "Table 2. B", "id": "T2"}],
            },
        ]
    }
    outline = select_sections(parsed, None).outline

    def skipped(*names: str) -> tuple[list[str], str]:
        return tables_left_out(without_sections(names, outline)[0], outline)

    assert skipped("discussion") == (["1", "2"], "Tables 1, 2 stand under Discussion and went with it")
    assert skipped("methods") == ([], "")


def test_only_the_heading_that_was_left_out_is_named_not_those_below_it() -> None:
    parsed = {
        "sections": [
            {"title": title, "path": ["3. Results", title], "content": text, "tables": [{"text": text, "id": f"T{n}"}]}
            for n, title in enumerate(("3.1. Yield", "3.2. Harm"), 1)
            for text in [f"Table {n}. A"]
        ]
    }
    outline = select_sections(parsed, None).outline

    def skipped(*names: str) -> str:
        return tables_left_out(without_sections(names, outline)[0], outline)[1]

    assert skipped("results") == "Tables 1, 2 stand under 3. Results and went with it"
    assert skipped("3.2. Harm") == "Table 2 stands under 3. Results > 3.2. Harm and went with it"

    # PMC8012744: text directly under the heading above stays.
    parsed["sections"].insert(0, {"title": "3. Results", "content": "Two trials were read."})
    parsed["sections"].pop(1)
    outline = select_sections(parsed, None).outline
    assert skipped("3.2. Harm") == "Table 2 stands under 3. Results > 3.2. Harm and went with it"
