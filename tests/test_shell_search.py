"""``pubmed-search``: many queries at once, filters on the records themselves, empty results and quiet output."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.search.strategy_lines import parse_strategy, smallest_cover
from pubmed_search.presentation.cli.fields import MEANINGS
from pubmed_search.presentation.cli.options import FIELDS, OPTIONAL_FIELDS, RELATION_FIELDS
from tests.test_shell_command import RCT, library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from pathlib import Path

    from tests.test_shell_command import Library


def _topics(library: Library) -> None:  # noqa: F811
    for pmid in "123":
        library.add(pmid, f"Paper {pmid}")
    library.hits = {"ketamine[ti]": ["1", "2"], "sedation[ti]": ["2", "3"], "nothing here": []}


# --- several queries ---------------------------------------------------------------------------


def test_every_line_of_a_file_keeps_a_row_also_without_hits(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    lines = "ket: ketamine[ti]\nnothing here\nsed: sedation[ti]\n"
    code, out, err = shell("search", "--file", "-", "--fields", "pmid,title", stdin=lines)
    assert code == 0
    assert [line.split("\t") for line in out] == [
        ["pmid", "title", "query", "hits"],
        ["1", "Paper 1", "ket", "2"],
        ["2", "Paper 2", "ket", "2"],
        ["", "", "nothing here", "0"],
        ["2", "Paper 2", "sed", "2"],
        ["3", "Paper 3", "sed", "2"],
    ]
    # Only `search` with one query takes it apart; `count` prints no hits of its parts.
    assert "1 of 3 queries found nothing: line 2 (give one to `search` as its QUERY to see" in err[-2]
    assert err[-1] == "pubmed-search: 3 of 3 queries run | 4 of 4 hits, 3 distinct records"
    # The output is an input: the row without a record is counted, not an error.
    code, out, err = shell("fetch", "-", "--fields", "pmid", stdin="pmid\tquery\n1\tket\n\tnothing")
    assert (code, out) == (0, ["pmid", "1"]) and "1 input rows without a PMID" in err[0]


def test_a_line_that_fails_does_not_look_like_one_without_hits(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    library.broken = {"sedation[ti]"}
    code, out, err = shell(
        "search",
        "--file",
        "-",
        "-n",
        "1",
        "--fields",
        "pmid",
        "--format",
        "jsonl",
        stdin="ketamine[ti]\nsedation[ti]\n",
    )
    assert code == 3
    assert [json.loads(line) for line in out] == [
        {"pmid": "1", "query": "ketamine[ti]", "hits": 2},
        {"pmid": None, "query": "sedation[ti]", "hits": None},
    ]
    assert "line 2 was not run" in err[0] and "INCOMPLETE: 1 of 2 queries run | 1 of 2 hits" in err[-1]


def test_the_most_cited_of_several_queries_and_a_filter_apply_per_line(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    library.citations.update({"1": 1, "2": 9, "3": 4})
    argv = ("search", "--file", "-", "--sort", "citations", "-n", "1", "--fields", "pmid,citations")
    out = shell(*argv, stdin="ketamine[ti]\nsedation[ti]\n")[1]
    assert [line.split("\t")[:2] for line in out[1:]] == [["2", "9"], ["2", "9"]]
    out = shell("search", "--file", "-", "--grep", "paper 3", "--fields", "pmid", stdin="ketamine[ti]\nsedation[ti]\n")[
        1
    ]
    assert [line.split("\t") for line in out[1:]] == [
        ["", "", "ketamine[ti]", "2"],
        ["3", "title: Paper 3", "sedation[ti]", "2"],
    ]


def test_what_the_filters_left_out_of_several_queries_is_said(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    library.records["2"]["abstract"] = "Sedation was given."
    argv = ("search", "--file", "-", "--grep", "orangutan", "--fields", "pmid")
    code, out, err = shell(*argv, stdin="ketamine[ti]\nsedation[ti]\nnothing here\n")
    assert code == 0
    assert out[1:] == ["\t\tketamine[ti]\t2", "\t\tsedation[ti]\t2", "\t\tnothing here\t0"]
    assert "1 of 3 queries found nothing: line 3" in err[0]
    assert "2 of 3 queries found records, but none that the filters keep: line 1, 2" in err[1]
    assert "0 of 4 hits, 0 distinct records | 4 without a match for --grep left out" in err[2]
    assert "2 of them without an abstract to search" in err[2]

    argv = ("search", "--file", "-", "--date", "issue", "--since", "2021", "--fields", "pmid")
    library.esearch_snapshot = _any_year(library)  # type: ignore[method-assign]
    err = shell(*argv, stdin="ketamine[ti]\nsedation[ti]\n")[2]
    assert "0 of 4 hits" in err[-1] and "4 of another issue year left out" in err[-1]


def _any_year(library: Library) -> Any:  # noqa: F811
    """PubMed's [dp] also matches the online year, which the fixture does not have."""
    search = library.esearch_snapshot

    async def esearch_snapshot(query: str, *, retmax: int, **_: Any) -> dict[str, Any]:
        return await search(query, retmax=retmax)

    return esearch_snapshot


