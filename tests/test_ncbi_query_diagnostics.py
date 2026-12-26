"""PubMed ESearch diagnostics reach callers instead of only the log.

Record shapes mirror Biopython ``Entrez.read`` output observed live on
2026-11-25: a quoted MeSH heading that does not exist is reported under
``WarningList.QuotedPhraseNotFound`` with its field tag, while an unquoted
unknown term is reported under ``ErrorList.PhraseNotFound`` without it.
"""

from __future__ import annotations

import copy
import json
import logging
import pickle
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from pubmed_search.application.unified.search_notes import misreading_note
from pubmed_search.domain.value_objects import query_diagnostics
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.infrastructure.ncbi.batch import _parse_esearch_snapshot
from pubmed_search.infrastructure.ncbi.diagnostics import parse_esearch_diagnostics
from pubmed_search.infrastructure.ncbi.search import ESearchIdList, SearchMixin
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search

SEARCH = "pubmed_search.infrastructure.ncbi.search"
BAD_MESH_QUERY = '"Post-Anesthesia Care Units"[Mesh] AND delirium[tiab]'

QUOTED_NOT_FOUND_RECORD: dict[str, Any] = {
    "Count": "0",
    "RetMax": "0",
    "RetStart": "0",
    "IdList": [],
    "TranslationSet": [],
    "QueryTranslation": BAD_MESH_QUERY,
    "WarningList": {
        "OutputMessage": ["No items found."],
        "QuotedPhraseNotFound": ['"Post-Anesthesia Care Units"[Mesh]'],
        "PhraseIgnored": [],
    },
}
UNQUOTED_NOT_FOUND_RECORD: dict[str, Any] = {
    "Count": "0",
    "IdList": [],
    "TranslationSet": [],
    "QueryTranslation": "PACU[mh]",
    "ErrorList": {"PhraseNotFound": ["PACU"], "FieldNotFound": []},
    "WarningList": {"OutputMessage": ["No items found."], "QuotedPhraseNotFound": [], "PhraseIgnored": []},
}


class _Handle:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def close(self) -> None:
        return None


class _Searcher(SearchMixin):
    async def fetch_details(self, id_list: list[str]) -> list[dict[str, Any]]:
        return [{"pmid": pmid, "title": f"Article {pmid}"} for pmid in id_list]


def _install(record: dict[str, Any]) -> Any:
    return (
        patch(f"{SEARCH}.Entrez.esearch", return_value=_Handle(record)),
        patch(f"{SEARCH}.Entrez.read", side_effect=lambda handle: handle.payload),
    )


def test_quoted_mesh_heading_not_found_is_parsed_with_its_field_tag() -> None:
    diagnostics = parse_esearch_diagnostics(QUOTED_NOT_FOUND_RECORD)

    assert diagnostics.quoted_phrases_not_found == ('"Post-Anesthesia Care Units"[Mesh]',)
    assert diagnostics.output_messages == ("No items found.",)
    assert diagnostics.query_translation == BAD_MESH_QUERY
    assert diagnostics.has_issues
    assert diagnostics.issue_messages() == [
        'PubMed did not find quoted phrase "Post-Anesthesia Care Units"[Mesh]; that clause matched nothing.'
    ]


async def test_missing_heading_is_not_reported_when_its_words_were_also_searched() -> None:
    heading, words = (f'"Pulmonary Disease Chronic Obstructive"[{field}]' for field in ("MeSH Terms", "All Fields"))
    query = f"({heading} OR {words}) AND remimazolam"
    searcher = _Searcher()

    async def warnings(sent: str, *missing: str) -> list[str]:
        record = {**QUOTED_NOT_FOUND_RECORD, "WarningList": {"QuotedPhraseNotFound": list(missing)}}
        esearch, read = _install(record)
        with esearch, read:
            return (await searcher.search_page(sent, limit=5)).warnings

    assert await warnings(query, heading) == []
    # Reported when the words are missing too, or when only the heading was searched.
    assert await warnings(query, heading, words) == [
        f"PubMed did not find quoted phrase {words}; that clause matched nothing."
    ]
    assert len(await warnings(f"{heading} AND remimazolam", heading)) == 1


def test_unquoted_unknown_term_is_an_error_list_entry() -> None:
    diagnostics = parse_esearch_diagnostics(UNQUOTED_NOT_FOUND_RECORD)

    assert diagnostics.phrases_not_found == ("PACU",)
    assert diagnostics.to_dict()["error_list"] == {"phrases_not_found": ["PACU"], "fields_not_found": []}


