"""``pubmed-search``: records as text, columns by name, several patterns, numbered lines and what is said beside them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.test_shell_command import RCT, article, library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from pathlib import Path

    from tests.test_shell_command import Library

# ruff: noqa: F811 - the imported fixtures are the arguments


@pytest.fixture
def trial(library: Library) -> Library:
    library.add("1", "Plasma for outpatients", RCT, "Retracted Publication", year=2022, cited=7)
    library.records["1"] |= {
        "abstract": "AIM: To ask. RESULTS: It works.",
        "abstract_sections": [{"label": "AIM", "start": 0, "end": 12}, {"label": "RESULTS", "start": 13, "end": 31}],
        "authors": ["Sullivan David J", "Gebo Kelly A", "The CSSC Group"],
        "keywords": ["Blood", "Virus"],
    }
    library.add("2", "A letter", cites=["1"])
    return library


# --- text --------------------------------------------------------------------------------------


def test_text_shows_each_record_to_read(trial: Library, shell: Any, tmp_path: Path) -> None:
    code, out, err = shell("fetch", "1", "2", "--format", "text")
    assert (code, err) == (0, ["pubmed-search: 2 of 2 records"])
    assert out == [
        "PMID 1 | 2022 | J Test | rct | Sullivan David J | integrity: retracted",
        "Plasma for outpatients",
        "AIM: To ask.",
        "RESULTS: It works.",
        "",
        "PMID 2 | 2020 | J Test | no type | no first author | integrity: none_found",
        "A letter",
        "no abstract in PubMed",
    ]
    # A file has the same, whole, and the screen the usual summary.
    long = " ".join(["Every word of it."] * 2_000)
    trial.records["2"]["abstract"] = long
    code, summary, _ = shell("fetch", "1", "2", "--format", "text", "-o", "read.txt")
    assert code == 0 and "type\trct 1 | no type (empty cell) 1" in summary
    assert (tmp_path / "read.txt").read_text(encoding="utf-8").splitlines() == [*out[:-1], long]


def test_text_adds_the_columns_asked_for_and_what_ties_a_record(trial: Library, shell: Any) -> None:
    for fields in ("pmid,keywords,citations,doi", "+keywords,citations,doi"):
        out = shell("fetch", "1", "--format", "text", "--fields", fields)[1]
        # A column without a value has no line; the head, title and abstract are always there.
        assert out[-3:] == ["RESULTS: It works.", "keywords: Blood|Virus", "citations: 7"] and len(out) == 6
    assert shell("citing", "1", "--format", "text")[1][-1] == "cites: 1"
    out = shell("fetch", "1", "--format", "text", "--grep", "plasma|works")[1]
    assert out[-2:] == ["match: title: Plasma for outpatients", "match: abstract: RESULTS: It works."]
    trial.hits = {"nothing": []}
    out = shell("search", "--file", "-", "--format", "text", stdin="nothing\n")[1]
    assert out == ["no record", "query: nothing", "hits: 0"]


def test_text_does_not_say_that_pubmed_has_no_abstract_when_it_has_another_one(trial: Library, shell: Any) -> None:
    trial.records["2"]["other_abstracts"] = ["PIP (eng)", "Publisher (fre)"]
    out = shell("fetch", "2", "--format", "text")[1]
    assert out[2:] == ["no abstract, but PubMed has an OtherAbstract, not shown here: PIP (eng), Publisher (fre)"]


def test_text_tells_a_query_that_was_not_run_from_one_without_a_record(trial: Library, shell: Any) -> None:
    trial.hits = {"nothing": []}
    asked = ("search", "--file", "-", "--format", "text")
    code, out, err = shell(*asked, stdin="1: plasma\n4: nothing\n5: #1 AND #9\n")
    assert code == 3 and "line 5 was not run" in " ".join(err)
    assert out[-7:] == ["", "no record", "query: 4", "hits: 0", "", "not run", "query: 5"]
    # Hits that the filter left out are no record to show, but the query was run.
    out = shell(*asked, "--grep", "zzzz", stdin="1: plasma\n")[1]
    assert out == ["no record", "query: 1", f"hits: {len(trial.records)}"]


def test_text_says_which_record_was_not_read_and_does_not_take_pairs(trial: Library, shell: Any) -> None:
    trial.unread = {"2"}
    code, out, err = shell("fetch", "2", "--format", "text")
    assert (code, out) == (3, ["PMID 2 | not read"]) and "PubMed did not return 1 records" in err[0]
    code, out, err = shell("shared", "1", "2", "--edges", "--format", "text")
    assert (code, out) == (2, []) and "--format tsv or jsonl" in err[0]
    # Tables of other things stay tables.
    assert shell("mesh", "a", "--format", "text")[0] == 2


# --- columns -----------------------------------------------------------------------------------


def test_the_first_and_last_author_are_columns(trial: Library, shell: Any) -> None:
    out = shell("fetch", "1", "2", "--fields", "pmid,first_author,last_author")[1]
    assert out[1:] == ["1\tSullivan David J\tThe CSSC Group", "2\t\t"]
    # The last name of a list that PubMed cut is not the last author.
    trial.records["1"]["authors_complete"] = False
    out = shell("fetch", "1", "--fields", "first_author,last_author", "--format", "jsonl")[1]
    assert json.loads(out[0]) == {"first_author": "Sullivan David J", "last_author": None}


def test_all_columns_keep_the_places_they_had_before_the_authors_came(trial: Library, shell: Any) -> None:
    trial.add("3", "Another", cites=["1"])
    for command, tied in (
        (("fetch", "1", "--grep", "plasma"), ["match"]),
        (("citing", "1"), ["listed_by", "cites"]),
        (("search", "--file", "-", "--grep", "plasma"), ["match", "query", "hits"]),
    ):
        header = shell(*command, "--fields", "all", stdin="topic\n")[1][0].split("\t")
        # As in 0.23.0, where registry was column 30.
        added = ["first_author", "last_author", "author_details", "orcids", "received", "accepted"]
        added += ["grants", "notice_titles", "mesh_full", "substances"]
        assert header[29:] == ["registry", *tied, *added], command


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("frist_author", "unknown field frist_author (closest: first_author, last_author, authors); choose from pmid"),
        ("jounal", "unknown field jounal (closest: journal); choose"),
        ("xyzzy", "unknown field xyzzy; choose"),
    ],
)
def test_an_unknown_column_comes_with_the_closest_names(library: Library, shell: Any, name: str, says: str) -> None:
    code, out, err = shell("fetch", "1", "--fields", f"pmid,{name}")
    assert (code, out) == (2, []) and says in err[0]


# --- options given more than once --------------------------------------------------------------


def test_every_pattern_has_to_match_somewhere_in_the_record(trial: Library, shell: Any) -> None:
    trial.records["2"]["abstract"] = "Plasma was not studied."
    asked = ("fetch", "1", "2", "--fields", "pmid", "--grep", "plasma")
    assert [line.split("\t")[0] for line in shell(*asked)[1][1:]] == ["1", "2"]
    code, out, err = shell(*asked, "--grep", "works")
    assert (code, out[1:]) == (0, ["1\ttitle: Plasma for outpatients|abstract: RESULTS: It works."])
    assert err == ["pubmed-search: 1 of 2 records | 1 without a match for every --grep left out"]
    # The first pattern counts as much as the last, and a capital letter only for its own pattern.
    assert len(shell("fetch", "1", "2", "--grep", "zzzzq", "--grep", "plasma")[1]) == 1
    assert len(shell("search", "topic", "--grep", "It", "--grep", "plasma")[1]) == 2
    assert len(shell("search", "topic", "--grep", "it", "--grep", "plasma for", "--grep", "WORKS")[1]) == 1


def test_any_of_several_patterns_finds_a_passage_of_a_full_text(library: Library, shell: Any, article: Any) -> None:
    alone = shell("fulltext", "PMC123", "--grep", "costs rose")
    assert "1 matches |" in alone[2][-1]
    both = ("fulltext", "PMC123", "--grep", "zzzzq", "--grep", "costs rose", "--grep", r"rose|8\.5%")
    code, out, err = shell(*both)
    assert code == 0 and [line.split("\t")[2] for line in out[1:]] == [
        "Delirium fell to 8.5%.",
        "Costs rose.",
        "Delirium | any | 8.5% | 12.1%",
    ]
    # The number for each says which of them the article does not have, and nothing is counted twice.
    assert r"3 matches of any pattern (zzzzq: 0, costs rose: 1, rose|8\.5%: 3)" in err[-1]
    assert "1 matches of any pattern (lancet: 0, costs: 1)" in " ".join(
        shell("fulltext", "PMC123", "--grep", "lancet", "--grep", "costs")[2]
    )
    assert "regular expression" in shell("fulltext", "PMC123", "--grep", "a", "--grep", "(")[2][0]


@pytest.mark.parametrize(
    "argv",
    [
        ("similar", "1", "--match", "a", "--match", "b"),
        ("search", "--file", "a", "--file", "b"),
        ("count", "--file", "a", "--file", "b"),
        ("trials", "--condition", "a", "--condition", "b"),
        ("trials", "--intervention", "a", "--intervention", "b"),
    ],
)
def test_an_option_that_takes_one_value_does_not_drop_the_first(shell: Any, argv: tuple[str, ...]) -> None:
    code, out, err = shell(*argv)
    assert (code, out) == (2, []) and "given twice, and only one can be used" in err[-1]


def test_lists_of_papers_given_twice_are_taken_together(library: Library, shell: Any) -> None:
    library.add("1", "One", cites=["3"])
    library.add("2", "Two", cites=["3", "4"])
    library.add("3", "Three")
    library.add("4", "Four")
    asked = ("expand", "--included", "1", "--included", "2", "--fields", "pmid")
    assert {line.split("\t")[0] for line in shell(*asked)[1][1:]} == {"3", "4"}
    err = shell(*asked, "--screened", "3", "--screened", "4")[2]
    assert "tied to 2 included records" in err[-1] and "nor are 2 screened" in err[-1]


# --- numbered lines ----------------------------------------------------------------------------


def test_a_numbered_line_keeps_its_number(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    lines = "1: celiac[ti]\n2b: gout[ti]\nmilk[ti]\n#7: a title: with a colon\n"
    code, out, _ = shell("search", "--file", "-", "--fields", "pmid", stdin=lines)
    assert code == 0
    assert out[1:] == ["1\t1\t1", "1\t2b\t1", "1\tmilk[ti]\t1", "1\t7\t1"]


# --- preprints ---------------------------------------------------------------------------------


def test_a_preprint_without_a_linked_version_is_not_said_to_be_unpublished(library: Library, shell: Any) -> None:
    for pmid in "123":
        library.add(pmid, f"Paper {pmid}", "Preprint")
    library.add("4", "Paper 4")
    library.records["1"]["comments_corrections"] = [{"ref_type": "UpdateIn", "pmid": "9"}]
    library.records["3"]["comments_corrections"] = [{"ref_type": "CommentIn", "pmid": "9"}]
    for fields in ((), ("--fields", "pmid,marks"), ("--format", "text")):
        code, _, err = shell("fetch", "1", "2", "3", "4", *fields)
        assert code == 0 and len(err) == 1
        assert "| 2 preprints without a later version linked in PubMed, which does not mean" in err[0]
        assert "published: 2, 3 (pubmed-search similar PMID" in err[0]
    # Only where the output has the column that is silent about it, and only when there is one.
    assert "preprints" not in shell("fetch", "2", "--fields", "pmid,title")[2][0]
    assert "preprints" not in shell("fetch", "1", "4")[2][0]


# --- help --------------------------------------------------------------------------------------


def test_the_help_of_articles_points_to_the_registry(shell: Any) -> None:
    for command in ("fetch", "fulltext"):
        assert "pubmed-search trials NCT..." in " ".join(shell(command, "-h")[1])


# --- columns read on request -------------------------------------------------------------------


def test_the_title_of_a_notice_tells_an_editors_note_from_an_erratum(library: Library, shell: Any) -> None:
    library.add("1", "A study")
    library.records["1"]["comments_corrections"] = [{"ref_type": "ErratumIn", "pmid": "77"}]
    library.add("77", "Editor's Note: A study.")
    library.records["77"]["crdt"] = "2023-04-04"
    out = shell("fetch", "1", "77", "--fields", "integrity,notice_titles,notice_dates")[1]
    assert out[1:] == ["corrected\t77:Editor's Note: A study.\t77:2023-04-04", "none_found\t\t"]
    del library.records["77"]
    code, out, err = shell("fetch", "1", "--fields", "notice_titles", "--format", "jsonl")
    assert (code, json.loads(out[0])) == (3, {"notice_titles": ["77:unknown"]})
    assert "1 notices could not be read: 77" in err[0]


def test_grants_and_subheadings_are_read_again_for_a_cached_record(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.add("1", "A study")
    library.records["1"]["mesh_terms"] = ["Asthma"]
    grant = {"id": "R01 HL066391", "acronym": "HL", "agency": "NHLBI NIH HHS", "country": "United States"}
    read = library.fetch_details

    async def fetch_details(ids: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        new = {"grants": [grant], "mesh_full": ["*Asthma/drug therapy"]} if max_age_seconds == 0 else {}
        return [row | new for row in await read(ids)]

    monkeypatch.setattr(library, "fetch_details", fetch_details)
    (line,) = shell("fetch", "1", "--fields", "mesh_full,grants")[1][1:]
    headings, grants = line.split("\t")
    assert (headings, json.loads(grants)) == ("*Asthma/drug therapy", [grant])

    # --grep reads the subheadings when the column is named; "all" keeps the records it kept before.
    asked = ("fetch", "1", "--grep", "asthma.*therapy", "--fields")
    assert shell(*asked, "pmid,mesh_full")[1][1:] == ["1\t*Asthma/drug therapy\tmesh_full: *Asthma/drug therapy"]
    assert len(shell(*asked, "pmid,mesh")[1]) == len(shell(*asked, "all")[1]) == 1


def test_a_doi_without_a_pubmed_record_comes_with_a_place_to_look(trial: Library, shell: Any) -> None:
    code, _, err = shell("fetch", "1", "10.1101/2020.03.02.20030189")
    assert code == 3 and err[0].endswith("published article): https://api.crossref.org/works/DOI")
    assert "crossref" not in " ".join(shell("fetch", "1", "99")[2]).lower()
