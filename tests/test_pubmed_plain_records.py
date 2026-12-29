"""PubMed records reach the reader as plain, complete and correctly labelled text."""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import MagicMock

import pytest

from pubmed_search.application.evidence_check import EvidenceCheckService, EvidenceItem
from pubmed_search.domain.entities.article import ArticleType
from pubmed_search.domain.services.article_mapper import article_from_pubmed, plain_abstract_text
from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.services.quote_grounding import quote_in_source
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.entrez_xml import StringElement
from pubmed_search.presentation.mcp_server.tools.discovery import register_discovery_tools

_UPDATE_OF_PREPRINT = {"publication_types": ["Journal Article"], "comments_corrections": [{"ref_type": "UpdateOf"}]}


# --- abstracts ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "plain"),
    [
        ("<i>P</i> < 0.00001; I<sup>2</sup> = 24%", "P < 0.00001; I2 = 24%"),
        ("10<sup>6</sup> cells, 5 × 10<sup>-3</sup> M, CO<sub>2</sub>", "10^6 cells, 5 × 10^-3 M, CO2"),
        ("<b>Background:</b> Patients", "Background: Patients"),
        (
            'dose <math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi><mo>=</mo><mn>2</mn></math> mg',
            "dose x=2 mg",
        ),
        ("if p<b and c>d then a <5% cut", "if p<b and c>d then a <5% cut"),
        (
            "The risk ratio was <mml:math><mml:mfrac><mml:mn>1</mml:mn><mml:mn>2</mml:mn></mml:mfrac></mml:math>.",
            "The risk ratio was 1/2.",
        ),
        ("3<math><msup><mn>10</mn><mn>6</mn></msup></math> cells", "3 10^6 cells"),
        ("<math><msqrt><mn>2</mn></msqrt><mo><</mo><msup><mi>x</mi><mn>2</mn></msup></math>", "sqrt(2)<x^2"),
        # As in PubMed's PMID 36478226: the formula once, without its TeX copy.
        (
            'dose ( <mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"> <mml:semantics><mml:msub><mml:mi>D</mml:mi>'
            " <mml:mrow><mml:mn>1</mml:mn> <mml:mi>c</mml:mi> <mml:mi>c</mml:mi></mml:mrow> </mml:msub>"
            " <mml:annotation>$D_{1cc}$</mml:annotation></mml:semantics> </mml:math> )",
            "dose ( D_(1cc) )",
        ),
        ("cut off <math><mn>1", "cut off 1"),
    ],
)
def test_inline_markup_becomes_plain_text(provider: str, plain: str) -> None:
    assert plain_abstract_text(provider) == plain


def test_hostile_formula_markup_is_neither_slow_nor_an_error() -> None:
    started = time.monotonic()
    assert plain_abstract_text("<math>" * 40_000 + "1") == "1"
    assert plain_abstract_text(f"<math>{'<mrow>' * 3_000}<mn>1</mn>{'</mrow>' * 3_000}</math>") == "1"
    assert time.monotonic() - started < 5


def _parsed(parts: list[Any]) -> tuple[str, list[dict[str, Any]]]:
    return LiteratureSearcher._extract_abstract(MagicMock(), {"Abstract": {"AbstractText": parts}})


def _part(text: str, label: str) -> StringElement:
    return StringElement(text, {"Label": label})


def test_section_labels_stay_in_the_text_and_offsets_skip_them() -> None:
    text, sections = _parsed(
        [_part("To compare.", "OBJECTIVE"), _part("Results: 9<sup>2</sup>.", "RESULTS"), _part("Note.", "UNLABELLED")]
    )

    assert text == "OBJECTIVE: To compare. Results: 9^2. Note."  # a label the text repeats is not doubled
    assert [text[row["start"] : row["end"]] for row in sections] == ["To compare.", "Results: 9^2.", "Note."]
    assert _parsed([_part("Results of the trial.", "RESULTS")])[0] == "RESULTS: Results of the trial."
    assert _parsed([]) == ("", [])


