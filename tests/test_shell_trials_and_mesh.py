"""``pubmed-search trials`` and ``mesh``: what a shell sees, over recorded registry, PubMed and MeSH answers.

Fixture provenance (2026-12-24): ``fixtures/trials/registry.json`` is a reply of
the ClinicalTrials.gov API v2, with some references of two trials left out;
``papers.json`` holds the PubMed records of these papers, their abstracts cut to
the first sentence and those that name a trial or an analysis.
``fixtures/mesh/desc2026_clostridium.xml`` holds descriptors of NLM's 2026 file
without qualifiers and notes, ``esummary_clostridium.json`` replies of
NCBI's ``db=mesh``.
"""

# ruff: noqa: F811 - the imported fixtures are the arguments

from __future__ import annotations

import asyncio
import copy
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from pubmed_search.application.trials.registry import result_pmids
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import stated_role
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
from pubmed_search.infrastructure.mesh.store import MeshStoreReader, build_store
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
from pubmed_search.infrastructure.sources.clinical_trials import ClinicalTrialsClient
from pubmed_search.shared import async_utils
from tests.test_shell_command import library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from tests.test_shell_command import Library

FIXTURES = Path(__file__).parent / "fixtures"
STUDIES = json.loads((FIXTURES / "trials" / "registry.json").read_text(encoding="utf-8"))["studies"]
PAPERS = json.loads((FIXTURES / "trials" / "papers.json").read_text(encoding="utf-8"))
MESH = json.loads((FIXTURES / "mesh" / "esummary_clostridium.json").read_text(encoding="utf-8"))
CLOSTRIDIUM = FIXTURES / "mesh" / "desc2026_clostridium.xml"


_BOTH = ("NCT03429075", "NCT04959253")


def _nct(study: dict[str, Any]) -> str:
    return study["protocolSection"]["identificationModule"]["nctId"]


class Clock:
    """Time that only passes while the transport waits."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds + 0.001  # a real wait ends late, never early


class Registry:
    """ClinicalTrials.gov behind HTTP: pages of two, numbers and aliases, its 400, and its 429 after ten quick requests."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.answered: list[float] = []
        self.refused = 0
        self.studies = list(STUDIES)
        self.asked: list[dict[str, str]] = []
        self.total: int | None = None
        self.undated = 0
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = {name: values[0] for name, values in parse_qs(urlsplit(str(request.url)).query).items()}
        self.asked.append(params)
        if len([moment for moment in self.answered if moment > self.clock.now - 10]) >= 10:
            self.refused += 1
            return httpx.Response(429)
        self.answered.append(self.clock.now)
        if self.status != 200:
            return httpx.Response(self.status, text="Problem in query.term:\n  no viable alternative")
        if numbers := params.get("filter.ids"):
            wanted = set(re.split(r"[,|]", numbers))
            found = [
                study
                for study in self.studies
                if wanted & {_nct(study), *study["protocolSection"]["identificationModule"].get("nctIdAliases", [])}
            ]
            return httpx.Response(200, json={"studies": found, "totalCount": len(found)})
        if "MISSING" in params.get("filter.advanced", ""):
            return httpx.Response(200, json={"studies": [], "totalCount": self.undated})
        start = int(params.get("pageToken", 0))
        end = start + min(2, int(params["pageSize"]))
        reply: dict[str, Any] = {"studies": self.studies[start:end]}
        if not start:
            reply["totalCount"] = len(self.studies) if self.total is None else self.total
        if end < len(self.studies):
            reply["nextPageToken"] = str(end)
        return httpx.Response(200, json=reply)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Registry:
    clock = Clock()
    monkeypatch.setattr(async_utils, "time", clock)
    monkeypatch.setattr(async_utils, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": clock.sleep}))
    found = Registry(clock)
    client = ClinicalTrialsClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(found))
    monkeypatch.setattr("pubmed_search.presentation.cli.trials.get_clinical_trials_client", lambda: client)
    return found