def test_no_items_message_alone_is_not_an_issue_and_translation_set_is_kept() -> None:
    record = {
        "Count": "0",
        "QueryTranslation": '"delirium"[MeSH Terms] OR "delirium"[All Fields]',
        "TranslationSet": [{"From": "delirium", "To": '"delirium"[MeSH Terms] OR "delirium"[All Fields]'}],
        "WarningList": {"OutputMessage": ["No items found."], "QuotedPhraseNotFound": [], "PhraseIgnored": []},
    }

    diagnostics = parse_esearch_diagnostics(record)

    assert not diagnostics.has_issues and diagnostics.issue_messages() == []
    assert diagnostics.to_dict()["translation_set"] == [
        {"from": "delirium", "to": '"delirium"[MeSH Terms] OR "delirium"[All Fields]'}
    ]


def test_diagnostics_round_trip_and_tolerate_malformed_payloads() -> None:
    diagnostics = parse_esearch_diagnostics(QUOTED_NOT_FOUND_RECORD)
    assert PubMedQueryDiagnostics.from_dict(json.loads(json.dumps(diagnostics.to_dict()))) == diagnostics

    malformed = parse_esearch_diagnostics(
        {"WarningList": "unexpected", "ErrorList": {"PhraseNotFound": "single"}, "TranslationSet": [{"From": "x"}]}
    )
    assert malformed.phrases_not_found == ("single",)
    assert malformed.translation_set == ()
    assert parse_esearch_diagnostics(None) == PubMedQueryDiagnostics()
    assert PubMedQueryDiagnostics.from_dict({"warning_list": [], "translation_set": "x"}) == PubMedQueryDiagnostics()


@pytest.mark.parametrize(
    ("phrase", "translation", "found", "says"),
    [
        # Live answers of PubMed in December 2026.
        ("NCT99999999", "NCT99999999", False, "did not find term NCT99999999; that clause matched nothing"),
        (
            '"zzqxfoo barqqz"',
            '("remimazolam"[Supplementary Concept] OR "remimazolam"[All Fields]) AND "zzqxfoo barqqz"[All Fields]',
            False,
            'did not find quoted phrase "zzqxfoo barqqz"; that clause matched nothing',
        ),
        ('"zzqxfoo barqqz"', '"aspirin"[MeSH Terms] OR "aspirin"[All Fields]', True, "that clause matched nothing"),
        (
            '"awake craniotomy bleeding zz"',
            '("awake"[All Fields] OR "awaked"[All Fields]) AND "craniotomy"[All Fields] AND "bleeding"[All Fields]',
            True,
            "searched the words separately, so a hit need not contain it",
        ),
        # Neither the operator nor the clause with a field tag is a word of the phrase.
        ('"zzqxfoo and barqqz"', '"aspirin"[Title] AND "headache"[Title]', True, "that clause matched nothing"),
        ('"zzqxfoo title"', '"aspirin"[Title]', True, "that clause matched nothing"),
        ('"zzqxfoo and barqqz"', '"signs and symptoms"[MeSH Terms]', True, "that clause matched nothing"),
        (
            '"title zzqfoo"',
            '("title"[All Fields] OR "titled"[All Fields] OR "titles"[All Fields]) AND "aspirin"[Title]',
            True,
            "searched the words separately",
        ),
        (
            '"smith ja zzqfoo"',
            "smith, ja[Author] OR smith ja[Author] OR smith ja[Investigator]",
            True,
            "searched the words separately",
        ),
    ],
)
def test_words_are_said_to_be_searched_only_when_pubmed_did(
    phrase: str, translation: str, found: bool, says: str
) -> None:
    diagnostics = PubMedQueryDiagnostics(
        query_translation=translation,
        quoted_phrases_not_found=(phrase,),
        output_messages=() if found else ("No items found.",),
    )
    (message,) = diagnostics.issue_messages()
    assert says in message


def test_missing_terms_are_counted_and_listed_in_full() -> None:
    record = {"Count": "0", "IdList": [], "ErrorList": {"PhraseNotFound": [f"t{i}" for i in range(59)]}}
    snapshot = _parse_esearch_snapshot(record, use_history=False)
    for diagnostics in (parse_esearch_diagnostics(record), PubMedQueryDiagnostics.from_snapshot(snapshot)):
        assert len(diagnostics.phrases_not_found) == 59
        (message,) = diagnostics.issue_messages()
        assert message.startswith("PubMed did not find 59 terms, whose clauses matched nothing: 't0', 't1', ")
        assert message.endswith("'t57', 't58'")


