"""Evidence ledger: shared screening and extraction queue for several agents."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from pubmed_search.application.evidence_ledger import EvidenceLedgerError, EvidenceLedgerService
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore

if TYPE_CHECKING:
    from pathlib import Path

ABSTRACT = "RESULTS: Delirium occurred in 9% vs 23% of 700 patients (odds ratio 0.35)."


class Records:
    def __init__(self, retracted: set[str] | None = None) -> None:
        self.retracted = retracted or set()
        self.calls: list[tuple[list[str], float | None]] = []

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        self.calls.append((list(id_list), max_age_seconds))
        return [
            {
                "pmid": pmid,
                "title": f"Trial {pmid}",
                "year": "2020",
                "journal": "J Test",
                "abstract": ABSTRACT,
                "publication_types": ["Randomized Controlled Trial"]
                + (["Retracted Publication"] if pmid in self.retracted else []),
            }
            for pmid in id_list
        ]


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def records() -> Records:
    return Records()


@pytest.fixture
def service(tmp_path: Path, records: Records, clock: Clock) -> EvidenceLedgerService:
    return EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), records, clock=clock)


def _ledger(service: EvidenceLedgerService, pmids: list[str], **kwargs: Any) -> None:
    service.create(
        "delirium", "Does dexmedetomidine prevent delirium?", ["Dexmedetomidine prevents delirium"], **kwargs
    )
    service.seed_pmids("delirium", pmids, agent="planner")


def _pmids(batch: dict[str, Any]) -> list[str]:
    return [item["pmid"] for item in batch["items"]]


async def test_concurrent_agents_never_lease_the_same_record(service: EvidenceLedgerService) -> None:
    _ledger(service, [str(n) for n in range(100, 140)])

    batches = await asyncio.gather(
        *(service.next_batch("delirium", agent=f"screener-{n}", kind="screen", limit=15) for n in range(1, 4))
    )

    leased = [pmid for batch in batches for pmid in _pmids(batch)]
    assert len(leased) == len(set(leased)) == 40
    assert all(item["abstract"] == ABSTRACT for batch in batches for item in batch["items"])
    assert "evidence_ledger(request=" in batches[0]["submit"]


async def test_a_repeated_call_returns_the_held_batch_and_expired_leases_return_to_the_queue(
    service: EvidenceLedgerService, clock: Clock
) -> None:
    _ledger(service, ["1", "2", "3"])
    first = await service.next_batch("delirium", agent="a", limit=2)
    assert _pmids(await service.next_batch("delirium", agent="a", limit=2)) == _pmids(first)
    assert _pmids(await service.next_batch("delirium", agent="b", limit=5)) == ["3"]

    clock.now += 901
    assert _pmids(await service.next_batch("delirium", agent="b", limit=5)) == ["1", "2", "3"]


async def test_dispositions_replay_refuse_held_items_and_complete_screening(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2"])
    await service.next_batch("delirium", agent="a", limit=1)

    refused = await service.record("delirium", agent="b", dispositions=[{"pmid": "1", "decision": "include"}])
    assert refused["accepted"] == 0 and "leased to a" in refused["rejected"][0]["error"]

    first = await service.record(
        "delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include", "submission_id": "a-1"}]
    )
    again = await service.record(
        "delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include", "submission_id": "a-1"}]
    )
    reused = await service.record(
        "delirium", agent="a", dispositions=[{"pmid": "1", "decision": "exclude", "submission_id": "a-1"}]
    )
    assert (first["accepted"], again["replayed"]) == (1, 1)
    assert "reused" in reused["rejected"][0]["error"]
    assert first["progress"]["included"] == 1
    assert first["progress"]["active_leases"] == 0  # the submitted item's lease is released
    assert (await service.record("delirium", agent="b", dispositions=[{"pmid": "77", "decision": "exclude"}]))[
        "rejected"
    ][0]["error"].startswith("not a record")


async def test_dual_review_disagreement_is_a_conflict_until_adjudicated(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1"], reviews_per_record=2)
    assert _pmids(await service.next_batch("delirium", agent="a")) == ["1"]
    assert _pmids(await service.next_batch("delirium", agent="b")) == ["1"]
    await service.record("delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include"}])
    result = await service.record("delirium", agent="b", dispositions=[{"pmid": "1", "decision": "exclude"}])
    assert result["progress"]["open_conflicts"] == 1

    batch = await service.next_batch("delirium", agent="lead", kind="adjudicate")
    assert batch["items"][0]["conflict"] == "screen:1"
    assert {p["decision"] for p in batch["items"][0]["positions"]} == {"include", "exclude"}
    resolved = service.adjudicate(
        "delirium", agent="lead", resolutions=[{"conflict": "screen:1", "resolution": "include"}]
    )
    assert resolved["progress"]["included"] == 1 and resolved["progress"]["open_conflicts"] == 0


async def test_findings_need_verbatim_abstract_quotes(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2"])
    await service.record(
        "delirium",
        agent="a",
        dispositions=[{"pmid": "1", "decision": "include"}, {"pmid": "2", "decision": "exclude"}],
    )
    batch = await service.next_batch("delirium", agent="a", kind="auto")
    assert batch["kind"] == "extract" and batch["items"][0]["claims"][0]["claim_id"] == "c1"

    result = await service.record(
        "delirium",
        agent="a",
        findings=[
            {"pmid": "1", "claim_id": "c1", "direction": "supports", "quote": "Delirium was halved"},
            {"pmid": "2", "claim_id": "c1", "direction": "supports", "quote": "Delirium occurred in 9% vs 23%"},
        ],
    )
    errors = [item["error"] for item in result["rejected"]]
    assert "not verbatim" in errors[0] and "not included" in errors[1]

    ok = await service.record(
        "delirium",
        agent="a",
        findings=[{"pmid": "1", "claim_id": "c1", "direction": "supports", "quote": "Delirium occurred in 9% vs 23%"}],
    )
    assert ok["accepted"] == 1 and ok["progress"]["findings_needed"] == 0
    with pytest.raises(EvidenceLedgerError, match="verbatim quote"):
        await service.record("delirium", agent="a", findings=[{"pmid": "1", "claim_id": "c1", "direction": "refutes"}])


async def test_disagreeing_findings_are_a_conflict_and_full_text_quotes_stay_unverified(
    service: EvidenceLedgerService,
) -> None:
    _ledger(service, ["1"])
    await service.record("delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include"}])
    await service.record(
        "delirium",
        agent="a",
        findings=[{"pmid": "1", "claim_id": "c1", "direction": "supports", "quote": "odds ratio 0.35"}],
    )
    other = await service.record(
        "delirium",
        agent="b",
        findings=[
            {
                "pmid": "1",
                "claim_id": "c1",
                "direction": "no_difference",
                "quote": "no difference at 30 days",
                "quote_field": "full_text",
            }
        ],
    )
    assert other["accepted"] == 1 and other["progress"]["open_conflicts"] == 1

    summary = await service.summary("delirium")
    assert summary["claims"][0]["conflicts"] == [{"study": "1", "positions": {"a": "supports", "b": "no_difference"}}]
    service.adjudicate(
        "delirium", agent="lead", resolutions=[{"conflict": "finding:1:c1", "resolution": "supports", "note": "30-day"}]
    )
    summary = await service.summary("delirium")
    row = summary["claims"][0]["studies"]["supports"][0]
    assert (row["study"], row["verified"], row["adjudicated"], row["design"]) == ("1", True, True, "trial")
    assert summary["claims"][0]["by_design"] == {"supports": {"trial": 1}}


async def test_linked_reports_form_one_study(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2"])
    await service.record(
        "delirium",
        agent="a",
        dispositions=[{"pmid": "1", "decision": "include"}, {"pmid": "2", "decision": "include"}],
    )
    assert (await service.summary("delirium"))["progress"]["studies"] == 2
    linked = service.link("delirium", agent="lead", study="1", reports=["2"])
    assert linked["reports"] == ["1", "2"] and linked["progress"]["studies"] == 1

    batch = await service.next_batch("delirium", agent="a", kind="extract")
    assert batch["items"][0]["study"] == "1" and len(batch["items"][0]["reports"]) == 2
    result = await service.record(
        "delirium",
        agent="a",
        findings=[{"pmid": "2", "claim_id": "c1", "direction": "supports", "quote": "odds ratio 0.35"}],
    )
    assert result["progress"]["findings_needed"] == 0


async def test_close_refuses_while_work_remains_and_closed_ledgers_are_read_only(
    service: EvidenceLedgerService,
) -> None:
    _ledger(service, ["1", "2"])
    blocked = service.close("delirium", agent="lead")
    assert blocked["closed"] is False and blocked["blockers"]["undecided_records"]["count"] == 2
    with pytest.raises(EvidenceLedgerError, match="needs a note"):
        service.close("delirium", agent="lead", force=True)

    closed = service.close("delirium", agent="lead", force=True, note="time box reached")
    assert closed["status"] == "incomplete"
    with pytest.raises(EvidenceLedgerError, match="read-only"):
        await service.next_batch("delirium", agent="a")
    assert service.read("delirium")["status"] == "incomplete"


async def test_complete_ledger_closes_and_check_reads_fresh_integrity(tmp_path: Path, clock: Clock) -> None:
    records = Records()
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), records, clock=clock)
    _ledger(service, ["1"])
    await service.record("delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include"}])
    await service.record(
        "delirium",
        agent="a",
        findings=[{"pmid": "1", "claim_id": "c1", "direction": "supports", "quote": "odds ratio 0.35"}],
    )
    assert (await service.check("delirium"))["passed"] is True

    records.retracted.add("1")  # retracted after the finding was recorded
    report = await service.check("delirium")
    assert report["passed"] is False
    assert report["integrity_flags"] == [{"pmid": "1", "status": "retracted"}]
    assert all(max_age == 0 for pmids, max_age in records.calls[-2:])
    assert service.close("delirium", agent="lead")["status"] == "complete"


def test_create_is_idempotent_and_adds_claims(service: EvidenceLedgerService) -> None:
    first = service.create("q", "Question?", ["Claim A"])
    again = service.create("q", "Question?", ["Claim A", {"claim_id": "harm", "text": "Claim B"}])
    assert (first["created"], again["created"], again["claims_added"]) == (True, False, ["harm"])
    with pytest.raises(EvidenceLedgerError, match="another question"):
        service.create("q", "Another question?")
    with pytest.raises(EvidenceLedgerError, match="ledger must be"):
        service.create("Bad Name", "Question?")
    assert service.list_ledgers()["ledgers"][0]["ledger"] == "q"


def test_reading_an_unknown_tenant_creates_no_file(tmp_path: Path) -> None:
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), None)
    assert service.list_ledgers() == {"ledgers": [], "next_offset": None}
    with pytest.raises(EvidenceLedgerError, match="No ledger"):
        service.read("missing")
    assert not (tmp_path / "evidence_ledgers.sqlite").exists()


def test_a_refused_first_write_leaves_a_usable_ledger_file(tmp_path: Path) -> None:
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), None)
    with pytest.raises(EvidenceLedgerError, match="claim text"):
        service.create("q1", "Does aspirin prevent stroke?", claims=[{"text": ""}])

    assert service.list_ledgers() == {"ledgers": [], "next_offset": None}
    with pytest.raises(EvidenceLedgerError, match="No ledger"):
        service.read("q1")
    assert service.create("q1", "Does aspirin prevent stroke?", ["Aspirin prevents stroke"])["created"] is True


def test_a_ledger_file_left_without_tables_reads_as_empty_and_heals_on_write(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(tmp_path / "evidence_ledgers.sqlite")) as db:
        db.execute("PRAGMA journal_mode=WAL")  # what a rolled-back first write used to leave
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), None)

    assert service.list_ledgers() == {"ledgers": [], "next_offset": None}
    service.create("q", "Question?", ["Claim A"])
    assert [row["ledger"] for row in service.list_ledgers()["ledgers"]] == ["q"]


async def test_tool_logs_the_storage_error_it_hides_from_the_caller(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import sqlite3
    from contextlib import closing

    from pubmed_search.presentation.mcp_server import create_server
    from pubmed_search.shared.tenancy import TenantIdentity, bind_tenant

    server = create_server(data_dir=str(tmp_path))
    tenant = TenantIdentity.for_principal("ledger-owner", source="auth")
    create = {"request": {"action": "create", "ledger": "q", "question": "Q?"}}
    with bind_tenant(tenant):
        assert not (await server.call_tool("evidence_ledger", create)).is_error
    (ledger_file,) = tmp_path.rglob("evidence_ledgers.sqlite")
    with closing(sqlite3.connect(ledger_file)) as db:
        db.execute("PRAGMA user_version=99")

    with bind_tenant(tenant), caplog.at_level("WARNING"):
        failed = await server.call_tool("evidence_ledger", create)

    assert failed.is_error
    assert "Could not access evidence ledger storage" in failed.content[0].text
    assert "DatabaseError" in caplog.text and "schema version 99" in caplog.text


class PubMed(Records):
    def __init__(self, counts: dict[str, int]) -> None:
        super().__init__()
        self.counts = counts
        self.queries: list[tuple[str, int]] = []

    async def esearch_snapshot(self, query: str, *, retmax: int, use_history: bool = True, **_: Any) -> dict[str, Any]:
        self.queries.append((query, retmax))
        count = next((value for marker, value in self.counts.items() if marker in query), 3)
        return {"count": count, "pmids": [str(900 + n) for n in range(min(count, retmax))], "query_translation": None}

    async def get_linked_pmids(self, pmid: str, relation: str) -> LinkedPmids:
        citing = tuple(str(number) for number in range(502, 502 + 92))
        return LinkedPmids({"related": ("501", "502"), "citing": citing}.get(relation, ()))


async def test_counter_purpose_logs_every_arm_including_searches_that_found_nothing(tmp_path: Path) -> None:
    from pubmed_search.application.evidence_ledger import run_purpose

    pubmed = PubMed({"retracted publication": 0})
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), pubmed)
    service.create("hcq", "Does hydroxychloroquine reduce mortality?", ["It reduces mortality"])

    result = await run_purpose(service, pubmed, "hcq", agent="lead", purpose="counter", query="hydroxychloroquine")

    arms = {row["arm"]: row for row in result["searches"]}
    assert set(arms) == {"negative_results", "commentary", "notices", "stopped_early"}
    assert arms["notices"]["result"] == "searched, none found"
    assert all(query.startswith("(hydroxychloroquine) AND (") for query, _ in pubmed.queries)
    read = service.read("hcq")
    assert len(read["searches"]) == 4 and read["progress"]["records"] == 3  # the arms found the same records


async def test_gap_grid_counts_cells_and_related_records_their_relation(tmp_path: Path) -> None:
    from pubmed_search.application.evidence_ledger import run_purpose

    pubmed = PubMed({"suvorexant": 0, "ramelteon": 1})
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), pubmed)
    service.create("grid", "Where are delirium trials missing?")
    grid = await run_purpose(
        service,
        pubmed,
        "grid",
        agent="lead",
        purpose="gap",
        query="delirium",
        rows={"children": "child*[tiab]"},
        columns={"suvorexant": "suvorexant[tiab]", "ramelteon": "ramelteon[tiab]"},
    )
    assert grid["empty_cells"] == [{"row": "children", "column": "suvorexant"}]
    assert grid["sparse_cells"] == [{"row": "children", "column": "ramelteon", "count": 1}]
    assert all(retmax == 0 for _query, retmax in pubmed.queries)

    related = await run_purpose(service, pubmed, "grid", agent="lead", purpose="related", seed_pmids=["123"])
    assert [(row["total"], row["retrieved"], row["added"], row["complete"]) for row in related["searches"]] == [
        (2, 2, 2, True),
        (92, 50, 49, False),
        (0, 0, 0, True),
    ]
    with SQLiteEvidenceLedgerStore(tmp_path).unit("grid", write=False) as unit:
        found_by = {row["pmid"]: row["found_by"] for row in unit.records()}
    assert [entry["source"] for entry in found_by["502"]] == ["related:similar:123", "related:citing:123"]


async def test_related_records_without_elink_are_not_logged_as_complete(tmp_path: Path) -> None:
    from pubmed_search.application.evidence_ledger import run_purpose

    pubmed = PubMed({})
    pubmed.get_linked_pmids = AsyncMock(return_value=LinkedPmids(("501",), elink_unavailable=True))  # type: ignore[method-assign]
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), pubmed)
    service.create("seed", "What is related?")
    related = await run_purpose(service, pubmed, "seed", agent="lead", purpose="related", seed_pmids=["123"])
    assert {row["complete"] for row in related["searches"]} == {False}


async def test_gap_grid_splits_each_cell_into_primary_and_secondary_counts(tmp_path: Path) -> None:
    from pubmed_search.application.evidence_ledger import run_purpose

    pubmed = PubMed({'"review"[pt]': 2, "melatonin": 5, "suvorexant": 0, "ramelteon": 2})
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), pubmed)
    service.create("split", "Where are delirium trials missing?")
    grid = await run_purpose(
        service,
        pubmed,
        "split",
        agent="lead",
        purpose="gap",
        query="delirium",
        rows={"adults": "adult[mh]"},
        columns={"melatonin": "melatonin[tiab]", "suvorexant": "suvorexant[tiab]", "ramelteon": "ramelteon[tiab]"},
    )

    cells = {cell["column"]: cell for cell in grid["cells"]}
    assert (cells["melatonin"]["count"], cells["melatonin"]["secondary"], cells["melatonin"]["primary_estimate"]) == (
        5,
        2,
        3,
    )
    assert grid["review_only_cells"] == [{"row": "adults", "column": "ramelteon", "secondary": 2}]
    assert sum('"review"[pt]' in query for query, _ in pubmed.queries) == 2  # the empty cell needs no split


async def test_gap_grid_reports_an_unavailable_split_when_pubmed_ignored_the_type_filter(tmp_path: Path) -> None:
    from pubmed_search.application.evidence_ledger import run_purpose

    class IgnoringPubMed(PubMed):
        async def esearch_snapshot(
            self, query: str, *, retmax: int, use_history: bool = True, **_: Any
        ) -> dict[str, Any]:
            snapshot = await super().esearch_snapshot(query, retmax=retmax, use_history=use_history)
            if '"review"[pt]' in query:
                snapshot["provider_warnings"] = {"phrases_ignored": ['"scoping review"[pt]']}
            return snapshot

    pubmed = IgnoringPubMed({'"review"[pt]': 4, "ramelteon": 4})
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), pubmed)
    service.create("split", "Where are delirium trials missing?")
    grid = await run_purpose(
        service,
        pubmed,
        "split",
        agent="lead",
        purpose="gap",
        query="delirium",
        rows={"adults": "adult[mh]"},
        columns={"ramelteon": "ramelteon[tiab]"},
    )

    [cell] = grid["cells"]
    # The secondary count came from a query PubMed changed, so no review-only gap is inferred from it.
    assert (cell["count"], cell["secondary"], cell["primary_estimate"]) == (4, None, None)
    assert grid["review_only_cells"] == []
    assert grid["split_unavailable_cells"] == [
        {"row": "adults", "column": "ramelteon", "reason": '"scoping review"[pt]'}
    ]


async def test_tool_requests_validate_and_trim_batches_to_the_response_budget(tmp_path: Path) -> None:
    from pydantic import TypeAdapter, ValidationError

    from pubmed_search.presentation.mcp_server.tools import evidence_ledger as tool

    adapter = TypeAdapter(tool.LedgerRequest)
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), Records())
    create = adapter.validate_python({"action": "create", "ledger": "q", "question": "Q?", "claims": ["A"]})
    assert json.loads(await tool._execute(service, None, create, None))["created"] is True  # type: ignore[arg-type]

    two_sources = adapter.validate_python(
        {"action": "seed", "ledger": "q", "agent": "a", "pmids": ["1"], "pipeline": "p"}
    )
    with pytest.raises(EvidenceLedgerError, match="exactly one"):
        await tool._execute(service, None, two_sources, None)  # type: ignore[arg-type]
    seed = adapter.validate_python(
        {"action": "seed", "ledger": "q", "agent": "a", "pmids": [str(n) for n in range(1, 21)]}
    )
    await tool._execute(service, None, seed, None)  # type: ignore[arg-type]

    batch = adapter.validate_python({"action": "next_batch", "ledger": "q", "agent": "a", "limit": 20})
    trimmed = json.loads(await tool._execute(service, None, batch, 2_500))  # type: ignore[arg-type]
    assert 1 <= len(trimmed["items"]) < 20
    assert "call next_batch again" in trimmed["response_budget"]["rest"]
    with pytest.raises(ValidationError):
        adapter.validate_python({"action": "next_batch", "ledger": "Q!", "agent": "a"})


async def test_check_fails_when_an_included_report_cannot_be_read(tmp_path: Path, clock: Clock) -> None:
    class Missing(Records):
        async def fetch_details(
            self, id_list: list[str], *, max_age_seconds: float | None = None
        ) -> list[dict[str, Any]]:
            rows = await super().fetch_details(id_list, max_age_seconds=max_age_seconds)
            return [row for row in rows if row["pmid"] != "2" or max_age_seconds != 0]

    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), Missing(), clock=clock)
    _ledger(service, ["2"])
    await service.record("delirium", agent="a", dispositions=[{"pmid": "2", "decision": "include"}])
    await service.record(
        "delirium", agent="a", findings=[{"pmid": "2", "claim_id": "c1", "direction": "not_addressed"}]
    )

    report = await service.check("delirium")
    assert report["passed"] is False and report["unknown_pmids"] == ["2"]  # never integrity-checked


async def test_a_closed_ledger_takes_no_new_claims_but_replays_its_own(service: EvidenceLedgerService) -> None:
    _ledger(service, [])
    assert service.close("delirium", agent="lead")["status"] == "complete"

    replay = service.create("delirium", "Does dexmedetomidine prevent delirium?", ["Dexmedetomidine prevents delirium"])
    assert replay["claims_added"] == []
    with pytest.raises(EvidenceLedgerError, match="takes no new claims"):
        service.create("delirium", "Does dexmedetomidine prevent delirium?", ["It shortens ICU stay"])


def test_reports_of_groups_linked_reports_in_record_order_without_rescanning_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pubmed_search.application.evidence_ledger.service import LedgerState

    calls: list[str] = []
    study_of = LedgerState.study_of

    def counting_study_of(self: LedgerState, pmid: str) -> str:
        calls.append(pmid)
        return study_of(self, pmid)

    monkeypatch.setattr(LedgerState, "study_of", counting_study_of)
    records = [{"pmid": str(pmid)} for pmid in range(1, 7)]
    links = [{"report_pmid": "5", "study_pmid": "2"}, {"report_pmid": "3", "study_pmid": "5"}]
    state = LedgerState({"reviews_per_record": 1}, [], records, [], [], links, [], [], [])
    built_with = len(calls)

    reports = {study: state.reports_of(study) for study in ("1", "2", "4", "6", "unknown")}

    assert reports == {"1": ["1"], "2": ["2", "3", "5"], "4": ["4"], "6": ["6"], "unknown": []}
    assert len(calls) == built_with <= len(records) * 2
    state.reports_of("2").append("mutated")
    assert state.reports_of("2") == ["2", "3", "5"]


async def test_record_can_return_the_next_batch_and_seed_takes_a_pmid_string(tmp_path: Path) -> None:
    """R3 friction F4/F5: one call per batch instead of two; PMIDs pasted as lines."""
    from pydantic import TypeAdapter

    from pubmed_search.presentation.mcp_server.tools import evidence_ledger as tool

    adapter = TypeAdapter(tool.LedgerRequest)
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), Records())
    await tool._execute(
        service, None, adapter.validate_python({"action": "create", "ledger": "q", "question": "Q?"}), None
    )  # type: ignore[arg-type]
    seed = adapter.validate_python({"action": "seed", "ledger": "q", "agent": "a", "pmids": "1\n2, 3;4 5 5"})
    assert seed.pmids == ["1", "2", "3", "4", "5"]  # type: ignore[union-attr]
    await tool._execute(service, None, seed, None)  # type: ignore[arg-type]

    first = json.loads(
        await tool._execute(
            service,
            None,
            adapter.validate_python({"action": "next_batch", "ledger": "q", "agent": "a", "limit": 2}),
            None,
        )
    )  # type: ignore[arg-type]
    decided = [{"pmid": item["pmid"], "decision": "exclude"} for item in first["items"]]
    record = {"action": "record", "ledger": "q", "agent": "a", "dispositions": decided, "next_limit": 2}
    combined = json.loads(await tool._execute(service, None, adapter.validate_python(record), None))  # type: ignore[arg-type]
    assert combined["recorded"]["accepted"] == 2
    assert len(combined["items"]) == 2
    assert {item["pmid"] for item in combined["items"]}.isdisjoint({item["pmid"] for item in first["items"]})
    assert combined["progress"]["decided"] == 2

    # A rejected item stops the hand-off: fix it first.
    bad = {**record, "dispositions": [{"pmid": "999", "decision": "include"}]}
    refused = json.loads(await tool._execute(service, None, adapter.validate_python(bad), None))  # type: ignore[arg-type]
    assert refused["rejected"] and "items" not in refused


async def _ask(service: EvidenceLedgerService, budget: int | None = None, **request: Any) -> dict[str, Any]:
    from pydantic import TypeAdapter

    from pubmed_search.presentation.mcp_server.tools import evidence_ledger as tool

    parsed = TypeAdapter(tool.LedgerRequest).validate_python({"ledger": "delirium", "agent": "a", **request})
    return json.loads(await tool._execute(service, None, parsed, budget))  # type: ignore[arg-type]


async def test_a_titles_only_skim_is_recorded_as_title_only_until_the_abstract_is_shown(
    service: EvidenceLedgerService,
) -> None:
    _ledger(service, [str(n) for n in range(1, 151)])
    skim = await _ask(service, action="next_batch", titles_only=True, limit=150)
    assert len(skim["items"]) == 150 and skim["items"][0].endswith(" | 2020 | Trial " + skim["items"][0].split(" ")[0])
    assert ABSTRACT not in json.dumps(skim)
    pmids = [line.split(" | ")[0] for line in skim["items"]]

    first = await _ask(
        service, action="record", dispositions=[{"pmid": pmid, "decision": "exclude"} for pmid in pmids[:140]]
    )
    assert (first["accepted"], first["on_title_only"]) == (140, 140)

    # The ten kept records come back with their abstracts, in the order they were listed.
    batch = await _ask(service, action="next_batch", limit=10)
    assert [item["pmid"] for item in batch["items"]] == pmids[140:]
    # A later skim does not undo that the abstract was shown.
    await _ask(service, action="next_batch", titles_only=True, limit=10)
    second = await _ask(
        service, action="record", dispositions=[{"pmid": pmid, "decision": "exclude"} for pmid in pmids[140:]]
    )
    assert "on_title_only" not in second
    assert second["progress"]["decided_on_title_only"] == 140


async def test_records_cut_from_a_reply_by_the_budget_do_not_count_as_read(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2", "3", "4", "5", "6", "7", "8"])
    trimmed = await _ask(service, budget=1_500, action="next_batch", limit=8)
    shown = [item["pmid"] for item in trimmed["items"]]
    assert 1 <= len(shown) < 8
    decided = await _ask(
        service, action="record", dispositions=[{"pmid": str(n), "decision": "exclude"} for n in range(1, 9)]
    )
    assert decided["on_title_only"] == 8 - len(shown)


async def test_a_record_without_an_abstract_does_not_count_as_read(
    service: EvidenceLedgerService, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = records.fetch_details

    async def patchy(id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        rows = await fetch(id_list, max_age_seconds=max_age_seconds)
        return [
            {**row, "abstract": "" if row["pmid"] == "1" else ABSTRACT} for row in rows if row["pmid"] != "999999999"
        ]

    monkeypatch.setattr(records, "fetch_details", patchy)
    _ledger(service, ["1", "2", "999999999"])
    batch = await _ask(service, action="next_batch", limit=3)
    assert {item["pmid"]: item["abstract"] for item in batch["items"]} == {"1": "", "2": ABSTRACT, "999999999": None}

    decided = await _ask(
        service,
        action="record",
        dispositions=[{"pmid": item["pmid"], "decision": "exclude"} for item in batch["items"]],
    )
    assert (decided["accepted"], decided["on_title_only"]) == (3, 2)
    assert decided["progress"]["decided_on_title_only"] == 2


async def test_a_ledger_file_from_the_first_schema_is_upgraded_in_place(tmp_path: Path, records: Records) -> None:
    import sqlite3

    store = SQLiteEvidenceLedgerStore(tmp_path)
    service = EvidenceLedgerService(store, records)
    _ledger(service, ["1", "2"])
    await service.record("delirium", agent="a", dispositions=[{"pmid": "1", "decision": "include"}])
    with sqlite3.connect(store.path) as db:
        for table in ("dispositions", "leases"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN title_only")
        db.execute("PRAGMA user_version=1")

    assert service.read("delirium")["progress"]["included"] == 1  # read before any write upgrades it
    await service.record("delirium", agent="a", dispositions=[{"pmid": "2", "decision": "exclude"}])
    assert service.read("delirium")["progress"]["decided"] == 2
    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2


async def test_the_rest_of_a_batch_is_excluded_with_one_reason(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2", "3", "4"])
    await _ask(service, action="next_batch", limit=4)
    reply = await _ask(
        service,
        action="record",
        dispositions=[{"pmid": "1", "decision": "include"}],
        exclude="2, 3",
        reason="not a trial",
    )
    assert reply["accepted"] == 3
    # PMID 4 was in neither list, so it stays undecided instead of being excluded by silence.
    assert reply["progress"]["decided"] == 3


async def test_a_named_decision_outranks_the_exclude_shorthand(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2"])
    reply = await _ask(
        service, action="record", dispositions=[{"pmid": "1", "decision": "include"}], exclude="1,2", reason="off topic"
    )
    assert (reply["accepted"], reply["progress"]["included"], reply["progress"]["excluded"]) == (2, 1, 1)
    assert reply["exclude_skipped"]["pmids"] == ["1"]
