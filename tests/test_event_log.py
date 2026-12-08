"""Tenant event log: the seam through which bounded contexts learn each other's facts.

Store tests pin the log's contract (one sequence, idempotent facts, reads that
never create files, failures reported as ``EventLogError``). Cross-context
tests check the two flows it carries today: a retraction an evidence-ledger
check observes reaches a chronicle revision recorded earlier, and one a
chronicle build observes reaches a ledger's summary, without either context
re-reading PubMed or knowing about the other.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from pubmed_search.application.chronicle import ChronicleService, ChronicleStore
from pubmed_search.application.event_log import EventLogError, integrity_observations, record_events
from pubmed_search.application.evidence_ledger import EvidenceLedgerService
from pubmed_search.domain.value_objects.domain_events import (
    CHRONICLE_REVISION_RECORDED,
    INTEGRITY_OBSERVED,
    DomainEvent,
    integrity_observed,
)
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from tests.test_chronicle import BASE_EVENTS, FakeEvidenceProvider, _chronicle_read_request
from tests.test_chronicle_knowledge_flow import (
    FakeCitationSource,
    citation_world,
    structure_tools,  # noqa: F401 - pytest fixture
)
from tests.test_evidence_ledger import Records

if TYPE_CHECKING:
    from pathlib import Path

    from pubmed_search.domain.entities.chronicle import ChronicleSnapshot


def fact(pmid: str, status: str = "retracted", producer: str = "test") -> DomainEvent:
    return integrity_observed(pmid, status, producer=producer)


class TestSQLiteEventLog:
    def test_events_get_one_increasing_sequence_and_a_transaction_time(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)

        first = log.append([fact("1"), fact("2")])
        second = log.append([fact("3")])

        assert [item.sequence for item in [*first, *second]] == [1, 2, 3]
        assert first[0].recorded_at == first[1].recorded_at
        assert [item.event.subject for item in log.read()] == ["pmid:1", "pmid:2", "pmid:3"]
        assert [item.sequence for item in log.read(after=1)] == [2, 3]

    def test_observing_the_same_fact_again_keeps_the_first_observation(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        [first] = log.append([fact("1", producer="chronicle")])

        assert log.append([fact("1", producer="evidence_ledger")]) == []
        [kept] = log.read()
        assert kept.sequence == first.sequence
        assert kept.event.producer == "chronicle"
        assert len(log.append([fact("1", status="expression_of_concern")])) == 1

    def test_reads_filter_by_type_and_subject(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        log.append([fact("1"), DomainEvent(type="other.event", subject="pmid:1", producer="test"), fact("2")])

        assert [item.event.type for item in log.read(subjects=["pmid:1"])] == [INTEGRITY_OBSERVED, "other.event"]
        assert [item.event.subject for item in log.read(types=[INTEGRITY_OBSERVED])] == ["pmid:1", "pmid:2"]
        assert log.read(subjects=[]) == []
        assert len(log.read(limit=1)) == 1

    def test_two_handles_on_one_directory_share_the_log(self, tmp_path: Path):
        SQLiteEventLog(tmp_path).append([fact("1")])

        assert [item.event.subject for item in SQLiteEventLog(tmp_path).read()] == ["pmid:1"]

    def test_reading_a_tenant_without_events_creates_no_file(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path / "tenant")

        assert log.read() == []
        assert not log.path.exists()

    def test_storage_failures_are_event_log_errors_and_never_reach_producers(self, tmp_path: Path):
        blocked = tmp_path / "file"
        blocked.write_text("not a directory")
        log = SQLiteEventLog(blocked)

        with pytest.raises(EventLogError):
            log.append([fact("1")])
        assert record_events(log, [fact("1")]) == []
        assert record_events(None, [fact("1")]) == []

    def test_only_notable_integrity_statuses_are_facts(self):
        with pytest.raises(ValueError, match="not one of"):
            integrity_observed("1", "ok", producer="test")

    def test_recorded_events_serialize_with_their_schema(self, tmp_path: Path):
        [recorded] = SQLiteEventLog(tmp_path).append([fact("7", producer="evidence_ledger")])

        assert recorded.to_dict() == {
            "schema": "pubmed-search-event/v1",
            "sequence": 1,
            "recorded_at": recorded.recorded_at,
            "type": INTEGRITY_OBSERVED,
            "subject": "pmid:7",
            "producer": "evidence_ledger",
            "data": {"pmid": "7", "status": "retracted", "context": {}},
        }


# ── Facts crossing bounded contexts ─────────────────────────────────────────


async def build_chronicle(tmp_path: Path, log: SQLiteEventLog) -> tuple[ChronicleService, ChronicleSnapshot]:
    service = ChronicleService(
        FakeEvidenceProvider(BASE_EVENTS),
        ChronicleStore(tmp_path / "chronicles"),
        FakeCitationSource(citation_world()),
        log,
    )
    return service, await service.build(topic="drug X")


async def complete_ledger(
    tmp_path: Path, log: SQLiteEventLog | None, records: Records, pmids: list[str]
) -> EvidenceLedgerService:
    ledger = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), records, events=log)
    ledger.create("delirium", "Does X prevent delirium?", ["X prevents delirium"])
    ledger.seed_pmids("delirium", pmids, agent="planner")
    await ledger.record("delirium", agent="a", dispositions=[{"pmid": pmid, "decision": "include"} for pmid in pmids])
    await ledger.record(
        "delirium",
        agent="a",
        findings=[
            {"pmid": pmid, "claim_id": "c1", "direction": "supports", "quote": "odds ratio 0.35"} for pmid in pmids
        ],
    )
    return ledger


class TestCrossContextFacts:
    async def test_a_build_records_its_revision_and_the_retractions_it_observed(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        _, snapshot = await build_chronicle(tmp_path, log)

        events = log.read()
        assert [item.event.type for item in events] == [CHRONICLE_REVISION_RECORDED, INTEGRITY_OBSERVED]
        assert events[0].event.data["revision"] == 1
        assert events[1].event.data == {
            "pmid": "3",
            "status": "retracted",
            "context": {"chronicle_id": snapshot.chronicle_id, "revision": 1, "on_main_path": True},
        }

    async def test_a_ledger_check_reaches_an_earlier_chronicle_revision(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        service, snapshot = await build_chronicle(tmp_path, log)
        records = Records()
        ledger = await complete_ledger(tmp_path, log, records, ["1"])

        records.retracted.add("1")
        await ledger.check("delirium")
        learned = service.integrity_learned_elsewhere(snapshot)

        assert learned is not None
        assert [(item["pmid"], item["status"], item["producer"], item["when"]) for item in learned] == [
            ("1", "retracted", "evidence_ledger", "after")
        ]
        assert learned[0]["context"] == {"ledger": "delirium"}

    async def test_retractions_a_revision_already_flags_are_not_repeated(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        service, snapshot = await build_chronicle(tmp_path, log)

        assert service.integrity_learned_elsewhere(snapshot) == []

    async def test_a_chronicle_build_reaches_a_ledger_summary(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        ledger = await complete_ledger(tmp_path, log, Records(), ["1", "3"])
        await build_chronicle(tmp_path, log)

        summary = await ledger.summary("delirium")

        assert summary["integrity_flags"] == []
        assert [(item["pmid"], item["study"], item["producer"]) for item in summary["integrity_events"]] == [
            ("3", "3", "chronicle")
        ]

    async def test_without_a_log_consumers_report_nothing_rather_than_none_found(self, tmp_path: Path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )
        snapshot = await service.build(topic="drug X")
        ledger = await complete_ledger(tmp_path, None, Records(), ["1"])

        assert service.integrity_learned_elsewhere(snapshot) is None
        assert "integrity_events" not in await ledger.summary("delirium")

    def test_observations_are_read_in_chunks_for_large_revisions(self, tmp_path: Path):
        log = SQLiteEventLog(tmp_path)
        log.append([fact(str(pmid)) for pmid in range(1, 1001)])

        found = integrity_observations(log, [str(pmid) for pmid in range(1, 1001, 2)])

        assert len(found) == 500


class TestChronicleToolSurface:
    async def test_summary_and_structure_show_integrity_learned_outside_the_revision(
        self,
        structure_tools,  # noqa: F811
        tmp_path: Path,
    ):
        built = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="json"))
        SQLiteEventLog(tmp_path).append([fact("2", producer="evidence_ledger")])

        summary = await structure_tools["read_research_chronicle"](
            request=_chronicle_read_request("load", chronicle_id=built["chronicle_id"])
        )
        structure = json.loads(
            await structure_tools["read_research_chronicle"](
                request=_chronicle_read_request("load", chronicle_id=built["chronicle_id"], output="structure")
            )
        )

        assert "Integrity learned outside this revision" in summary
        assert "PMID 2: retracted" in summary
        assert [item["pmid"] for item in structure["integrity_learned_elsewhere"]] == ["2"]