def _read(translation: str | None, **mapped: str) -> PubMedQueryDiagnostics:
    """A reply as recorded on 2026-12-25; *mapped* has the texts PubMed names in its translation set."""
    return PubMedQueryDiagnostics.from_snapshot(
        {"query_translation": translation, "translation_set": [{"from": a, "to": b} for a, b in mapped.items()]}
    )


@pytest.mark.parametrize(
    ("query", "untagged"),
    [
        ("Lancet (London, England) aspirin", ["Lancet (London, England)", "aspirin"]),
        ("lancet  (London, England)[ta] aspirin", ["aspirin"]),
        ("Lancet (London, England) [ta] AND aspirin", ["aspirin"]),
    ],
)
def test_a_name_with_a_bracket_is_tagged_only_where_the_query_tags_it(query: str, untagged: list[str]) -> None:
    diagnostics = _read(
        "", **{"Lancet (London, England": '"Lancet"[Journal:__jid2985213R]', "aspirin": '"aspirin"[All Fields]'}
    )
    assert diagnostics.untagged_expansions(query) == untagged


@pytest.mark.parametrize(
    ("query", "translation", "mapped", "notes"),
    [
        (
            "Diabetes Mellitus, Type 2/prevention & control[mh]",
            '"diabetes mellitus, type 2/prevention and control"[MeSH Terms] AND "control groups"[MeSH Terms]',
            {"control[mh]": '"control groups"[MeSH Terms]'},
            [
                'PubMed cannot read "&" in Diabetes Mellitus, Type 2/prevention & control[mh]; '
                "write Diabetes Mellitus, Type 2/prevention and control[mh]"
            ],
        ),
        (
            'aspirin AND "Asthma/prevention & control"[majr] AND "prevention & control"[sh]',
            None,
            {"aspirin": '"aspirin"[All Fields]'},
            [
                'PubMed cannot read "&" in "Asthma/prevention & control"[majr]; '
                'write "Asthma/prevention and control"[majr]',
                'PubMed cannot read "&" in "prevention & control"[sh]; write "prevention and control"[sh]',
            ],
        ),
        (
            "aspirin AND Vaccines, Combined/administration & dosage[mh]",
            None,
            {
                "aspirin": '"aspirin"[All Fields]',
                "Vaccines, Combined": '"vaccines, combined"[All Fields]',
                "/administration": '"administrate"[All Fields]',
            },
            [
                'PubMed cannot read "&" in Vaccines, Combined/administration & dosage[mh]; '
                "write Vaccines, Combined/administration and dosage[mh]"
            ],
        ),
        (
            "HIV Infections/prevention & control/transmission[mh]",
            '"hiv infections/prevention and control"[MeSH Terms] AND "control groups/transmission"[MeSH Terms]',
            {},
            [
                "PubMed reads only one subheading per heading, not HIV Infections/prevention & control/transmission[mh]; "
                "write HIV Infections/prevention and control[mh] and HIV Infections/transmission[mh] as two terms"
            ],
        ),
        # Not only in a query without hits: the other half of this OR has some.
        (
            "methotrexate/adverse effects/therapeutic use[mh] OR psoriasis[ti]",
            '(("methotrexate"[All Fields]) AND ()) OR "psoriasis"[Title]',
            {"methotrexate": '"methotrexate"[All Fields]'},
            [
                "PubMed reads only one subheading per heading, not methotrexate/adverse effects/therapeutic use[mh]; "
                "write methotrexate/adverse effects[mh] and methotrexate/therapeutic use[mh] as two terms"
            ],
        ),
        (
            "x[ti] AND y[ti]",
            '"x"[Title] AND ()',
            {},
            ["PubMed dropped part of the query and searched an empty () for it, which finds nothing"],
        ),
        ("Science & Justice[ta]", None, {}, []),
        ("Ischemia/Reperfusion Injury[mh]", '"reperfusion injury"[MeSH Terms]', {}, []),
        ("Asthma/prevention and control[mh]", '"asthma/prevention and control"[MeSH Terms]', {}, []),
    ],
)
def test_a_subheading_pubmed_cannot_read_is_named_with_what_to_write(
    query: str, translation: str | None, mapped: dict[str, str], notes: list[str]
) -> None:
    diagnostics = _read(translation, **mapped)
    assert diagnostics.tag_notes(query) == notes
    # unified_search says the same, also with hits.
    assert misreading_note(diagnostics, zero_hits=False, query=query) == (". ".join(notes) or None)
    assert diagnostics.untagged_expansions(query) == [word for word in mapped if word == "aspirin"]


