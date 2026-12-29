"""``pubmed-search trials`` and ``mesh``: what a shell sees, over recorded registry, PubMed and MeSH answers.

Fixture provenance (2026-12-24): ``fixtures/trials/registry.json`` is a reply of
the ClinicalTrials.gov API v2, with some references of two trials left out;
``papers.json`` holds the PubMed records of these papers, their abstracts cut to
the first sentence and those that name a trial or an analysis. ``tops.json``
(2026-12-25) is one registration with every field that is asked for, four of its
references kept, and PubMed records cut the same way; one of them is registered
in Japan.
``outcomes.json`` (2026-12-29) holds posted outcomes of nine trials, some with fewer groups, classes and
analyses than the registry has, and their descriptions cut.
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
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from pubmed_search.application.records import record_values
from pubmed_search.application.trials.registry import result_pmids
from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import stated_role
from pubmed_search.domain.value_objects.trial_numbers import (
    _REGISTRIES,
    parse_trial_number,
    spellings,
    trial_address,
    trial_numbers,
)
from pubmed_search.infrastructure.mesh.installation import InstalledVersion, MeshInstallation
from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
from pubmed_search.infrastructure.mesh.store import MeshStoreReader, build_store, lacking_values
from pubmed_search.infrastructure.ncbi.mesh_database import NCBIMeshDatabase
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
from pubmed_search.infrastructure.sources.clinical_trials import ClinicalTrialsClient
from pubmed_search.presentation.cli.options import build_parser
from pubmed_search.presentation.cli.trial_options import TRIAL_FIELDS
from pubmed_search.shared import async_utils
from tests.test_shell_command import library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from tests.test_shell_command import Library

FIXTURES = Path(__file__).parent / "fixtures"
STUDIES = json.loads((FIXTURES / "trials" / "registry.json").read_text(encoding="utf-8"))["studies"]
PAPERS = json.loads((FIXTURES / "trials" / "papers.json").read_text(encoding="utf-8"))
OUTCOMES = json.loads((FIXTURES / "trials" / "outcomes.json").read_text(encoding="utf-8"))["studies"]
TOPS = json.loads((FIXTURES / "trials" / "tops.json").read_text(encoding="utf-8"))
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
    """Whether PubMed finds the record with a query of numbers, PMIDs and operators.

    As PubMed does (tried on 2026-12-25): a number is found as a whole word, a hyphen in it does not
    matter and its last part is found too, ``*`` stands for its end, and one whose letters and digits are apart
    by the digits or by proximity. An entry of the databank list is found only whole, with or without the name of
    its databank, and any sign in it is a blank.
    """
    row = json.loads(record)
    shown = {
        "all": record,
        "tiab": f"{row['title']} {row.get('abstract', '')}",
    }

    def plain(text: str) -> str:
        return " ".join(re.findall(r"\w+", text.lower()))

    entries = {plain(form) for entry in row.get("databank_entries", []) for form in (entry, entry.split(" ", 1)[1])}

    def found(term: re.Match[str]) -> str:
        if term[2] == "si":
            wanted = plain(term[1])
            return str(any(entry.startswith(wanted) if term[1].endswith("*") else entry == wanted for entry in entries))
        whole = re.findall(r"[\w-]+(?:/[\d/]+)?", shown[term[2]].lower())
        words = [part.replace("-", "") for word in whole for part in (word, *word.split("-"))]
        wanted = term[1].replace("-", "").lower()
        if term[3]:
            parts, near = (re.findall(r"\w+", text.lower()) for text in (shown[term[2]], term[1]))
            size = len(near) + int(term[3][2:])
            return str(any(set(near) <= set(parts[at : at + size]) for at in range(len(parts))))
        if wanted.endswith("*"):
            return str(any(word.startswith(wanted[:-1]) for word in words))
        return str(wanted in words)

    query = re.sub(r'"([^"]+)"\[(all|si|tiab)(:~\d)?\]', found, query)
    query = re.sub(r"(\d+)\[uid\]", lambda uid: str(uid[1] == pmid), query)
    assert not set(re.findall(r"\w+", query)) - {"True", "False", "OR", "AND", "NOT"}, query
    return eval(query.replace("NOT", "and not").lower().replace("true", "True").replace("false", "False"))  # noqa: S307


@pytest.fixture
def papers(library: Library, monkeypatch: pytest.MonkeyPatch) -> Library:
    """PubMed with the recorded papers; a search for a number finds it in databank list and text."""
    for paper in [*PAPERS, *TOPS["papers"]]:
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
        "primaryOutcomes": [
            {"measure": "Pain", "timeFrame": "24 hours", "description": "Worst pain on a scale of 0 to 10"},
            {"measure": "Death"},
        ],
    }
    registry.studies = [study]
    _, out, _ = shell("trials", _nct(study), "--fields", "nct,primary_outcomes,secondary_outcomes")
    assert _rows(out) == [
        {"nct": _nct(study), "primary_outcomes": "Pain [24 hours]|Death", "secondary_outcomes": ""},
    ]
    described = ("primary_outcome_descriptions", "secondary_outcome_descriptions")
    _, out, _ = shell("trials", _nct(study), "--fields", ",".join(described))
    assert _rows(out) == [{described[0]: "Pain: Worst pain on a scale of 0 to 10", described[1]: ""}]
    assert {"PrimaryOutcomeDescription", "SecondaryOutcomeDescription"} <= {*registry.asked[-1]["fields"].split(",")}
    # Behind the columns of earlier versions, which scripts read by position.
    assert shell("trials", _nct(study), "--fields", "all")[1][0].split("\t")[-2:] == [*described]


def _posting(study: dict[str, Any], results: dict[str, Any] | None) -> dict[str, Any]:
    """*study* with the results its sponsor posted, or without any."""
    study = {**copy.deepcopy(study), "hasResults": results is not None}
    return study if results is None else study | {"resultsSection": results}


@pytest.fixture
def adverse(registry: Registry) -> Registry:
    """Four trials: with adverse events, with some values left out, with results but no such events, without results."""
    arms = [
        {
            "id": "EG000",
            "title": "Drug",
            "description": "5 mg\ndaily, age \\<65",
            "seriousNumAffected": 3,
            "seriousNumAtRisk": 40,
        }
        | {"otherNumAffected": 0, "otherNumAtRisk": 0, "deathsNumAffected": 1, "deathsNumAtRisk": 41},
        {"id": "EG001", "title": "Placebo", "seriousNumAffected": 0, "seriousNumAtRisk": 39},
    ]
    serious = {
        "term": "Acute KIDNEY injury",
        "organSystem": "Renal and urinary disorders",
        "sourceVocabulary": "MedDRA 23.0",
        "stats": [
            {"groupId": "EG000", "numEvents": 4, "numAffected": 3, "numAtRisk": 40},
            {"groupId": "EG001", "numAffected": 0, "numAtRisk": 39},
        ],
    }
    # As NCT00076752 has it: one term twice, and only the sponsor's note says which event it is.
    infections = [
        {"term": "Infection", "notes": note, "stats": [{"groupId": "EG000", "numAffected": count, "numAtRisk": 40}]}
        for note, count in (("with neutropenia:: Bladder", 2), ("with neutropenia:: Lung", 5))
    ]
    # As NCT02702115 has it: a group nobody was in has no count; and one group is not there at all.
    other = {"term": "Kidney pain", "stats": [{"groupId": "EG000", "numAtRisk": 0}]}
    posted = {
        "frequencyThreshold": "5",
        "timeFrame": "28 days",
        "eventGroups": arms,
        "seriousEvents": [serious, {"term": "Stroke", "stats": []}],
        "otherEvents": [other, *infections],
    }
    few = {"eventGroups": [{"id": "EG000", "title": "All", "seriousNumAffected": 6}], "frequencyThreshold": "0"}
    registry.studies = [
        _posting(STUDIES[0], {"adverseEventsModule": posted}),
        _posting(STUDIES[1], {"adverseEventsModule": few}),
        _posting(STUDIES[2], {}),
        _posting(STUDIES[3], None),
    ]
    return registry


def test_posted_adverse_events_have_a_row_per_trial_and_group(
    library: Library, adverse: Registry, shell: Any, tmp_path: Path
) -> None:
    full, few, without_events, without_results = map(_nct, adverse.studies)
    given = tmp_path / "nct.tsv"
    given.write_text(f"nct\n{few}\n{full}\n{without_events}", encoding="utf-8")
    code, out, err = shell("trials", str(given), without_results, "--adverse")
    assert code == 0
    assert out == [
        "nct\tgroup\tgroup_title\tgroup_description\tserious_affected\tserious_at_risk\tother_affected"
        "\tother_at_risk\tdeaths_affected\tdeaths_at_risk\ttime_frame",
        # What the registry leaves out is empty; a zero it states is a zero.
        f"{few}\tEG000\tAll\t\t6\t\t\t\t\t\t",
        f"{full}\tEG000\tDrug\t5 mg daily, age <65\t3\t40\t0\t0\t1\t41\t28 days",
        f"{full}\tEG001\tPlacebo\t\t0\t39\t\t\t\t\t28 days",
    ]
    assert any("1 have no posted results" in line and without_results in line for line in err)
    assert any("without adverse events" in line and without_events in line for line in err)
    assert "4 of 4 trials" in err[-1]
    # The registry is asked for the terms, hundreds of a trial, only when they are wanted.
    assert all("AdverseEventsModule" not in asked["fields"] for asked in adverse.asked)
    assert without_results not in adverse.asked[-1]["filter.ids"]


def test_posted_terms_that_match_have_a_row_per_group(library: Library, adverse: Registry, shell: Any) -> None:
    full, few, *_ = map(_nct, adverse.studies)
    code, out, err = shell("trials", full, few, "--event", "Kidney")
    assert code == 0
    assert out == [
        "nct\tgroup\tgroup_title\tkind\torgan_system\tterm\taffected\tat_risk\tevents\tnotes",
        f"{full}\tEG000\tDrug\tserious\tRenal and urinary disorders\tAcute KIDNEY injury\t3\t40\t4\t",
        f"{full}\tEG001\tPlacebo\tserious\tRenal and urinary disorders\tAcute KIDNEY injury\t0\t39\t\t",
        f"{full}\tEG000\tDrug\tother\t\tKidney pain\t\t0\t\t",
        f"{full}\tEG001\tPlacebo\tother\t\tKidney pain\t\t\t\t",
    ]
    assert any("no term that matches" in line and line.endswith(few) for line in err)

    asked = ("trials", full, "--adverse", "--event", "stroke|nausea", "--format", "jsonl")
    _, out, _ = shell(*asked, "--fields", "+time_frame,other_threshold")
    first = json.loads(out[0])
    assert (first["term"], first["affected"], first["at_risk"]) == ("Stroke", None, None)
    assert (first["time_frame"], first["other_threshold"]) == ("28 days", "5")
    code, out, err = shell("trials", full, "--event", "nausea", "--format", "jsonl")
    assert (code, out) == (0, [])
    assert any(
        "N%: events that are not serious are listed only above it" in line and f"{full} (5%)" in line for line in err
    )


def test_what_only_the_notes_of_a_term_say_is_not_lost(library: Library, adverse: Registry, shell: Any) -> None:
    full, few, *_ = map(_nct, adverse.studies)
    rows = [row for row in _rows(shell("trials", full, "--event", "infection")[1]) if row["group"] == "EG000"]
    assert [(row["affected"], row["notes"]) for row in rows] == [
        ("2", "with neutropenia:: Bladder"),
        ("5", "with neutropenia:: Lung"),
    ]
    code, out, err = shell("trials", full, few, "--event", "kidney|bladder|lung")
    assert code == 0 and not any("Infection" in line for line in out)
    assert any("1 terms match only in the sponsor's notes" in line and f"{full} (Infection)" in line for line in err)
    assert not any("only in the sponsor's notes" in line for line in shell("trials", full, "--event", "kidney")[2])


def test_adverse_events_are_incomplete_when_a_trial_is_not_read(
    library: Library, adverse: Registry, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    full = _nct(adverse.studies[0])
    code, out, err = shell("trials", full, "NCT99999999", "jRCTs042180102", "--adverse")
    assert code == 3 and len(out) == 3
    assert any("no record of 1: NCT99999999" in line for line in err)
    # Nothing is known of a trial that another registry holds, also not that it posted no results.
    assert not any("no posted results" in line for line in err)
    [elsewhere] = [line for line in err if "jRCTs042180102" in line]
    assert "what they posted is not known" in elsewhere and "jrct" in elsewhere.partition("https://")[2]
    # Advice for the other tables: this one has no column url, and no paper.
    assert "--fields" not in elsewhere and "paper" not in elsewhere

    async def forgetful(self: Any, *_: Any, **__: Any) -> Any:
        return SimpleNamespace(items=[])

    records = ClinicalTrialsClient.registered_studies
    whole = ClinicalTrialsClient._studies_page

    async def registered(self: Any, numbers: Any) -> Any:
        monkeypatch.setattr(ClinicalTrialsClient, "_studies_page", whole)
        read = await records(self, numbers)
        monkeypatch.setattr(ClinicalTrialsClient, "_studies_page", forgetful)
        return read

    monkeypatch.setattr(ClinicalTrialsClient, "registered_studies", registered)
    code, out, err = shell("trials", full, "--adverse")
    assert (code, out) == (3, []) and "ClinicalTrials.gov failed" in err[-1]


def _results(shell: Any, *argv: str) -> list[dict[str, Any]]:
    code, out, err = shell("trials", *argv, "--format", "jsonl")
    assert code == 0, err
    return [json.loads(line) for line in out]


@pytest.fixture
def posted(registry: Registry) -> Registry:
    registry.studies = [*OUTCOMES, _posting(STUDIES[2], {}), _posting(STUDIES[3], None)]
    return registry


def test_posted_outcomes_have_a_row_per_group_and_per_analysis(library: Library, posted: Registry, shell: Any) -> None:
    code, out, err = shell("trials", "NCT01206062", "--outcomes")
    assert code == 0, err
    intensive, standard, compared, *_ = _rows(out)
    assert (intensive["value"], intensive["participants"], intensive["unit"]) == ("243", "4678", "Participants")
    assert (standard["group_title"], standard["value"], standard["participants"]) == (
        "Standard Control of SBP",
        "319",
        "4683",
    )
    assert compared["kind"] == "analysis" and compared["group"] == "OG000|OG001"
    assert [compared[name] for name in ("statistic", "value", "lower", "upper", "dispersion", "p_value", "method")] == [
        *("Hazard Ratio (HR)", "0.75", "0.64", "0.89", "95% TWO_SIDED CI", "<0.001", "Regression, Cox")
    ]
    # Nothing is computed, and what is not posted for an analysis is empty.
    assert compared["participants"] == compared["unit"] == ""


def test_denominators_are_those_of_the_class_and_name_other_units(
    library: Library, posted: Registry, shell: Any
) -> None:
    [samples, *_] = _results(shell, "NCT00127608", "--outcomes")
    # 472 samples in all, 65 of them of this kind.
    assert (samples["class"], samples["participants"], samples["units_analyzed"]) == (
        "Vesicle fluid (dry storage)",
        "35",
        ["65 samples"],
    )
    # The registry names participants as the denominator here though the sponsor counts eyes: both are given.
    [eyes, *_] = _results(shell, "NCT00369486", "--outcomes")
    assert (eyes["value"], eyes["unit"], eyes["denominator_unit"]) == ("5", "eyes", "Participants")
    assert (eyes["participants"], eyes["units_analyzed"]) == ("38", ["38 Eyes"])


def test_categories_missing_groups_and_missing_outcomes_are_told_apart(
    library: Library, posted: Registry, shell: Any
) -> None:
    success, partial, _ = _results(shell, "NCT00010374", "--outcomes")
    assert (success["value"], partial["value"]) == ("52", "1") and success["category"] != partial["category"]
    reached, nobody = _results(shell, "NCT00049127", "--outcomes")
    assert (reached["lower"], reached["upper"]) == ("1.7", "NA") and "was not reached" in reached["notes"][0]
    assert (nobody["kind"], nobody["value"], nobody["participants"]) == ("no_data", None, "0")
    [without, _] = _results(shell, "NCT00031551", "--outcomes")
    assert without["kind"] == "no_data" and "terminated before any data collected" in without["notes"][0]
    [later] = _results(shell, "NCT01272037", "--outcomes")
    assert (later["kind"], later["notes"], later["group"]) == ("not_posted", ["anticipated 2026-12"], [])


def test_analyses_keep_their_groups_sides_and_margin(
    library: Library, posted: Registry, shell: Any, tmp_path: Path
) -> None:
    one_sided = _results(shell, "NCT00045435", "--outcomes")[-1]
    assert (one_sided["lower"], one_sided["upper"], one_sided["dispersion"]) == (None, "69", "95% ONE_SIDED CI")
    assert one_sided["group"] == ["OG000"] and one_sided["notes"][0].endswith("survival was <35%.")
    three = _results(shell, "NCT00369486", "--outcome", "2")[-1]
    assert (three["group"], three["value"]) == (["OG000", "OG001", "OG002"], "1.2")
    code, out, err = shell("trials", "NCT00289731", "--outcomes")
    noninferior = _rows(out)[-1]
    assert noninferior["test"] == "NON_INFERIORITY"
    # A table shows the start of every note, so the margin does not go with the end of a long one.
    assert "|test: Non-inferiority was defined" in noninferior["notes"] and "characters)" in noninferior["notes"]
    assert any("cut after 150 characters" in line and "--outcome, -o FILE" in line for line in err)
    for whole in (("--outcomes", "--fields", "+notes"), ("--outcome", "1"), ("--outcomes", "-o", str(tmp_path / "x"))):
        _, out, err = shell("trials", "NCT00289731", *whole)
        out = (tmp_path / "x").read_text(encoding="utf-8").splitlines() if "-o" in whole else out
        assert _rows(out)[-1]["notes"].endswith("being - 10%.") and not any("cut after" in line for line in err)


def test_outcomes_are_chosen_by_number_or_title(library: Library, posted: Registry, shell: Any) -> None:
    assert {row["outcome"] for row in _results(shell, "NCT01206062", "--outcome", "2")} == {2}
    assert {row["title"] for row in _results(shell, "NCT01206062", "--outcome", "RENAL disease")} == {
        "Participants Who Developed End Stage Renal Disease"
    }
    code, out, err = shell("trials", "NCT01206062", "--outcome", "2,99")
    assert code == 0 and {row["outcome"] for row in _rows(out)} == {"2"}
    assert any("have no outcome with these numbers: NCT01206062 99" in line for line in err)
    # The title of a class finds its outcome too.
    assert _results(shell, "NCT00127608", "--outcome", "swab")
    code, out, err = shell("trials", "NCT01206062", "NCT00127608", "--outcome", "log10|dementia", "--format", "jsonl")
    assert (code, out) == (0, [])
    assert any("NCT01206062 (has 2), NCT00127608 (has 1)" in line and "--outcomes lists" in line for line in err)
    assert any("only in description" in line and "NCT00127608 1" in line for line in err)


def test_a_long_table_of_outcomes_names_what_it_leaves_out(
    library: Library, posted: Registry, shell: Any, tmp_path: Path
) -> None:
    posted.studies = copy.deepcopy(posted.studies)
    outcomes = posted.studies[0]["resultsSection"]["outcomeMeasuresModule"]["outcomeMeasures"]
    outcomes[1]["classes"] *= 40
    code, out, err = shell("trials", "NCT01206062", "--outcomes", "-q")
    assert code == 0 and [line.split("\t")[5] for line in out] == ["result", "result", "analysis", "left_out"]
    assert "80 rows" in out[-1]
    assert any("1 outcomes of 1 trials, with 80 rows, were left out" in line and "--outcome ." in line for line in err)
    for whole in (("--outcome", "."), ("--outcomes", "--format", "jsonl")):
        assert len([line for line in shell("trials", "NCT01206062", *whole)[1] if "NCT01206062" in line]) == 83
    # With more left out than rows fit, no trial goes without a word, not even one that comes last.
    outcomes += [copy.deepcopy(outcomes[1]) for _ in range(70)]
    code, out, err = shell("trials", "NCT01206062", "NCT00127608", "NCT00289731", "--outcomes")
    rows = _rows(out)
    assert {row["nct"] for row in rows} == {"NCT01206062", "NCT00127608", "NCT00289731"}
    [left] = [row for row in rows if (row["nct"], row["kind"]) == ("NCT01206062", "left_out")]
    assert left["notes"] == "71 outcomes (0 PRIMARY), 5680 rows" and not left["title"]
    del outcomes[2:]
    kept = tmp_path / "outcomes.tsv"
    shell("trials", "NCT01206062", "--outcomes", "-o", str(kept))
    assert len(kept.read_text(encoding="utf-8").splitlines()) == 84


def test_trials_without_posted_outcomes_are_named(library: Library, posted: Registry, shell: Any) -> None:
    empty, without = map(_nct, posted.studies[-2:])
    code, out, err = shell("trials", empty, without, "NCT99999999", "--outcomes")
    assert code == 3 and len(out) == 1
    assert any("posted results without outcomes" in line and empty in line for line in err)
    assert any("no posted results" in line and without in line for line in err)
    posted.studies = posted.studies[:1]
    posted.status = 503
    code, out, err = shell("trials", "NCT01206062", "--outcomes")
    assert (code, out) == (3, []) and "ClinicalTrials.gov failed (HTTP 503)" in err[-1]


def test_the_help_of_trials_begins_with_what_it_can_give(shell: Any) -> None:
    first = "\n".join(shell("trials", "-h")[1]).partition("positional arguments")[0]
    examples = re.findall(r"^  pubmed-search .+", first, re.MULTILINE)
    parsed = [build_parser("0").parse_args(shlex.split(line, comments=True)[1:]) for line in examples]
    assert "primary_outcomes" in parsed[0].fields and set(parsed[0].fields.split(",")) <= {*TRIAL_FIELDS}
    assert any(args.adverse for args in parsed) and any(args.papers for args in parsed)
    assert any(args.outcomes for args in parsed)
    assert any(args.condition for args in parsed)


def test_unknown_and_earlier_numbers_are_named(
    library: Library,
    registry: Registry,
    shell: Any,
) -> None:
    table = "pmid\tregistry\n1\tISRCTN1|NCT00001691\n2\t\n3\tNCT99999999?\n"
    code, out, err = shell("trials", "-", "--format", "jsonl", stdin=table)
    assert code == 3
    assert [json.loads(line)["nct"] for line in out] == ["NCT00019435"]
    said = "\n".join(err)
    assert "no record of 1: NCT99999999" in said
    assert "NCT00001691 is now NCT00019435" in said
    assert "1 numbers stand only in a title or abstract" in said and "reported: NCT99999999" in said
    assert "1 input rows without a registration number" in said


def _many(registry: Registry, count: int) -> None:
    """The registry with *count* trials, two on a page."""
    registry.studies = []
    for number in range(count):
        study = copy.deepcopy(STUDIES[0])
        study["protocolSection"]["identificationModule"]["nctId"] = f"NCT{number:08d}"
        registry.studies.append(study)


@pytest.mark.paced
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
        (("trials", "12345"), "not a trial registration number, and no file has that name"),
        (("trials", "NL53205.042.15"), "file number of the Dutch ethics committees"),
        (("trials", "NCT04959253", "--background"), "--background goes with --papers"),
        (("trials", "NCT04959253", "--papers", "--adverse"), "--papers and --adverse are two tables"),
        (("trials", "--condition", "x", "--adverse"), "--results yes --all --fields nct -o nct.tsv"),
        (("trials", "NCT04959253", "--outcome", "x", "--event", "y"), "--adverse and --outcomes are two tables"),
        (("trials", "--condition", "x", "--outcomes"), "--results yes --all --fields nct -o nct.tsv"),
        (("trials", "NCT04959253", "--outcome", "("), "--outcome '(' is not a regular expression"),
        (("trials", "NCT04959253", "--event", "("), "--event '(' is not a regular expression"),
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
        *("trials", "NCT04959253", "NCT05733546", "NCT03429075", "NCT00019435", "NCT06957704"),
        *("--papers", "--background"),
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
    assert 'Europe PMC also searches full texts: "NCT00019435"' in err[-1]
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
    papers.records["88"] |= {
        "databank_entries": ["ClinicalTrials.gov NCT04959253"],
        "coi_statement": "Paid for NCT03429075.",
    }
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
    code, out, err = shell("trials", "NCT03429075", "--papers", "--background")
    assert code == 0
    roles = {row["pmid"]: row["role"] for row in _rows(out) if row["link"] == "registry:BACKGROUND"}
    assert roles == {"5": "trial_report", "6": "protocol?", "7": "before_start", "8": "trial_report"}
    assert any("may be older than the trial" in line and line.endswith("8 (NCT03429075)") for line in err)


def test_a_registry_extraction_has_every_design_column(papers: Library, registry: Registry, shell: Any) -> None:
    registry.studies = [copy.deepcopy(TOPS["study"])]
    design = registry.studies[0]["protocolSection"]["designModule"]["designInfo"]
    design["maskingInfo"] = {"masking": "DOUBLE", "whoMasked": ["PARTICIPANT", "OUTCOMES_ASSESSOR"]}
    code, out, _ = shell("trials", "NCT02901626", "--fields", "all", "--format", "jsonl")
    assert code == 0
    row = json.loads(out[0])
    assert row["arms"] == [
        "EXPERIMENTAL: Arabin Cervical Pessary [Device: Arabin Cervical Pessary]",
        "NO_INTERVENTION: No Pessary",
    ]
    assert row["arm_descriptions"][0].startswith("Arabin Cervical Pessary: Arabin pessary. Participants will")
    assert row["intervention_descriptions"][0].startswith("Arabin Cervical Pessary: The Arabin cervical pessary is")
    assert row["masking"] == "DOUBLE [PARTICIPANT, OUTCOMES_ASSESSOR]"
    assert row["intervention_model"] == "PARALLEL"
    assert (row["start_date"], row["start_date_type"]) == ("2017-02-14", "ACTUAL")
    assert (row["primary_completion_date"], row["primary_completion_date_type"]) == ("2022-04-02", "ACTUAL")
    assert row["submitted_date"] == "2016-09-12"
    assert row["keywords"] == ["Short cervix", "Preterm delivery", "Singletons", "Pregnancy", "Pessary"]
    assert {"Keyword", "StudyFirstSubmitDate"} <= set(registry.asked[0]["fields"].split(","))
    assert (row["registered_date"], row["results_date"]) == ("2016-09-15", "2023-06-22")
    assert row["countries"] == ["United States"]
    assert row["secondary_ids"] == ["NIH: UG1HD087230", "NIH: UG1HD027915"]
    asked = registry.asked[0]["fields"].split(",")
    assert {"ArmGroupDescription", "DesignWhoMasked", "LocationCountry", "SecondaryId", "StudyFirstPostDate"} <= {
        *asked
    }


def test_a_result_paper_is_found_in_pubmed_when_the_sponsor_entered_none(
    papers: Library, registry: Registry, shell: Any
) -> None:
    registry.studies = [TOPS["study"], *STUDIES]
    code, out, err = shell("trials", "NCT02901626", "NCT03429075", "NCT05733546", "NCT04959253")
    assert code == 0, err
    rows = {row["nct"]: row for row in _rows(out)}
    # Not the paper that calls itself an analysis of associations and is not typed as a trial.
    assert rows["NCT02901626"]["result_pmids"] == "37490086"
    assert rows["NCT02901626"]["result_sources"] == "37490086:pubmed"
    assert rows["NCT03429075"]["result_sources"].split("|")[0] == "33852780:registry+pubmed"
    # A chemistry paper lists the number of the first, and a protocol the number of the second.
    assert rows["NCT05733546"]["result_pmids"] == "" == rows["NCT04959253"]["result_pmids"]
    assert "2 without a result paper" in err[-1] and "does not mean that none is published" in err[-1]
    # One search for all, and none when no column needs it.
    assert len([query for query in papers.queries if "[si]" in query]) == 1
    papers.queries.clear()
    assert shell("trials", "NCT02901626", "--fields", "nct,title")[0] == 0
    assert not papers.queries


def test_results_that_were_not_looked_up_in_pubmed_are_not_an_empty_list(
    papers: Library, registry: Registry, shell: Any
) -> None:
    papers.broken.add("PubMed search")
    code, out, err = shell("trials", "NCT03429075", "NCT00019435")
    assert code == 3
    assert [row["result_sources"] for row in _rows(out)] == [
        "33852780:registry+pubmed|pubmed incomplete",
        "pubmed incomplete",
    ]
    assert any("PubMed did not answer for all papers of 2 trials" in line for line in err)


def test_a_paper_that_may_not_report_the_trial_is_marked(papers: Library, registry: Registry, shell: Any) -> None:
    # From the abstract of PMID 33050934; NCT02901626 ran from 2017-02 to 2022-04.
    design = "This article reports the design and objectives of the phase 3 study. NCT02901626 is an ongoing trial."
    for pmid, year, abstract, listed in (
        ("5", 2019, "Baseline values. NCT02901626.", []),
        (
            "6",
            2023,
            "Extension of an earlier trial (NCT02901626).",
            [f"ClinicalTrials.gov NCT0000000{n}" for n in "12"],
        ),
        ("7", 2023, design, ["ClinicalTrials.gov NCT02901626"]),
        ("8", 2023, "Patients will be randomized 1:1. NCT02901626.", []),
    ):
        papers.add(pmid, "Pessary for short cervix: a randomized trial", "Randomized Controlled Trial", year=year)
        papers.records[pmid] |= {"abstract": abstract, "databank_entries": listed}
    study = copy.deepcopy(TOPS["study"])
    study["protocolSection"]["referencesModule"]["references"] = [
        {"pmid": "8", "type": "RESULT", "citation": "A. T. JAMA. 2023 Jul 25;330:340."},
        {"pmid": "9", "type": "RESULT", "citation": "A. T. JAMA. 2020 Jul 25;330:340."},
    ]
    registry.studies = [study]
    asked = ("trials", "NCT02901626", "--fields", "result_sources")
    _, out, err = shell(*asked)
    assert out[1].split("|") == [
        "8:registry:protocol",
        "9:registry:not_in_pubmed:before_completion",
        "5:pubmed:before_completion",
        "6:pubmed:3_trials",
        "37490086:pubmed",
    ]
    assert not any("only result papers that may not" in line for line in err)
    del papers.records["37490086"]
    err = shell(*asked)[2]
    assert any("1 have only result papers that may not report" in line and "NCT02901626" in line for line in err)


def test_background_references_are_counted_and_left_out(papers: Library, registry: Registry, shell: Any) -> None:
    study = copy.deepcopy(TOPS["study"])
    references = study["protocolSection"]["referencesModule"]["references"]
    # The trial's own report, entered as background.
    references.append({"pmid": "37490086", "type": "BACKGROUND", "citation": "Hoffman MK. JAMA. 2023 Jul 25;330:340."})
    references.append({"pmid": "9", "type": "BACKGROUND", "citation": "A. T. JAMA. 2024 Jul 25;330:340."})
    alone = copy.deepcopy(STUDIES[1])
    alone["protocolSection"]["identificationModule"]["nctId"] = "NCT00000009"
    alone["protocolSection"]["referencesModule"] = {"references": references[:1]}
    registry.studies = [study, alone]
    code, out, err = shell("trials", "NCT02901626", "NCT00000009", "--papers")
    assert code == 0
    assert [(row["nct"][-2:], row["pmid"], row["link"]) for row in _rows(out)] == [
        ("26", "37490086", "registry:DERIVED|pubmed:databank|pubmed:abstract|registry:BACKGROUND"),
        ("26", "42181103", "registry:DERIVED|pubmed:databank|pubmed:abstract"),
        ("09", "", "background_only"),
    ]
    assert any(
        "4 references of 2 trials" in line and "1 of them not shown to be older" in line and "--background" in line
        for line in err
    )


def test_a_number_of_another_registry_gives_its_papers_and_the_address_of_its_record(
    papers: Library, registry: Registry, shell: Any
) -> None:
    code, out, err = shell("trials", "jrcts042180102", "--papers")
    assert code == 0 and not registry.asked
    assert [(row["nct"], row["pmid"], row["link"], row["registrations"]) for row in _rows(out)] == [
        ("jRCTs042180102", "35589684", "pubmed:abstract", "1")
    ]
    assert any("https://jrct.mhlw.go.jp/en-latest-detail/jRCTs042180102" in line for line in err)

    registry.studies = [TOPS["study"]]
    code, out, err = shell("trials", "NCT02901626", "jRCTs042180102", "--fields", "nct,status,url")
    assert code == 3 and "INCOMPLETE: 1 of 2 trials" in err[-1]
    assert _rows(out)[1] == {
        "nct": "jRCTs042180102",
        "status": "",
        "url": "https://jrct.mhlw.go.jp/en-latest-detail/jRCTs042180102",
    }


def test_a_number_is_found_in_every_form_pubmed_holds(papers: Library, registry: Registry, shell: Any) -> None:
    trial = "Drug for coma: a randomized controlled trial."
    for pmid, abstract, listed in (
        ("33743237", "Registered with the Netherlands Trial Register, NTR 2224/NL2107.", ["NTR NTR 2224"]),
        ("41570882", "Clinicaltrialsregister.eu; EUCTR2018-000005-23-NL.", []),
        ("41348454", "Clinical Trials Register ACTRN12624000655549p; https://", ["ANZCTR ACTRN12624000655549p"]),
        ("40313942", "", ["JPRN JPRN-UMIN000003984"]),
        ("26604914", "ClinicalTrials.gov NCT 02901626.", []),
        ("24994790", "www.clinicaltrialsregister.eu/ctr-search/trial/2008-000793-20/NL.", []),
    ):
        papers.add(pmid, trial, "Randomized Controlled Trial", year=2024)
        papers.records[pmid] |= {"abstract": abstract, "databank_entries": listed}
    registry.studies = [TOPS["study"]]
    asked = (
        "NTR 2224",
        "EUCTR2018-000005-23-NL",
        "ACTRN12624000655549p",
        "JPRN-UMIN000003984",
        "NCT02901626",
        "2008-000793-20",
    )
    _, out, _ = shell("trials", *asked, "--papers")
    rows = {row["pmid"]: row for row in _rows(out)}
    ties = {pmid: (rows[pmid]["nct"], rows[pmid]["link"]) for pmid in rows if pmid not in {"37490086", "42181103"}}
    assert ties == {
        "33743237": ("NTR2224", "pubmed:databank|pubmed:abstract"),
        "41570882": ("2018-000005-23", "pubmed:abstract"),
        "41348454": ("ACTRN12624000655549", "pubmed:databank|pubmed:abstract"),
        "40313942": ("UMIN000003984", "pubmed:databank"),
        "26604914": ("NCT02901626", "pubmed:abstract"),
        "24994790": ("2008-000793-20", "pubmed:abstract"),
    }
    # One Dutch trial, under its old and its new number.
    assert rows["33743237"]["registrations"] == "1"
    _, out, _ = shell("trials", *asked, "--fields", "nct,result_pmids")
    assert [row["result_pmids"].split("|")[0] for row in _rows(out)][:4] == [
        *("33743237", "41570882", "41348454", "40313942")
    ]


def test_the_papers_of_a_trial_say_which_preprints_have_no_linked_version(
    papers: Library, registry: Registry, shell: Any
) -> None:
    papers.add("6", "Drug for coma: a randomized trial", "Randomized Controlled Trial", "Preprint")
    papers.records["6"]["abstract"] = "Registered in the Dutch trial register as NL63."
    asked = ("trials", "NL63", "--papers")
    said = "| 1 preprints without a later version linked in PubMed, which does not mean that none is published: 6 ("
    assert said in " ".join(shell(*asked)[2])
    # Only where the column that is silent about it is written, and only when there is one.
    assert "preprints" not in " ".join(shell(*asked, "--fields", "title")[2])
    papers.records["6"]["comments_corrections"] = [{"ref_type": "UpdateIn", "pmid": "9"}]
    assert "preprints" not in " ".join(shell(*asked)[2])


def test_a_short_number_needs_a_word_about_registration(papers: Library, registry: Registry, shell: Any) -> None:
    papers.add("5", "Human coronavirus NL63 in children: a randomized trial", "Randomized Controlled Trial")
    papers.add("6", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["6"]["abstract"] = "Registered in the Dutch trial register as NL63."
    code, out, err = shell("trials", "NL63", "--papers")
    assert code == 0 and [row["pmid"] for row in _rows(out)] == ["6"]
    assert any(line.startswith("pubmed-search: NL63: NL or NTR") for line in err)


def test_a_number_is_found_by_its_digits_and_the_name_of_its_registry(
    papers: Library, registry: Registry, shell: Any
) -> None:
    # Abstracts of PMIDs 30102174, 25469309, 40240063, 43161361, 36660051, 41746943, 32785552, 43200335, 38047054.
    written = {
        "ISRCTN01027104": "This study is registered with ISRCTN, number 01027104. 221 patients",
        "UMIN000009992": "in unnecessary CAGs. UMIN ID: 000009992.",
        "UMIN000016894": "is not strongly recommended. UMIN-CTR000016894.",
        "jRCTs051180164": "Japan Registry of Clinical Trials (jRCT s051180164).",
        "jRCTs031200128": "registered in the jRCT database (jRCT031200128). The",
        "jRCTa030220741": "cancer patients (jRCTa030220741; URL: https://jrct.mhlw.go.jp).",
        "RBR-2hd6sm": "Trial registration : RBR 2hd6sm on November",
        "IRCT20220803055605N1": "designs is warranted. IRCT20220803055605 N1. Registration",
        "CTRI/2021/07/034751": "breast cancer patients (CTRI no: 2021/07/034751). Three groups",
        # PMIDs 35977775, 33970256, 38064218, 25099545, 34775221, 27009620, 42028335, 38361839.
        "ACTRN12621000680864": "TRIAL REGISTRATION: ANZCTR12621000680864.",
        "ACTRN12618001759280": "TRIAL REGISTRATION: anzctr.org.au Identifier: ANZCTR12618001759280.",
        "ACTRN12620000729921": "Identifier: ANZCTRN12620000729921.",
        "ACTRN12612000906853": "This trial was registered at www.anzctr.org.au as 12612000906853.",
        "UMIN000007651": "(http://www.umin.ac.jp; registration number ID 000007651).",
        "UMINC000000137": "URL: http://www.umin.ac.jp/ctr/index.htm. Unique identifier: C000000137.",
        "ChiCTR2200056954": "Trial Registration: Chinese Clinical Trial Registry: 2200056954.",
        "CTRI/2021/07/035182": "in the CTRI (Clinical Trials Registry India, Number: CTRI-2021-07-035182).",
    }
    for pmid, abstract in enumerate(written.values(), start=11):
        papers.add(str(pmid), "Drug for coma: a randomized trial", "Randomized Controlled Trial")
        papers.records[str(pmid)]["abstract"] = abstract
    # The same digits without the registry, and as the number of another one.
    for pmid, abstract in (("30", "Grant 01027104, 2 patients."), ("31", "ClinicalTrials.gov, NCT 01027104.")):
        papers.add(pmid, "Drug for coma: a randomized trial", "Randomized Controlled Trial")
        papers.records[pmid]["abstract"] = abstract
    code, out, err = shell("trials", *written, "--papers")
    assert code == 0, err
    found = [(row["nct"], row["pmid"], row["link"]) for row in _rows(out)]
    assert found == [(number, str(pmid), "pubmed:abstract") for pmid, number in enumerate(written, start=11)]
    assert any("1 papers have the digits" in line and "not counted: 30 (ISRCTN01027104)" in line for line in err)


def test_the_dutch_register_and_older_australian_numbers_find_their_papers(
    papers: Library, registry: Registry, shell: Any
) -> None:
    # PMIDs 31701267, 26511879, 26666295, 32222762, 30963779 and 19775469.
    for pmid, abstract in {
        "11": "TRIAL REGISTRATION: NTR - Dutch Trial Register number: 5589.",
        "12": "http://www.trialregister.nl/trialreg/admin/rctview.asp?TC=2018 .",
        "13": "Dutch trial registry: TC5262. Trial registration date",
        "14": "were obtained under Netherlands Trial Registry number 1979 and 1298.",
        "15": "Netherlands Trial Register number 8610.",
        "16": "Australian Clinical Trials Registry; number: ACTRN012606000274572.",
    }.items():
        papers.add(pmid, "Drug for coma: a randomized trial", "Randomized Controlled Trial")
        papers.records[pmid]["abstract"] = abstract
    asked = (
        "NTR5589",
        "NTR2018",
        "NTR5262",
        "NTR1979",
        "ACTRN012606000274572",
        "NTR1298",
        "NTR8610",
        "NL5589",
        "NL8610",
    )
    code, out, err = shell("trials", *asked, "--papers")
    assert code == 0
    assert {row["nct"]: row["pmid"] for row in _rows(out)} == {
        "NTR5589": "11",
        "NTR2018": "12",
        "NTR5262": "13",
        "NTR1979": "14",
        "ACTRN12606000274572": "16",
        "NTR1298": "",
        "NTR8610": "",
        "NL5589": "",
        "NL8610": "",
    }
    # What cannot be read is named, also in a paper that names another trial asked for.
    told = next(line for line in err if "have the digits of a number asked for" in line)
    assert (
        all(pair in told for pair in ("11 (NL5589)", "14 (NTR1298)", "15 (NTR8610)", "15 (NL8610)"))
        and "3 papers" in told
    )


def test_digits_without_their_registry_are_told_in_the_table_of_trials(
    papers: Library, registry: Registry, shell: Any
) -> None:
    registry.studies = [TOPS["study"]]
    papers.add("5", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["5"]["abstract"] = "Study 02901626."
    papers.add("6", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["6"]["abstract"] = "Registered at clinicaltrials.gov as 02901626."
    code, out, err = shell("trials", "NCT02901626", "--fields", "nct,result_pmids")
    assert code == 0 and "6" in _rows(out)[0]["result_pmids"].split("|")
    assert any("not counted: 5 (NCT02901626)" in line for line in err)


@pytest.mark.parametrize(
    ("number", "digits"),
    [
        ("NCT02901626", "02901626"),
        ("jRCTs031200128", "031200128"),
        ("UMIN000009992", "000009992"),
        ("ISRCTN01027104", "01027104"),
        ("ACTRN12620000729921", "12620000729921"),
        ("ChiCTR2200056954", "2200056954"),
        ("DRKS00030614", "00030614"),
        ("PACTR202205775486864", "202205775486864"),
        ("TCTR20231106004", "20231106004"),
        ("KCT0009790", "0009790"),
    ],
)
def test_letters_that_are_read_with_the_digits_are_searched_with_them(number: str, digits: str) -> None:
    # PubMed holds "ANZCTR12621000680864" as one word, which a search for the digits does not find.
    parsed = parse_trial_number(number)
    assert parsed is not None
    registry = next(entry for entry in _REGISTRIES if entry.name == parsed.registry)
    searched = {form.text for form in spellings(number)}
    for letters in registry.joined:
        text = f"{registry.names[0]} {letters}{digits}"
        assert trial_numbers(text) == {parsed}, text
        assert f"{letters}{digits}" in searched


def test_the_digits_and_not_the_spelling_make_two_numbers_one(papers: Library, registry: Registry, shell: Any) -> None:
    papers.add("5", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["5"]["abstract"] = "ChiCTR-TRC-10001234, ChiCTR 10001234."
    code, out, _ = shell("trials", "ChiCTR-TRC-10001234", "ChiCTR10001234", "--papers")
    assert code == 0
    assert [(row["nct"], row["pmid"], row["registrations"]) for row in _rows(out)] == [
        ("ChiCTR-TRC-10001234", "5", "1")
    ]


def test_a_dutch_number_is_not_looked_for_in_addresses(papers: Library, registry: Registry, shell: Any) -> None:
    papers.add("5", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["5"]["affiliations"] = ["Arnhem, NL-6803, The Netherlands"]
    # PMIDs 21881160 and 36076265: a pedometer.
    papers.add("6", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["6"]["abstract"] = "wore a sealed NL-6803 pedometer. Steps registered by the NL-6803 pedometers"
    papers.add("7", "Drug for coma: a randomized trial", "Randomized Controlled Trial")
    papers.records["7"]["abstract"] = "analysis of the DHOPE-PRO trial (NL6803) included"
    code, out, _ = shell("trials", "NL6803", "--papers")
    assert code == 0 and [row["pmid"] for row in _rows(out)] == ["7"]
    assert not any("[all]" in query for query in papers.queries)


def test_the_columns_that_tie_a_paper_to_its_trial_can_be_named(
    papers: Library, registry: Registry, shell: Any
) -> None:
    asked = ("trials", "NCT03429075", "--papers", "--fields")
    plain = shell(*asked, "title,year")
    assert plain[1][0] == "nct\tpmid\tlink\trole\tregistrations\tprimary_completion\ttitle\tyear"
    # They stand first whether they are named or not, so the output does not change.
    for fields in ("nct,pmid,title,year", "title,links,year,role"):
        assert shell(*asked, fields)[:2] == plain[:2]
    assert shell(*asked, "pmid")[1][0].split("\t") == plain[1][0].split("\t")[:6]
    default = shell(*asked[:-1])[1][0]
    assert shell(*asked, "+pmid")[1][0] == default and shell(*asked, "+doi")[1][0] == f"{default}\tdoi"
    assert "unknown field jurnal (closest: journal)" in shell(*asked, "pmid,jurnal")[2][0]


def test_the_sponsors_number_and_the_acronym_are_columns(library: Library, registry: Registry, shell: Any) -> None:
    study = copy.deepcopy(TOPS["study"])
    study["protocolSection"]["identificationModule"] |= {"orgStudyIdInfo": {"id": "CR103517"}, "acronym": "CREDENCE"}
    registry.studies = [study, STUDIES[0]]
    fields = ("--fields", "nct,org_study_id,acronym")
    code, out, _ = shell("trials", "NCT02901626", _nct(STUDIES[0]), "jRCT1080220001", *fields)
    assert code == 3
    assert out[1:] == ["NCT02901626\tCR103517\tCREDENCE", f"{_nct(STUDIES[0])}\t\t", "jRCT1080220001\t\t"]
    assert {"OrgStudyId", "Acronym"} <= set(registry.asked[0]["fields"].split(","))
    # Only on request, and behind the others when all are asked for.
    header = shell("trials", "NCT02901626")[1][0].split("\t")
    assert not {"org_study_id", "acronym"} & {*header}
    assert "\turl\torg_study_id\tacronym" in shell("trials", "NCT02901626", "--fields", "all")[1][0]


def test_a_refused_number_is_shown_with_all_that_was_given(library: Library, registry: Registry, shell: Any) -> None:
    code, out, _ = shell("trials", "EU-CT 2023-505254-17-00, NTR 2224", "--papers", "--fields", "title")
    assert code == 0 and [row["nct"] for row in _rows(out)] == ["2023-505254-17-00", "NTR2224"]
    code, _, err = shell("trials", "study 2023-505254-17-00")
    assert code == 2 and "argument 'study 2023-505254-17-00': 'study' is not a trial registration number" in err[0]


def test_what_the_sponsor_entered_as_results_is_read_in_pubmed(papers: Library, registry: Registry, shell: Any) -> None:
    # As for NCT04813094, NCT00329784 and NCT03679676: a guideline, an editorial and a design paper without the number.
    for pmid, title, kind, abstract in (
        ("5", "Guidelines for the management of preterm birth", "Practice Guideline", ""),
        ("6", "Pessaries: time to stop", "Editorial", ""),
        ("7", "Pessary for short cervix: design, rationale, and method of a trial", "Randomized Controlled Trial", ""),
        ("8", "Another pessary trial", "Randomized Controlled Trial", "NCT00000001."),
        ("9", "Pessary for short cervix", "Randomized Controlled Trial", ""),
    ):
        papers.add(pmid, title, kind, year=2024)
        papers.records[pmid]["abstract"] = abstract
    study = copy.deepcopy(TOPS["study"])
    study["protocolSection"]["referencesModule"]["references"] = [
        {"pmid": pmid, "type": "RESULT", "citation": "A. T. JAMA. 2024 Jul 25;330:340."} for pmid in "56789"
    ]
    registry.studies = [study]
    del papers.records["37490086"], papers.records["9"]
    code, out, err = shell("trials", "NCT02901626", "--fields", "result_sources")
    assert code == 0 and out[1].split("|") == [
        "5:registry:review",
        "6:registry:comment",
        "7:registry:protocol",
        "8:registry:another_trial",
        "9:registry:not_in_pubmed",
    ]
    assert any("1 have only result papers that may not report" in line for line in err)


def test_a_second_registration_of_a_trial_is_not_another_trial(papers: Library, registry: Registry, shell: Any) -> None:
    # As ClinicalTrials.gov has it for NCT01712490.
    study = copy.deepcopy(TOPS["study"])
    study["protocolSection"]["identificationModule"]["secondaryIdInfos"] = [
        {"id": "2011-005450-60", "type": "EUDRACT_NUMBER"}
    ]
    registry.studies = [study]
    papers.add("5", "Drug for lymphoma: a randomized trial", "Randomized Controlled Trial", year=2024)
    papers.records["5"]["abstract"] = "EudraCT 2011-005450-60."
    table = "pmid\tregistry\n1\tNCT02901626|2011-005450-60\n2\tNCT02901626|2014-000001-10|PRJNA1\n"
    code, out, err = shell("trials", "-", "--fields", "nct,status,result_pmids", stdin=table)
    assert code == 0, err
    assert [(row["nct"], row["status"]) for row in _rows(out)] == [("NCT02901626", "TERMINATED")]
    assert _rows(out)[0]["result_pmids"] == "5|37490086"
    assert "1 of 1 trials" in err[-1]
    assert any("2011-005450-60 is NCT02901626" in line for line in err)
    assert any("passed over" in line and "2014-000001-10" in line for line in err)
    # A paper that names no other number keeps its trial, and so does an argument.
    code, out, _ = shell("trials", "-", "--fields", "nct", stdin=f"{table}3\t2014-000001-10\n")
    assert code == 3 and out == ["nct", "NCT02901626", "2014-000001-10"]


@pytest.mark.parametrize(
    ("given", "value", "address"),
    [
        ("JPRN-UMIN000022141", "UMIN000022141", "trialsearch.who.int/Trial2.aspx?TrialID=JPRN-UMIN000022141"),
        ("ISRCTN-14717755", "ISRCTN14717755", "www.isrctn.com/ISRCTN14717755"),
        ("actrn12622000567729", "ACTRN12622000567729", "www.anzctr.org.au/ACTRN12622000567729.aspx"),
        ("ChiCTR-TRC-10001234", "ChiCTR-TRC-10001234", "trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR-TRC-10001234"),
        ("ChiCTR-2000033524", "ChiCTR2000033524", "trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2000033524"),
        ("CTRI/2024/10/075712", "CTRI/2024/10/075712", "trialsearch.who.int/Trial2.aspx?TrialID=CTRI/2024/10/075712"),
        ("EUCTR2016-002463-33-DE", "2016-002463-33", "www.clinicaltrialsregister.eu/ctr-search/search?query=eudract_"),
        ("2022-502832-37", "2022-502832-37-00", "euclinicaltrials.eu/ctis-public/view/2022-502832-37-00"),
        ("DRKS00030614", "DRKS00030614", "drks.de/search/en/trial/DRKS00030614"),
        ("SLCTR/ 2018/002", "SLCTR/2018/002", "slctr.lk/trials/slctr-2018-002"),
        ("RBR-9D8Z6M", "RBR-9d8z6m", "ensaiosclinicos.gov.br/rg/RBR-9d8z6m"),
        ("NL-OMON52854", "NL-OMON52854", "onderzoekmetmensen.nl/en/trial/52854"),
        ("NTR 2224", "NTR2224", "onderzoekmetmensen.nl/en/search?trial_id=NTR2224"),
        ("EudraCT 2018-002510-13", "2018-002510-13", "www.clinicaltrialsregister.eu/ctr-search/search?query=eudract_"),
        ("ACTRN12624000655549p", "ACTRN12624000655549", "www.anzctr.org.au/ACTRN12624000655549.aspx"),
        ("NTR6373", "NTR6373", "onderzoekmetmensen.nl/en/search?trial_id=NTR6373"),
        ("IRCT20230212057393N3", "IRCT20230212057393N3", "trialsearch.who.int/"),
        ("PACTR202205775486864", "PACTR202205775486864", "trialsearch.who.int/"),
        ("TCTR-20231106004", "TCTR20231106004", "trialsearch.who.int/"),
        ("KCT0009790", "KCT0009790", "trialsearch.who.int/"),
        ("EU-CT 2023-505254-17-00", "2023-505254-17-00", "euclinicaltrials.eu/ctis-public/view/2023-505254-17-00"),
        ("EU CT ID: 2024-517196-20-00", "2024-517196-20-00", "euclinicaltrials.eu/ctis-public/view/2024-517196-20-00"),
        ("EudraCT ID: EUCTR2020-005045-17-NL", "2020-005045-17", "www.clinicaltrialsregister.eu/"),
        ("CTIS, EU Trial number: 2023-507348-35-00", "2023-507348-35-00", "euclinicaltrials.eu/ctis-public/view/2023-"),
        ("jRCTs2051190027", "jRCT2051190027", "jrct.mhlw.go.jp/en-latest-detail/jRCT2051190027"),
        ("jRCTa030220741", "jRCTa030220741", "jrct.mhlw.go.jp/en-latest-detail/jRCTa030220741"),
        ("jRCT031200128", "jRCTs031200128", "jrct.mhlw.go.jp/en-latest-detail/jRCTs031200128"),
        ("UMIN-CTR C000000233", "UMINC000000233", "trialsearch.who.int/Trial2.aspx?TrialID=JPRN-C000000233"),
        ("RBR - 87ndrv", "RBR-87ndrv", "ensaiosclinicos.gov.br/rg/RBR-87ndrv"),
        # PMIDs 38361839, 36703681 and 29609704.
        ("CTRI-2021-07-035182", "CTRI/2021/07/035182", "trialsearch.who.int/Trial2.aspx?TrialID=CTRI/2021/07/035182"),
        ("CTRI/2020/ 03/024296", "CTRI/2020/03/024296", "trialsearch.who.int/Trial2.aspx?TrialID=CTRI/2020/03/024296"),
        ("CTRI/2016/07.007104", "CTRI/2016/07/007104", "trialsearch.who.int/Trial2.aspx?TrialID=CTRI/2016/07/007104"),
        ("12612000906853", "ACTRN12612000906853", "www.anzctr.org.au/ACTRN12612000906853.aspx"),
        ("ACTRN012606000274572", "ACTRN12606000274572", "www.anzctr.org.au/ACTRN12606000274572.aspx"),
        ("C000000166", "UMINC000000166", "trialsearch.who.int/Trial2.aspx?TrialID=JPRN-C000000166"),
    ],
)
def test_registration_numbers_are_read_as_authors_write_them(given: str, value: str, address: str) -> None:
    number = parse_trial_number(given)
    assert number is not None and number.value == value
    assert trial_address(value).startswith(f"https://{address}")
    assert value in {found.value for found in trial_numbers(f"registered (number {given}). On 3 May 2020")}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        # As PMIDs 33743237, 32621263, 41570882, 41348454, 40313942 and 26604914 have them.
        ("registered with the Netherlands Trial Register, NTR 2224/NL2107.", "NTR2224"),
        ("Netherlands Trial Register (NTR 2256), registered on 23-3-2010.", "NTR2256"),
        ("Clinicaltrialsregister.eu; EUCTR2018-000005-23-NL.", "2018-000005-23"),
        ("Clinical Trials Register ACTRN12624000655549p; https://", "ACTRN12624000655549"),
        ("JPRN-UMIN000003984", "UMIN000003984"),
        ("Netherlands Trial Register (NTR; 4302 ).", "NTR4302"),
        ("trial (CTRI/ 2013/08/003897)", "CTRI/2013/08/003897"),
        ("www.clinicaltrialsregister.eu/ctr-search/trial/2008-000793-20/NL.", "2008-000793-20"),
        ("NCT 01920867.", "NCT01920867"),
        ("Nederlands Trial Register (NTR): 2224.", "NTR2224"),
        ("EUDRA-CT-2014-001968-35", "2014-001968-35"),
        ("Netherlands trial register (NTR37) and Current Controlled Trials", "NTR37"),
        # PMIDs 32014119, 42199818, 30341665, 29659413, 36403020, 34910264, 32640132, 38769814, 33232472, 33765967.
        ("This trial is registered with ISRCTN, number 22944367.", "ISRCTN22944367"),
        ("(UMIN Clinical Trial Registry ID: 000038334).", "UMIN000038334"),
        ("Network (UMIN) Clinical Trials Registry as 000029630 on 20 June", "UMIN000029630"),
        ("arrest scene (UMIN-Clinical Trials Registry 000016506).", "UMIN000016506"),
        ("registry (TCTR) no. 20220101003.", "TCTR20220101003"),
        ("(DRKS No. 00012713), Date", "DRKS00012713"),
        ("(Funded by Maruho; JapicCTI number, 173740.).", "JapicCTI-173740"),
        ("In the present study (jRCT no. 061180025), a", "jRCTs061180025"),
        ("registered at http://www.isrctn.com as #49407852.", "ISRCTN49407852"),
        ("Trial NL7293 (old NTR ID: 7502)", "NTR7502"),
        # PMIDs 31701267, 22872770, 19765497, 24951468, 30081863, 26511879, 30367435, 29371262, 29344351 and 25608876: the
        # Dutch register by its name or address, and "TC" for the number.
        ("TRIAL REGISTRATION: NTR - Dutch Trial Register number: 5589.", "NTR5589"),
        ("Netherlands Trial Register registration no. 1295 (www.trialregister.nl/trialreg/index.asp).", "NTR1295"),
        ("Netherlands Trial Register (NTR), www.trialregister.nl, study no. TC 1365.", "NTR1365"),
        ("Dutch Trial Register identifier: NTR TC1563).", "NTR1563"),
        ("Dutch Trial Register ( NTR, TC = 6340 ). Retrospectively registered 14-04-2017.", "NTR6340"),
        ("http://www.trialregister.nl/trialreg/admin/rctview.asp?TC=2018 .", "NTR2018"),
        ("registered in The Netherlands National Trial Register (Trial Code 5860).", "NTR5860"),
        ("registered at The Netherlands Trial Registry (number 1530).", "NTR1530"),
        ("registered at www.trialregister.nl (No:5541)", "NTR5541"),
        ("The Netherlands National Trial Register (NTR). TRIAL NUMBER: 2160 .", "NTR2160"),
        # PMIDs 36550522, 33054780 and 41905472: the later sites use the later letters.
        ("Dutch trial register, trial 6998 (NTR 7188), https://www.trialregister.nl/trial/6998", "NL6998"),
        ("Netherlands Trial Register, 4888 , registered; https://www.trialregister.nl/trial/4888.", "NL4888"),
        ("is available at https://onderzoekmetmensen.nl/nl/trial/27884.", "NL-OMON27884"),
        # PMIDs 19775469, 21708057, 27561357 and 28409736.
        ("the Australian Clinical Trials Registry; number: ACTRN012606000274572.", "ACTRN12606000274572"),
        ("REGISTRY ANZCTR.ORG.AU IDENTIFIER: 012607000192482.", "ACTRN12607000192482"),
        ("Australian New Zealand Clinical Trial Registry ( ACTRNO12607000168459 ).", "ACTRN12607000168459"),
        ("(clinical trial registration no.: C000000166 [ www.umin.ac.jp/ctr/index.htm ])", "UMINC000000166"),
        # PMIDs 39996522, 29303905, 24175980, 36972114, 28935843, 34167763 and 25740807.
        ("The UMIN registration number for this study is 000033348.", "UMIN000033348"),
        ("University Hospital Medical Information Network in Japan 000014004.", "UMIN000014004"),
        ("in meat processing workers. 12613000087752.", "ACTRN12613000087752"),
        ("New Zealand Clinical Trials Registry ACTR 12620000409976; https:", "ACTRN12620000409976"),
        ("MabEase (clinicaltrials.gov Identifier: 01649856) examined", "NCT01649856"),
        ("Pan African Clinical Trials Registry, number 201807329096632.", "PACTR201807329096632"),
        ("Chinese Clinical Trial Registry (TRC-13003122).", "ChiCTR-TRC-13003122"),
    ],
)
def test_a_number_is_read_through_what_authors_put_around_it(text: str, value: str) -> None:
    assert value in {number.value for number in trial_numbers(text)}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        # PMIDs 24068763, 40148710, 27881103, 41869742, 23816755 and 34888735.
        ("NCT01 680 848", "NCT01680848"),
        ("NCT0 2,092,090", "NCT02092090"),
        ("NCT006 14445", "NCT00614445"),
        ("NCT05 140330", "NCT05140330"),
        ("NCT01\u200b238705", "NCT01238705"),
        ("NCT030.49995", "NCT03049995"),
    ],
)
def test_a_registration_number_in_pieces_is_one_number(text: str, value: str) -> None:
    assert {number.value for number in trial_numbers(f"ClinicalTrials.gov: {text}. On 3 May 2020")} == {value}
    parsed = parse_trial_number(text)
    assert parsed is not None and parsed.value == value


@pytest.mark.parametrize("text", ["NCT0264867, 3 May", "NCT0264 2019", "NCT009-3713.", "NCT01 680 8481"])
def test_a_mistyped_number_takes_no_digits_from_its_neighbours(text: str) -> None:
    assert trial_numbers(text) == set()


def test_digits_of_the_dutch_register_are_not_given_letters_they_may_not_have() -> None:
    def read(text: str) -> set[str]:
        return {number.value for number in trial_numbers(text)}

    # The later site's address says NL (PMIDs 36550522 and 33054780).
    assert read("Dutch trial register, trial 6998 (NTR 7188), https://www.trialregister.nl/trial/6998") == {
        *("NL6998", "NTR7188")
    }
    assert read("Netherlands Trial Register, 4888; https://www.trialregister.nl/trial/4888.") == {"NL4888"}
    assert read("http://www.trialregister.nl/NTR4576, registered") == {"NTR4576"}
    # Dates (PMIDs 27852283, 27957725 and 27836979), and numbers above the last with NTR (PMIDs 30963779 and 34476648).
    assert not read("Dutch Trial Register, www.trialregister.nl . Registered 16 August 2007")
    assert not read("Dutch Trial Register 26 January 2010. Trialregister.nl). TRIAL REGISTER DATE: 01 March 2011.")
    assert not read("Netherlands Trial Register 2012")
    assert not read("Netherlands Trial Register number 8610. Netherlands Trial Registry, Trial 7686 . Registered")


@pytest.mark.parametrize(
    ("entry", "value"),
    [
        # PMIDs 37269068, 38500445, 36892305, 39304079, 29773602, 26888208, 24951468, 25142189, 27009620, 24279841.
        ("ClinicalTrials.gov NCT 04315948", "NCT04315948"),
        ("ClinicalTrials.gov 05485948", "NCT05485948"),
        ("ISRCTN 13787486", "ISRCTN13787486"),
        ("ChiCTR 2100048935", "ChiCTR2100048935"),
        ("NTR 1880", "NTR1880"),
        ("NTR TC-4342", "NTR4342"),
        ("NTR NTRTC1563", "NTR1563"),
        ("ANZCTR ACTRN012605000095662", "ACTRN12605000095662"),
        ("JPRN C000000137", "UMINC000000137"),
        ("DRKS 00004708", "DRKS00004708"),
    ],
)
def test_an_entry_of_the_databank_list_is_read_with_the_name_of_its_databank(
    papers: Library, registry: Registry, shell: Any, entry: str, value: str
) -> None:
    study = copy.deepcopy(TOPS["study"])
    study["protocolSection"]["identificationModule"]["nctId"] = value
    registry.studies = [study]
    papers.add("5", "Drug for coma: a randomized trial", "Randomized Controlled Trial", year=2024)
    papers.records["5"]["databank_entries"] = [entry]
    code, out, _ = shell("trials", value, "--papers")
    assert code == 0
    row = next(row for row in _rows(out) if row["pmid"] == "5")
    assert (row["link"], row["role"], row["registrations"]) == ("pubmed:databank", "trial_report", "1")


def test_other_numbers_are_no_registration() -> None:
    assert not trial_numbers("PRJNA1289705, U1111-1255-2364, protocol NL63386.078.17, ISRCTN1, 10.34973/c7cr-0z09")
    # Receipt and application numbers, as PMIDs 26433717 and 29796913 give them.
    assert not trial_numbers("(UMIN-CTR) R000014000. CTRI: REF/2014/06/007146. RBR-binding, RBR domain 123")
    # As PMIDs 31092278, 35798526, 40602691, 38226890, 42553580 and 42134836 give them: numbers of a sponsor, of the
    # Chinese drug agency's registry, of a registry whose site is named, and of an ethics committee.
    assert not trial_numbers("Clinicaltrials.gov, 90075552, sponsored. The electrical function of 12345678 cells")
    assert not trial_numbers("randomized controlled trials with 12345678 patients")
    assert not trial_numbers("Chinese Clinical Trial Registry (CTR20230092; identifier: CTR202000268-01)")
    assert not trial_numbers("https://www.chictr.org.cn/searchprojEN.html, identifier [ITMCTR2025002518].")
    assert not trial_numbers("(Approval No.: PTR-JUST/IRB/2025/09/192404)")
    # Of nine digits without the letter, these would be jRCTa, jRCTb or jRCTc.
    assert parse_trial_number("jRCT030220741") is None
    # A coronavirus, a strain of HIV and a receptor.
    assert not trial_numbers("HCoV-NL63, NL-63, HIV-1 NL4-3 and NL4 - 3, and neurotensin receptor 1 (NTR1)")


@pytest.mark.parametrize(
    ("types", "title", "abstract", "role"),
    [
        (["Randomized Controlled Trial"], "Drug for delirium", "Post hoc analyses were exploratory.", "trial_report"),
        (["Randomized Controlled Trial"], "Drug and sleep: a post hoc analysis", "", "secondary_analysis?"),
        ([], "Drug and sleep", "This secondary analysis of a randomized trial.", "secondary_analysis?"),
        # As 33787831 and 32219386 have it; a report also names the pooled analysis among its methods.
        (
            ["Randomized Controlled Trial"],
            "Drug and sleep",
            "DESIGN, SETTING, AND PARTICIPANTS: Prespecified subgroup analysis of a phase 3 randomized clinical trial.",
            "secondary_analysis?",
        ),
        (
            ["Randomized Controlled Trial"],
            "Drug and sleep",
            "DESIGN: Randomised trial. METHODS: Pooled analysis of two trials gave the sample size.",
            "trial_report",
        ),
        (["Clinical Trial Protocol"], "Drug for delirium", "", "protocol"),
        (["Meta-Analysis"], "Drugs for delirium", "", "review"),
        ([], "Drug library", "", None),
        *(
            (["Clinical Trial, Phase III"], "A phase 3 trial to evaluate a drug.", abstract, "protocol?")
            for abstract in (
                "Here, we describe the design and objectives of SOURCE, a phase 3 OCS-sparing study.",
                "We describe the methods of the Intravenous Magnesium in Sickle Vaso-occlusive Crisis trial.",
                "Patients with metastatic disease will be randomized (1:1) to receive docetaxel.",
                "This phase III, open-label, two-arm study aims to recruit 812 patients.",
                # PMIDs 24456698 and 38044460.
                "DISCUSSION: Steps to Growing Up Healthy will provide important information about whether it works.",
                "DISCUSSION: The trial will provide evidence on the route of administration.",
                # PMIDs 36208720, 39610971, 34645704, 23171536, 28993286 and 33318079: a part with results that has none.
                "RESULTS: Expected 2023. CONCLUSION: The patients will be randomized.",
                "152 patients will be recruited. The sample size was calculated considering 90% power and a between-group "
                "difference of 1/2 MET.",
                "This study will assess the efficacy. RESULTS: Up to 1000 subjects may be enrolled. Clots will be collected.",
                "Outcome will be assessed, and costs will be evaluated. RESULTS: The methodology has been detailed.",
                "We will recruit 400 dyads of patients. RESULTS: Study procedures are ongoing.",
                "Patients will be randomized. ESTIMATED DATES FOR COMPLETING ACCRUAL AND PRESENTING RESULTS: The trial was "
                "launched in 2018.",
            )
        ),
        *(
            (["Clinical Trial, Phase III"], "Survival with a drug.", abstract, "trial_report")
            for abstract in (
                "Here we report the results of a protocol-specified interim analysis of overall survival.",
                "Efficacy of both strategies will be evaluated after longer follow-up.",
                "This paper describes a pharmacological conditioning design, optimized for effects of cortisol.",
                "Here we describe the design and main results of the trial.",
                # PMIDs 23608562 and 25326163.
                "CONCLUSION: The results of this study will help to inform policy.",
                "The dissemination of the results of this underpowered study will inform future reviews.",
                # PMIDs 39919447, 40961127, 40025641 and 26815247.
                "Here we report findings on the primary and secondary objectives for efficacy. RESULTS: Noninferior.",
                "Power calculations suggest we will need to recruit 230 participants for a definitive RCT.",
                "Interpret with care, considering that they will likely rapidly enroll a large overrun population.",
                "One year follow-up will be conducted, and data will be collected. More responded (P < 0.001).",
                # PMIDs 39779455, 26490434, 30554184, 32894238, 37704229 and 21178977: findings without a P value.
                "RESULTS: A statistically significant improvement was observed in the 1st and 3rd months. CONCLUSIONS: "
                "Exercise should be included. SIGNIFICANCE: It is a valuable study. Our study will help clinicians.",
                "RESULTS: 5 out of 32 eligible patients consented to be randomised. CONCLUSIONS: It is unlikely that a "
                "prospective study will successfully recruit.",
                "METHODS: This trial will enroll 2632 patients over 5 years. RESULTS: The vancomycin group comprised 257 "
                "patients, of whom 2 exhibited weakly positive serum levels.",
                "This study will determine the effects. RESULTS: The patients demonstrated significant improvement in pain.",
                "RESULTS: PP achieved 89.7% blood flow reduction. CONCLUSION: This pilot study will inform a larger trial.",
                "This report describes the initial study design, baseline characteristics, and quality of life of patients. "
                "Overall, the quality of life of the patients with FSGS was lower than healthy controls.",
            )
        ),
        *(
            (["Randomized Controlled Trial"], title, "", "protocol?")
            for title in (
                "The pediatric hydroxyurea phase III clinical trial (BABY HUG): challenges of study design.",
                "Magnesium for sickle cell crisis: methodological issues of a randomized controlled trial.",
                "Decision support in a general hospital: the CODES study protocol for a randomized controlled trial.",
                "Prevention of exacerbations through vitamin D supplementation (PRECOVID): a study protocol.",
                "SGLT2 inhibition in heart failure (RECEDE-CHF): protocol for a randomised cross-over trial.",
                "Effect of SGLT2 inhibition on remodelling (REFORM) trial rationale and design.",
                "Resistance training during chemoradiotherapy -- design of the DAHANCA 31 randomized trial.",
                "Rationale and design of the EXenatide Study of Cardiovascular Event Lowering (EXSCEL) trial.",
                "Design and baseline characteristics of the CARdiovascular Outcome Trial of LINAgliptin (CAROLINA).",
                "Titrated disease management for hypertension: Study design and baseline sample characteristics.",
                "Study protocol for improving asthma outcomes: a randomized trial of physician training.",
                "Design, statistical analysis and sample size calculation of dose response study of telmisartan.",
                "Systematic care for caregivers: designing a multicentre, cluster, randomized, controlled trial.",
                "Treatment of nonalcoholic fatty liver disease in children: TONIC trial design.",
                "Clinical pathway for hospital treatment of heart failure: study design and population.",
                "SPIRIT IV trial design: a large-scale randomized comparison of everolimus-eluting stents.",
                "Rationale for an early aldosterone blockade and design of the ALBATROSS trial.",
                "Exercise adherence and weight control: rationale and intervention description.",
            )
        ),
        # PMID 27405353, 19761606 and 22980306: the title does not say it, the abstract does.
        (
            ["Randomized Controlled Trial"],
            "Effectiveness of a cervical pessary after threatened preterm labor (Apostel VI trial).",
            "METHODS/DESIGN: Women will be allocated to a pessary or no intervention. "
            "DISCUSSION: The trial will provide evidence whether a pessary is effective.",
            "protocol?",
        ),
        (
            ["Randomized Controlled Trial"],
            "Pessaries in multiple pregnancy: the ProTwin Trial.",
            "Eligible women will be randomly allocated. RESULTS: Preterm birth fell (p = 0.03).",
            "trial_report",
        ),
        (
            ["Randomized Controlled Trial"],
            "Vitamin D levels do not predict cardiovascular events.",
            "This post hoc nested case-control analysis of the TNT study was designed to investigate vitamin D.",
            "secondary_analysis?",
        ),
        *(
            (["Randomized Controlled Trial"], title, "", "trial_report")
            for title in (
                "Metacognitive Therapy on OCD Severity: A Three-Wave Multisite RCT With Panel Mediation Analysis.",
                "Preoperative docetaxel in breast cancer: exploratory analyses identify Ki67 as a biomarker.",
                "Prevention of Cardiotoxicity of Cancer Survivors (POSTHOC): a randomized controlled trial.",
                "Mixed tree pollen extract: a clinical trial and responder analysis.",
            )
        ),
        # Main reports whose abstract mentions the analyses that led to the trial, or pools its own two trials: PMID
        # 19066370, 19903918, 11289345, 42208560, 18757089, 22417254 and 33306989.
        *(
            (
                ["Randomized Controlled Trial"],
                "Effect of a drug: a randomised controlled trial.",
                abstract,
                "trial_report",
            )
            for abstract in (
                "CONTEXT: Secondary analyses of 2 randomized controlled trials indicated the potential of selenium.",
                "CONTEXT: Post hoc analysis of a previous trial has suggested that prone positioning may help.",
                "Post-hoc analyses of diabetic subpopulations in lipid intervention trials suggest a benefit.",
                "In a post-hoc analysis of phase 3 trials using a 600 mg dose, higher exposure lowered the risk.",
                "BACKGROUND: Small prospective studies and post-hoc analyses of randomised clinical trials have "
                "suggested that statins could be beneficial.",
                "RESULTS: In a pooled analysis of the two trials involving the face, clearance was higher.",
                "We evaluated the safety and efficacy of the vaccine in a pooled interim analysis of four trials.",
            )
        ),
        # PMID 20558628, 40605757, 38592722 and 25071111: the paper says of itself that it is one.
        *(
            (["Randomized Controlled Trial"], "Blood pressure and outcome.", abstract, "secondary_analysis?")
            for abstract in (
                "METHODS: Secondary analysis of the Fluid and Catheter Treatment Trial. A total of 501 patients",
                "METHODS: We conducted an exploratory secondary analysis of the OPTIMAL-BP trial.",
                "This cohort study was a secondary analysis of the PAOLA-1 randomized clinical trial.",
                "This is a secondary analysis of a multicenter quasi-experimental study.",
            )
        ),
        # PMID 41449147, 40009494 and 37127047: the trial's own final report, and a randomisation of its own.
        *(
            (["Randomized Controlled Trial"], title, "", "trial_report")
            for title in (
                "Temozolomide for glioma (CATNON): final and exploratory analyses of a randomised, phase 3 trial.",
                "The MURANO study: final analysis and retreatment/crossover substudy results of VenR.",
                "Yellow fever vaccine (YEFE): a randomised, double-blind, non-inferiority substudy of a phase 4 trial.",
            )
        ),
        (
            ["Randomized Controlled Trial"],
            "Blood Pressure Management: A POP-HT Randomized Clinical Trial Imaging Substudy.",
            "",
            "secondary_analysis?",
        ),
        (["Preprint"], "How? Protocol For a Multimethod Ambulatory Assessment Study.", "", "protocol?"),
        *(
            (["Randomized Controlled Trial"], title, "", "trial_report")
            for title in (
                "Rationale, design, and first results of the X trial.",
                "A sedation protocol for ventilated patients: a randomized trial.",
                "Protocol-based care for early septic shock.",
                "Effect of trial design on the placebo response.",
                "Implant design affects walking after total knee arthroplasty: a randomised controlled trial.",
                "Lisdexamfetamine in children: randomized-withdrawal study design.",
                "Baseline characteristics predicting return rates of questionnaires.",
                "Designing warnings for sugary drinks: A randomized experiment.",
                # PMID 39916293.
                "Designing a meditation module to affect etiological and preventive factors in patients-A pilot study.",
            )
        ),
        *(
            (["Randomized Controlled Trial"], title, "Data will be collected and will be analysed.", role)
            for title, role in (
                ("A drug for stenosis: trial report of 6-month results.", "trial_report"),
                # PMID 24486636.
                ("Protocol and recruitment results from a randomized trial of phone calls.", "protocol?"),
            )
        ),
        *(
            (["Randomized Controlled Trial"], title, "", "secondary_analysis?")
            for title in (
                "Baseline characteristics in the Trial to Reduce Cardiovascular Events With Aranesp Therapy (TREAT).",
                "Baseline characteristics of the Nateglinide and Valsartan (NAVIGATOR) trial population.",
                "Dual-chamber defibrillators and atrial fibrillation: a subanalysis of the DAPPAR trial.",
                "Carotid intima-media thickness in low-risk individuals: baseline data from the METEOR study.",
            )
        ),
        # PMIDs 36109083, 32888121, 37138385, 35197420 and 36560861: only the abstract says it.
        *(
            (["Randomized Controlled Trial"], "Outcomes with a drug: the ADVOR trial.", abstract, "secondary_analysis?")
            for abstract in (
                "METHODS: This was a subanalysis of the PRIZE Study, a randomised trial to evaluate the effect of a drug.",
                "METHOD: In this sub-analysis of the CASTLE-AF study, we included patients treated pharmacologically.",
                "METHODS AND RESULTS: This is a sub-analysis of the randomized, double-blind ADVOR trial.",
                "METHODS: This was a predefined sub-analysis of the THAWS trial. Patients who had an infarct were eligible.",
                "This study is a predefined sub-analysis of a single-centre, double-blinded, randomised feasibility study.",
                # PMIDs 43165496, 26542697, 26600017 and 32915027.
                "This is a secondary analysis based on data from the INTEGRATION randomized cluster trial.",
                "This is a secondary analysis derived from the Randomized Trial of Revascularization cohort.",
                "Therefore, we evaluated Mg in a post-hoc analysis using pooled data from the CONTRAST Study.",
                "Here we tested this hypothesis with secondary analyses of data from a Stage 2 RCT.",
            )
        ),
        # Main reports that mention such an analysis: PMIDs 32448972, 34237107, 36474100, 30316888, 30105946, 36442064
        # and 33812487, and one with its results and one that announces another paper.
        *(
            (["Randomized Controlled Trial"], "Outcomes with a drug: a trial.", abstract, "trial_report")
            for abstract in (
                "On sub-analysis of the patients with single tracts in both groups the results were comparable.",
                "Sub-analysis showed some improvements in care processes not directly related to oxygen.",
                "A sub-analysis explored the time to symptomatic infection.",
                "Investigator evaluation of haze was a prespecified, planned secondary analysis.",
                "Although, in a sub-analysis, we found significantly better results for the instructor group.",
                "An unplanned subgroup analysis by country found that infection occurred in 8 of 131.",
                "The margin was -10% (superiority was tested in a pre-planned secondary analysis).",
                "The drug did not lower mortality despite a subanalysis of the results by sex.",
                "A secondary analysis of the biomarkers of this trial is planned.",
            )
        ),
    ],
)
def test_a_role_is_what_the_paper_states(types: list[str], title: str, abstract: str, role: str | None) -> None:
    design = classify_study_design(["Journal Article", *types], [], title=title, abstract=abstract)
    stated, from_text = stated_role(design, title=title, abstract=abstract)
    assert (f"{stated}?" if stated and from_text else stated) == role


def test_the_type_of_a_trial_says_beside_it_what_the_text_states() -> None:
    record = {
        "title": "Sedation: a post hoc analysis",
        "abstract": "",
        "publication_types": ["Randomized Controlled Trial"],
    }
    assert record_values(record)["type"] == "rct|secondary_analysis?"
    assert record_values(record | {"title": "Sedation in delirium"})["type"] == "rct"
    # Read from the text alone, or tagged so by PubMed: nothing stands beside it.
    assert record_values(record | {"publication_types": ["Clinical Trial Protocol"]})["type"] == "trial_protocol"
    stated = {"title": "Sedation: a randomized controlled trial", "publication_types": ["Journal Article"]}
    assert record_values(record | stated)["type"] == "rct?"


@pytest.mark.parametrize(
    ("title", "abstract", "registry", "kind"),
    [
        # PMIDs 30256671, 43148871, 33822396: records that PubMed has not tagged as a trial.
        ("Pressure and risk: A secondary analysis of the SPRINT trial.", "", [], "secondary_analysis?"),
        ("Gaze guidance: A post hoc analysis of the EYE-SIGHT randomized trial.", "", [], "secondary_analysis?"),
        (
            "Pressure and choice: a post-hoc analysis of SPRINT.",
            "We used the data of SPRINT, a trial of blood pressure targets.",
            ["NCT01206062"],
            "secondary_analysis?",
        ),
        ("Drug in lupus: Pooled analysis of the A-I and A-II trials.", "", ["NCT03616912"], "secondary_analysis?"),
        (
            "Drug and sleep.",
            "This secondary analysis of a randomized trial had 90 patients.",
            [],
            "secondary_analysis?",
        ),
        # Surveys and cohorts are analysed again too: PMIDs 41020152, 38933099, 38643289 and 38678096.
        ("Chiropractic identity: A secondary analysis of a survey of chiropractors.", "", [], None),
        ("Readmission of children: a secondary analysis of CHAIN cohort.", "", ["NCT03208725"], None),
        (
            "Markers and fetal growth: a secondary analysis of the PRINCESA cohort.",
            "Unlike a clinical trial.",
            [],
            None,
        ),
        ("Bleeding: prespecified All Nippon Registry subanalysis.", "", ["UMIN000024006"], None),
        # About the method, and the trials of others: PMIDs 38855534 and 38767783.
        ("Challenges in Subgroup Analysis-Based Guidelines in Oncology Trials.", "", [], None),
        ("Power Analysis for Subgroup Analysis for a Randomized Controlled Clinical Trial.", "", [], None),
        ("Drugs for sleep: a pooled analysis of randomized trials.", "", [], None),
        ("Sleep in hospital.", "", ["NCT01206062"], None),
        # Registered, but no trials: PMIDs 40475723, 40963583, 38363541, 40686682 and 40671863.
        (
            "Sleep apnea and events: A Post-Hoc Analysis of the OSA-ACS Study.",
            "The project was a prospective cohort study. THE CLINICAL TRIAL REGISTRATION: NCT03362385.",
            ["NCT03362385"],
            None,
        ),
        (
            "Experiences in mental healthcare: a qualitative substudy of the PSYKIM project.",
            "TRIAL REGISTRATION: registered in the German Clinical Trial Registry with trial ID DRKS00032426.",
            [],
            None,
        ),
        (
            "Characteristics and outcomes with a drug: Post Hoc Analysis of SPARTA Japan.",
            "The retrospective, observational study had 432 people, unlike earlier trials.",
            ["UMIN000044126"],
            None,
        ),
        ("Lithotripsy in advanced age: a post-hoc analysis of the BENELUX-IVL study.", "", ["NCT06577038"], None),
        (
            "Drug use: A Pooled Analysis of Seven Real-World Studies.",
            "Unlike in trials, all chose.",
            ["NCT04559815"],
            None,
        ),
        # What was analysed is not what the title names: PMIDs 41573419 and 40312940.
        (
            "Treatment before and after Randomized Clinical Trials: A Secondary Analysis of the STOP-CAD Study.",
            "This is a secondary analysis of a retrospective multinational observational cohort study.",
            [],
            None,
        ),
        (
            "Bone and implants: a secondary analysis.",
            "This is a secondary analysis of a preclinical study. The teeth of 6 dogs were randomly assigned to 4 groups.",
            [],
            None,
        ),
        (
            "Drug and sleep in the cohort of a trial: a secondary analysis.",
            "This was a secondary analysis of a prospective cohort nested in a randomized trial.",
            [],
            "secondary_analysis?",
        ),
    ],
)
def test_a_record_without_a_type_is_told_to_be_a_secondary_analysis_of_a_trial(
    title: str, abstract: str, registry: list[str], kind: str | None
) -> None:
    record = {
        "title": title,
        "abstract": abstract,
        "publication_types": ["Journal Article"],
        "accession_numbers": registry,
        "databank_entries": [f"ClinicalTrials.gov {number}" for number in registry],
    }
    assert record_values(record)["type"] == kind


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
        from pubmed_search.domain.services.mesh_phrase_matching import term_key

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
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.entrez.esearch", esearch)
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.entrez.esummary", esummary)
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
    assert entry["year_introduced"] == "1968"
    assert "previous_indexing" not in entry and "all_narrower" not in entry
    assert heading["match"] == "heading"
    assert substance["search"] == '"remimazolam"[Supplementary Concept]'
    assert (partial["match"], partial["heading"]) == ("partial", "none")
    assert partial["candidates"].split("|") == ["Clostridium Infections", "Infections"]
    assert (none["match"], none["heading"], none["candidates"]) == ("none", "none", "")
    assert "3 of 5 terms have a heading | from the installed MeSH" in err[-1]
    assert err[-1].endswith("from the installed MeSH vocabulary")


def test_everything_below_a_heading_and_its_previous_indexing_are_columns_to_ask_for(
    library: Library, vocabulary: None, shell: Any
) -> None:
    asked = "heading,year_introduced,narrower,all_narrower,previous_indexing"
    code, out, _ = shell("mesh", "Gram-Positive Bacterial Infections", "bevonium", "--fields", asked)
    assert code == 0 and out[0].split("\t") == asked.split(",")
    gram_positive, substance = _rows(out)
    assert (gram_positive["year_introduced"], gram_positive["narrower"]) == ("1992", "Clostridium Infections")
    below = ["Botulism", "Clostridium Infections", "Enterocolitis, Pseudomembranous", "Tetanus"]
    assert gram_positive["all_narrower"].split("|") == below
    # As NLM writes it, here with the years abbreviated.
    assert (substance["year_introduced"], substance["previous_indexing"]) == ("", "PIPERIDINES (71-81)")
    assert shell("mesh", "Infections", "--fields", "year")[0] == 2


def test_a_supplementary_concept_names_the_headings_its_records_get(
    library: Library, vocabulary: None, shell: Any
) -> None:
    _, out, err = shell("mesh", "bevonium", "Tetanus")
    assert "mapped_to" not in out[0]
    assert [line for line in err if "supplementary" in line] == [
        "pubmed-search: bevonium: a supplementary concept, indexed under Benzilates"
    ]
    assert not any("supplementary" in line for line in shell("mesh", "bevonium", "-q")[2])
    _, out, err = shell("mesh", "bevonium", "--fields", "mapped_to,pharmacological_actions")
    assert _rows(out)[0]["mapped_to"] == "Benzilates" and not any("supplementary" in line for line in err)


async def test_ncbi_has_the_headings_of_a_substance_too(ncbi: list[dict[str, Any]], monkeypatch: Any) -> None:
    """As ESummary answered on 2026-12-27."""

    def heading(name: str, kind: str = "descriptor") -> dict[str, Any]:
        return {"ds_meshterms": [name], "ds_recordtype": kind}

    known = {
        "67575681": {
            **heading("sotagliflozin", "supplemental-record"),
            "ds_headingmappedtolist": ["68006027", "68011714"],
            "ds_papx": ["2028264"],
        },
        "68006027": heading("Glycosides"),
        "68011714": heading("Pyrans"),
        "2028264": heading("Sodium-Glucose Transporter 2 Inhibitors", "pharmacological-action"),
    }
    monkeypatch.setitem(MESH, "esummary", known)
    generator = SearchStrategyGenerator(email="test@example.invalid")
    substance = MeshRecord(uid="67575681", preferred="sotagliflozin", record_type="supplementary_concept")
    around = (await NCBIMeshDatabase(generator, email="test@example.invalid").neighbours([substance]))["67575681"]
    assert around.mapped_to == ("Glycosides", "Pyrans")
    assert around.pharmacological_actions == ("Sodium-Glucose Transporter 2 Inhibitors",)
    assert len(ncbi) == 2


def test_an_entry_term_that_only_reorders_words_is_left_out_unless_asked_for(
    library: Library, vocabulary: None, shell: Any
) -> None:
    def terms(*options: str) -> list[str]:
        return _rows(shell("mesh", "Clostridium Infections", *options)[1])[0]["entry_terms"].split("|")

    short, full = terms(), terms("--fields", "+entry_terms")
    assert set(short) < set(full) and full == terms("--fields", "entry_terms")
    # Another column whose name holds "all" is no wish for every term.
    assert terms("--fields", "+all_narrower") == short and terms("--fields", "all") == full
    assert terms("--fields", "Entry_Term") == full
    # The form without the comma stays, as papers write it.
    assert "Clostridium difficile Infection" in short and "Clostridioides Infection" in short
    assert {"Infection, Clostridioides", "Infection, Clostridium difficile"} <= {*full} - {*short}
    # No set of words is lost.
    words = [{frozenset(term.lower().replace(",", "").split()) for term in some} for some in (full, short)]
    assert words[0] == words[1]


def test_a_vocabulary_of_the_earlier_schema_says_what_it_lacks(
    library: Library, vocabulary: None, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = MeshInstallation.reader(None)  # type: ignore[arg-type]
    assert reader is not None
    earlier = {**reader.meta, "schema_version": "1"}
    monkeypatch.setattr(reader, "lacks", lacking_values(earlier))
    version = InstalledVersion(reader.path, 2026, "2026-12-01T00:00:00Z", earlier)
    monkeypatch.setattr(MeshInstallation, "current", lambda _self: version)
    said = "which has no year_introduced until pubmed-search-mcp-mesh update is run"
    _, out, err = shell("mesh", "Clostridium Infections")
    assert _rows(out)[0]["year_introduced"] == "" and err[-1].endswith(said)
    assert "which has no" not in shell("mesh", "Clostridium Infections", "--fields", "heading,all_narrower")[2][-1]
    # The next version had the year, but not yet the headings of a substance.
    version.meta["schema_version"] = "2"
    assert "which has no" not in shell("mesh", "Clostridium Infections")[2][-1]
    said = "which has no mapped_to until pubmed-search-mcp-mesh update is run"
    assert shell("mesh", "bevonium", "--fields", "heading,mapped_to")[2][-1].endswith(said)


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
    assert "from NCBI's MeSH database (no local vocabulary is installed" in err[-1] and "which has no" not in err[-1]
    assert {call["term"] for call in ncbi if "term" in call} == {"difficile*[WORD] AND infection*[WORD]"}
    _, out, err = shell("mesh", "Clostridium Infections", "--fields", "all_narrower,previous_indexing,heading")
    assert _rows(out)[0]["all_narrower"] == "" and err[-1].endswith("which has no all_narrower")


def test_a_mesh_source_that_fails_writes_nothing(
    library: Library,
    ncbi: list[dict[str, Any]],
    shell: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**_: Any) -> io.StringIO:
        return io.StringIO("<html>")

    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.entrez.esummary", broken)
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


def test_the_clause_to_write_instead_is_one_pubmed_reads(library: Library, vocabulary: None, shell: Any) -> None:
    """Live 2026-12-25: PubMed finds nothing for "Myocardial Infarction/pc"[mh] or "prevention & control"[Subheading]."""
    clauses = ['"Clostridioides difficile Infections/pc"[mh]', '"Clostridium Infections/pc"[mh]']
    for wrong in (*clauses, '"prevention & control"[mh]'):
        library.diagnostics[wrong] = {"provider_warnings": {"quoted_phrases_not_found": [wrong]}}
    said = "\n".join(shell("count", *clauses, '"prevention & control"[mh]')[2])
    for wrong in clauses:
        assert f'{wrong} is not a heading; MeSH has it as "Clostridium Infections/prevention and control"[mh]' in said
    assert '"prevention & control"[mh] is a subheading, not a heading: "prevention and control"[Subheading]' in said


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
