"""MeSH phrase mapping accepts only preferred-term or entry-term equality.

The fake NCBI boundary below answers db=mesh ESearch only for quoted exact-term
clauses and fails the test on any other MeSH search, so a regression to
free-text MeSH lookups (which match scope notes) cannot pass silently. Record
terms mirror NCBI ESummary output observed on 2026-11-25 unless noted.
"""

from __future__ import annotations

import re
from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

import pytest

from pubmed_search.domain.services.mesh_phrase_matching import (
    MeshRecord,
    contains_phrase,
    lookup_variants,
    match_term,
    matches_for,
    parse_topic,
    resolve_matches,
    select_mappings,
    term_key,
)
from pubmed_search.infrastructure.ncbi.base import NCBIInfrastructureError
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator, _mesh_record_from_summary

TOPIC = (
    "processed electroencephalography monitoring in post-anesthesia care unit adults "
    "emergence delirium recovery of consciousness length of stay"
)
STRATEGY = "pubmed_search.infrastructure.ncbi.strategy"
_EXACT_CLAUSE = re.compile(r'"([^"]+)"\[(MeSH Terms|Substance Name)\]')


def _doc(uid: str, *terms: str, trees: tuple[str, ...] = ("X00",), scr: bool = False, **extra: Any) -> dict:
    return {
        "Id": uid,
        "DS_MeshTerms": list(terms),
        "DS_IdxLinks": [{"TreeNum": tree} for tree in trees],
        "DS_HeadingMappedToList": [68001569] if scr else [],
        "DS_PaList": [],
        **extra,
    }


LIVE_RECORDS = [
    # No post-anesthesia care unit / PACU entry term exists in the live record.
    _doc(
        "68011997",
        "Recovery Room",
        "Recovery Rooms, Hospital",
        "Room, Hospital Recovery",
        "Rooms, Hospital Recovery",
        "Hospital Recovery Room",
        "Recovery Room, Hospital",
        "Recovery Rooms",
        "Room, Recovery",
        "Rooms, Recovery",
        "Hospital Recovery Rooms",
        trees=("N02.278.388.493.592",),
    ),
    _doc(
        "68007902",
        "Length of Stay",
        "Stay Length",
        "Stay Lengths",
        "Hospital Stay",
        "Hospital Stays",
        "Stay, Hospital",
        "Stays, Hospital",
        trees=("E02.760.400.480", "N02.421.585.400.480"),
    ),
    _doc(
        "68004569",
        "Electroencephalography",
        "EEG",
        "Electroencephalogram",
        "Electroencephalograms",
        trees=("E01.370.376.300", "E01.370.405.245"),
    ),
    _doc("68003243", "Consciousness", "Consciousnesses", trees=("F02.463.188.409", "F02.830.233")),
    _doc("68000328", "Adult", "Adults", trees=("M01.060.116",)),
    _doc(
        "2016453",
        "Emergence Delirium",
        "Delirium, Emergence",
        "Emergence Agitation",
        "Anesthesia Emergence Delirium",
        "Postoperative Delirium",
        "Post-Operative Delirium",
        trees=("C10.597.606.337.500.500", "F01.700.250.500.500"),
    ),
]

# Descriptors the pre-fix fuzzy lookup returned for stopword-bounded n-grams.
DECOY_RECORDS = [
    _doc("68000001", "Neurophysiological Monitoring", "Monitoring, Neurophysiological"),
    _doc("68000002", "Delayed Emergence from Anesthesia", "Emergence from Anesthesia, Delayed"),
    _doc("68000003", "Postanesthesia Nursing", "Post-Anesthesia Nursing", "Nursing, Postanesthesia"),
    _doc("68000004", "Hospital Rapid Response Team", "Rapid Response Team"),
    _doc("68000005", "Lysholm Knee Score"),
    _doc("68000006", "Consciousness Monitors", "Monitors, Consciousness"),
    _doc("68000007", "3-Hydroxyacyl-CoA Dehydrogenase", "Long-Chain 3-Hydroxyacyl-CoA Dehydrogenase"),
    _doc("68000008", "Utilization Review", "Review, Utilization"),
    _doc("68000009", "Diet, Western", "Western Diet"),
    _doc("68000010", "Intensive Care Units", "Intensive Care Unit", "Care Units, Intensive"),
]

