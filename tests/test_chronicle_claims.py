"""Mechanical checks of historical claims (``read_research_chronicle`` action ``check``).

Unit tests pin each claim kind's verdicts, including the difference between a
contradicted claim (the record shows the opposite) and an unsupported one (an
incomplete record does not show it). Fixture tests check claims about the two
frozen PubMed populations. Service and tool tests check that an iCite outage
leaves structure claims verifiable and that the request schema is strict.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from pubmed_search.application.chronicle import ChronicleService, ChronicleStore
from pubmed_search.application.chronicle.claims import HistoricalClaim, verify_claims
from pubmed_search.application.chronicle.knowledge_flow import CitationRecord
from pubmed_search.shared.exceptions import ServiceUnavailableError
from tests.test_chronicle import BASE_EVENTS, FakeEvidenceProvider, _chronicle_read_request
from tests.test_chronicle_knowledge_flow import (
    KETAMINE,
    REMIMAZOLAM,
    FakeCitationSource,
    citation_world,
    structure_tools,  # noqa: F401 - pytest fixture
)


def records() -> dict[str, CitationRecord]:
    return {
        "1": CitationRecord(pmid="1", year=2010),
        "2": CitationRecord(pmid="2", year=2012, references=("1",)),
        "3": CitationRecord(pmid="3", year=2012, references=("2",)),
        "4": CitationRecord(pmid="4", year=2015),
    }


STRUCTURE: dict[str, Any] = {
    "status": "ok",
    "time_model": {"valid_time": {"cut_year": None}},
    "population": {"years": [2010, 2015]},
    "main_path": {"all_literature": ["1", "2", "3"], "primary_studies": ["1", "3"]},
    "roots": [{"pmid": "900", "citing_papers": 3, "share": 0.75}],
}


def verdict(claim: HistoricalClaim, structure: dict[str, Any] | None = STRUCTURE, **kwargs: Any) -> dict[str, Any]:
    return verify_claims([claim], structure=structure, records=records(), **kwargs)["claims"][0]


class TestClaimVerdicts:
    def test_precedes_uses_publication_years_and_refuses_to_order_one_year(self):
        assert verdict(HistoricalClaim("precedes", "1", other="2"))["verdict"] == "supported"
        assert verdict(HistoricalClaim("precedes", "4", other="2"))["verdict"] == "contradicted"
        same_year = verdict(HistoricalClaim("precedes", "2", other="3"))
        assert same_year["verdict"] == "unverifiable"
        assert "2012" in same_year["reason"]

    def test_builds_on_separates_impossible_from_merely_unlisted(self):
        direct = verdict(HistoricalClaim("builds_on", "3", other="2"))
        assert direct["verdict"] == "supported"
        assert direct["evidence"]["references_with_pmid"] == 1

        assert verdict(HistoricalClaim("builds_on", "2", other="4"))["verdict"] == "contradicted"
        assert verdict(HistoricalClaim("builds_on", "3", other="1"))["verdict"] == "not_supported"
        assert verdict(HistoricalClaim("builds_on", "4", other="1"))["verdict"] == "unverifiable"
        assert verdict(HistoricalClaim("builds_on", "77", other="1"))["verdict"] == "unverifiable"

    def test_structure_claims_are_judged_on_the_stored_revision(self):
        on_path = verdict(HistoricalClaim("on_main_path", "2"))
        assert on_path["verdict"] == "supported"
        assert on_path["evidence"]["on_primary_studies"] is False
        assert verdict(HistoricalClaim("on_main_path", "2", path="primary_studies"))["verdict"] == "contradicted"
        assert verdict(HistoricalClaim("root", "900"))["verdict"] == "supported"
        assert verdict(HistoricalClaim("root", "901"))["verdict"] == "not_supported"

    def test_published_by_and_earliest(self):
        assert verdict(HistoricalClaim("published_by", "2", year=2012))["verdict"] == "supported"
        assert verdict(HistoricalClaim("published_by", "4", year=2012))["verdict"] == "contradicted"
        assert verdict(HistoricalClaim("earliest_in_population", "1"))["verdict"] == "supported"
        assert verdict(HistoricalClaim("earliest_in_population", "2"))["verdict"] == "contradicted"

    def test_without_a_structure_only_structure_claims_become_unverifiable(self):
        report = verify_claims(
            [HistoricalClaim("on_main_path", "2"), HistoricalClaim("precedes", "1", other="2")],
            structure=None,
            records=records(),
        )

        assert [item["verdict"] for item in report["claims"]] == ["unverifiable", "supported"]
        assert report["limits"]

    def test_without_icite_year_and_citation_claims_become_unverifiable(self):
        report = verify_claims(
            [HistoricalClaim("root", "900"), HistoricalClaim("builds_on", "3", other="2")],
            structure=STRUCTURE,
            records={},
            records_available=False,
        )

        assert [item["verdict"] for item in report["claims"]] == ["supported", "unverifiable"]
        assert report["counts"] == {"supported": 1, "contradicted": 0, "not_supported": 0, "unverifiable": 1}

    def test_an_as_of_chronicle_flags_papers_published_after_its_cut(self):
        cut = {**STRUCTURE, "time_model": {"valid_time": {"cut_year": 2012}}}

        report = verify_claims([HistoricalClaim("precedes", "2", other="4")], structure=cut, records=records())

        assert report["claims"][0]["after_cut"] == ["4"]
        assert report["cut_year"] == 2012
        assert "hindsight" in report["limits"][0]

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"kind": "first_ever", "pmid": "1"}, "Unknown claim kind"),
            ({"kind": "precedes", "pmid": "1"}, "second PMID"),
            ({"kind": "published_by", "pmid": "1"}, "needs a year"),
            ({"kind": "root", "pmid": "PMID1"}, "ASCII digits"),
            ({"kind": "on_main_path", "pmid": "1", "path": "reviews"}, "path must be"),
        ],
    )
    def test_malformed_claims_are_rejected(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            HistoricalClaim(**kwargs)

    def test_claim_count_is_bounded(self):
        with pytest.raises(ValueError, match="at least one"):
            verify_claims([], structure=STRUCTURE, records={})
        with pytest.raises(ValueError, match="At most 25"):
            verify_claims([HistoricalClaim("root", "900")] * 26, structure=STRUCTURE, records={})


class TestFixtureClaims:
    def test_remimazolam_history_claims(self):
        structure = REMIMAZOLAM.structure()
        claims = [
            HistoricalClaim("on_main_path", "17585216"),
            HistoricalClaim("on_main_path", "30292760", path="primary_studies"),
            HistoricalClaim("precedes", "17585216", other="30292760"),
            HistoricalClaim("earliest_in_population", "17585216"),
        ]

        report = verify_claims(claims, structure=structure, records=REMIMAZOLAM.records)

        assert [item["verdict"] for item in report["claims"]] == ["supported"] * 4

    def test_ketamine_roots_and_citations(self):
        structure = KETAMINE.structure()
        citing = next(
            pmid for pmid, item in sorted(KETAMINE.records.items()) if "16894061" in item.references and item.year
        )

        report = verify_claims(
            [
                HistoricalClaim("root", "16894061"),
                HistoricalClaim("root", "10686270"),
                HistoricalClaim("builds_on", citing, other="16894061"),
            ],
            structure=structure,
            records=KETAMINE.records,
        )

        assert [item["verdict"] for item in report["claims"]] == ["supported", "supported", "supported"]

    def test_a_2019_account_citing_later_work_is_flagged(self):
        structure = REMIMAZOLAM.structure(as_of_year=2019)
        later = next(pmid for pmid, item in sorted(REMIMAZOLAM.records.items()) if item.year and item.year > 2020)

        report = verify_claims(
            [HistoricalClaim("published_by", later, year=2019)], structure=structure, records=REMIMAZOLAM.records
        )

        assert report["claims"][0]["verdict"] == "contradicted"
        assert report["claims"][0]["after_cut"] == [later]


class FailingRecords(FakeCitationSource):
    """A citation source whose iCite record lookups can be switched off."""

    fail_records = False

    async def citation_records(self, pmids: list[str]) -> dict[str, CitationRecord]:
        if self.fail_records:
            raise ServiceUnavailableError("down", service="NIH iCite")
        return await super().citation_records(pmids)


class TestServiceCheck:
    async def test_check_reports_verdicts_with_the_revision_and_times(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )
        snapshot = await service.build(topic="drug X")

        report = await service.check(
            snapshot,
            [HistoricalClaim("builds_on", "3", other="2"), HistoricalClaim("on_main_path", "4")],
        )

        assert report["chronicle_id"] == snapshot.chronicle_id
        assert report["revision"] == 1
        assert report["recorded_at"] == snapshot.updated_at
        assert [item["verdict"] for item in report["claims"]] == ["supported", "supported"]

    async def test_an_icite_outage_leaves_structure_claims_verifiable(self, tmp_path):
        source = FailingRecords(citation_world())
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), source)
        snapshot = await service.build(topic="drug X")
        source.fail_records = True

        report = await service.check(
            snapshot,
            [HistoricalClaim("on_main_path", "4"), HistoricalClaim("precedes", "1", other="2")],
        )

        assert [item["verdict"] for item in report["claims"]] == ["supported", "unverifiable"]


class TestToolCheck:
    async def test_check_returns_json_verdicts(self, structure_tools):  # noqa: F811
        built = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="json"))
        chronicle_id = built["chronicle_id"]

        body = json.loads(
            await structure_tools["read_research_chronicle"](
                request=_chronicle_read_request(
                    "check",
                    chronicle_id=chronicle_id,
                    claims=[
                        {"kind": "precedes", "earlier": "1", "later": "4"},
                        {"kind": "builds_on", "pmid": "5", "on": "4"},
                        {"kind": "on_main_path", "pmid": "3", "path": "primary_studies"},
                        {"kind": "published_by", "pmid": "5", "year": 2020},
                    ],
                )
            )
        )

        assert [item["verdict"] for item in body["claims"]] == ["supported", "supported", "supported", "contradicted"]
        assert body["claims"][1]["claim"] == {"kind": "builds_on", "pmid": "5", "other": "4"}

    @pytest.mark.parametrize(
        "claim",
        [
            {"kind": "builds_on", "pmid": "5"},
            {"kind": "precedes", "earlier": "1", "later": "4", "note": "extra"},
            {"kind": "first_ever", "pmid": "1"},
            {"kind": "root", "pmid": "0123"},
        ],
    )
    def test_the_claim_schema_is_strict(self, claim):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            _chronicle_read_request("check", chronicle_id="drug-x", claims=[claim])