def test_what_pubmed_did_with_the_words_of_several_queries_is_summed_up(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    expanded = [{"from": "sedation", "to": '"sedation"[All Fields]'}]
    for title, words in (("Sedation in the ICU", ["in", "the", ","]), ("Sedation with ketamine", ["with"])):
        library.diagnostics[title] = {"translation_set": expanded, "provider_warnings": {"phrases_ignored": words}}
    library.diagnostics["metamizole[nm]"] = {
        "translation_set": [{"from": "metamizole[nm]", "to": '"dipyrone"[Supplementary Concept]'}]
    }
    lines = "Sedation in the ICU\nSedation with ketamine\nmetamizole[nm]\n"
    err = shell("search", "--file", "-", "--fields", "pmid", stdin=lines)[2]
    assert err[0] == "pubmed-search: line 3: PubMed searched metamizole[nm] as dipyrone" and len(err) == 2
    assert "expanded untagged words itself in 2 of 3 queries" in err[1]
    assert "ignored stopwords in 2 of 3 queries: in, the, with" in err[1]
    # A stopword before a tagged word was skipped too, and not searched without a field.
    library.diagnostics["The Scabies[ti]"] = {
        "query_translation": '"scabies"[Title]',
        "provider_warnings": {"phrases_ignored": ["The"]},
    }
    err = shell("search", "--file", "-", "--fields", "pmid", stdin="The Scabies[ti]\nketamine[ti]\n")[2]
    assert len(err) == 1 and "ignored stopwords in 1 of 2 queries: the" in err[0]
    # One query alone has its own line.
    assert "PubMed ignored 'with' (stopword)" in shell("search", "Sedation with ketamine")[2][0]


def test_a_line_that_cannot_be_used_does_not_stop_the_others(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    lines = "(open\nketamine[ti]\n#MeToo in medicine\npop: sedation[ti] OR x\nPain: a history\n"
    code, out, err = shell("search", "--file", "-", "-n", "1", "--fields", "pmid", stdin=lines)
    assert code == 3
    assert out[1:] == ["\t(open\t", "1\tketamine[ti]\t2", "\t#MeToo in medicine\t", "2\tpop\t2", "1\tPain\t3"]
    assert "line 1 was not run" in err[0] and "line 3 was not run" in err[1] and "#MeToo" in err[1]
    # A name is said where it could be a word of the query.
    assert err[2].startswith(
        "pubmed-search: what stands before the colon is the name of the line and was not searched: Pain ("
    )
    assert "INCOMPLETE: 3 of 5 queries run" in err[3]


@pytest.mark.parametrize("command", ["search", "count"])
def test_the_first_word_of_a_title_with_a_tag_behind_it_is_said_to_be_a_name(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
    command: str,
) -> None:
    library.add("38056975", "Heart Failure With Atrial Fibrillation: Who Will Benefit the Most From Ablation?")
    lines = (
        "Reply: Heart Failure With Atrial Fibrillation: Who Will Benefit the Most From Ablation?[ti]\n"
        "Nursing: Forever Changed by a Pandemic[ti] AND 2020[dp]\n"
        # Lines of a strategy stay without a note.
        "drug: remimazolam[tiab]\nmdd: depressive disorder, major[mh]\n"
        "all: (heart failure in the elderly[ti]) AND #drug\nboth: mania OR bipolar disorder in the elderly[ti]\n"
    )
    err = shell(command, "--file", "-", "--fields", {"search": "pmid", "count": "line"}[command], stdin=lines)[2]
    (note,) = [line for line in err if "before the colon" in line]
    assert "was not searched: Reply, Nursing (" in note


@pytest.mark.parametrize(
    ("argv", "stdin", "says"),
    [
        (("search",), "", "--file"),
        (("search", "a", "--file", "-"), "b", "--file"),
        (("search", "--file", "-"), "# only a note\n", "no query"),
        (("search", "--file", "-"), "(open\n#gone\n", "line 1"),
        (("search", "--file", "-", "--grep", "("), "a[ti]\nb[ti]\n", "regular expression"),
        (("search", "a", "--grep", "("), "", "regular expression"),
        (("count", "a", "b", "--compare", "1", "x"), "", "no line is named x; there are 1, 2"),
        (("count", "a", "--fields", "hits"), "", "unknown field hits"),
    ],
)
def test_wrong_arguments_name_what_is_wrong(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
    argv: tuple[str, ...],
    stdin: str,
    says: str,
) -> None:
    code, out, err = shell(*argv, stdin=stdin)
    assert (code, out) == (2, []) and says in err[-1]


def test_count_and_search_read_the_names_of_a_file_in_the_same_way(library: Library, shell: Any) -> None:  # noqa: F811
    library.hits = {"(remimazolam) AND (delirium)": ["1"]}
    library.add("1", "Both")
    library.add("2", "One")
    lines = "drug: remimazolam\nout: delirium\nfinal: #drug AND #out\n"
    counted = shell("count", "--file", "-", "--fields", "line,count", stdin=lines)
    code, out, err = shell("search", "--file", "-", "-n", "1", "--fields", "pmid", stdin=lines)
    assert code == counted[0] == 0
    assert [line.split("\t")[1:] for line in out] == [["query", "hits"], *(row.split("\t") for row in counted[1][1:])]
    # A name another line uses is a name without doubt.
    assert "not searched" not in " ".join([*err, *counted[2]])

    # Without that, the word may have been meant as part of the query, and both commands say it was not searched.
    titles = "Metformin: first choice\n2: Sepsis: a review\nki: esketamine[ti]\n2021: x\n"
    for command in ("count", "search"):
        code, _, err = shell(command, "--file", "-", stdin=titles)
        assert code == 0 and [line for line in err if "was not searched: Metformin, 2021 (" in line]
    assert library.queries[-4:] == ["first choice", "Sepsis: a review", "esketamine[ti]", "x"]


def test_lines_with_the_same_name_are_told_apart_and_run(library: Library, shell: Any) -> None:  # noqa: F811
    _topics(library)
    lines = "RECOVERY: ketamine[ti]\nRECOVERY: sedation[ti] OR x\nboth: #RECOVERY AND y[ti]\n"
    code, out, err = shell("search", "--file", "-", "-n", "1", "--fields", "pmid", stdin=lines)
    assert code == 3
    assert out[1:] == ["1\tRECOVERY (line 1)\t2", "2\tRECOVERY (line 2)\t2", "\tboth\t"]
    assert "line both was not run: strategy line both uses #RECOVERY, which names several lines" in err[0]
    assert "are listed as RECOVERY (line 1), RECOVERY (line 2)" in err[1]
    code, out, err = shell("count", "--file", "-", "--fields", "line", stdin="".join(lines.splitlines(True)[:2]))
    assert (code, out[1:]) == (0, ["RECOVERY (line 1)", "RECOVERY (line 2)"]) and "same name" in err[0]
    # The number of a line can be a name as well.
    assert list(parse_strategy("2: a\nb\nc\n")) == ["2 (line 1)", "2 (line 2)", "3"]


# --- filters on the records --------------------------------------------------------------------


def test_grep_keeps_matching_records_of_the_whole_set_and_counts_the_others(library: Library, shell: Any) -> None:  # noqa: F811
    for pmid in range(1, 61):
        library.add(str(pmid), f"Paper {pmid}")
        library.records[str(pmid)]["abstract"] = "Sedation was given."
    library.records["60"]["abstract"] = "Sedation was given. Remimazolam was non-inferior. Costs rose."
    library.records["59"]["mesh_terms"] = ["Equivalence Trials as Topic"]
    del library.records["58"]["abstract"]

    code, out, err = shell("search", "topic", "--grep", "non-?inferior|equivalence", "--fields", "pmid")
    assert code == 0
    assert out == [
        "pmid\tmatch",
        "59\tmesh: Equivalence Trials as Topic",
        "60\tabstract: Remimazolam was non-inferior.",
    ]
    assert "2 of 2 records | 58 without a match for --grep left out, 1 of them without an abstract" in err[-1]
    # A match may run over several sentences, and column match has all of them.
    code, out, err = shell("fetch", "59", "60", "--grep", "^sedation.*inferior", "--fields", "pmid")
    assert out[1:] == ["60\tabstract: Sedation was given. Remimazolam was non-inferior."]
    # But not from one section of the abstract into the next.
    library.records["60"]["abstract_sections"] = [{"label": "", "start": 0, "end": 19}, {"label": "", "start": 20}]
    assert len(shell("fetch", "60", "--grep", "sedation.*inferior", "--fields", "pmid")[1]) == 1
    # A capital letter makes the pattern exact, as in fulltext --grep.
    code, out, err = shell("fetch", "59", "60", "--grep", "Non-inferior", "--fields", "pmid")
    assert (code, out) == (0, ["pmid\tmatch"]) and "0 of 2 records | 2 without a match" in err[-1]


def test_a_record_that_could_not_be_read_is_not_said_to_lack_the_words(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "Paper")
    library.unread = {"1"}
    code, out, err = shell("search", "topic", "--grep", "paper", "--fields", "pmid")
    assert (code, out) == (3, ["pmid\tmatch"])
    assert "whether they fit is unknown: 1" in err[0] and "0 without a match" in err[-1]


def test_the_issue_year_can_be_asked_for_apart_from_the_online_year(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "Issue of the year", year=2023)
    library.add("2", "Online in the year, issue of the next", year=2023)
    library.add("3", "Without a year", year=2023)

    # PubMed's [dp] finds all three; the record says which year is that of the issue.
    async def fetch_details(ids: list[str], **_: Any) -> list[dict[str, Any]]:
        years = {"1": "2023", "2": "2024", "3": ""}
        return [{**library.records[pmid], "year": years[pmid]} for pmid in ids]

    library.fetch_details = fetch_details  # type: ignore[method-assign]
    options = ("--since", "2023", "--until", "2023", "--fields", "pmid")
    assert shell("search", "topic", *options)[1] == ["pmid", "1", "2", "3"]
    code, out, err = shell("search", "topic", *options, "--date", "issue")
    assert (code, out) == (0, ["pmid", "1"])
    assert "2 of another issue year left out, 1 of them without a year" in err[-1]


# --- a query without hits ----------------------------------------------------------------------


def test_the_part_that_empties_a_query_is_named_with_the_hits_of_each(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "Paper", year=2020)
    library.hits = {
        "a[ti] AND b[ti]": [],
        "a[ti] AND c[ti]": [],
        "c[ti] NOT a[ti]": [],
        "gone[ti]": [],
        "a[ti]": ["1"],
        "b[ti]": ["1"],
        "c[ti]": ["1"],
    }
    code, out, err = shell("search", "(a[ti] AND gone[ti]) AND b[ti]", "--fields", "pmid")
    assert (code, out) == (0, ["pmid"])
    assert err[0] == "pubmed-search: hits of each part: a[ti] 1; gone[ti] 0; b[ti] 1"

    err = shell("search", "a[ti] AND b[ti]")[2]
    assert "a[ti] 1; b[ti] 1" in err[0] and "no record has b[ti] together with a[ti]" in err[1]
    assert "NOT a[ti] excludes every record the other parts find" in shell("search", "c[ti] NOT a[ti]")[2][1]
    err = shell("search", "a[ti]", "--since", "2024")[2]
    assert "over all years the query finds 1" in err[0]


def test_a_proximity_search_without_hits_says_whether_its_words_are_only_too_far_apart(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
) -> None:
    library.add("1", "Remimazolam and the delirium of a child")
    near = '"remimazolam delirium child"[tiab:~3]'
    words = "remimazolam[tiab] AND delirium[tiab] AND child[tiab]"
    library.hits = {near: [], f"{near} AND 2023[dp]": [], words: ["1"], "2023[dp]": ["1"]}
    apart = f"pubmed-search: no record has the words of {near} with at most 3 other words between them; {words} finds 1"
    assert shell("search", near)[2][0] == apart
    err = shell("search", f"{near} AND 2023[dp]")[2]
    assert err[:2] == [f"pubmed-search: hits of each part: {near} 0; 2023[dp] 1", apart]
    # A word that nothing contains, or that never comes with the others, is the reason and not the distance.
    library.hits |= {words: [], "remimazolam[tiab]": ["1"], "delirium[tiab]": [], "child[tiab]": ["1"]}
    assert shell("search", near)[2][:-1] == [
        f"pubmed-search: hits of each word of {near}: remimazolam[tiab] 1; delirium[tiab] 0; child[tiab] 1"
    ]


def test_an_untagged_sentence_is_taken_apart_as_pubmed_read_it(library: Library, shell: Any) -> None:  # noqa: F811
    query = "Kangaroo Care Stress[ti]"
    kangaroo = '("kangaroos"[All Fields] OR "kangaroo"[All Fields])'
    library.add("1", "Paper")
    library.hits = {f'{kangaroo} AND "care stress"[Title]': [], query: []}
    library.diagnostics[query] = {
        "query_translation": f'{kangaroo} AND "care stress"[Title]',
        "translation_set": [{"from": "Kangaroo", "to": kangaroo[1:-1]}],
    }
    code, _, err = shell("search", query)
    assert code == 0
    assert '[ti] applies only to "Care Stress"; PubMed searched "Kangaroo" without a field' in err[0]
    assert f'PubMed read {query} as 2 parts that must all match: Kangaroo 1; "care stress"[Title] 1' in err[1]
    assert 'no record has "care stress"[Title] together with Kangaroo' in err[2]
    # Running it as typed: nothing was rewritten.
    assert library.queries[0] == query


def test_an_or_without_hits_is_taken_apart_by_its_alternatives(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "Paper")
    first, second = "(a[ti] AND x[ti])", "(b[ti] AND x[ti])"
    library.hits = {
        f"{first} OR {second}": [],
        "a[ti] OR b[ti] AND x[ti]": [],
        "(a[ti] OR b[ti]) AND x[ti]": [],
        first: [],
        second: [],
        "a[ti] AND x[ti]": [],
        "b[ti] AND x[ti]": [],
        "x[ti]": ["1"],
        "a[ti]": ["1"],
        "b[ti]": [],
    }
    assert shell("search", f"{first} OR {second}")[2][:-1] == [
        "pubmed-search: none of the 2 alternatives joined with OR has a hit",
        f"pubmed-search: {first}: hits of each part: a[ti] 1; x[ti] 1",
        f"pubmed-search: {first}: no record has x[ti] together with a[ti]",
        f"pubmed-search: {second}: hits of each part: b[ti] 0; x[ti] 1",
    ]
    # PubMed runs operators from left to right, so the OR is one part.
    err = shell("search", "a[ti] OR b[ti] AND x[ti]")[2]
    assert "hits of each part: (a[ti] OR b[ti]) 1; x[ti] 1" in err[0]


def test_an_outage_while_a_query_is_taken_apart_is_said(library: Library, shell: Any) -> None:  # noqa: F811
    library.hits = {"a[ti] AND b[ti]": []}
    library.broken = {"b[ti]"}
    code, _, err = shell("search", "a[ti] AND b[ti]")
    assert code == 0 and "could not be counted" in err[0]


# --- count -------------------------------------------------------------------------------------


def test_two_lines_can_be_compared(library: Library, shell: Any) -> None:  # noqa: F811
    lines = "words: a[tiab]\nmesh: a[mh]\n"
    code, out, _ = shell(
        "count", "--file", "-", "--compare", "mesh", "words", "--fields", "line,count,query", stdin=lines
    )
    assert code == 0
    assert [line.split("\t")[::2] for line in out[1:]] == [
        ["words", "a[tiab]"],
        ["mesh", "a[mh]"],
        ["mesh AND words", "(a[mh]) AND (a[tiab])"],
        ["mesh NOT words", "(a[mh]) NOT (a[tiab])"],
        ["words NOT mesh", "(a[tiab]) NOT (a[mh])"],
    ]


def test_several_pairs_of_lines_are_compared_in_one_run(library: Library, shell: Any) -> None:  # noqa: F811
    lines = "r1: a[mh]\nr2: b[mh]\nd1: a[tiab]\nd2: b[tiab]\n"
    pairs = ("--compare", "r1", "d1", "--compare", "r2", "d2")
    code, out, _ = shell("count", "--file", "-", *pairs, "--fields", "line", stdin=lines)
    assert code == 0
    assert out[1:] == [
        *("r1", "r2", "d1", "d2"),
        *("r1 AND d1", "r1 NOT d1", "d1 NOT r1"),
        *("r2 AND d2", "r2 NOT d2", "d2 NOT r2"),
    ]


def test_the_name_of_a_line_is_not_searched_as_a_word(library: Library, shell: Any) -> None:  # noqa: F811
    lines = "r1: a[mh]\nr2: b[mh]\n"
    code, out, err = shell("count", "--file", "-", "--compare", "r1", "r2", "r2", "r1", stdin=lines)
    assert (code, out) == (2, [])
    assert "r2, r1: the name of a line of --file" in err[-1] and "write r2[all]" in err[-1]
    # A reference to a line is a query, and without a file nothing has a name.
    assert shell("count", "--file", "-", "#r1 OR #r2", stdin=lines)[0] == 0
    assert shell("count", "r1", "1")[0] == 0


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (("search", "a", "--since", "2016/03/01"), 'in the QUERY: "2016/03/01"[dp] : "3000"[dp], or [crdt]'),
        (("count", "a", "--until", "2016-3-1"), 'in the QUERY: "1000"[dp] : "2016/03/01"[dp]'),
        (("citing", "1", "--since", "2016/03"), 'in --match: "2016/03"[dp] : "3000"[dp]'),
        (("expand", "--included", "1", "--since", "2016/03/01"), 'in --match: "2016/03/01"[dp]'),
        (
            ("trials", "--condition", "a", "--since", "2016/3/1"),
            "--term, for the start: AREA[StartDate]RANGE[2016-03-01,",
        ),
        (("trials", "--condition", "a", "--until", "2016-03-01"), "RANGE[MIN,2016-03-01]"),
        (("search", "a", "--since", "20x"), "invalid year value: '20x'"),
        (("search", "a", "--since", "3016"), "invalid year value: '3016'"),
    ],
)
def test_a_day_for_a_year_is_told_where_it_goes(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
    argv: tuple[str, ...],
    says: str,
) -> None:
    code, out, err = shell(*argv)
    assert (code, out) == (2, []) and says in err[-1]
    assert ("takes a year" in err[-1]) == ("invalid" not in says)