LIVE_TRANSLATION_SET = [
    {"From": "processed", "To": '"process"[All Fields] OR "processed"[All Fields]'},
    {
        "From": "electroencephalography",
        "To": '"electroencephalographies"[All Fields] OR "electroencephalography"[MeSH Terms] OR '
        '"electroencephalography"[All Fields]',
    },
    {"From": "monitoring", "To": '"monitor"[All Fields] OR "monitoring"[All Fields]'},
    {"From": "adults", "To": '"adult"[MeSH Terms] OR "adult"[All Fields] OR "adults"[All Fields]'},
    {
        "From": "emergence delirium",
        "To": '"emergence delirium"[MeSH Terms] OR ("emergence"[All Fields] AND "delirium"[All Fields])',
    },
    {"From": "recovery", "To": '"recoveries"[All Fields] OR "recovery"[All Fields]'},
    {"From": "consciousness", "To": '"consciousness"[MeSH Terms] OR "consciousness"[All Fields]'},
    {"From": "length of stay", "To": '"length of stay"[MeSH Terms] OR ("length"[All Fields] AND "stay"[All Fields])'},
]

JUNK_INPUTS = {
    "monitoring in",
    "in post-anesthesia",
    "post-anesthesia care",
    "care unit",
    "recovery of",
    "of consciousness",
    "length of",
    "of stay",
    "processed",
}


class _Handle:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def close(self) -> None:
        return None


class FakeNCBI:
    """Exact-term MeSH index plus a fixed PubMed automatic term mapping."""

    def __init__(self, docs: list[dict], translation_set: list[dict] | None = None) -> None:
        self.docs = {doc["Id"]: doc for doc in docs}
        self.translation_set = translation_set or []
        self.calls: list[tuple[str, str, str]] = []
        self.mesh_clauses: list[str] = []
        self.fail_summary = False
        self.fail_translation = False

    def esearch(self, *, db: str, term: str, retmax: int, retstart: int = 0, **_: Any) -> _Handle:
        self.calls.append(("esearch", db, term))
        if db == "pubmed":
            if self.fail_translation:
                raise RuntimeError("translation outage")
            return _Handle(
                {
                    "Count": "0",
                    "IdList": [],
                    "QueryTranslation": term,
                    "TranslationSet": self.translation_set,
                    "TranslationStack": [],
                }
            )
        assert db == "mesh"
        hits: list[str] = []
        for clause in term.split(" OR "):
            match = _EXACT_CLAUSE.fullmatch(clause)
            assert match, f"non-exact MeSH search issued: {clause!r}"
            self.mesh_clauses.append(clause)
            phrase, field = match.groups()
            for uid, doc in self.docs.items():
                if (field == "Substance Name") != bool(doc.get("DS_HeadingMappedToList")):
                    continue
                if any(term.casefold() == phrase.casefold() for term in doc["DS_MeshTerms"]):
                    hits.append(uid)
        unique = list(dict.fromkeys(hits))
        return _Handle({"Count": str(len(unique)), "IdList": unique[retstart : retstart + retmax]})

    def esummary(self, *, db: str, id: str, **_: Any) -> _Handle:  # noqa: A002 - Entrez keyword
        assert db == "mesh"
        self.calls.append(("esummary", db, id))
        if self.fail_summary:
            raise RuntimeError("summary outage")
        return _Handle([self.docs[uid] for uid in id.split(",")])

    def count(self, kind: str, db: str) -> int:
        return sum(1 for call_kind, call_db, _ in self.calls if (call_kind, call_db) == (kind, db))

    def install(self, stack: ExitStack) -> None:
        stack.enter_context(patch(f"{STRATEGY}.Entrez.esearch", side_effect=self.esearch))
        stack.enter_context(patch(f"{STRATEGY}.Entrez.esummary", side_effect=self.esummary))
        stack.enter_context(patch(f"{STRATEGY}.Entrez.read", side_effect=lambda handle: handle.payload))


async def _generate(fake: FakeNCBI, topic: str, generator: SearchStrategyGenerator | None = None, **kwargs: Any):
    generator = generator or SearchStrategyGenerator(email="test@example.com")
    options = {"check_spelling": False, "include_suggestions": False, **kwargs}
    with ExitStack() as stack:
        fake.install(stack)
        return await generator.generate_strategies(topic=topic, **options)


# ---------------------------------------------------------------------------
# Phrase extraction and acceptance rules (pure domain)
# ---------------------------------------------------------------------------