def test_stopwords_before_a_tagged_word_are_not_said_to_be_searched() -> None:
    ivermectin = {"query_translation": '"ivermectin"[Title/Abstract]', "translation_set": []}
    ignored = {"provider_warnings": {"phrases_ignored": ["use", "of"]}}
    diagnostics = PubMedQueryDiagnostics.from_snapshot({**ivermectin, **ignored})
    assert diagnostics.issue_messages("Use of ivermectin[tiab]") == ["PubMed ignored 'use', 'of' (stopword)."]
    (short,) = diagnostics.short_tags("use of kangaroo ivermectin[tiab]")
    assert short.untagged == "use of kangaroo"


def test_a_phrase_pubmed_names_is_the_one_of_the_query_without_html_entities() -> None:
    # Entrez.read of ESearch for "Asthma/prevention & control"[mh], recorded on 2026-12-25.
    phrase = '"Asthma/prevention &amp; control"[mh]'
    record = {"Count": "0", "IdList": [], "WarningList": {"QuotedPhraseNotFound": [phrase]}}
    clause = '"Asthma/prevention & control"[mh]'
    assert parse_esearch_diagnostics(record).quoted_phrases_not_found == (clause,)
    snapshot = _parse_esearch_snapshot(record, use_history=False)
    assert snapshot["provider_warnings"]["quoted_phrases_not_found"] == [clause]


def test_a_tagged_term_is_no_untagged_word_and_is_named_only_under_a_new_name() -> None:
    diagnostics = _read(
        "",
        **{
            "Singh RB[au]": "Singh, Rb[Full Author Name] OR singh rb[Author]",
            "BMJ[ta]": '"Br Med J"[Journal:__jid0372673] OR "BMJ"[Journal:__jid8900488]',
            "ureteral calculi[mh]": '"ureteral calculi"[MeSH Terms]',
            "renal calculus[mh]": '"renal calculi"[MeSH Terms]',
            "metamizole[nm]": '"dipyrone"[Supplementary Concept]',
            "heart attack[mh]": '"myocardial infarction"[MeSH Terms]',
            "sepsis": '"sepsis"[MeSH Terms] OR "sepsis"[All Fields]',
            # PubMed cuts the tag off with the bracket of a name.
            "Lancet (London, England": '"Lancet"[Journal:__jid2985213R]',
            "Purpura (Thrombocytopenic": '"purpura, thrombocytopenic"[MeSH Terms]',
        },
    )
    query = "Lancet (London, England)[ta] AND Purpura (Thrombocytopenic)[mh] AND sepsis"
    assert diagnostics.untagged_expansions(query) == ["sepsis"]
    assert diagnostics.renamed_terms == [
        ("BMJ[ta]", "Br Med J or BMJ"),
        ("renal calculus[mh]", "renal calculi"),
        ("metamizole[nm]", "dipyrone"),
        ("heart attack[mh]", "myocardial infarction"),
    ]


