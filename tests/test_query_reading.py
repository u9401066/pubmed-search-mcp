"""What PubMed made of a query: authors it knows only half, signs and numbers in words, and notes said once.

The replies are those ESearch sent on 2026-12-25.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.empty_result import why_nothing
from pubmed_search.application.search.pubmed_query import pubmed_query, reread_query
from pubmed_search.application.search.strategy_lines import (
    line_reference,
    lost_seeds,
    name_notes,
    parse_strategy,
    resolve_strategy,
)
from pubmed_search.domain.value_objects.query_diagnostics import (
    PubMedQueryDiagnostics,
    TranslationEntry,
    issues_of_many,
)
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.presentation.cli.inputs import TRIALS, read_identifiers
from pubmed_search.shared.exceptions import PublicRequestError
from tests.test_shell_command import library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from pathlib import Path

    from tests.test_shell_command import Library

REPLIES: dict[str, dict[str, Any]] = {
    "Oduya LC[au] OR Katzenbacher U[au]": {
        "Count": "453",
        "QueryTranslation": "LC[Author] OR U[Author]",
        "ErrorList": {"PhraseNotFound": ["Oduya", "Katzenbacher"], "FieldNotFound": []},
    },
    '"Oduya LC"[au] OR "Katzenbacher U"[au]': {
        "Count": "0",
        "QueryTranslation": '"Oduya LC"[Author] OR "Katzenbacher U"[Author]',
        "WarningList": {"PhraseIgnored": [], "QuotedPhraseNotFound": [], "OutputMessage": ["No items found."]},
    },
}


async def test_an_author_pubmed_does_not_know_is_not_searched_by_initials_alone() -> None:
    sent: list[str] = []

    def esearch(**kwargs: Any) -> AsyncMock:
        sent.append(kwargs["term"])
        return AsyncMock(close=lambda: None)

    def read(_handle: Any) -> dict[str, Any]:
        return {"IdList": [], "RetMax": "0", **REPLIES[sent[-1]]}

    searcher = LiteratureSearcher(email="tests@example.org")
    first, second = REPLIES
    with (
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.esearch", side_effect=esearch),
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.read", side_effect=read),
    ):
        snapshot = await searcher.esearch_snapshot(first, retmax=0, use_history=False)
        page = await searcher.search_page(first, limit=1)
    assert sent == [first, second] * 2
    assert snapshot["count"] == page.total == 0
    assert snapshot["physical_query"] == page.metadata["physical_query"] == second
    # That PubMed knows neither name is still said.
    assert snapshot["provider_errors"]["phrases_not_found"] == ["Oduya", "Katzenbacher"]
    assert "Katzenbacher" in str(page.metadata)


@pytest.mark.parametrize(
    ("query", "translation", "unfound", "rewritten"),
    [
        (
            "sepsis van der Oduyax LC[au]",
            '(("sepsis"[MeSH Terms] OR "sepsis"[All Fields]) AND (van, der[Author] OR van der[Author])) AND LC[Author]',
            ("Oduyax",),
            'sepsis "van der Oduyax LC"[au]',
        ),
        # PubMed names the surname without its accents, and some letters as two.
        ("H\u00e4gglundqvist M[au]", "M[Author]", ("Hagglundqvist",), '"H\u00e4gglundqvist M"[au]'),
        ("Zzqtre\u0308x K[au]", "K[Author]", ("Zzqtrex",), '"Zzqtre\u0308x K"[au]'),
        ("\u0141\u00f8\u00df\u00e6x M[au]", "M[Author]", ("Lossaex",), '"\u0141\u00f8\u00df\u00e6x M"[au]'),
        ("G\u00f6\u00dfqler \u0141[au]", "L[Author]", ("Gossqler",), '"G\u00f6\u00dfqler \u0141"[au]'),
        ("H\u00e4gglund M[au] AND zzqtrex", "Hagglund M[Author] AND zzqtrex", ("zzqtrex",), None),
        (
            "sepsis Zzqtrex K. L.[au]",
            '"sepsis"[All Fields] AND k l[Author]',
            ("Zzqtrex",),
            'sepsis "Zzqtrex K. L."[au]',
        ),
        # Smith J is a name of its own.
        ("Zzqtrex Smith J[au]", "smith j[Author]", ("Zzqtrex",), None),
        # PubMed knows the word before the name, so it is a term of its own, whatever its author's capitals.
        ("acupuncture LI[au]", '"acupuncture"[All Fields] AND LI[Author]', (), None),
        ("sepsis XU[au]", '("sepsis"[MeSH Terms] OR "sepsis"[All Fields]) AND XU[Author]', (), None),
        ("Kunz XQ[au]", '"Kunz"[All Fields] AND XQ[Author]', (), None),
        # In quotes PubMed would no longer add the further initials of an author it knows.
        ("Guyatt GH[au] AND Kunz R[au]", "guyatt gh[Author] AND kunz r[Author]", (), None),
        ("cancer Smith[au]", '"cancer"[All Fields] AND Smith[Author]', (), None),
    ],
)
def test_only_a_name_whose_surname_pubmed_does_not_know_is_quoted(
    query: str, translation: str, unfound: tuple[str, ...], rewritten: str | None
) -> None:
    diagnostics = PubMedQueryDiagnostics(query_translation=translation, phrases_not_found=unfound)
    assert reread_query(query, 5, diagnostics) == rewritten


#: What ESearch made of ``Katzenbacher U[TAG]`` on 2026-12-26.
@pytest.mark.parametrize(
    ("field", "tags"),
    [
        ("Author", ["au", "Author Name", "auth", "AUTH", "full", "fau", "Full Author Name", " au ", "Author - Full"]),
        ("Author - First", ["1au", "First Author Name", "First Author", "faut", "Author - First"]),
        ("Author - Last", ["Last Author Name", "Last Author", "laut", "Author - Last"]),
        ("Investigator", ["ir", "invr", "finv", "fir", "Full Investigator Name"]),
        ("Investigator", ["Full Investigator", "Investigator - Full"]),
    ],
)
def test_every_tag_that_means_an_author_is_read_alike(field: str, tags: list[str]) -> None:
    unfound = PubMedQueryDiagnostics(query_translation=f"U[{field}]", phrases_not_found=("Katzenbacher",))
    for tag in tags:
        assert reread_query(f"Katzenbacher U[{tag}]", 440, unfound) == f'"Katzenbacher U"[{tag}]'
        # A surname PubMed knows stays as it is, whatever the tag.
        known = PubMedQueryDiagnostics(query_translation=f"kunz r[{field}]")
        assert reread_query(f"Kunz R[{tag}]", 5, known) is None


def test_a_tag_that_means_no_person_or_none_at_all_is_not_an_author() -> None:
    unfound = PubMedQueryDiagnostics(query_translation='"U"[All Fields]', phrases_not_found=("Katzenbacher",))
    editor = PubMedQueryDiagnostics(query_translation="Katzenbacher U[ed]", phrases_not_found=("U",))
    assert reread_query("Katzenbacher U[authors]", 11041542, unfound) is None
    assert reread_query("Katzenbacher U[ed]", 0, editor) is None
    # Beside the same words as a name: only the clause whose tag is known as an author's is one.
    both = PubMedQueryDiagnostics(
        query_translation='"U"[Title/Abstract] OR U[Author]', phrases_not_found=("Katzenbacher",)
    )
    query = "Katzenbacher U[tiab] OR Katzenbacher U[au]"
    assert reread_query(query, 435654, both) == 'Katzenbacher U[tiab] OR "Katzenbacher U"[au]'


@pytest.mark.parametrize(
    ("query", "translation", "unfound", "name"),
    [
        ("Katzenbacher Ulrich M[au]", "ulrich m[Author]", "Katzenbacher", '"Katzenbacher Ulrich M"[au]'),
        (
            "sepsis Katzenbacher Ulrich M[fau]",
            '("sepsis"[MeSH Terms] OR "sepsis"[All Fields]) AND ulrich m[Author]',
            "Katzenbacher",
            '"Katzenbacher Ulrich M"[fau]',
        ),
        (
            "Zzqtrex Smith John A[au] AND sepsis[ti]",
            '(smith, john a[Author] OR smith john a[Author]) AND "sepsis"[Title]',
            "Zzqtrex",
            '"Zzqtrex Smith John A"[au]',
        ),
    ],
)
def test_an_unknown_word_before_a_name_is_left_and_the_warning_says_what_to_write(
    query: str, translation: str, unfound: str, name: str
) -> None:
    diagnostics = PubMedQueryDiagnostics(query_translation=translation, phrases_not_found=(unfound,))
    assert reread_query(query, 663, diagnostics) is None
    (note,) = diagnostics.tag_notes(query)
    assert note.endswith(f" counts. If {name.partition('[')[0]} is one name, write {name}")
    assert f'did not find "{unfound}" and left it out' in note
    # Two lines of a strategy have two names, so neither stands for the other.
    many = issues_of_many({"1": diagnostics.issues(query), "2": diagnostics.issues(query)})
    assert sum(name in line for line in many) == 2


@pytest.mark.parametrize(
    ("word", "target", "says"),
    [
        (
            "COVID",
            '"sars-cov-2"[MeSH Terms] OR "covid"[All Fields] OR "covid-19"[MeSH Terms]',
            'searched "COVID" without a field and did not find "Katzenbacher" and left it out, so every "Ulrich M" '
            'counts. If "Katzenbacher Ulrich M" is one name, write "Katzenbacher Ulrich M"[au]',
        ),
        # Garcia is no heading, and can be the first of two surnames.
        (
            "Garcia",
            '"garcia"[All Fields] OR "garcia\'s"[All Fields]',
            'searched "Garcia" without a field and did not find "Katzenbacher" and left it out, so every "Ulrich M" '
            'counts. If "Garcia Katzenbacher Ulrich M" is one name, write "Garcia Katzenbacher Ulrich M"[au]',
        ),
    ],
)
def test_a_word_pubmed_took_for_a_heading_is_no_part_of_the_name(word: str, target: str, says: str) -> None:
    """ESearch on 2026-12-26."""
    diagnostics = PubMedQueryDiagnostics(
        query_translation=f"({target.replace('-', ' ')}) AND ulrich m[Author]",
        translation_set=(TranslationEntry(word, target), TranslationEntry("Ulrich M[au]", "ulrich m[Author]")),
        phrases_not_found=("Katzenbacher",),
    )
    (note,) = diagnostics.tag_notes(f"{word} Katzenbacher Ulrich M[au]")
    assert note == f'[au] applies only to "Ulrich M"; PubMed {says}'


@pytest.mark.parametrize(
    ("query", "count", "word", "ran", "translation"),
    [
        (
            "sarcopenic[mh] OR sarcopenic care stress[ti]",
            0,
            "sarcopenic",
            '[ti] applies only to "care stress"',
            '"sarcopenic"[All Fields] AND "care stress"[Title]',
        ),
        (
            "sarcopenic[ed] OR sarcopenic Smith J[au]",
            3,
            "sarcopenic",
            '[au] applies only to "Smith J"',
            '"sarcopenic"[All Fields] AND smith j[Author]',
        ),
        (
            "sarcopenic[mh] OR sarcopenic LI[full]",
            301,
            "sarcopenic",
            '[full] applies only to "LI"',
            '"sarcopenic"[All Fields] AND LI[Author]',
        ),
        (
            "dermato-oncologic[mh] OR dermato-oncologic LI[au]",
            0,
            "dermato-oncologic",
            '[au] applies only to "LI"',
            '"dermato-oncologic"[All Fields] AND LI[Author]',
        ),
    ],
)
def test_a_word_missing_only_under_the_tag_of_another_clause_was_searched(
    query: str, count: int, word: str, ran: str, translation: str
) -> None:
    """ESearch on 2026-12-26: it names a term it did not find without the tag."""
    diagnostics = PubMedQueryDiagnostics(query_translation=translation, phrases_not_found=(word,))
    assert reread_query(query, count, diagnostics) is None
    (note,) = diagnostics.tag_notes(query)
    assert note.startswith(f'{ran}; PubMed searched "{word}" without a field. Tag every term')


@pytest.mark.parametrize(
    ("query", "tagged", "source", "target", "name"),
    [
        (
            "Smith J, Zzqtrex Ulrich M[au]",
            "ulrich m",
            "Smith J",
            "J, Smith[Full Investigator Name]",
            "Zzqtrex Ulrich M",
        ),
        ("Smith J Zzqtrex U[au]", "U", "Smith J", "smith j[Author]", "Zzqtrex U"),
        ("Smith JA Zzqtrex U[au]", "U", "Smith JA", "smith ja[Author]", "Zzqtrex U"),
        ("H\u00e4gglund M Zzqtrex Ulrich M[au]", "ulrich m", "Hagglund M", "hagglund m[Author]", "Zzqtrex Ulrich M"),
        ("Garcia, Zzqtrex U[au]", "U", "Garcia", '"garcia"[All Fields]', "Zzqtrex U"),
        # Words written out, also in capitals, can be the first surnames of the same author.
        ("Souza Silva Zzqtrex U[au]", "U", "Souza Silva", "souza silva[Author]", "Souza Silva Zzqtrex U"),
        ("SOUZA DA ZZQTREX U[au]", "U", "SOUZA DA", "souza da[Author]", "SOUZA DA ZZQTREX U"),
        # The comma within the name itself.
        ("Zzqtrex, Ulrich M[au]", "ulrich m", "x", "x", "Zzqtrex, Ulrich M"),
    ],
)
def test_the_name_to_write_does_not_join_two_authors(
    query: str, tagged: str, source: str, target: str, name: str
) -> None:
    """ESearch on 2026-12-26."""
    diagnostics = PubMedQueryDiagnostics(
        query_translation=f"{target} AND {tagged}[Author]",
        translation_set=(TranslationEntry(source, target),),
        phrases_not_found=("Zzqtrex",),
    )
    (short,) = diagnostics.short_tags(query)
    assert short.name == name
    if tagged == "U":
        assert reread_query(query, 0, diagnostics) == query.replace(f"{name}[au]", f'"{name}"[au]')


def test_words_pubmed_did_not_find_are_not_said_to_be_searched() -> None:
    diagnostics = PubMedQueryDiagnostics(
        query_translation='"kangaroo"[All Fields] AND "care stress"[Title]', phrases_not_found=("Zzqtrex", "Yyxwqa")
    )
    (note,) = diagnostics.tag_notes("kangaroo Zzqtrex Yyxwqa care stress[ti]")
    assert note.startswith(
        '[ti] applies only to "care stress"; PubMed searched "kangaroo" without a field and did not find '
        '"Zzqtrex Yyxwqa" and left it out. Tag every term'
    )


@pytest.mark.parametrize(
    ("query", "translation", "says"),
    [
        (
            "zzqtrex AND sepsis",
            "zzqtrex AND sepsis",
            "PubMed did not find term 'zzqtrex'; that clause matched nothing.",
        ),
        (
            "zzqtrex sepsis",
            '"sepsis"[MeSH Terms] OR "sepsis"[All Fields]',
            "PubMed did not find a term and searched the rest without it: 'zzqtrex'",
        ),
    ],
)
def test_a_term_pubmed_left_out_is_not_said_to_have_matched_nothing(query: str, translation: str, says: str) -> None:
    diagnostics = PubMedQueryDiagnostics(query_translation=translation, phrases_not_found=("zzqtrex",))
    assert diagnostics.issue_messages(query) == [says]


def test_a_sign_within_a_word_or_quotes_is_no_reference_to_a_line() -> None:
    assert line_reference("VSL#3 AND probiotic[ti]") is None
    assert line_reference('"#MeToo"[ti]') is None
    assert line_reference("#drug AND delirium") == "#drug"
    named = parse_strategy("drug: VSL#3[tiab]\nfinal: #drug AND colitis[ti]")
    assert resolve_strategy(named)["final"] == "(VSL#3[tiab]) AND colitis[ti]"
    with pytest.raises(PublicRequestError, match="goes in quotes"):
        resolve_strategy({"1": "#MeToo in medicine"})


@pytest.mark.parametrize(
    ("line", "resolved"),
    [
        ("#1 AND#2", "(a[ti]) AND(b[ti])"),
        ("(#1 OR#2)NOT#3", "((a[ti]) OR(b[ti]))NOT(VSL#3[ti])"),
        ("#1#2", "(a[ti])(b[ti])"),
        ("hand#2 AND #1", "hand#2 AND (a[ti])"),
    ],
)
def test_a_sign_right_behind_an_operator_is_a_reference(line: str, resolved: str) -> None:
    assert resolve_strategy({"1": "a[ti]", "2": "b[ti]", "3": "VSL#3[ti]", "4": line})["4"] == resolved


def test_a_line_number_behind_an_operator_is_refused_where_there_are_no_lines() -> None:
    # PubMed searches it as the word "2".
    assert line_reference("sacubitril AND#2") == "#2"
    with pytest.raises(PublicRequestError, match="#2 is a line number"):
        pubmed_query("sacubitril[tiab] AND#2")
    assert pubmed_query("VSL#3[tiab] AND colitis[ti]") == "VSL#3[tiab] AND colitis[ti]"


def test_names_as_the_help_shows_them_raise_no_doubt() -> None:
    lines = 'a: "tai chi"[tiab:~0]\nc: tai chi chuan for balance in the elderly[ti]\nmeshed: pain[mh]\nT1: "x y"[ti]\n'
    assert not name_notes(parse_strategy(lines))


@pytest.mark.parametrize(
    "line",
    [
        "Reply: heart failure with atrial fibrillation[ti]",
        "melatonin: a randomised trial of sleep in ICU patients",
        "p53: guardian of the genome",
        "HYPERTENSION: DIAGNOSIS AND TREATMENT",
        'Sarcopenia: "forever" young muscles',
        "Reply: [Heart failure] in children",
    ],
)
def test_the_first_word_of_a_title_with_a_colon_is_said_not_to_be_searched(line: str) -> None:
    (note,) = name_notes(parse_strategy(line))
    assert f"was not searched: {line.partition(':')[0]} " in note
    # A name that another line refers to is one.
    assert not name_notes(parse_strategy(f"{line}\nboth: #{line.partition(':')[0]} AND pain[ti]"))


def test_the_same_issue_of_many_queries_is_said_once() -> None:
    def issues(title: str) -> Any:
        query = f"{title} balance[ti]"
        return PubMedQueryDiagnostics(query_translation=f'"{title}"[All Fields] AND "balance"[Title]').issues(query)

    notes = issues_of_many({"t1": issues("yoga"), "t2": issues("qigong")})
    assert len(notes) == 1
    assert notes[0].endswith("line t1, t2") and '"WORDS"[ti:~0]' in notes[0]
    (alone,) = issues_of_many({"t1": issues("yoga")})
    assert alone.startswith("line t1: ") and '"yoga"' in alone


@pytest.mark.parametrize(
    ("query", "warned"),
    [
        ('"28.8%"[tiab] AND delirium', True),
        ("28.8 AND delirium", True),
        ("10.1016/j.ekir.2021.11.008[doi]", False),
        ("1.2.3[tiab]", False),
        ("0.5[pg]", False),
    ],
)
def test_a_decimal_number_is_said_to_be_two_numbers_for_pubmed(query: str, warned: bool) -> None:
    messages = PubMedQueryDiagnostics(query_translation=query).issue_messages(query)
    assert any("28 beside 8" in message for message in messages) is warned


class _Counts:
    def __init__(self, **found: int) -> None:
        self.found = found

    async def esearch_snapshot(self, query: str, **_: Any) -> dict[str, Any]:
        count = next((hits for part, hits in self.found.items() if part in query.replace("~", "near")), 0)
        if query == '"kangaroo mother stress"[ti:~0]':
            count = self.found.get("beside", 0)
        elif query == '"kangaroo mother stress"[ti]':
            count = 0
        return {"count": count, "pmids": [], "query_translation": query, "physical_query": query}


@pytest.mark.parametrize(
    ("counts", "says"),
    [
        (_Counts(beside=1), 'as "kangaroo mother stress"[ti:~0] it finds 1'),
        (_Counts(kangaroo=9), "side by side; kangaroo[ti] AND mother[ti] AND stress[ti] finds 9"),
    ],
)
async def test_a_phrase_missing_from_the_index_is_looked_for_without_it(counts: Any, says: str) -> None:
    query = '"kangaroo mother stress"[ti]'
    lines = await why_nothing(counts, query, await counts.esearch_snapshot(query))
    assert any(says in line for line in lines), lines


# --- the command -------------------------------------------------------------------------------


def test_a_list_longer_than_a_file_name_is_read(library: Library, shell: Any) -> None:  # noqa: F811
    pmids = [str(number) for number in range(30_000_000, 30_000_400)]
    for pmid in pmids:
        library.add(pmid, "Title")
    code, out, err = shell("fetch", ",".join(pmids), "--fields", "pmid")
    assert (code, len(out)) == (0, 401), err
    code, _, err = shell("fetch", "x" * 5_000)
    assert code == 2 and len(err[0]) < 500


def test_an_error_of_the_command_itself_is_not_blamed_on_a_source(
    library: Library,  # noqa: F811
    shell: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise OSError(36, "File name too long")

    monkeypatch.setattr("pubmed_search.presentation.cli.records.read_identifiers", broken)
    code, _, err = shell("fetch", "1")
    assert code == 3 and "internal error (OSError" in err[0] and "source failed" not in err[0]


FOUND = {"drug": {"1", "2", "4"}, "code": {"2"}, "hf": {"1", "3", "4"}, "cohort": {"1", "3"}}


@pytest.mark.parametrize(
    ("line", "found", "lost"),
    [
        ("#drug AND #hf", {"1", "4"}, {"drug": ["3"], "hf": ["2"]}),
        ("(#drug AND #hf) AND#cohort", {"1"}, {"drug": ["3"], "hf": ["2"], "cohort": ["2", "4"]}),
        # A line behind NOT loses what it finds, not what it misses.
        ("#drug AND #hf NOT #cohort", {"4"}, {"drug": ["3"], "hf": ["2"], "NOT cohort": ["1", "3"]}),
        # Nobody tested what loses a record here.
        ("(#drug OR #code) AND #hf", {"1", "4"}, None),
        ("#drug NOT (#hf AND #cohort)", {"2", "4"}, None),
        ("#drug AND adult[mh]", {"1"}, None),
        ("#drug", {"1", "2", "4"}, None),
    ],
)
def test_the_lines_that_lose_a_seed_are_named_only_where_each_can_by_itself(
    line: str, found: set[str], lost: dict[str, list[str]] | None
) -> None:
    named = {**dict.fromkeys(FOUND, "x[ti]"), "final": line}
    assert lost_seeds(named, {**FOUND, "final": found}, ["1", "2", "3", "4"]) == ({"final": lost} if lost else {})


def test_no_line_is_blamed_for_a_seed_outside_the_years(library: Library, shell: Any) -> None:  # noqa: F811
    for pmid, year in (("1", 2019), ("2", 2022)):
        library.add(pmid, "Title", year=year)
    library.hits = {"drug[ti]": ["1", "2"], "pain[ti]": ["1", "2"], "all[sb]": ["1", "2"]}
    strategy = "drug: drug[ti]\npain: pain[ti]\nboth: #drug AND #pain\n"
    asked = ("count", "--file", "-", "--seeds", "1,2", "--fields", "line,seeds_missed")
    # PubMed's reply names the query with its years, which is what the seeds are looked for in.
    for query in ("drug[ti]", "pain[ti]", "(drug[ti]) AND (pain[ti])"):
        library.diagnostics[query] = {"physical_query": f"({query}) AND 2020:2026[pdat]"}
    _, out, err = shell(*asked, "--since", "2020", stdin=strategy)
    assert out[1:] == ["drug\t1", "pain\t1", "both\t1"]
    assert "pubmed-search: 1 seeds lie outside the years given, so no line finds them: 1" in err
    assert not [line for line in err if "loses" in line or "no line finds 1" in line]


def test_counts_can_be_limited_to_years_and_name_the_lines_that_lose_a_seed(library: Library, shell: Any) -> None:  # noqa: F811
    for pmid, year in (("1", 2019), ("2", 2022), ("3", 2023)):
        library.add(pmid, "Title", year=year)
    library.hits = {"(drug[ti]) AND (pain[ti])": ["1"], "drug[ti]": ["1", "2"], "pain[ti]": ["1", "3"]}
    strategy = "drug: drug[ti]\npain: pain[ti]\nboth: #drug AND #pain\n"
    code, out, err = shell("count", "--file", "-", "--since", "2020", "--fields", "line,count", stdin=strategy)
    assert code == 0 and out[1:] == ["drug\t1", "pain\t1", "both\t0"], err
    _, _, err = shell("count", "--file", "-", "--seeds", "2,3", stdin=strategy)
    assert "pubmed-search: line both loses seeds to drug: 3; pain: 2" in err


def test_a_marked_registration_can_be_given_to_trials(tmp_path: Path) -> None:
    (tmp_path / "found.tsv").write_text("pmid\tregistry\n1\tNCT03759938?\n2\tNCT02901626|GEO/GSE1\n", encoding="utf-8")
    given = read_identifiers([str(tmp_path / "found.tsv")], kind=TRIALS)
    assert given.values == ["NCT03759938", "NCT02901626"]
    assert given.only_marked == ["NCT03759938"]
    # Another record lists the number, so it is a registration.
    given = read_identifiers([str(tmp_path / "found.tsv"), "NCT03759938"], kind=TRIALS)
    assert given.only_marked == []
