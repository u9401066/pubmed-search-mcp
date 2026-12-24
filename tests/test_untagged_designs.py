"""Records whose text states a design that PubMed did not tag, whatever other tag they carry."""

from __future__ import annotations

import re

import pytest

from pubmed_search.application.untagged import _STATED, wording
from pubmed_search.domain.services.study_design import classify_study_design, text_states_design

META = _STATED["meta-analysis"][0]
REVIEW = _STATED["systematic review"][0]
RCT = _STATED["randomized controlled trial"][0]
TRIAL = _STATED["clinical trial"][0]


def _key(keys: frozenset[str], title: str, *types: str, abstract: str = "") -> str | None:
    design = text_states_design(keys, ["Journal Article", *types], title=title, abstract=abstract)
    return design.key if design else None


@pytest.mark.parametrize(
    ("keys", "title", "types", "expected"),
    [
        (META, "Berberine: a systematic review and meta-analysis", ["Systematic Review"], "systematic_review_"),
        (META, "Pilates after stroke: a meta-analysis of trials", ["Systematic Review"], "meta_analysis"),
        (META, "Pilates after stroke: a systematic review", ["Systematic Review"], None),
        (REVIEW, "Berberine: a systematic review and meta-analysis", ["Meta-Analysis"], "systematic_review_"),
        (REVIEW, "Thymoma: case report and systematic review", ["Case Reports"], "systematic_review"),
        (RCT, "Tirzepatide: a randomised, open-label, phase 3 trial", ["Clinical Trial, Phase III"], "rct"),
        (RCT, "Plasma therapy: a systematic review of randomized controlled trials", ["Review"], None),
        (RCT, "Tea and stroke: a Mendelian randomized study", [], None),
        (TRIAL, "Qigong: a non-randomized controlled trial", ["Preprint"], "non_randomized_trial"),
        # A trial under "Observational Study" is usually the one it observes.
        (RCT, "Registry of the MR CLEAN randomized trial", ["Observational Study"], None),
        # Titled like a paper, a letter is a research letter; the others are about another article.
        (META, "Embolic protection: a meta-analysis of randomized trials", ["Letter"], "meta_analysis"),
        (META, 'Letter to the editor regarding "Tea: a meta-analysis"', ["Letter"], None),
        (META, "Re: Role of iodoform: a meta-analysis", ["Letter"], None),
        (META, "Reader Response: Stroke Recurrence: A Meta-analysis", ["Comment"], None),
        (META, "Corrigendum: Tea and stroke: a meta-analysis", ["Published Erratum"], None),
        (META, "Tuina after stroke: a protocol for systematic review and meta-analysis", [], None),
        (META, "Type 1 diabetes: a systematic review and meta-analysis protocol", ["Systematic Review"], None),
    ],
)
def test_the_text_decides_not_another_tag(
    keys: frozenset[str], title: str, types: list[str], expected: str | None
) -> None:
    found = _key(keys, title, *types)
    assert found is None if expected is None else found is not None and found.startswith(expected)


def test_an_abstract_speaks_for_its_own_paper_only() -> None:
    allocated = "Patients were randomly assigned to drug or placebo."
    assert _key(RCT, "Drug in pain", "Clinical Trial", abstract=allocated) == "rct"
    assert _key(RCT, "Drug in pain", "Review", abstract=allocated) is None
    pooled = "We performed a systematic review and meta-analysis."
    title = "Drug in pain: a systematic review"
    assert _key(META, title, "Systematic Review", abstract=pooled) == "systematic_review_meta_analysis"


def test_a_review_protocol_is_no_finished_review() -> None:
    title = "Tuina after stroke: A protocol for systematic review and meta-analysis"
    assert classify_study_design(["Journal Article"], title=title).key == "review_protocol"
    driven = "Protocol-driven care for the critically ill: a systematic review"
    assert classify_study_design(["Journal Article"], title=driven).key == "systematic_review"


def _type(title: str, *types: str, abstract: str | None = None) -> str:
    return classify_study_design(["Journal Article", *types], title=title, abstract=abstract).key