def test_candidates_are_stopword_bounded_longest_first_and_keep_hyphenated_compounds():
    phrases = parse_topic(TOPIC)
    texts = [candidate.text for candidate in phrases.candidates]

    # Stopword-bounded fragments are never built; the remaining junk inputs are
    # valid phrases that the acceptance rule must reject instead.
    assert not {"monitoring in", "in post-anesthesia", "recovery of", "of consciousness", "length of", "of stay"} & set(
        texts
    )
    for candidate in texts:
        words = candidate.split()
        assert words[0] not in {"in", "of"} and words[-1] not in {"in", "of"}, candidate
    assert "post-anesthesia care unit" in texts
    assert "length of stay" in texts and "recovery of consciousness" in texts
    assert "post" not in phrases.tokens and "anesthesia" not in phrases.tokens
    sizes = [candidate.size for candidate in phrases.candidates]
    assert sizes == sorted(sizes, reverse=True)
    assert max(sizes) == 6


def test_candidates_never_cross_punctuation_quotes_field_tags_or_boolean_operators():
    phrases = parse_topic('"heart failure"[tiab] AND (dapagliflozin OR placebo), COVID-19; Alzheimer\'s disease.')
    texts = {candidate.text for candidate in phrases.candidates}
    assert {"heart failure", "dapagliflozin", "placebo", "COVID-19", "Alzheimer's disease"} <= texts
    assert not any(word in text.split() for text in texts for word in ("AND", "OR", "tiab"))
    assert "failure dapagliflozin" not in texts and "placebo COVID-19" not in texts


def test_lowercase_or_and_not_split_a_topic_like_pubmed_but_and_does_not():
    texts = {
        candidate.text
        for candidate in parse_topic("delirium or agitation not dementia; head and neck neoplasms").candidates
    }
    assert "delirium or agitation" not in texts and "agitation not dementia" not in texts
    assert {"delirium", "agitation", "dementia", "head and neck neoplasms"} <= texts


def test_long_topics_are_bounded_and_flagged():
    phrases = parse_topic(" ".join(f"word{index}" for index in range(80)))
    assert len(phrases.tokens) == 48 and phrases.truncated


HYPHEN_LIKE = {
    "hyphen": "\u2010",
    "non-breaking hyphen": "\u2011",
    "figure dash": "\u2012",
    "en dash": "\u2013",
    "minus sign": "\u2212",
    "small hyphen-minus": "\ufe63",
    "full-width hyphen-minus": "\uff0d",
}


@pytest.mark.parametrize("dash", HYPHEN_LIKE.values(), ids=HYPHEN_LIKE.keys())
def test_unicode_hyphens_keep_a_compound_whole(dash: str):
    phrases = parse_topic(f"pre{dash}eclampsia in twins")
    assert "pre-eclampsia" in phrases.tokens and "eclampsia" not in phrases.tokens
    assert lookup_variants(f"pre{dash}eclampsia") == lookup_variants("pre-eclampsia")
    assert {"pre-eclampsia", "pre eclampsia", "preeclampsia"} <= set(lookup_variants(f"pre{dash}eclampsia"))
    match = match_term(f"Pre{dash}Eclampsia", MeshRecord(uid="1", preferred="Pre-Eclampsia"))
    assert match is not None and match.matched_on == "preferred"


def test_a_soft_hyphen_vanishes_and_a_long_dash_still_separates():
    assert "preeclampsia" in parse_topic("pre\u00adeclampsia").tokens
    texts = {candidate.text for candidate in parse_topic("delirium\u2014a review").candidates}
    assert "delirium" in texts and not any("-" in text for text in texts)
    # Inside one heading every dash is a hyphen.
    assert lookup_variants("Pre\u2014Eclampsia")[0] == "Pre-Eclampsia"


async def test_unicode_hyphenated_topic_maps_to_the_compound_heading_not_its_last_word():
    # Before: U+2011 split "pre-eclampsia" into two segments and "eclampsia" mapped to Eclampsia.
    fake = FakeNCBI(
        [
            _doc("68011225", "Pre-Eclampsia", "Pre Eclampsia", "Preeclampsia", "EPH Gestosis", trees=("C12.050.703",)),
            _doc("68004461", "Eclampsia", trees=("C12.050.703.395.249",)),
        ]
    )

    result = await _generate(fake, "pre\u2011eclampsia in twins")

    assert [(mesh["input"], mesh["preferred"]) for mesh in result["mesh_terms"]] == [("pre-eclampsia", "Pre-Eclampsia")]
    assert "Eclampsia" not in {mesh["preferred"] for mesh in result["mesh_terms"]}