async def test_quotes_with_and_without_labels_or_superscript_marks_are_verbatim() -> None:
    source = "METHODS: We gave 10^6 cells. RESULTS: Delirium fell (P < 0.05)."

    class Searcher:
        async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
            return [{"pmid": pmid, "title": "T", "abstract": source} for pmid in pmids]

    quotes = ["RESULTS: Delirium fell (P < 0.05).", "Delirium fell", "10(6) cells", "10<sup>6</sup> cells. RESULTS"]
    report = await EvidenceCheckService(Searcher()).check([EvidenceItem("1", quote) for quote in quotes])
    assert report.passed
    assert not quote_in_source("gave 107 cells", source)


# --- integrity ------------------------------------------------------------------


def test_an_article_that_supersedes_its_preprint_is_a_clean_record() -> None:
    integrity = assess_integrity([("pubmed", _UPDATE_OF_PREPRINT)])

    assert (integrity.is_notice, integrity.flagged, integrity.badge) == (False, False, None)


def test_a_notice_record_is_labelled_as_one() -> None:
    erratum = {"publication_types": ["Published Erratum"]}

    assert assess_integrity([("pubmed", erratum)]).label == "notice_record"
    assert assess_integrity([("pubmed", {"publication_types": ["Retracted Publication"]})]).label == "retracted"


# --- study design ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("types", "mesh", "title", "abstract"),
    [
        # PMID 34322079, 35283476: indexed as a case report and under Retrospective Studies.
        (["Case Reports"], [], "EEG-Guided Anesthesia After Endarterectomy: A Randomized Clinical Trial.", ""),
        ([], ["Humans", "Retrospective Studies"], "Abdominal Wall Blocks: A Randomized Controlled Study.", ""),
        (["Multicenter Study"], [], "Remimazolam in older adults", "METHODS: Patients were randomized in two groups."),
        ([], [], "Nerve block for arthroscopy", "In this prospective, randomized study, 400 patients had surgery."),
        ([], [], "Omega-3", "Adults were randomized to fish oil or placebo."),
        ([], [], "Awareness", "We randomly assigned 2000 patients to BIS-guided anesthesia."),
        ([], [], "Topical anesthesia", "DESIGN: Randomized, controlled, single-site clinical trial. SETTING: Clinic."),
        # An arm may be called "training group" or "test group" (PMIDs 43042458, 41543457).
        ([], [], "Exercise", "Women were randomly assigned to a resistance training group or a control group."),
        ([], [], "Implants", "Patients were randomly divided into a test group (n=20) and a control group (n=20)."),
        ([], [], "Sedation", "Patients from two hospitals were randomized to remimazolam or propofol."),
        ([], [], "Pain", "Patients of both sexes were randomized to receive drug or placebo."),
        ([], [], "Bevacizumab", "Patients who needed trabeculectomy were randomised to either arm."),
        ([], [], "Mindfulness before surgery: Results From a Randomized Controlled Trial.", ""),
        # PMID 36162789: typed observational, allocates its own participants.
        (["Observational Study"], [], "Observing pain", "Participants were randomly allocated to 2 groups."),
    ],
)
def test_a_paper_that_randomized_its_participants_is_a_trial(
    types: list[str], mesh: list[str], title: str, abstract: str
) -> None:
    design = classify_study_design(["Journal Article", *types], mesh, title=title, abstract=abstract)

    assert (design.key, design.heuristic) == ("rct", True)