def test_an_expanded_acronym_comes_with_the_query_for_the_word_alone(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "Paper")
    for word in ("SPRINT", "Heart"):
        library.diagnostics[word] = {"translation_set": [{"from": word, "to": f'"{word}s"[All Fields]'}]}
        library.hits[word] = ["1"]
    said = shell("search", "SPRINT", "--fields", "pmid")[2][-1]
    assert 'words itself: SPRINT (only the word as typed: "SPRINT"[tiab])' in said and "how:" not in said
    assert "Heart (how: pubmed-search count)" in shell("search", "Heart", "--fields", "pmid")[2][-1]


def test_the_smallest_combination_of_lines_is_named_with_the_seeds_nobody_finds(library: Library, shell: Any) -> None:  # noqa: F811
    for pmid in "1234":
        library.add(pmid, "Paper")
    library.hits = {"x[ti]": ["1"], "y[ti]": ["1", "2"], "z[ti]": ["3"]}
    err = shell("count", "x[ti]", "y[ti]", "z[ti]", "--seeds", "1,2,3,4")[2]
    assert "fewest lines that together find the 3 of 4 seeds that any line finds: 2 OR 3; no line finds 4" in err[0]


def test_a_combination_too_large_to_try_is_not_called_the_smallest() -> None:
    assert smallest_cover({"a": {"1"}, "b": {"1", "2"}, "c": {"3"}}) == (["b", "c"], True)
    # The greedy choice would start with the largest line; the exact answer has two.
    assert smallest_cover({"big": {"1", "2", "4", "5"}, "l": {"1", "2", "3"}, "r": {"4", "5", "6"}}) == (
        ["l", "r"],
        True,
    )
    lines, proven = smallest_cover({str(number): {str(number)} for number in range(40)})
    assert (len(lines), proven) == (40, False)
    assert smallest_cover({"a": set()}) == ([], True)