@pytest.mark.parametrize(
    ("query", "translation", "mapped", "short"),
    [
        (
            "kangaroo mother care stress[ti] 2020[dp]",
            '(("macropodidae"[MeSH Terms] OR "kangaroo"[All Fields]) AND "mother"[All Fields] AND "care stress"[Title]) '
            "AND 2020/01/01:2020/12/31[Date - Publication]",
            {},
            [("ti", "care stress", "kangaroo mother")],
        ),
        (
            "smith[au] AND Delirium drug therapy[mh]",
            'smith[Author] AND ("delirium"[MeSH Terms] AND "drug therapy"[MeSH Terms])',
            {"Delirium": '"delirium"[MeSH Terms]', "drug therapy[mh]": '"drug therapy"[MeSH Terms]'},
            [("mh", "drug therapy", "Delirium")],
        ),
        # A heading with a subheading is not in PubMed's translation set, only in the translation.
        (
            "Diabetes Mellitus, Type 2/drug therapy[mh] AND ertugliflozin[ti]",
            '"diabetes mellitus, type 2/drug therapy"[MeSH Terms] AND "ertugliflozin"[Title]',
            {},
            [],
        ),
        (
            "Angioplasty, Balloon, Coronary/genetics[mh]",
            '"angioplasty, balloon, coronary/genetics"[MeSH Terms]',
            {},
            [],
        ),
        ("Carcinoma, Hepatocellular/surgery[majr]", '"carcinoma, hepatocellular/surgery"[MeSH Major Topic]', {}, []),
        (
            "Lupus Erythematosus, Systemic/genetics[mh:noexp]",
            '"lupus erythematosus, systemic/genetics"[MeSH Terms:noexp]',
            {},
            [],
        ),
        (
            "sepsis, neonatal death[ti]",
            '("sepsis"[MeSH Terms] OR "sepsis"[All Fields]) AND "neonatal death"[Title]',
            {},
            [("ti", "neonatal death", "sepsis,")],
        ),
        ("van den berg j[au] sleep[ti]", 'van den berg j[Author] AND "sleep"[Title]', {}, []),
        ("CRISPR-Cas9 gene editing[tiab]", '"crispr cas9 gene editing"[Title/Abstract]', {}, []),
        ("post operat* delirium[tiab]", '"post operat* delirium"[Title/Abstract]', {}, []),
        (
            "renal failure chronic[mh]",
            '"kidney failure, chronic"[MeSH Terms]',
            {"renal failure chronic[mh]": '"kidney failure, chronic"[MeSH Terms]'},
            [],
        ),
        # Words before an operator belong to another term, and an unknown reading is not guessed at.
        ("sepsis OR heart failure[tiab]", '"sepsis"[All Fields] OR "heart failure"[Title/Abstract]', {}, []),
        ("foo bar baz[ti]", "", {}, []),
    ],
)
def test_a_tag_that_covers_only_the_last_words_is_found(
    query: str, translation: str, mapped: dict[str, str], short: list[tuple[str, str, str]]
) -> None:
    diagnostics = _read(translation, **mapped)
    assert [(tag.field, tag.tagged, tag.untagged) for tag in diagnostics.short_tags(query)] == short
    assert ("applies only to" in " ".join(diagnostics.issue_messages(query))) is bool(short)


_GROUP = '("gout"[MeSH Terms] OR "gout"[All Fields] OR ("psoriasis"[MeSH Terms] OR "psoriasis"[All Fields]))'
_NOT_A_TAG = "is not a PubMed field tag"
_AS_A_WORD = "behind a parenthesis PubMed searched it as a word, joined with AND, which can remove hits"


@pytest.mark.parametrize(
    ("query", "translation", "field", "note"),
    [
        # Live answers of PubMed on 2026-12-26. Its message "[" goes with the letters of a tag that it searched.
        (
            "(gout OR psoriasis)[tiab] AND cough[tiab]",
            f'{_GROUP} AND "cough"[Title/Abstract]',
            "tiab",
            "PubMed ignored [tiab] behind a parenthesis: terms inside it without a tag of their own were searched "
            "without a field. Tag every term.",
        ),
        (
            '5" (gout OR psoriasis)[tiab] AND "cough"[tiab]',
            f'{_GROUP} AND "cough"[Title/Abstract]',
            "tiab",
            "PubMed ignored [tiab] behind a parenthesis: terms inside it without a tag of their own were searched "
            "without a field. Tag every term.",
        ),
        (
            "cough[tiab] [ti]",
            '"cough"[Title/Abstract]',
            "ti",
            "PubMed ignored [ti] behind another tag; a term takes one.",
        ),
        (
            "(Lancet OR BMJ)[journal] AND journal impact factor",
            '("lancet"[All Fields] OR "bmj"[Journal]) AND ("journal"[All Fields] AND "impact"[All Fields])',
            "journal",
            "PubMed ignored [journal] behind a parenthesis: terms inside it without a tag of their own were searched "
            "without a field. Tag every term.",
        ),
        (
            "(gout OR psoriasis) [xyz] AND cough[xyz]",
            f'{_GROUP} AND "xyz"[All Fields] AND ("cough"[MeSH Terms] OR "cough"[All Fields])',
            "xyz",
            f"[xyz] {_NOT_A_TAG}; {_AS_A_WORD}.",
        ),
        ("(asthma OR copd)[ab]", f'{_GROUP} AND "ab"[All Fields]', "", f"[ab] {_NOT_A_TAG}; {_AS_A_WORD}."),
        (
            "gout[ti] [in children]",
            '"gout"[Title] AND "children"[All Fields]',
            "",
            f"[in children] {_NOT_A_TAG}; behind another tag PubMed searched it as words, joined with AND, which can "
            "remove hits.",
        ),
        # Which of the two PubMed searched as a word it does not say.
        (
            "(gout OR psoriasis)[tiab] AND cough[tiab] AND [children]",
            f'{_GROUP} AND "cough"[Title/Abstract] AND "children"[All Fields]',
            "tiab",
            "PubMed did not apply [tiab] behind a parenthesis; tag every term.",
        ),
        (
            "cough[ab]",
            '"cough"[MeSH Terms] OR "cough"[All Fields]',
            "ab",
            f"[ab] {_NOT_A_TAG}, so PubMed ignored it.",
        ),
    ],
)
def test_a_known_tag_that_stands_behind_no_term_is_not_called_unknown(
    query: str, translation: str, field: str, note: str
) -> None:
    letters = ("[", "]") if "searched it as" in note or "did not apply" in note else ()
    named = (field,) if field else ()
    diagnostics = replace(_read(translation), fields_not_found=named, output_messages=letters)
    assert diagnostics.issue_messages(query) == [note]
    assert misreading_note(diagnostics, zero_hits=False, query=query) == note.removesuffix(".")