def test_comma_inverted_headings_are_candidates_but_other_punctuation_still_separates():
    texts = {candidate.text for candidate in parse_topic("insulin for diabetes mellitus, type 2 in adults").candidates}
    assert "diabetes mellitus, type 2" in texts
    assert "diabetes mellitus type 2" not in texts  # the comma is kept, so only inverted terms can match
    assert not any(text.endswith(",") or ", in" in text for text in texts)
    texts = {candidate.text for candidate in parse_topic("leukemia, myeloid, acute; obesity").candidates}
    assert "leukemia, myeloid, acute" in texts and not any("obesity" in text and "," in text for text in texts)


def test_a_comma_list_never_matches_an_uninverted_term():
    anxiety_depression = MeshRecord(uid="1", preferred="Anxiety Depression")  # synthetic
    assert match_term("anxiety, depression", anxiety_depression) is None
    assert match_term("anxiety depression", anxiety_depression) is not None
    type_2 = MeshRecord(uid="2", preferred="Diabetes Mellitus, Type 2", entry_terms=("Type 2 Diabetes Mellitus",))
    match = match_term("Diabetes mellitus, type 2", type_2)
    assert match is not None and match.matched_on == "preferred"
    assert match_term("Mellitus, diabetes type 2", type_2) is None


async def test_comma_inverted_heading_maps_whole_instead_of_its_first_half():
    # Before: the comma split the topic, so "Diabetes Mellitus, Type 2" mapped to Diabetes
    # Mellitus and left "Type 2" unmapped (master looked the whole topic up and found it).
    fake = FakeNCBI(
        [
            _doc(
                "68003924",
                "Diabetes Mellitus, Type 2",
                "Diabetes Mellitus, Adult-Onset",
                "Type 2 Diabetes Mellitus",
                trees=("C18.452.394.750.149", "C19.246.300"),
            ),
            _doc("68003920", "Diabetes Mellitus", trees=("C18.452.394.750", "C19.246")),
        ]
    )

    result = await _generate(fake, "Diabetes Mellitus, Type 2")

    assert [(mesh["input"], mesh["preferred"]) for mesh in result["mesh_terms"]] == [
        ("Diabetes Mellitus, Type 2", "Diabetes Mellitus, Type 2")
    ]
    assert result["unmapped_phrases"] == []
    assert '"Diabetes Mellitus, Type 2"[MeSH Terms]' in fake.mesh_clauses


@pytest.mark.parametrize(
    ("phrase", "term"),
    [
        ("post-anesthesia care unit", "Post-Anesthesia Care Units"),
        ("postanesthesia care unit", "Post-Anesthesia Care Units"),
        ("ADULTS", "Adult"),
        ("therapies", "Therapy"),
        ("Alzheimer's disease", "Alzheimer Disease"),
        ("length of stay", "Length of Stay"),
    ],
)
def test_term_key_folds_case_hyphen_spacing_and_simple_plurals(phrase: str, term: str):
    assert term_key(phrase) == term_key(term)


@pytest.mark.parametrize(
    ("phrase", "term"),
    [
        ("care unit", "Intensive Care Units"),
        ("length of", "Length of Stay"),
        ("monitoring", "Neurophysiological Monitoring"),
        ("emergence delirium", "Delirium, Emergence"),
    ],
)
def test_partial_or_reordered_terms_never_match(phrase: str, term: str):
    assert match_term(phrase, MeshRecord(uid="1", preferred=term)) is None


def test_lookup_variants_share_the_phrase_key():
    variants = lookup_variants("post-anesthesia care unit")
    assert "post-anesthesia care units" in variants
    assert "postanesthesia care unit" in variants and "post anesthesia care unit" in variants
    assert {term_key(variant) for variant in variants} == {term_key("post-anesthesia care unit")}
    assert lookup_variants("consciousness") == ("consciousness",)


def test_literal_entry_term_is_reported_before_normalized_preferred_term():
    record = MeshRecord(uid="68000328", preferred="Adult", entry_terms=("Adults",))
    match = match_term("adults", record)
    assert match is not None
    assert (match.matched_on, match.matched_term) == ("entry_term", "Adults")
    preferred = match_term("Adult", record)
    assert preferred is not None and preferred.matched_on == "preferred"


def test_phrase_claimed_by_several_records_is_not_resolved():
    cold = [
        MeshRecord(uid="1", preferred="Common Cold", entry_terms=("Cold",)),
        MeshRecord(uid="2", preferred="Cold Temperature", entry_terms=("Cold",)),
    ]
    assert resolve_matches(matches_for("cold", cold)) is None
    shadow = [
        MeshRecord(uid="82014151", preferred="Anti-Anxiety Agents"),
        MeshRecord(uid="68014151", preferred="Anti-Anxiety Agents", tree_numbers=("D27.505",)),
    ]
    chosen = resolve_matches(matches_for("anti-anxiety agents", shadow))
    assert chosen is not None and chosen.record.uid == "68014151"