@pytest.mark.parametrize(
    "title",
    [
        'Comment on "Dual Blocks for Recurrent Tachycardia: A Randomized, Placebo-Controlled Trial".',
        "Re: Prevention of Urinary Stones with Hydration: A Randomised Clinical Trial.",
        "Reply to Baroni, F. Comment on Tekin et al. Fascia Exercises in a Randomized Controlled Trial.",
        "Remimazolam Versus Propofol: A Randomized Controlled Trial [Response to Letter].",
        "Fentanyl after sugammadex: a randomized trial - authors' response.",
        "Commentary: Creatine and cognition: a systematic review and meta-analysis.",
        "Response to: The air massage pillow: a randomized double-blind study.",
        'Sexual health: Perspective on "Pelvic floor muscles: a systematic review and meta-analysis".',
        "Reader Response: Thrombectomy for Stroke: Systematic Review and Meta-Analysis.",
        "Tea and stroke: a systematic review and meta-analysis - Response.",
    ],
)
def test_a_comment_has_no_design_of_its_own_whatever_its_tag(title: str) -> None:
    for abstract in (None, "", "We thank the authors."):
        assert _type(title, abstract=abstract) == "comment"
    assert _type(title, "Review") == "comment"
    assert _key(TRIAL | META | REVIEW, title) is None
    assert _key(TRIAL | META | REVIEW, title, "Letter") is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Response to neoadjuvant chemotherapy in breast cancer: a systematic review", "systematic_review"),
        ("Provider comments and prescribing: a randomized trial", "rct"),
        ("Re-irradiation of glioma: a meta-analysis", "meta_analysis"),
        ("A letter to general practices to raise vaccine uptake: a randomised trial", "rct"),
        ('"Patient Experiences with Checkpoint Inhibitors: A Systematic Review"', "systematic_review"),
        ('Weekly "all-comers" clinics: a randomized trial', "rct"),
        ("Prediction models for sarcopenia: a systematic review and critical appraisal", "systematic_review"),
        (
            "Glucose and cancer: a systematic review and meta-analysis of dose-response.",
            "systematic_review_meta_analysis",
        ),
    ],
)
def test_a_study_with_the_words_of_a_comment_keeps_its_design(title: str, expected: str) -> None:
    assert _type(title, abstract="We studied 200 people.") == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Hydration: protocol for multicentre randomized controlled trial.", "trial_protocol"),
        ("Multicentre, randomised trial comparing trapeziectomy and placebo: protocol.", "trial_protocol"),
        ("Placebo-controlled trial of microbiota transplantation: the Livergut protocol.", "trial_protocol"),
        ("Infusion thresholds: statistical analysis plan for a randomized trial", "trial_protocol"),
        ("Glucose sensors: Design and protocol of a pilot randomized trial", "trial_protocol"),
        ("Foot osteomyelitis: a Bayesian network meta-analysis protocol.", "review_protocol"),
        ("Supervision: a qualitative systematic review and meta-synthesis protocol.", "review_protocol"),
        ("Fibrosis: a systematic review and meta-analysis: A protocol.", "review_protocol"),
        ("Osteoporosis: protocol for Bayesian network meta-analysis.", "review_protocol"),
        ("Depression: a protocol for an overview of systematic reviews and meta-analyses.", "review_protocol"),
        ("PROTOCOL: Home-based interventions against child neglect: A systematic review.", "trial_protocol"),
        ("Protocol for evaluating physiotherapy: a two-arm randomized trial.", "trial_protocol"),
        ("Wearable limb after stroke: Protocols for a Randomized Controlled Trial.", "trial_protocol"),
        ("Laser endomicroscopy: Protocols for Two Prospective Explorative Studies.", "trial_protocol"),
        ("Play outside: Protocol for the PRO-ECO 2.0 Wait-List Cluster Randomized Trial.", "trial_protocol"),
        ("Language models for systematic review tasks: a protocol for evaluating accuracy.", "trial_protocol"),
        # A protocol that is the treatment, or part of a finished review.
        ("A triage protocol for minor trauma: a randomized controlled trial", "rct"),
        ("Stopping the agonist protocol: a randomized trial evaluating a restorative protocol", "rct"),
        ("Knee arthroplasty with a fast recovery protocol: a systematic review", "systematic_review"),
        ("Protocol and performance of CT angiography: a systematic review", "systematic_review"),
        ("Hormones and performance: meta-analysis and suggested standardised protocol", "meta_analysis"),
        (
            "Protocols for decolonisation of carriers: a systematic review and meta-analysis",
            "systematic_review_meta_analysis",
        ),
        ("Protocol for Microbiota Transplantation in Colitis: A Systematic Review", "systematic_review"),
        ("Protocol for oral carcinoma - A Systematic Review and Meta-Analysis.", "systematic_review_meta_analysis"),
        ("Protocol heterogeneity in platelet-rich fibrin: A systematic review", "systematic_review"),
    ],
)
def test_a_protocol_is_told_from_a_study_of_a_protocol(title: str, expected: str) -> None:
    assert _type(title, abstract="") == expected
    keys = TRIAL | META | REVIEW
    assert _key(keys, title) == (None if expected.endswith("protocol") else expected)


@pytest.mark.parametrize(
    "title",
    [
        "Protocols for sperm cryopreservation in the domestic cat: A review.",
        "Protocols for cardiac differentiation of embryonic stem cells.",
        "Protocol for isolating innate lymphoid cells from the murine small intestine.",
        "Protocols for the study of antizyme expression.",
        "Clinical protocols for stoma care.",
        "Establishing scanning protocols for a lung cancer screening trial",
        # What a protocol is for is not done yet, nor is it always a study.
        "Protocols for meta-analysis of intervention safety seldom specified methods for rare events.",
        "Protocol for the development of a clinical practice guideline for stroke patients.",
    ],
)
def test_a_method_or_course_of_care_is_no_study_protocol(title: str) -> None:
    assert _type(title, "Review", abstract="We describe the steps.") == "review"
    assert _type(title) == ("review" if title.endswith("A review.") else "unspecified")
    assert _key(TRIAL | META | REVIEW, title) is None