def test_tags_that_pubmed_skipped_and_searched_in_one_query_are_told_apart() -> None:
    query = "(french OR german)[xyz] AND (Lancet OR BMJ)[journal] AND journal impact factor"
    diagnostics = replace(
        _read('"french"[All Fields] AND "xyz"[All Fields] AND "lancet"[All Fields] AND "journal"[All Fields]'),
        fields_not_found=("journal",),
        output_messages=("[", "]", "No items found."),
    )
    skipped, searched = diagnostics.issue_messages(query)
    assert skipped.startswith("PubMed ignored [journal] behind a parenthesis")
    assert searched == f"[xyz] {_NOT_A_TAG}; {_AS_A_WORD}."


@pytest.mark.parametrize(
    ("query", "translation", "says"),
    [
        # Live answers of PubMed on 2026-12-26.
        ("hospitali?ed[tiab]", '"hospitali"[All Fields] AND "ed"[Title/Abstract]', "no wildcard ? and read a space"),
        ("colo$r[tiab]", '"colo r"[Title/Abstract]', "no wildcard $ and read a space instead: colo$r. Write each"),
        ("child$[tiab] AND gout[tiab]", '"child"[Title/Abstract] AND "gout"[Title/Abstract]', "instead: child$."),
        ("an#sthesia[tiab]", '"an"[All Fields] AND "sthesia"[Title/Abstract]', "no wildcard # and"),
        # PubMed says of this one itself that it does not find it.
        ('"hospitali?ed"[tiab]', '"hospitali?ed"[tiab]', ""),
        ("Is sepsis worse? A trial of US$100", '"sepsis"[All Fields] AND "worse"[All Fields]', ""),
        ('"barking cough"[tiab:~3]', '"barking cough"[Title/Abstract:~3]', ""),
        (
            '"barking cough*"[tiab:~3]',
            '"barking cough*"[Title/Abstract]',
            'ignored the distance in "barking cough*"[tiab:~3], as it does for words with *, and searched the words as a',
        ),
        ('"barking cough"[tw:~3]', '"barking cough"[Text Word]', "~3], which only [ti], [tiab] and [ad] take, and"),
        ('"barking zcoug*"[tiab:~3]', '"barking zcoug*"[tiab:~3]', ""),
        # A * behind fewer than four characters, spaces included.
        (
            "fat*[tiab] AND zebrafish*[tiab]",
            '"fat"[Title/Abstract] AND "zebrafish*"[Title/Abstract]',
            "ignored the * in fat* (a term needs 4 characters before its first *) and searched fat. Write the word forms",
        ),
        ('"a b*"[tiab] OR "a bc*"[tiab]', '"a b"[Title/Abstract] OR "a bc*"[Title/Abstract]', 'the * in "a b*" ('),
        ("fat* AND rib* gout", '"fat"[All Fields] AND ("rib"[All Fields] AND "gout"[All Fields])', "in fat*, rib* ("),
        (
            '"fat* mass"[tiab] OR "fatt* mass"[tiab] OR "rib* fra*"[tiab] OR *itis[tiab]',
            '"fat mass"[Title/Abstract] OR "fatt* mass"[Title/Abstract] OR "rib fra"[Title/Abstract] OR '
            '"itis"[Title/Abstract]',
            'in "fat* mass", "rib* fra*", *itis (a term needs 4 characters before its first *) and searched fat mass, rib',
        ),
        ("li*[au] OR smit*[au]", 'li[Author] OR "smit*"[Author]', "in li* ("),
        ("il6*[tiab] OR il-6*[tiab] OR co-*[tiab]", '"il6"[tiab] OR "il 6*"[tiab] OR "co"[tiab]', "in il6*, co-* ("),
        (
            "rib fra*[tiab] OR in vi*[tiab] OR m*n[tiab] OR nih*[gr] OR \u03b22*[tiab]",
            '"rib fra*"[Title/Abstract] OR "in vi*"[Title/Abstract] OR "m*n"[Title/Abstract] OR '
            '"nih*"[Grants and Funding] OR "beta2*"[Title/Abstract]',
            "",
        ),
        # A short word with * ran in a phrase, and its letters stand alone elsewhere.
        ("body fat*[tiab] AND fat[tiab]", '"body fat*"[Title/Abstract] AND "fat"[Title/Abstract]', ""),
        (
            "body fat*[tiab] AND fat*[tiab]",
            '"body fat*"[Title/Abstract] AND "fat"[Title/Abstract]',
            "ignored the * in fat* (a term needs 4 characters before its first *) and searched fat. Write",
        ),
        (
            "zebra body fat* AND fat",
            '"zebra"[All Fields] AND "body"[All Fields] AND "fat"[All Fields] AND "fat"[All Fields]',
            "in fat* (",
        ),
        ("202*[dp] AND aspirin[ti]", "202*[dp] AND aspirin[ti]", ""),
        # One * is named once.
        (
            "gut* microbio*[tiab] AND gut[tiab]",
            '"gut microbio"[Title/Abstract] AND "gut"[Title/Abstract]',
            "ignored the * in gut* microbio* (a term needs 4 characters before its first *) and searched gut microbio. ",
        ),
        # One word and a name lose nothing.
        ('"asthma"[tiab:~3]', '"asthma"[Title/Abstract]', ""),
        ('"Smith J"[au:~2]', '"Smith J"[Author]', ""),
    ],
)
def test_a_wildcard_or_distance_that_pubmed_did_not_use_is_named(query: str, translation: str, says: str) -> None:
    messages = _read(translation).issue_messages(query)
    assert len(messages) == bool(says)
    assert says in " ".join(messages)