def _finds(query: str, pmid: str, record: str) -> bool:
    """Whether PubMed finds the record with a query of numbers, PMIDs and operators."""
    query = re.sub(r'"(NCT\d{8})"\[all\]', lambda number: str(number[1] in record), query)
    query = re.sub(r"(\d+)\[uid\]", lambda uid: str(uid[1] == pmid), query)
    assert not set(re.findall(r"\w+", query)) - {"True", "False", "OR", "AND", "NOT"}
    return eval(query.replace("NOT", "and not").lower().replace("true", "True").replace("false", "False"))  # noqa: S307


@pytest.fixture
def papers(library: Library, monkeypatch: pytest.MonkeyPatch) -> Library:
    """PubMed with the recorded papers; a search for a number finds it in databank list and text."""
    for paper in PAPERS:
        library.add(paper["pmid"], paper["title"])
        library.records[paper["pmid"]] |= paper

    async def search(query: str, *, retmax: int, **_: Any) -> dict[str, Any]:
        library.queries.append(query)
        if "PubMed search" in library.broken:
            return {"count": 3, "pmids": ["1"]}
        hits = [pmid for pmid, row in library.records.items() if _finds(query, pmid, json.dumps(row))]
        return {"count": len(hits), "pmids": hits}

    monkeypatch.setattr(library, "esearch_snapshot", search)
    return library


def _rows(out: list[str]) -> list[dict[str, str]]:
    header = out[0].split("\t")
    return [dict(zip(header, line.split("\t"), strict=True)) for line in out[1:]]


# --- trials ------------------------------------------------------------------------------------