def test_greedy_cover_prefers_longest_phrase_and_reports_unmapped_text():
    phrases = parse_topic("emergence delirium after surgery")
    records = {
        "emergencedelirium": (MeshRecord(uid="1", preferred="Emergence Delirium"),),
        "delirium": (MeshRecord(uid="2", preferred="Delirium"),),
    }
    selection = select_mappings(phrases, records)
    assert [mapping.phrase.text for mapping in selection.confirmed] == ["emergence delirium"]
    assert selection.unmapped == ("surgery",)
    assert contains_phrase("emergence delirium", "Delirium") and not contains_phrase("delirium", "emergence")


def test_summary_parser_classifies_records_and_skips_qualifiers_and_actions():
    scr = _mesh_record_from_summary(
        _doc("67522201", "remimazolam", "CNS 7056", trees=("@167407",), scr=True)  # live SCR shape
    )
    assert scr is not None and scr.record_type == "supplementary_concept" and scr.tree_numbers == ()
    assert scr.search_field == "Supplementary Concept"
    pt = _mesh_record_from_summary(_doc("68016449", "Randomized Controlled Trial", trees=("V03.175.250.500.500",)))
    assert pt is not None and pt.search_field == "Publication Type"
    assert _mesh_record_from_summary(_doc("81000628", "therapy", "treatment", trees=("Y11",))) is None
    assert (
        _mesh_record_from_summary(_doc("82014151", "Anti-Anxiety Agents", trees=(), DS_PaList=["Chalazepam"])) is None
    )
    with pytest.raises(ValueError, match="identifier"):
        _mesh_record_from_summary(_doc("D003920", "Diabetes Mellitus"))


def test_summary_parser_keeps_a_descriptors_allowable_qualifiers():
    # Live Bio.Entrez key and spelling (ESummary 2026-11-25): "DS_Subheading", "and" for "&".
    descriptor = _mesh_record_from_summary(
        _doc("68020927", "Dexmedetomidine", DS_Subheading=["administration and dosage", "adverse effects"])
    )
    assert descriptor is not None
    assert descriptor.allowed_qualifiers == ("administration and dosage", "adverse effects")
    unlisted = _mesh_record_from_summary(_doc("68003920", "Diabetes Mellitus"))
    assert unlisted is not None and unlisted.allowed_qualifiers == ()  # unknown, not "none allowed"


def test_drug_descriptor_with_pharmacological_actions_stays_a_descriptor():
    # Live ESummary 2026-11-25: drug descriptors list their actions in DS_PaPx and leave DS_PaList
    # empty; only pharmacological-action records (82xxxxxx) fill DS_PaList.
    drug = _mesh_record_from_summary(
        _doc(
            "68020927",
            "Dexmedetomidine",
            "MPV-1440",
            trees=("D03.383.129.539.250",),
            DS_PaList=[],
            DS_PaPx=["Hypnotics and Sedatives", "Adrenergic alpha-2 Receptor Agonists", "Analgesics, Non-Narcotic"],
        )
    )
    assert drug is not None and (drug.record_type, drug.preferred) == ("descriptor", "Dexmedetomidine")


@pytest.mark.parametrize(
    ("phrase", "term"),
    [
        ("new", "News"),  # "news" used to fold to "new"
        ("lens", "Len"),
        ("patients care", "Patient Care"),  # an inner plural is never searched, so never matched
        ("care units intensive", "Care Unit Intensive"),
    ],
)
def test_a_plural_fold_never_matches_a_form_the_phrase_lookup_would_not_search(phrase: str, term: str):
    assert term_key(phrase) != term_key(term) or match_term(phrase, MeshRecord(uid="1", preferred=term)) is None
    assert not any(variant.casefold() == term.casefold() for variant in lookup_variants(phrase))


@pytest.mark.parametrize(
    ("phrase", "term"),
    [("units", "Unit"), ("unit", "Units"), ("therapies", "Therapy"), ("Emergence Deliriums", "Emergence Delirium")],
)
def test_last_word_plural_folding_still_matches_both_ways(phrase: str, term: str):
    assert match_term(phrase, MeshRecord(uid="1", preferred=term)) is not None


# ---------------------------------------------------------------------------
# generate_strategies through the fake Entrez boundary
# ---------------------------------------------------------------------------