@pytest.mark.parametrize(
    ("types", "mesh", "title", "abstract"),
    [
        ([], [], "Sleep and depression: a secondary analysis of a randomized controlled trial", ""),
        ([], [], "ESR1 mutations: a post hoc analysis of BOLERO-2", "Patients were randomized to everolimus."),
        ([], [], "Handgrip strength", "This was a secondary analysis. Patients were randomized to two diets."),
        ([], [], "Expectations and meaningfulness of randomized controlled trials", ""),
        ([], [], "Exercise after stroke: study protocol for a randomized controlled trial", ""),
        ([], [], "Exercise after stroke", "Participants will be randomized. In this randomized trial we will compare."),
        (["Review"], [], "Blocks for hip fracture", "In a randomized trial, patients were randomized to a block."),
        (["Meta-Analysis"], [], "A meta-analysis of randomized trials", ""),
        (["Case Reports"], [], "Vasculitis after lecanemab", "She was enrolled in a randomized controlled trial."),
        ([], ["Animals", "Rats"], "Irisin and the endometrium", "Forty rats were randomly divided into four groups."),
        ([], [], "Cardamonin in infarction", "Mice were randomly assigned to three groups."),
        ([], [], "A model of sepsis", "Records were randomly divided into training and validation sets."),
        # Data splits as published: PMIDs 43099330, 43151102, 41333544, 43228155, 39413232.
        ([], [], "Nomogram", "Patients were randomly assigned to training (n = 240) and validation (n = 102) sets."),
        ([], [], "Embolism", "AF patients were randomly classified into training (n = 7; 70%) and validation (n = 3)."),
        ([], [], "Pneumonitis", "Patients were randomly assigned to the training group (N = 16) or the test group."),
        ([], [], "Thrombosis", "These were randomly assigned to 2/3 testing and 1/3 validation cohorts."),
        ([], [], "Radiomics", "Patients were randomly assigned in a 7:3 ratio."),
        ([], ["Retrospective Studies"], "Nomogram", "Patients were randomly divided into two groups."),
        (["Comparative Study"], ["Retrospective Studies"], "Spine", "Patients were randomly divided into two groups."),
        ([], [], "Spine", "This retrospective study included 90 adults. They were randomly divided into two groups."),
        # Studies about, or nested in, a trial: PMIDs 43114564, 42972567, 42879398, 35834516.
        (["Observational Study"], [], "Impact of COVID-19 on an international randomized trial", ""),
        (["Observational Study"], [], "Reminder recall: a telephone survey within a randomized trial", ""),
        (
            ["Observational Study"],
            [],
            "Infections",
            "This study was nested in a randomized, double-blind clinical trial.",
        ),
        ([], [], "Closure registry", "We enrolled patients who were excluded from randomised trials."),
        ([], [], "Policy evaluation", "We conducted a study to emulate a randomized trial."),
        ([], [], "A quasi-randomized trial of ultrasound", ""),
    ],
)
def test_papers_about_other_trials_or_without_participants_are_not_trials(
    types: list[str], mesh: list[str], title: str, abstract: str
) -> None:
    assert classify_study_design(["Journal Article", *types], mesh, title=title, abstract=abstract).key != "rct"


def test_search_rows_do_not_file_a_randomized_trial_under_case_reports() -> None:
    row = {"pmid": "34322079", "publication_types": ["Case Reports"], "title": "Guidance: A Randomized Clinical Trial."}

    assert article_from_pubmed(row).article_type is ArticleType.RANDOMIZED_CONTROLLED_TRIAL
    assert article_from_pubmed({**row, "title": "A rare rash"}).article_type is ArticleType.CASE_REPORT


# --- fetch_article_details ------------------------------------------------------


async def _fetch(**arguments: Any) -> str:
    abstract = "RESULTS: Hypotension was rarer (72.7% vs 37.3%, p < 0.001). " * 20
    rows = {
        "1": {"pmid": "1", "title": "[Trial | arm].", "abstract": abstract, "publication_types": []},
        "2": {"pmid": "2", "title": "Letter", "abstract": "", **_UPDATE_OF_PREPRINT},
        "4": {"pmid": "4", "title": "Muscle", "abstract": "1. Contraction was slow.", "publication_types": []},
        "5": {"pmid": "5", "title": "Survey", "abstract": "", "other_abstracts": ["PIP (eng)"]},
    }

    class Searcher:
        async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
            return [rows[pmid] for pmid in pmids if pmid in rows]

    tools: dict[str, Any] = {}
    mcp = MagicMock()
    mcp.tool = lambda *_a, **_k: lambda func: tools.setdefault(func.__name__, func)
    register_discovery_tools(mcp, Searcher())  # type: ignore[arg-type]
    return await tools["fetch_article_details"](**arguments)


async def test_default_reply_quotes_whole_abstracts_and_names_what_is_missing() -> None:
    text = await _fetch(pmids="1,2,3")

    assert text.count("Hypotension was rarer (72.7% vs 37.3%, p < 0.001).") == 20
    assert "**[Trial | arm].**" in text
    assert "Abstract: no abstract in PubMed" in text
    assert "PubMed returned no record for: 3" in text
    assert "Integrity" not in text


async def test_an_abstract_that_opens_with_a_numbered_list_is_verbatim() -> None:
    assert "Abstract: 1. Contraction was slow." in await _fetch(pmids="4")
    assert "| 4 | 1. Contraction was slow. |" in await _fetch(pmids="4", fields="abstract")