@pytest.mark.parametrize("last", ["fat", "fat*"])
def test_a_long_query_is_read_without_trying_every_run_of_its_words(monkeypatch: pytest.MonkeyPatch, last: str) -> None:
    words = [f"word{number}" for number in range(300)]
    translation = " AND ".join(f'"{word}"[All Fields]' for word in [*words, "fat"])
    tried: list[str] = []
    real = query_diagnostics._without_star
    monkeypatch.setattr(query_diagnostics, "_without_star", lambda text: tried.append(text) or real(text))

    messages = _read(translation).issue_messages(" ".join([*words, last]))

    assert tried == [last] * last.endswith("*")
    assert ["the * in fat* (" in message for message in messages] == [True] * len(tried)


def test_a_dropped_star_within_words_that_pubmed_split_is_named_beside_the_short_tag() -> None:
    # PubMed on 2026-12-26, shortened.
    translation = (
        '("nurses"[MeSH Terms] OR "nurses"[All Fields]) AND "hip fractures"[Title/Abstract] AND 2020/01/01[Date]'
    )
    tag, star = _read(translation).issue_messages("nurses hip* fractures[tiab] AND 2020[dp]")
    assert tag.startswith('[tiab] applies only to "hip* fractures"; PubMed searched "nurses" without a field')
    assert star.startswith("PubMed ignored the * in hip* fractures (a term")
    assert "and searched hip fractures. " in star


def test_a_wildcard_that_ran_in_the_last_words_of_a_phrase_is_not_called_ignored() -> None:
    # PubMed on 2026-12-26: the tag reaches "body fat*" only, which is a note of its own.
    translation = (
        '("equidae"[MeSH Terms] OR "zebra"[All Fields]) AND "body fat*"[Title/Abstract] AND "fat"[Title/Abstract]'
    )
    assert "ignored" not in " ".join(_read(translation).issue_messages("zebra body fat*[tiab] AND fat[tiab]"))