async def test_pacu_topic_rejects_junk_ngrams_and_maps_exact_terms_only():
    fake = FakeNCBI(LIVE_RECORDS + DECOY_RECORDS, LIVE_TRANSLATION_SET)

    result = await _generate(fake, TOPIC)

    mapped = {mesh["input"]: mesh for mesh in result["mesh_terms"]}
    assert {phrase: mesh["preferred"] for phrase, mesh in mapped.items()} == {
        "electroencephalography": "Electroencephalography",
        "adults": "Adult",
        "emergence delirium": "Emergence Delirium",
        "consciousness": "Consciousness",
        "length of stay": "Length of Stay",
    }
    assert [mesh["input"] for mesh in result["mesh_terms"]] == list(mapped)  # topic order
    assert mapped["electroencephalography"]["matched_on"] == "preferred"
    assert (mapped["adults"]["matched_on"], mapped["adults"]["matched_term"]) == ("entry_term", "Adults")
    assert mapped["length of stay"]["mesh_id"] == "68007902"
    assert mapped["emergence delirium"]["search_field"] == "MeSH Terms"
    assert {mesh["pubmed_atm"] for mesh in result["mesh_terms"]} == {"agrees"}

    assert not JUNK_INPUTS & set(mapped)
    decoys = {doc["DS_MeshTerms"][0] for doc in DECOY_RECORDS}
    assert not decoys & {mesh["preferred"] for mesh in result["mesh_terms"]}
    assert result["mesh_candidates"] == []
    assert result["unmapped_phrases"] == ["processed", "monitoring", "post-anesthesia care unit", "recovery"]
    assert "Recovery Room" not in str(result["mesh_terms"])

    coverage = result["coverage"]["mesh"]
    assert coverage["status"] == "completed" and coverage["matched"] == 5 and coverage["unconfirmed"] == 0
    assert result["coverage"]["pubmed_atm"]["status"] == "completed"
    # One ATM translation, batched exact ESearch, one ESummary; previously ~50 requests.
    assert fake.count("esearch", "pubmed") == 1
    assert 1 <= fake.count("esearch", "mesh") <= 2
    assert fake.count("esummary", "mesh") == 1
    assert '"post-anesthesia care units"[MeSH Terms]' in fake.mesh_clauses


async def test_suggested_queries_use_confirmed_mappings_only():
    fake = FakeNCBI(LIVE_RECORDS + DECOY_RECORDS, LIVE_TRANSLATION_SET)

    result = await _generate(fake, TOPIC, include_suggestions=True, analyze_queries=False)

    mesh_queries = [query["query"] for query in result["suggested_queries"] if query["id"].endswith("_mesh")]
    assert mesh_queries == ['"Electroencephalography"[MeSH Terms]', '"Adult"[MeSH Terms]']
    rendered = str(result["suggested_queries"])
    for decoy in DECOY_RECORDS:
        assert decoy["DS_MeshTerms"][0] not in rendered
    assert set(result["all_synonyms"]) <= {synonym for doc in LIVE_RECORDS for synonym in doc["DS_MeshTerms"]}


async def test_entry_term_match_maps_pacu_phrase_to_recovery_room():
    # Synthetic record: live MeSH (2026-11-25) lists no PACU entry term for
    # Recovery Room. This proves hyphen/plural folding through an entry term.
    recovery_room = _doc(
        "68011997",
        "Recovery Room",
        "Post-Anesthesia Care Units",
        "PACU",
        "Recovery Rooms",
        trees=("N02.278.388.493.592",),
    )
    fake = FakeNCBI([recovery_room, *LIVE_RECORDS[1:]])

    result = await _generate(fake, "post-anesthesia care unit length of stay")

    pacu, stay = result["mesh_terms"]
    assert pacu["input"] == "post-anesthesia care unit"
    assert pacu["preferred"] == "Recovery Room"
    assert (pacu["matched_on"], pacu["matched_term"]) == ("entry_term", "Post-Anesthesia Care Units")
    assert pacu["pubmed_atm"] == "not_mapped"
    assert (stay["input"], stay["preferred"], stay["matched_on"]) == ("length of stay", "Length of Stay", "preferred")
    assert result["unmapped_phrases"] == []


async def test_pubmed_atm_only_link_is_an_unconfirmed_candidate():
    diabetes = _doc("68003920", "Diabetes Mellitus", trees=("C18.452.394.750", "C19.246"))
    translation = [{"From": "diabetes", "To": '"diabetes mellitus"[MeSH Terms] OR "diabetes"[All Fields]'}]
    fake = FakeNCBI([diabetes], translation)

    result = await _generate(fake, "diabetes", include_suggestions=True, analyze_queries=False)

    assert result["mesh_terms"] == []
    assert result["mesh_candidates"] == [
        {
            "input": "diabetes",
            "preferred": "Diabetes Mellitus",
            "mesh_id": "68003920",
            "record_type": "descriptor",
            "reason": "pubmed_atm_only",
            "note": result["mesh_candidates"][0]["note"],
        }
    ]
    assert result["unmapped_phrases"] == ["diabetes"]
    assert not any("[MeSH Terms]" in query["query"] for query in result["suggested_queries"])
    assert result["coverage"]["mesh"]["unconfirmed"] == 1


