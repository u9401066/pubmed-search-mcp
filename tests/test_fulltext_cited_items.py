"""Tables that the results cite, and where the source has them."""

from __future__ import annotations

from pubmed_search.application.fulltext.cited_items import tables_elsewhere
from pubmed_search.application.fulltext.sections import select_sections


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