def test_a_search_uses_the_registrys_fields_and_reads_every_page(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    registry.undated = 4
    code, out, err = shell(
        *("trials", "--condition", "depression", "--intervention", "psilocybin", "--sponsor", "Imperial"),
        *("--status", "active,completed", "--allocation", "randomised", "--phase", "2,3", "--results", "yes"),
        *("--since", "2019", "--until", "2024", "--date", "completion", "--all"),
    )
    assert code == 0, err
    first, second, *_ = registry.asked
    assert first["query.cond"] == "depression" and first["query.intr"] == "psilocybin"
    assert first["query.spons"] == "Imperial"
    assert first["filter.overallStatus"] == "ACTIVE_NOT_RECRUITING,COMPLETED"
    assert first["filter.advanced"] == (
        "AREA[DesignAllocation](RANDOMIZED) AND AREA[Phase](PHASE2 OR PHASE3) AND AREA[HasResults]true"
        " AND AREA[CompletionDate]RANGE[2019-01-01,2024-12-31]"
    )
    assert second["pageToken"] == "2"
    assert [row["nct"] for row in _rows(out)] == [_nct(study) for study in STUDIES]
    assert f"{len(STUDIES)} of {len(STUDIES)} trials" in err[-1] and "completion date 2019 to 2024" in err[-1]
    assert any("4 more match but have no completion date" in line for line in err)


def test_the_first_trials_are_shown_with_the_registrys_total(library: Library, registry: Registry, shell: Any) -> None:
    code, out, err = shell("trials", "--term", "psilocybin", "-n", "3")
    assert code == 0 and len(out) == 4
    assert f"3 of {len(STUDIES)} trials" in err[-1]


def test_a_listing_shorter_than_the_registrys_count_is_incomplete(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    registry.total = 9
    code, out, err = shell("trials", "--term", "psilocybin", "--all")
    assert code == 3 and len(out) == len(STUDIES) + 1
    assert any(f"listed {len(STUDIES)} trials of the 9" in line for line in err)


def test_columns_keep_the_registrys_codes_and_what_can_be_supported(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    code, out, err = shell("trials", "NCT03429075", "nct05733546", "NCT06957704", "--fields", "+doubtful_pmids")
    assert code == 0
    escitalopram, bioproduction, reading_list = _rows(out)
    assert escitalopram["allocation"] == "RANDOMIZED" and escitalopram["phase"] == "PHASE2"
    assert (escitalopram["enrollment"], escitalopram["enrollment_type"]) == ("59", "ACTUAL")
    assert (escitalopram["start_year"], escitalopram["completion_year"]) == ("2019", "2020")
    assert escitalopram["results_posted"] == "yes" and escitalopram["result_pmids"] == "33852780"
    assert escitalopram["interventions"].startswith("DRUG: Psilocybin")
    # The registry derived this link by machine; the paper is about bioproduction.
    assert bioproduction["result_pmids"] == ""
    # A sponsor entered papers from before the trial as its results.
    assert reading_list["result_pmids"] == ""
    assert set(reading_list["doubtful_pmids"].split("|")) == {"28969441", "15820269", "37414272"}
    assert any("NCT05733546" in line and "machine" in line for line in err)


def test_registered_outcomes_come_with_their_time_frame(library: Library, registry: Registry, shell: Any) -> None:
    study = json.loads(json.dumps(STUDIES[0]))
    study["protocolSection"]["outcomesModule"] = {
        "primaryOutcomes": [{"measure": "Pain", "timeFrame": "24 hours"}, {"measure": "Death"}],
    }
    registry.studies = [study]
    _, out, _ = shell("trials", _nct(study), "--fields", "nct,primary_outcomes,secondary_outcomes")
    assert _rows(out) == [
        {"nct": _nct(study), "primary_outcomes": "Pain [24 hours]|Death", "secondary_outcomes": ""},
    ]


def test_unknown_and_earlier_numbers_are_named(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    table = "pmid\tregistry\n1\tISRCTN1|NCT00001691\n2\t\n3\tNCT99999999\n"
    code, out, err = shell("trials", "-", "--format", "jsonl", stdin=table)
    assert code == 3
    assert [json.loads(line)["nct"] for line in out] == ["NCT00019435"]
    said = "\n".join(err)
    assert "no record of 1: NCT99999999" in said
    assert "NCT00001691 is now NCT00019435" in said
    assert "1 input rows without an NCT number" in said


def _many(registry: Registry, count: int) -> None:
    """The registry with *count* trials, two on a page."""
    registry.studies = []
    for number in range(count):
        study = copy.deepcopy(STUDIES[0])
        study["protocolSection"]["identificationModule"]["nctId"] = f"NCT{number:08d}"
        registry.studies.append(study)


def test_a_set_of_many_pages_keeps_the_registrys_pace(library: Library, registry: Registry, shell: Any) -> None:
    _many(registry, 60)
    code, out, err = shell("trials", "--term", "x", "--all")
    assert code == 0, err
    assert len(out) == 61 and registry.refused == 0


def test_a_refusal_for_pace_is_waited_out(library: Library, registry: Registry, shell: Any) -> None:
    # Another program at this address has just used up the registry's allowance.
    registry.answered = [registry.clock.now] * 10
    code, out, _ = shell("trials", "--term", "x", "--all")
    assert code == 0 and len(out) == len(STUDIES) + 1
    assert registry.refused >= 1


def test_a_lasting_refusal_names_the_registry_and_what_to_do(library: Library, registry: Registry, shell: Any) -> None:
    registry.answered = [registry.clock.now + 9_999] * 10
    code, out, err = shell("trials", "--term", "x", "--all")
    assert (code, out) == (3, [])
    assert "ClinicalTrials.gov failed (HTTP 429)" in err[-1] and "wait a minute" in err[-1]


@pytest.mark.parametrize(
    ("citation", "start", "supported"),
    [
        ("Wu J. Hemothorax. J Zhejiang Univ Sci B. 2012 Jan;13(1):43-8.", "2012-11", False),
        ("A. Escape rooms. Nurse Educ Today. 2024 Jan;132:106. Epub 2023 Oct 24.", "2023-12-01", False),
        ("A. T. Lancet. 2012 Nov 3;380:1.", "2012-11-20", True),
        ("A. T. J Consum Aff. 2023 Winter;57(4):1.", "2018-05-09", True),
        ("A. T. J Policy Anal Manage. 2024 Summer;43(3):1.", "2024-02", False),
        ("A. T. Clin Interv Aging. 2009;4:91-100.", "2009-02", False),
        ("A. T. Clin Interv Aging. 2009;4:91-100. Epub 2009 May 14.", "2009-02", True),
        ("A. T. Ann Hepatol. 2017 March-April;16(2):207.", "2017-05", False),
        ("A. T. Ann Hepatol. 2017 March-April;16(2):207.", "2017-04", False),
        ("A. T. Lancet. 2012;379(1):1. Erratum in: Lancet. 2013 Jan 5;381(1):2.", "2012-12", False),
        ("A. T.", "2012-12", False),
        ("A. T. Lancet. 2015 Jan;1:1.", None, False),
    ],
)
def test_a_result_is_supported_only_when_its_citation_is_not_older(
    citation: str, start: str | None, supported: bool
) -> None:
    trial = {"start_date": start, "references": [{"pmid": "1", "type": "RESULT", "citation": citation}]}
    assert result_pmids(trial) == ((["1"], []) if supported else ([], ["1"]))


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (("trials",), "give NCT numbers or a search"),
        (("trials", "NCT04959253", "--term", "x"), "not both"),
        (("trials", "12345"), "not a NCT number"),
        (("trials", "--term", "x", "--phase", "5"), "--phase: '5' is not one of"),
    ],
)
def test_wrong_trial_requests_exit_2(
    library: Library,
    registry: Registry,
    shell: Any,
    argv: tuple[str, ...],
    says: str,
) -> None:
    code, out, err = shell(*argv)
    assert (code, out) == (2, []) and says in err[-1]
    assert not registry.asked


def test_the_registrys_refusal_and_its_failure_differ(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    registry.status = 400
    code, _, err = shell("trials", "--term", "foo AND (")
    assert code == 2 and "no viable alternative" in err[-1]
    registry.status = 404
    code, out, err = shell("trials", "--term", "foo")
    assert (code, out) == (3, []) and "ClinicalTrials.gov failed (HTTP 404)" in err[-1]


def test_papers_say_where_the_link_comes_from_and_what_they_are(
    papers: Library, registry: Registry, shell: Any
) -> None:
    code, out, err = shell(
        "trials", "NCT04959253", "NCT05733546", "NCT03429075", "NCT00019435", "NCT06957704", "--papers"
    )
    assert code == 0, err
    rows = {(row["nct"], row["pmid"]): row for row in _rows(out)}

    protocol = rows["NCT04959253", "34853114"]
    assert protocol["link"] == "registry:DERIVED|pubmed:databank|pubmed:abstract" and protocol["role"] == "protocol"
    # The registry misses this paper of 2026.
    later = rows["NCT04959253", "43163711"]
    assert later["link"] == "pubmed:abstract" and later["role"] == "secondary_analysis?"
    unrelated = rows["NCT05733546", "40375477"]
    assert unrelated["role"] == "" and unrelated["registrations"] == "3"

    trial = rows["NCT03429075", "33852780"]
    assert trial["link"].startswith("registry:RESULT") and trial["role"] == "trial_report"
    # From 2018, the year before the trial.
    assert rows["NCT03429075", "29119217"]["role"] == "before_start"
    assert rows["NCT06957704", "15820269"]["role"] == "before_start"
    # A reference without a PubMed record keeps the registry's citation.
    assert rows["NCT06957704", ""]["title"]
    assert rows["NCT00019435", ""]["link"] == "none_found"
    assert "none is called the primary report" in err[-1]
    assert not any("primary" in row["role"] for row in rows.values())


def test_a_failed_paper_search_is_not_an_absent_paper(papers: Library, registry: Registry, shell: Any) -> None:
    papers.broken.add("PubMed search")
    code, out, err = shell("trials", "NCT04959253", "NCT00019435", "--papers")
    assert code == 3
    links = {row["nct"]: row["link"] for row in _rows(out)}
    assert links["NCT00019435"] == "not_searched"
    assert any("PubMed was not searched for 2 trials" in line for line in err)


def test_a_number_outside_title_abstract_and_databank_is_given_to_its_trial(
    papers: Library,
    registry: Registry,
    shell: Any,
) -> None:
    papers.add("77", "Paper with a second abstract")
    papers.records["77"]["other_abstract"] = "NCT00001691"
    _, out, _ = shell("trials", "NCT04959253", "NCT05733546", "NCT00019435", "--papers")
    assert [(row["nct"], row["link"]) for row in _rows(out) if row["pmid"] == "77"] == [("NCT00019435", "pubmed:other")]


def test_a_number_in_the_competing_interests_is_only_a_mention_whatever_else_is_asked(
    papers: Library,
    registry: Registry,
    shell: Any,
) -> None:
    # PMID 40972137 reports NCT05557643; an author's interests name NCT05711940.
    papers.add("88", "Drug for delirium: a randomized controlled trial.", "Randomized Controlled Trial", year=2025)
    papers.records["88"] |= {"accession_numbers": ["NCT04959253"], "coi_statement": "Paid for NCT03429075."}
    alone, both = (
        {(row["nct"], row["link"], row["role"]) for row in _rows(out) if row["pmid"] == "88"}
        for _, out, _ in (shell("trials", "NCT03429075", "--papers"), shell("trials", *_BOTH, "--papers"))
    )
    mention = ("NCT03429075", "pubmed:other", "mentioned")
    assert alone == {mention}
    assert both == {mention, ("NCT04959253", "pubmed:databank", "trial_report")}


def test_a_background_reference_keeps_what_the_paper_says(papers: Library, registry: Registry, shell: Any) -> None:
    study = copy.deepcopy(next(study for study in STUDIES if _nct(study) == "NCT03429075"))
    study["protocolSection"]["referencesModule"]["references"] = [
        {"pmid": pmid, "type": "BACKGROUND", "citation": "A. T. J. 2020 Dec;1:1."} for pmid in ("5", "6", "7", "8")
    ]
    registry.studies = [study]
    papers.add("5", "Drug for depression", "Clinical Trial, Phase II", year=2022)
    papers.add("6", "Drug for depression: protocol of a feasibility study", year=2017)
    papers.add("7", "Drug for depression in January", "Randomized Controlled Trial", year=2019)
    papers.records["7"]["month"] = "Jan"
    papers.add("8", "Drug for depression some time that year", "Randomized Controlled Trial", year=2019)
    assert study["protocolSection"]["statusModule"]["startDateStruct"]["date"].startswith("2019-01")
    study["protocolSection"]["statusModule"]["startDateStruct"]["date"] = "2019-03"
    code, out, err = shell("trials", "NCT03429075", "--papers")
    assert code == 0
    roles = {row["pmid"]: row["role"] for row in _rows(out) if row["link"] == "registry:BACKGROUND"}
    assert roles == {"5": "trial_report", "6": "protocol?", "7": "before_start", "8": "trial_report"}
    assert any("may be older than the trial" in line and line.endswith("8 (NCT03429075)") for line in err)


@pytest.mark.parametrize(
    ("types", "title", "abstract", "role"),
    [
        (["Randomized Controlled Trial"], "Drug for delirium", "Post hoc analyses were exploratory.", "trial_report"),
        (["Randomized Controlled Trial"], "Drug and sleep: a post hoc analysis", "", "secondary_analysis?"),
        ([], "Drug and sleep", "This secondary analysis of a randomized trial.", "secondary_analysis?"),
        (["Clinical Trial Protocol"], "Drug for delirium", "", "protocol"),
        (["Meta-Analysis"], "Drugs for delirium", "", "review"),
        ([], "Drug library", "", None),
        *(
            (["Randomized Controlled Trial"], title, "", "protocol?")
            for title in (
                "Decision support in a general hospital: the CODES study protocol for a randomized controlled trial.",
                "Prevention of exacerbations through vitamin D supplementation (PRECOVID): a study protocol.",
                "SGLT2 inhibition in heart failure (RECEDE-CHF): protocol for a randomised cross-over trial.",
                "Effect of SGLT2 inhibition on remodelling (REFORM) trial rationale and design.",
                "Resistance training during chemoradiotherapy -- design of the DAHANCA 31 randomized trial.",
                "Rationale and design of the EXenatide Study of Cardiovascular Event Lowering (EXSCEL) trial.",
                "Design and baseline characteristics of the CARdiovascular Outcome Trial of LINAgliptin (CAROLINA).",
                "Titrated disease management for hypertension: Study design and baseline sample characteristics.",
            )
        ),
        (["Preprint"], "How? Protocol For a Multimethod Ambulatory Assessment Study.", "", "protocol?"),
        *(
            (["Randomized Controlled Trial"], title, "", "trial_report")
            for title in (
                "Rationale, design, and first results of the X trial.",
                "A sedation protocol for ventilated patients: a randomized trial.",
                "Protocol-based care for early septic shock.",
                "Effect of trial design on the placebo response.",
            )
        ),
    ],
)
def test_a_role_is_what_the_paper_states(types: list[str], title: str, abstract: str, role: str | None) -> None:
    design = classify_study_design(["Journal Article", *types], [], title=title, abstract=abstract)
    stated, from_text = stated_role(design, title=title, abstract=abstract)
    assert (f"{stated}?" if stated and from_text else stated) == role


# --- mesh --------------------------------------------------------------------------------------


@pytest.fixture
def vocabulary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """A local vocabulary of a few headings around Clostridium Infections."""
    store = tmp_path / "store.sqlite"
    build_store(
        store,
        production_year=2026,
        sources={"descriptor": CLOSTRIDIUM, "supplementary": FIXTURES / "mesh" / "supp2026_sample.xml"},
    )
    reader = MeshStoreReader(store)
    monkeypatch.setattr(MeshInstallation, "reader", lambda _self: reader)
    monkeypatch.setattr(
        "pubmed_search.infrastructure.mesh.vocabulary.LocalMeshPolicy.active_source", lambda _self: ("local", "local")
    )
    reset_mesh_runtimes()
    yield
    reset_mesh_runtimes()


@pytest.fixture
def ncbi(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """NCBI's MeSH database without a local vocabulary; the calls made to it."""
    asked: list[dict[str, Any]] = []
    reset_mesh_runtimes()

    async def exact(_self: Any, phrases: Iterable[str]) -> dict[str, tuple[Any, ...]]:
        from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, term_key

        names = MESH["esummary"]["68003015"]["ds_meshterms"]
        record = MeshRecord(
            uid="68003015", preferred=names[0], entry_terms=tuple(names[1:]), tree_numbers=("C01.150.252.410.222",)
        )
        keys = {term_key(name) for name in names}
        return {term_key(phrase): (record,) if term_key(phrase) in keys else () for phrase in phrases}

    def reply(content: Any) -> io.StringIO:
        return io.StringIO(json.dumps(content))

    def esearch(**parameters: Any) -> io.StringIO:
        asked.append(parameters)
        found = "difficile" in parameters["term"]
        return reply({"esearchresult": MESH["esearch"] if found else {"count": "0", "idlist": []}})

    def esummary(**parameters: Any) -> io.StringIO:
        asked.append(parameters)
        uids = parameters["id"].split(",")
        return reply({"result": {"uids": uids, **{uid: MESH["esummary"][uid] for uid in uids}}})

    monkeypatch.setattr(SearchStrategyGenerator, "lookup_mesh_records", exact)
    monkeypatch.setattr("Bio.Entrez.esearch", esearch)
    monkeypatch.setattr("Bio.Entrez.esummary", esummary)
    return asked


def test_an_entry_term_leads_to_its_heading(library: Library, vocabulary: None, shell: Any) -> None:
    code, out, err = shell(
        *("mesh", '"Clostridioides difficile Infections"[Mesh]', "clostridium infections", "remimazolam"),
        *("C difficile infection", "zzqqx"),
    )
    assert code == 0
    entry, heading, substance, partial, none = _rows(out)
    assert (entry["match"], entry["heading"], entry["id"]) == ("entry_term", "Clostridium Infections", "D003015")
    assert entry["matched_term"] == "Clostridioides difficile Infections"
    assert entry["search"] == '"Clostridium Infections"[MeSH Terms]'
    assert entry["tree_numbers"] == "C01.150.252.410.222"
    assert entry["broader"] == "Gram-Positive Bacterial Infections"
    assert entry["narrower"].split("|") == ["Botulism", "Enterocolitis, Pseudomembranous", "Tetanus"]
    assert "Clostridium difficile Infection" in entry["entry_terms"].split("|")
    assert entry["year_introduced"] == ""
    assert heading["match"] == "heading"
    assert substance["search"] == '"remimazolam"[Supplementary Concept]'
    assert (partial["match"], partial["heading"]) == ("partial", "none")
    assert partial["candidates"].split("|") == ["Clostridium Infections", "Infections"]
    assert (none["match"], none["heading"], none["candidates"]) == ("none", "none", "")
    assert "3 of 5 terms have a heading | from the installed MeSH" in err[-1]
    assert err[-1].endswith("which has no year introduced")


def test_candidates_beyond_those_listed_are_counted(library: Library, vocabulary: None, shell: Any) -> None:
    code, out, err = shell("mesh", "bacterial infection gram", "difficile", "--candidates", "1", "--format", "jsonl")
    assert code == 0
    assert [json.loads(line)["match"] for line in out] == ["partial", "partial"]
    assert all(len(json.loads(line)["candidates"]) == 1 for line in out)
    assert any("1 of 2 candidates listed" in line for line in err)


def test_without_a_local_vocabulary_ncbi_answers_and_is_named(
    library: Library,
    ncbi: list[dict[str, Any]],
    shell: Any,
) -> None:
    code, out, err = shell("mesh", "Clostridioides difficile Infections", "C difficile infection")
    assert code == 0
    entry, partial = _rows(out)
    assert (entry["match"], entry["heading"], entry["id"]) == ("entry_term", "Clostridium Infections", "D003015")
    assert entry["year_introduced"] == "1968"
    assert entry["broader"] == "Gram-Positive Bacterial Infections"
    assert "Enterotoxemia" in entry["narrower"].split("|")
    assert (partial["match"], partial["candidates"]) == ("partial", "Clostridium Infections")
    assert "from NCBI's MeSH database (no local vocabulary is installed" in err[-1]
    assert {call["term"] for call in ncbi if "term" in call} == {"difficile*[WORD] AND infection*[WORD]"}


def test_a_mesh_source_that_fails_writes_nothing(
    library: Library,
    ncbi: list[dict[str, Any]],
    shell: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**_: Any) -> io.StringIO:
        return io.StringIO("<html>")

    monkeypatch.setattr("Bio.Entrez.esummary", broken)
    code, out, err = shell("mesh", "Clostridioides difficile Infections")
    assert (code, out) == (3, []) and "nothing written" in err[-1]


def test_count_names_the_heading_of_a_clause_pubmed_did_not_find(
    library: Library,
    vocabulary: None,
    shell: Any,
) -> None:
    wrong = '"Clostridioides difficile Infections"[Mesh]'
    library.diagnostics[wrong] = {"provider_warnings": {"quoted_phrases_not_found": [wrong]}}
    code, out, err = shell("count", wrong)
    assert code == 0 and out[1].split("\t")[2] == wrong
    assert any(
        f'line 1: {wrong} is not a heading; MeSH has it as "Clostridium Infections"[Mesh]' in line for line in err
    )


def test_count_keeps_its_answer_when_mesh_cannot_be_asked(
    library: Library,
    shell: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pubmed_search.shared.exceptions import ServiceUnavailableError

    async def down(*_: Any) -> Any:
        raise ServiceUnavailableError("down", service="PubMed")

    monkeypatch.setattr(SearchStrategyGenerator, "lookup_mesh_records", down)
    library.diagnostics['"x y"[mh]'] = {"provider_warnings": {"quoted_phrases_not_found": ['"x y"[mh]']}}
    code, out, err = shell("count", '"x y"[mh]')
    assert code == 0 and len(out) == 2
    assert any("could not be looked up in MeSH" in line for line in err)