async def test_ambiguous_exact_term_is_not_presented_as_a_mapping():
    fake = FakeNCBI(
        [
            _doc("1", "Common Cold", "Cold", trees=("C01.925",)),
            _doc("2", "Cold Temperature", "Cold", trees=("G01.358",)),
        ]
    )

    result = await _generate(fake, "cold")

    assert result["mesh_terms"] == []
    (candidate,) = result["mesh_candidates"]
    assert candidate["reason"] == "ambiguous_exact_term"
    assert {item["preferred"] for item in candidate["candidates"]} == {"Common Cold", "Cold Temperature"}
    assert result["unmapped_phrases"] == []


async def test_supplementary_concept_uses_its_own_search_field():
    remimazolam = _doc("67522201", "remimazolam", "CNS 7056", "ONO 2745", trees=("@167407",), scr=True)
    translation = [{"From": "remimazolam", "To": '"remimazolam"[Supplementary Concept] OR "remimazolam"[All Fields]'}]
    fake = FakeNCBI([remimazolam], translation)

    result = await _generate(fake, "remimazolam", include_suggestions=True, analyze_queries=False)

    (mesh,) = result["mesh_terms"]
    assert (mesh["record_type"], mesh["pubmed_atm"]) == ("supplementary_concept", "agrees")
    assert '"remimazolam"[Supplementary Concept]' in [query["query"] for query in result["suggested_queries"]]


async def test_mesh_lookups_are_cached_including_misses():
    generator = SearchStrategyGenerator(email="test@example.com")
    fake = FakeNCBI(LIVE_RECORDS, LIVE_TRANSLATION_SET)

    first = await _generate(fake, TOPIC, generator)
    lookups = fake.count("esearch", "mesh") + fake.count("esummary", "mesh")
    second = await _generate(fake, TOPIC, generator)

    assert fake.count("esearch", "mesh") + fake.count("esummary", "mesh") == lookups
    assert first["mesh_terms"] == second["mesh_terms"]
    assert first["unmapped_phrases"] == second["unmapped_phrases"]


NEWS = _doc("68016433", "News", "Newspaper Article", trees=("V02.680",))
ANTICOAGULANTS = _doc("68000925", "Anticoagulants", "Anticoagulant", trees=("D27.505.954.502.119",))


@pytest.mark.parametrize("looked_up_first", [None, "news", "News"])
async def test_mapping_does_not_depend_on_what_was_looked_up_before(looked_up_first: str | None):
    # Before: after "news" was looked up, the cache key "new" held the News record, so
    # "new oral anticoagulants" confirmed new -> News[pt]; without the prior lookup it did not.
    generator = SearchStrategyGenerator(email="test@example.com")
    fake = FakeNCBI([NEWS, ANTICOAGULANTS])
    if looked_up_first:
        with ExitStack() as stack:
            fake.install(stack)
            assert (await generator.get_mesh_info(looked_up_first) or {}).get("preferred_term") == "News"

    result = await _generate(fake, "new oral anticoagulants", generator)

    assert [(mesh["input"], mesh["preferred"]) for mesh in result["mesh_terms"]] == [
        ("anticoagulants", "Anticoagulants")
    ]


async def test_one_batch_never_lends_a_folded_records_to_another_phrase():
    generator = SearchStrategyGenerator(email="test@example.com")
    fake = FakeNCBI([NEWS])
    with ExitStack() as stack:
        fake.install(stack)
        records = await generator.lookup_mesh_records(["new", "news"])

    assert {record.preferred for record in records.get(term_key("news"), ())} == {"News"}
    assert records.get(term_key("new"), ()) == ()