# --- output ------------------------------------------------------------------------------------


def test_quiet_leaves_out_names_and_the_closing_line_but_nothing_that_is_missing(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    _topics(library)
    assert shell("search", "topic", "-q", "--fields", "pmid") == (0, ["1", "2", "3"], [])
    code, out, err = shell("search", "topic", "-q", "-n", "2", "--fields", "pmid")
    assert (code, out) == (0, ["1", "2"]) and "2 of 3 records" in err[-1]
    assert "INCOMPLETE" in shell("fetch", "1", "99", "-q", "--fields", "title")[2][-1]
    # A file has to stand for itself, so it keeps the names.
    assert shell("search", "topic", "-q", "--fields", "pmid", "-o", "a.tsv") == (0, [], [])
    assert (tmp_path / "a.tsv").read_text(encoding="utf-8").splitlines() == ["pmid", "1", "2", "3"]


def test_every_column_is_explained_once(shell: Any) -> None:  # noqa: F811
    tied = {name for group in (RELATION_FIELDS, OPTIONAL_FIELDS) for names in group.values() for name in names}
    assert {*MEANINGS} == {*FIELDS, *tied, "match", "query", "hits"}
    code, out, _ = shell("fields")
    assert code == 0 and len(out) == len(MEANINGS) + 1
    assert "day of the last revision" in MEANINGS["crdt"]
    named = shell("fields", "edat", "crdt")[1]
    assert [line.split("\t")[0] for line in named] == ["field", "edat", "crdt"] and set(named) < set(out)
    code, wrong, err = shell("fields", "registy")
    assert (code, wrong) == (2, []) and "unknown field registy (closest: registry" in err[-1]
    for command in ("fetch", "search", "citing", "shared", "expand"):
        text = " ".join(" ".join(shell(command, "-h")[1]).split())
        assert "pubmed-search fields" in text and "expression_of_concern" not in text


def test_the_entry_dates_of_a_record_and_of_its_notices_are_columns(library: Library, shell: Any) -> None:  # noqa: F811
    library.add("1", "A trial", RCT, "Retracted Publication")
    library.records["1"] |= {
        "crdt": "2012-09-18",
        "edat": "2012-09-17",
        "comments_corrections": [
            {"ref_type": "RetractionIn", "pmid": "77"},
            {"ref_type": "ErratumIn", "pmid": "", "ref_source": "Lancet. 2011;377:382"},
        ],
    }
    library.add("77", "Retraction notice", "Retraction Notice")
    library.records["77"]["crdt"] = "2013-08-28"
    out = shell("fetch", "1", "--fields", "crdt,edat,notice_dates,marks")[1]
    assert out[1].split("\t") == [
        "2012-09-18",
        "2012-09-17",
        "77:2013-08-28",
        "retracted:77|corrected (no PMID: Lancet. 2011;377:382)",
    ]
    del library.records["77"]
    code, out, err = shell("fetch", "1", "--fields", "notice_dates")
    assert (code, out[1]) == (3, "77:unknown") and "1 notices could not be read: 77" in err[0]
