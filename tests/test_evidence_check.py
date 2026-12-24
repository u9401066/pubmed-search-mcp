"""Pre-delivery evidence check: quote grounding rules, the service and the MCP tool."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from pubmed_search.application.evidence_check import (
    MAX_CHECK_ITEMS,
    EvidenceCheckInputError,
    EvidenceCheckService,
    EvidenceItem,
)
from pubmed_search.domain.services.quote_grounding import normalize_text, number_in_text, quote_in_source
from pubmed_search.presentation.mcp_server.tools.evidence_check import (
    EvidenceItemInput,
    register_evidence_check_tools,
)

ABSTRACT = (
    "Dexmedetomidine for ICU sedation. BACKGROUND: Delirium is common. RESULTS: A total of 1,204 patients "
    "were randomised. Delirium occurred in 9% vs 23% (odds ratio 0.35; 95% CI 0.22–0.54)."
)


class FakeSearcher:
    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[list[str]] = []

    async def fetch_details(self, pmids: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        if max_age_seconds is not None:  # Notice titles, unlike the status itself, may come from the cache.
            assert max_age_seconds == 0, "integrity checks must read fresh records"
            self.calls.append(list(pmids))
        return [self.rows[pmid] for pmid in pmids if pmid in self.rows]


def _row(pmid: str, **extra: Any) -> dict[str, Any]:
    return {"pmid": pmid, "title": "Dexmedetomidine for ICU sedation.", "abstract": ABSTRACT[34:], **extra}


class TestQuoteGrounding:
    def test_quotes_match_after_normalization_and_in_order(self) -> None:
        assert quote_in_source("RESULTS: A total of 1,204 patients  were randomised.", ABSTRACT)
        assert quote_in_source("“odds ratio 0.35; 95% CI 0.22-0.54”", ABSTRACT)
        assert quote_in_source("1,204 patients ... odds ratio 0.35", ABSTRACT)
        assert not quote_in_source("odds ratio 0.35 ... 1,204 patients", ABSTRACT)
        assert not quote_in_source("Dexmedetomidine reduced delirium", ABSTRACT)
        assert not quote_in_source("  ", ABSTRACT)

    def test_inline_markup_matches_either_way(self) -> None:
        # The server keeps PubMed's inline tags; E-utilities XML text drops them.
        tagged = "a highly selective α<sub>2</sub> adrenoceptor agonist at 0.4 μg kg<sup>-1</sup> h<sup>-1</sup>"
        plain = "a highly selective α2 adrenoceptor agonist at 0.4 μg kg-1 h-1"
        assert quote_in_source(plain, tagged)
        assert quote_in_source(tagged, plain)
        assert quote_in_source("p&lt;0.05", "difference (p<0.05) in delirium")
        assert normalize_text("p<0.05 and <b>bold</b> <in vitro>") == "p<0.05 and bold <in vitro>"

    def test_normalize_text_folds_case_dashes_quotes_and_space(self) -> None:
        assert normalize_text("  A–B “C”  ") == 'a-b "c"'

    def test_number_must_be_a_whole_number_of_the_text(self) -> None:
        assert number_in_text(1204, "A total of 1,204 patients")
        assert number_in_text(1204, "A total of 1 204 patients")
        assert not number_in_text(120, "A total of 1,204 patients")
        assert not number_in_text(35, "odds ratio 0.35")
        assert not number_in_text(True, "1 patient")
        assert not number_in_text(0, "0 events")
        assert not number_in_text("1204", "1204 patients")


class TestEvidenceCheckService:
    async def test_grounded_answer_passes(self) -> None:
        searcher = FakeSearcher({"1": _row("1"), "2": _row("2")})
        report = await EvidenceCheckService(searcher).check(
            [EvidenceItem("1", "A total of 1,204 patients were randomised", 1204), EvidenceItem("2")],
            expected_pmids=["1", "2"],
        )
        assert report.passed
        assert report.to_dict()["coverage"] == {"expected": 2, "missing": [], "outside": [], "duplicates": []}
        assert searcher.calls == [["1", "2"]]

    async def test_reports_each_problem_against_its_item(self) -> None:
        searcher = FakeSearcher({"1": _row("1"), "2": _row("2")})
        report = await EvidenceCheckService(searcher).check(
            [
                EvidenceItem("1", "Delirium was halved in 1,204 patients", label="row 1"),
                EvidenceItem("2", "A total of 1,204 patients were randomised", 1200),
                EvidenceItem("2", number=23),
                EvidenceItem("doi:10.1/x"),
                EvidenceItem("99"),
            ]
        )
        items = report.to_dict()["items"]
        problems = {(item["index"], item["pmid"]): list(item["problems"]) for item in items if item["problems"]}
        assert problems == {
            (1, "1"): ["quote is not verbatim in the PubMed title or abstract"],
            (2, "2"): ["number 1200 does not appear in its quote"],
            (3, "2"): ["number has no quote to check it against"],
            (4, "doi:10.1/x"): ["not a PubMed ID"],
        }
        assert report.unknown_pmids == ["99"]
        assert items[0]["label"] == "row 1"
        assert [(item["quote"], item["number"]) for item in items] == [
            ("fail", "not_given"),
            ("ok", "fail"),
            ("not_given", "not_checked"),
            ("not_given", "not_given"),
            ("not_given", "not_given"),
        ]
        assert [item["in_pubmed"] for item in items] == [True, True, True, False, False]
        assert not report.passed

    async def test_coverage_against_an_expected_set(self) -> None:
        searcher = FakeSearcher({pmid: _row(pmid) for pmid in ("1", "2", "3")})
        report = await EvidenceCheckService(searcher).check(
            [EvidenceItem("1"), EvidenceItem("1"), EvidenceItem("3")], expected_pmids=["1", " 2 ", "2"]
        )
        assert (report.expected, report.missing, report.outside, report.duplicates) == (2, ["2"], ["3"], ["1"])
        assert not report.passed

    async def test_retracted_records_and_cited_notices_are_flagged(self) -> None:
        searcher = FakeSearcher(
            {
                "1": _row("1", publication_types=["Journal Article", "Retracted Publication"]),
                "2": _row("2", publication_types=["Retraction of Publication"]),
                "3": _row("3", publication_types=["Journal Article"], comments_corrections=[]),
            }
        )
        report = await EvidenceCheckService(searcher).check([EvidenceItem("1"), EvidenceItem("2"), EvidenceItem("3")])
        assert report.flagged == [{"pmid": "1", "status": "retracted"}, {"pmid": "2", "status": "notice_record"}]
        assert not report.passed

    @pytest.mark.parametrize("link", ["UpdateOf", "RepublishedFrom", "CorrectedandRepublishedFrom"])
    async def test_a_newer_version_of_an_article_is_not_a_notice(self, link: str) -> None:
        # PMID 30073665, a Cochrane review that updates its 2013 version.
        review = _row(
            "30073665",
            publication_types=["Journal Article", "Meta-Analysis", "Systematic Review"],
            comments_corrections=[{"ref_type": link, "pmid": "23450531"}],
        )
        report = await EvidenceCheckService(FakeSearcher({"30073665": review})).check([EvidenceItem("30073665")])
        assert report.passed
        assert "NOTICE RECORD" not in await _capture_tool(FakeSearcher({"30073665": review}))(
            items=[EvidenceItemInput(pmid="30073665")]
        )

    async def test_rejects_empty_and_oversized_answers(self) -> None:
        service = EvidenceCheckService(FakeSearcher({}))
        with pytest.raises(EvidenceCheckInputError):
            await service.check([])
        with pytest.raises(EvidenceCheckInputError):
            await service.check([EvidenceItem(str(i)) for i in range(MAX_CHECK_ITEMS + 1)])


def _capture_tool(searcher: Any) -> Any:
    tools: dict[str, Any] = {}
    mcp = MagicMock()

    def _tool(*_args: Any, **_kwargs: Any) -> Any:
        def _decorator(func: Any) -> Any:
            tools[func.__name__] = func
            return func

        return _decorator

    mcp.tool = _tool
    register_evidence_check_tools(mcp, searcher)
    return tools["evidence_check"]


class TestEvidenceCheckTool:
    async def test_json_and_markdown_reports(self) -> None:
        tool = _capture_tool(FakeSearcher({"1": _row("1", publication_types=["Retracted Publication"])}))
        items = [EvidenceItemInput(pmid="1", quote="not in the abstract", label="row 1")]
        payload = json.loads(await tool(items=items, expected_pmids=["1", "2"], output_format="json"))
        assert payload["tool"] == "evidence_check"
        assert payload["passed"] is False
        assert payload["coverage"]["missing"] == ["2"]
        assert payload["scope"] == "quotes are matched against PubMed titles and abstracts"

        text = await tool(items=items, expected_pmids=["1", "2"])
        assert "problems found" in text
        assert "1. PMID 1 (row 1): FAIL: quote is not verbatim" in text
        assert "1. PMID abc: FAIL: not a PubMed ID" in await tool(items=[EvidenceItemInput(pmid="abc")])
        assert "integrity RETRACTED" in text
        assert "Expected but not cited: 2" in text

    async def test_every_item_has_a_line_and_corrections_name_their_notice(self) -> None:
        corrected = _row("2", comments_corrections=[{"ref_type": "ErratumIn", "pmid": "20"}])
        rows = {
            "1": _row("1", comments_corrections=[]),
            "2": corrected,
            "20": {"pmid": "20", "title": "Erratum to <b>sedation</b> table 2.", "year": "2021"},
        }
        text = await _capture_tool(FakeSearcher(rows))(
            items=[
                EvidenceItemInput(pmid="1", quote="1,204 patients", number=1204),
                EvidenceItemInput(pmid="2"),
                EvidenceItemInput(pmid="99"),
            ]
        )
        assert "1. PMID 1: quote ok; number ok; integrity none found" in text
        # A correction is shown but does not fail the item; provider text stays inert Markdown.
        assert "2. PMID 2: quote not given; integrity corrected: 20 2021" in text and "<b>" not in text
        assert "3. PMID 99: FAIL: no such record in PubMed" in text
        assert "1 of 3 items failed: item 3\n" in text

    async def test_upstream_failure_is_a_retryable_error_not_a_verdict(self) -> None:
        class Failing:
            async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
                raise TimeoutError

        tool = _capture_tool(Failing())
        payload = json.loads(await tool(items=[EvidenceItemInput(pmid="1")], output_format="json"))
        assert "passed" not in payload
        assert "Retry the same call" in json.dumps(payload)

    def test_input_items_reject_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            EvidenceItemInput(pmid="1", quote="x", source="full text")  # type: ignore[call-arg]