async def test_cache_entries_are_per_searched_form_not_per_folded_key():
    # Only the closed spelling is an entry term. Before: the space-separated phrase cached an
    # empty result under the shared key, and the hyphenated phrase then reused it unsearched.
    record = _doc("68011997", "Recovery Room", "Postanesthesia Care Unit", trees=("N02.278.388.493.592",))
    generator = SearchStrategyGenerator(email="test@example.com")
    fake = FakeNCBI([record])
    with ExitStack() as stack:
        fake.install(stack)
        spaced = await generator.lookup_mesh_records(["post anesthesia care unit"])
        hyphenated = await generator.lookup_mesh_records(["post-anesthesia care unit"])
        again = await generator.lookup_mesh_records(["post-anesthesia care unit"])

    assert spaced == {term_key("post anesthesia care unit"): ()}
    assert [item.preferred for item in hyphenated[term_key("post-anesthesia care unit")]] == ["Recovery Room"]
    assert again == hyphenated
    assert fake.count("esearch", "mesh") == 2  # the repeat was served from the cache


async def test_truncated_mesh_search_is_paged_and_never_cached_incomplete():
    cold = [
        _doc("1", "Common Cold", "Cold", trees=("C01.925",)),
        _doc("2", "Cold Temperature", "Cold", trees=("G01.358",)),
    ]
    fake = FakeNCBI(cold)
    generator = SearchStrategyGenerator(email="test@example.com")
    with ExitStack() as stack, patch(f"{STRATEGY}.MESH_LOOKUP_RETMAX", 1):
        fake.install(stack)
        records = await generator.lookup_mesh_records(["cold"])
    assert {record.uid for record in records[term_key("cold")]} == {"1", "2"}  # Count 2 > retmax 1: paged

    fresh = SearchStrategyGenerator(email="test@example.com")
    with (
        ExitStack() as stack,
        patch(f"{STRATEGY}.MESH_LOOKUP_RETMAX", 1),
        patch(f"{STRATEGY}.MESH_LOOKUP_MAX_PAGES", 1),
        patch(f"{STRATEGY}.MAX_RETRIES", 1),
    ):
        fake.install(stack)
        with pytest.raises(NCBIInfrastructureError):
            await fresh.lookup_mesh_records(["cold"])
    with ExitStack() as stack:
        fake.install(stack)
        records = await fresh.lookup_mesh_records(["cold"])
    assert {record.uid for record in records[term_key("cold")]} == {"1", "2"}  # nothing incomplete was cached


async def test_summary_outage_fails_closed_without_mappings():
    fake = FakeNCBI(LIVE_RECORDS, LIVE_TRANSLATION_SET)
    fake.fail_summary = True

    with patch(f"{STRATEGY}.MAX_RETRIES", 1):
        result = await _generate(fake, "emergence delirium")

    assert result["mesh_terms"] == [] and result["mesh_candidates"] == []
    assert result["coverage"]["mesh"]["status"] == "failed"
    assert result["unmapped_phrases"] == ["emergence delirium"]
    assert "NCBI MeSH analysis was unavailable for one or more terms." in result["warnings"]

    generator = SearchStrategyGenerator(email="test@example.com")
    with ExitStack() as stack, patch(f"{STRATEGY}.MAX_RETRIES", 1):
        fake.install(stack)
        with pytest.raises(NCBIInfrastructureError):
            await generator.get_mesh_info("emergence delirium")
    fake.fail_summary = False
    with ExitStack() as stack:
        fake.install(stack)
        info = await generator.get_mesh_info("Emergence Delirium")
    assert info is not None and info["matched_on"] == "preferred"


async def test_translation_outage_keeps_exact_mappings_without_corroboration():
    fake = FakeNCBI(LIVE_RECORDS, LIVE_TRANSLATION_SET)
    fake.fail_translation = True

    with patch(f"{STRATEGY}.MAX_RETRIES", 1):
        result = await _generate(fake, "emergence delirium length of stay")

    assert [(mesh["input"], mesh["pubmed_atm"]) for mesh in result["mesh_terms"]] == [
        ("emergence delirium", None),
        ("length of stay", None),
    ]
    assert result["mesh_candidates"] == []
    assert result["coverage"]["pubmed_atm"]["status"] == "failed"
    assert result["coverage"]["mesh"]["status"] == "completed"


def test_distinct_entry_terms_fold_plurals_and_inversions():
    record = _mesh_record_from_summary(LIVE_RECORDS[0])
    assert record is not None
    assert record.distinct_entry_terms == ("Hospital Recovery Room",)


async def test_a_long_synonym_list_says_that_it_is_cut():
    terms = [f"Name {chr(65 + n)}{chr(65 + n)}" for n in range(26)] + ["Name Extra"]
    result = await _generate(FakeNCBI([_doc("68000001", "Alpha Syndrome", *terms)]), "alpha syndrome")
    (mapped,) = result["mesh_terms"]
    assert (len(mapped["synonyms"]), mapped["synonyms_total"]) == (25, 27)