def test_a_design_paper_is_a_trial_protocol_only_where_a_trial_is_named() -> None:
    trial = "Patients are randomized to drug or placebo."
    cohort = "The registry follows 3,000 children."
    for title in (
        "Rationale and design of the CALM study",
        "Heart failure in Kerala: Rationale, design and methods.",
        "Metformin and fibrillation (TRIM-AF)-rationale and study design.",
    ):
        assert _type(title, abstract=trial) == "trial_protocol"
        assert _type(title, abstract=cohort) == "unspecified"
        # Without the abstract the title is all there is to go by.
        assert _type(title) == "trial_protocol"
    assert _type("Birth cohort study: rationale, design, and cohort description.", abstract=cohort) == "observational"
    assert _type("A scoping review of rationale, methods, and advances", abstract=trial) == "scoping_review"


def test_an_abstract_that_announces_the_study_makes_it_a_protocol() -> None:
    title = "Early mobilisation: a randomized controlled trial"
    assert _type(title, abstract="A total of 280 patients will be randomly assigned to two arms.") == "trial_protocol"
    planned = "We will search PubMed. Risk of bias will be assessed by two reviewers."
    assert _type("Tea and stroke: a systematic review", abstract=planned) == "review_protocol"
    assert _key(TRIAL, title, abstract="Patients will be randomised 1:1.") is None
    # One look ahead is how finished papers close.
    outlook = "Patients were randomized 1:1. A larger trial will determine the best dose."
    assert _type(title, abstract=outlook) == "rct"


@pytest.mark.parametrize(
    "title",
    [
        "Methodological considerations in a meta-analysis on pain management: a critical appraisal.",
        "Critical appraisal of bone graft meta-analysis in tibial plateau fractures.",
        "Methodological flaws in a meta-analysis compromise the integrity of the evidence.",
        "Acute response versus clinical benefit: A Methodological Concern in the Meta-Analysis by Cheng et al.",
        "Tea and stroke: A Systematic Review and Meta-Analysis - Response.",
        "Systematic review practices in surgical disciplines.",
    ],
)
def test_without_an_abstract_a_title_must_give_the_design_as_its_own(title: str) -> None:
    assert _key(META | REVIEW, title, "Letter") is None
    assert _type(title, abstract="") in {"unspecified", "comment"}


@pytest.mark.parametrize(
    "title",
    [
        "Hair loss in kidney disease: a meta-analysis",
        "Prognosis of a marker: evidence from a multi-cohort meta-analysis",
        "Recurrent arrhythmia: A focused time-to-event meta-analysis.",
    ],
)
def test_a_research_letter_keeps_its_design(title: str) -> None:
    assert _key(META, title, "Letter") == "meta_analysis"
    assert _type(title, abstract="") == "meta_analysis"


SPELLINGS = {
    "clinical trial": [
        *(
            f"Drug: a {prefix}{dash}{word} controlled trial"
            for prefix in ("non", "quasi", "pseudo")
            for dash in ("", "-", " ")
            for word in ("randomized", "randomised")
        ),
        "Drug: a randomized trial",
        "Drug versus placebo: an RCT",
    ],
    "randomized controlled trial": ["Drug: a cluster-randomised trial", "Drug versus placebo: an RCT"],
    "meta-analysis": [
        f"Drug: a {word}"
        for word in (
            "meta-analysis",
            "meta\u2011analysis",
            "meta analysis",
            "metaanalysis",
            "metanalysis",
            "meta-nalysis",
            "meta-analyses",
        )
    ],
    "systematic review": [
        "Drug: a systematic review",
        "Drug: a systematic literature review",
        "Drug: a systematic literature review and meta-analysis",
        "Drug: a meta-analysis and systematic literature review",
    ],
}


def _found_by(clause: str, text: str) -> bool:
    """PubMed's word matching: a hyphen separates words, and only ``*`` matches the rest of one."""

    def words(value: str) -> str:
        return " ".join(re.findall(r"[\w*]+", value.lower()))

    return any(
        re.search(rf"\b{words(term).replace('*', '')}{'' if term.endswith('*') else chr(92) + 'b'}", words(text))
        for term in clause.replace("[tiab]", "").split(" OR ")
    )


@pytest.mark.parametrize("term", _STATED)
def test_every_accepted_spelling_is_searched_for(term: str) -> None:
    for title in SPELLINGS[term]:
        assert _key(_STATED[term][0], title), title
        assert _found_by(wording([term]), title), title