async def test_projection_says_no_notices_and_no_abstract() -> None:
    text = await _fetch(pmids="1,2", fields="title,integrity,abstract")

    assert "| 1 | [Trial \\| arm]. | no notices | RESULTS: Hypotension" in text
    assert "| 2 | Letter | no notices | no abstract in PubMed |" in text


async def test_a_reply_names_the_abstract_that_pubmed_has_instead_of_the_usual_one() -> None:
    note = "no abstract, but PubMed has an OtherAbstract, not shown here: PIP (eng)"
    assert f"Abstract: {note}" in await _fetch(pmids="5")
    assert f"| 5 | {note} |" in await _fetch(pmids="5", fields="abstract")
    rows = json.loads(await _fetch(pmids="2,5", fields="abstract", output_format="json"))["articles"]
    assert rows == [{"pmid": "2", "abstract": ""}, {"pmid": "5", "abstract": "", "other_abstracts": ["PIP (eng)"]}]


async def test_a_cut_reply_opens_with_the_continuation_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "1000")

    first_line = (await _fetch(pmids="1,2")).splitlines()[0]
    assert "Showing 1 of 2 articles" in first_line
    assert '`fetch_article_details(pmids="2")`' in first_line
    assert (await _fetch(pmids="1,2", output_format="json")).startswith('{"response_budget":')


@pytest.mark.parametrize(
    ("title", "abstract", "key"),
    [
        ("An RCT to compare two sedatives in adults", "", "rct"),
        ("Drug versus placebo in sepsis: a double-blind RCT", "", "rct"),
        ("Two sedatives", "Sixty patients were randomly divided into two groups.", "rct"),
        ("Two sedatives", "We randomized 300 subjects to drug or placebo.", "rct"),
        ("Two sedatives", "This is a randomized, open-label, single-centre trial.", "rct"),
        ("Randomized controlled data are lacking for the drug", "", "unspecified"),
        ("The drug in adults", "A randomized controlled trial is needed.", "unspecified"),
        ("The drug in adults", "Patients will be randomly assigned to two groups.", "unspecified"),
        ("The drug in adults", "We used data from the PROTECT RCT.", "unspecified"),
        ("Two cements on extracted molars", "Forty molars were randomly divided into two groups.", "unspecified"),
        ("Remimazolam: a metanalysis", "", "meta_analysis"),
    ],
)
def test_a_design_is_read_only_from_what_the_paper_says_of_itself(title: str, abstract: str, key: str) -> None:
    assert classify_study_design(["Journal Article"], title=title, abstract=abstract).key == key


def test_databank_numbers_are_read_once_each() -> None:
    from pubmed_search.infrastructure.ncbi.search import SearchMixin

    banks = [
        {"DataBankName": "ClinicalTrials.gov", "AccessionNumberList": ["NCT00000001", "NCT00000002"]},
        {"DataBankName": "GEO", "AccessionNumberList": ["NCT00000001", "GSE1"]},
    ]
    assert SearchMixin._extract_accession_numbers({"DataBankList": banks}) == ["NCT00000001", "NCT00000002", "GSE1"]
    assert SearchMixin._extract_accession_numbers({}) == []
    # PMID 29773602 has the number of the Dutch register as "1880".
    banks = [{"DataBankName": "NTR", "AccessionNumberList": ["1880"]}, banks[1]]
    assert SearchMixin._extract_databank_entries({"DataBankList": banks}) == ["NTR 1880", "GEO NCT00000001", "GEO GSE1"]
    assert SearchMixin._extract_databank_entries({}) == []


def test_a_databank_entry_without_a_digit_is_no_number() -> None:
    """PMID 36809199: NLM's own list has scraps of the abstract; a mistyped number stays."""
    from pubmed_search.infrastructure.ncbi.search import SearchMixin

    numbers = ["NCTID-an id", "NCTID to re", "NCT00411216", "NCT0130657"]
    record = {"DataBankList": [{"DataBankName": "ClinicalTrials.gov", "AccessionNumberList": numbers}]}
    assert SearchMixin._extract_accession_numbers(record) == ["NCT00411216", "NCT0130657"]
    assert SearchMixin._extract_databank_entries(record) == [
        "ClinicalTrials.gov NCT00411216",
        "ClinicalTrials.gov NCT0130657",
    ]