@pytest.mark.parametrize(
    ("query", "quoted", "bare", "named"),
    [
        # Live answers of PubMed on 2026-12-26.
        ('"Rib Fractures"[sh]', ('"Rib Fractures"[sh]',), (), '"Rib Fractures"'),
        ("aspirin[mh] AND rib fractures[sh] OR therapy[sh]", (), ("fractures",), "rib fractures"),
        ('"Rib Fracturs"[mh] AND therapy[sh]', ('"Rib Fracturs"[mh]',), (), ""),
    ],
)
def test_a_heading_with_the_tag_of_a_subheading_is_told_its_own(
    query: str, quoted: tuple[str, ...], bare: tuple[str, ...], named: str
) -> None:
    diagnostics = replace(_read(query), quoted_phrases_not_found=quoted, phrases_not_found=bare)
    note = f"[sh] takes only a subheading such as therapy; a heading takes [mh]: {named}"
    assert diagnostics.tag_notes(query) == ([note] if named else [])


async def test_search_page_returns_diagnostics_and_warnings_while_ids_still_unpack() -> None:
    searcher = _Searcher()
    esearch, read = _install(QUOTED_NOT_FOUND_RECORD)
    with esearch, read:
        ids = await searcher._search_ids(BAD_MESH_QUERY, 5, "relevance")
        page = await searcher.search_page(BAD_MESH_QUERY, limit=5)

    assert isinstance(ids, ESearchIdList)
    assert ids == ([], 0, "", "")  # four-way unpacking contract is unchanged
    assert page.items == [] and page.total == 0
    diagnostics = page.metadata["query_diagnostics"]
    assert diagnostics["warning_list"]["quoted_phrases_not_found"] == ['"Post-Anesthesia Care Units"[Mesh]']
    assert diagnostics["has_issues"] is True
    assert page.warnings == [
        'PubMed did not find quoted phrase "Post-Anesthesia Care Units"[Mesh]; that clause matched nothing.'
    ]


def test_esearch_id_list_survives_copy_deepcopy_and_pickle() -> None:
    # Before: tuple's default reduction re-called __new__ without the keyword-only diagnostics.
    diagnostics = PubMedQueryDiagnostics(quoted_phrases_not_found=('"X"[Mesh]',), output_messages=("No items found.",))
    original = ESearchIdList(["1", "2"], 2, "WE", "1", diagnostics=diagnostics)

    pickled = pickle.loads(pickle.dumps(original))  # noqa: S301 - round trip of bytes this test just produced
    for clone in (copy.copy(original), copy.deepcopy(original), pickled):
        assert type(clone) is ESearchIdList
        assert clone == (["1", "2"], 2, "WE", "1")
        assert clone.diagnostics == diagnostics


async def test_clean_search_has_diagnostics_without_warnings() -> None:
    record = {
        "Count": "2",
        "IdList": ["111", "222"],
        "QueryTranslation": '"delirium"[MeSH Terms]',
        "TranslationSet": [],
    }
    esearch, read = _install(record)
    with esearch, read:
        page = await _Searcher().search_page('"Delirium"[Mesh]', limit=2)

    assert [item["pmid"] for item in page.items] == ["111", "222"]
    assert page.warnings == []
    assert page.metadata["query_diagnostics"]["has_issues"] is False
    assert page.metadata["query_diagnostics"]["query_translation"] == '"delirium"[MeSH Terms]'


async def test_diagnostics_are_logged_as_counts_without_query_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    esearch, read = _install(QUOTED_NOT_FOUND_RECORD)
    with esearch, read:
        await _Searcher().search_page(BAD_MESH_QUERY, limit=5)

    assert "quoted_not_found=1" in caplog.text
    assert "Post-Anesthesia" not in caplog.text


async def test_unified_search_source_metadata_carries_pubmed_warnings() -> None:
    esearch, read = _install(QUOTED_NOT_FOUND_RECORD)
    with esearch, read:
        result = await run_unified_search(
            searcher=_Searcher(),  # type: ignore[arg-type]
            query=BAD_MESH_QUERY,
            sources="pubmed",
            output_format="json",
            options="shallow,no_relax,no_analysis,no_scores",
        )

    metadata = json.loads(result)["source_metadata"]["pubmed"]
    assert any("Post-Anesthesia Care Units" in warning for warning in metadata["warnings"])
