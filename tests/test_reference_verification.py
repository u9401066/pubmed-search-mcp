"""Tests for MCP-native reference verification.

This covers the first-stage workflow:
plain-text reference list -> parser -> PubMed evidence -> MCP JSON report.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.service import (
    MAX_REFERENCE_CHARS,
    MAX_REFERENCE_TEXT_BYTES,
    MAX_REFERENCES,
    MAX_SOURCE_NAME_CHARS,
    ReferenceVerificationInputError,
)
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.presentation.mcp_server.tools.reference_verification import register_reference_verification_tools


def _pubmed_page(items: list[dict[str, Any]], *, total: int | None = None) -> SourceSearchPage[dict[str, Any]]:
    return SourceSearchPage(
        source="pubmed",
        items=items,
        total=len(items) if total is None else total,
        query="reference lookup",
        metadata={"physical_query": "reference lookup", "query_executed": True},
    )


def _capture_tools(register_fn, *args):
    tools: dict[str, object] = {}
    mcp = MagicMock()

    def _tool(*decorator_args, **decorator_kwargs):
        del decorator_args, decorator_kwargs

        def _decorator(func):
            tools[func.__name__] = func
            return func

        return _decorator

    mcp.tool = _tool
    register_fn(mcp, *args)
    return tools


class TestReferenceVerificationService:
    async def test_timeout_does_not_wait_for_cancellation_resistant_provider(self):
        release = asyncio.Event()

        async def fetch(_pmids):
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return []

        self.searcher.fetch_details.side_effect = fetch
        service = ReferenceVerificationService(self.searcher, total_timeout_seconds=0.01)
        try:
            row = await asyncio.wait_for(service.verify_reference("PMID:12345678", index=1), timeout=0.2)
            assert row["status"] == "not_checked"
            assert service._task_supervisor.pending_count == 1
        finally:
            release.set()
            await service._task_supervisor.aclose()

    async def test_different_journal_with_shared_name_is_not_verified(self):
        self.searcher.fetch_details.return_value = [
            {
                "pmid": "12345678",
                "title": "Example title",
                "journal": "Science Advances",
                "year": "2024",
                "volume": "12",
                "pages": "1-9",
                "authors_full": [{"last_name": "Smith"}],
            }
        ]
        result = await self.service.verify_reference(
            "Smith J. Example title. Science. 2024;12:1-9. PMID:12345678",
            index=1,
        )
        assert result["status"] != "verified"
        assert "journal" in result["mismatched_fields"]

    async def test_malformed_batch_payload_falls_back_to_individual_resolution(self):
        self.searcher.verify_references.return_value = None
        self.searcher.fetch_details.return_value = None
        report = await self.service.verify_reference_list("Smith J. Example. Science. 2024;12:1-9.")
        assert len(report["results"]) == 1

    @pytest.mark.parametrize("timeout", [float("nan"), float("inf")])
    def test_rejects_nonfinite_deadline(self, timeout):
        with pytest.raises(ReferenceVerificationInputError):
            ReferenceVerificationService(self.searcher, total_timeout_seconds=timeout)

    @pytest.mark.parametrize("unit", ["2000 ", "2000. ", "(2000) a ", "2000 Jan "])
    def test_parsing_cost_is_linear_in_adversarial_entry_length(self, unit):
        # Parsing runs synchronously on the event loop before any upstream call,
        # and one request may carry 50 maximum-length entries. Year-dense input
        # used to cost O(years x length): 4x the text took ~3x longer per
        # character. Compare per-character cost instead of wall time so the
        # check does not depend on machine speed.
        def best_seconds(entry: str) -> float:
            best = float("inf")
            for _ in range(15):
                started = time.thread_time()  # what other processes take does not count
                self.service.parse_reference(entry, index=1)
                best = min(best, time.thread_time() - started)
            return best

        long_entry = (unit * (MAX_REFERENCE_CHARS // len(unit)))[:MAX_REFERENCE_CHARS].strip()
        short_entry = long_entry[: len(long_entry) // 4].strip()
        ratio = best_seconds(long_entry) / (4 * best_seconds(short_entry))

        assert ratio < 2.0, f"4x longer input cost {ratio:.1f}x more per character"

    def test_short_pmid_and_author_initial_block(self):
        parsed = self.service.parse_reference("Smith AB. Example. Science. 2024;12:1-9. PMID:123", index=1)
        assert parsed.pmid == "123"
        assert parsed.first_author == "Smith"

    def setup_method(self):
        self.searcher = MagicMock()
        self.searcher.find_by_citation = AsyncMock(return_value=None)
        self.searcher.verify_references = AsyncMock(return_value=[])
        self.searcher.fetch_details = AsyncMock(return_value=[])
        self.searcher.search_page = AsyncMock(return_value=_pubmed_page([], total=0))
        self.service = ReferenceVerificationService(self.searcher)

    def test_extract_references_from_numbered_block(self):
        reference_text = """
        1. Smith J. Example title. N Engl J Med. 2024;390(1):12-18.
        continuation line.

        2. Doe A. Another title. JAMA. 2023;330(4):44-50.
        """

        entries = self.service.extract_references(reference_text)

        assert len(entries) == 2
        assert entries[0].startswith("Smith J.")
        assert "continuation line" in entries[0]
        assert entries[1].startswith("Doe A.")

    def test_parse_reference_extracts_core_fields(self):
        parsed = self.service.parse_reference(
            "1. Smith J, Doe A. Example title. N Engl J Med. 2024;390(1):12-18. doi:10.1056/NEJMoa2400001 PMID:12345678",
            index=1,
        )

        assert parsed.first_author == "Smith"
        assert parsed.journal == "N Engl J Med"
        assert parsed.year == "2024"
        assert parsed.volume == "390"
        assert parsed.first_page == "12"
        assert parsed.doi == "10.1056/nejmoa2400001"
        assert parsed.pmid == "12345678"

    @pytest.mark.parametrize("limit", [0, -1, MAX_REFERENCES + 1, True])
    def test_rejects_invalid_reference_limit(self, limit):
        with pytest.raises(ReferenceVerificationInputError, match="max_references"):
            self.service.extract_references("Example reference", limit=limit)

    @pytest.mark.asyncio
    async def test_rejects_more_entries_than_requested_without_truncation(self):
        references = "\n".join(f"Reference {index}" for index in range(MAX_REFERENCES + 1))

        with pytest.raises(ReferenceVerificationInputError, match="more than max_references"):
            await self.service.verify_reference_list(references, limit=MAX_REFERENCES)

    @pytest.mark.asyncio
    async def test_rejects_oversized_reference_entry(self):
        with pytest.raises(ReferenceVerificationInputError, match="reference entry 1"):
            await self.service.verify_reference_list("x" * (MAX_REFERENCE_CHARS + 1))

    @pytest.mark.asyncio
    async def test_rejects_reference_text_over_utf8_byte_budget(self):
        reference_text = "文" * (MAX_REFERENCE_TEXT_BYTES // 3 + 1)

        with pytest.raises(ReferenceVerificationInputError, match="UTF-8 bytes"):
            await self.service.verify_reference_list(reference_text)

    @pytest.mark.asyncio
    async def test_rejects_unsafe_or_oversized_source_name(self):
        with pytest.raises(ReferenceVerificationInputError, match="single-line"):
            await self.service.verify_reference_list("Reference", source_name="file\nname")
        with pytest.raises(ReferenceVerificationInputError, match="characters"):
            await self.service.verify_reference_list(
                "Reference",
                source_name="x" * (MAX_SOURCE_NAME_CHARS + 1),
            )

    @pytest.mark.asyncio
    async def test_verify_reference_prefers_explicit_pmid(self):
        self.searcher.fetch_details = AsyncMock(
            return_value=[
                {
                    "pmid": "12345678",
                    "doi": "10.1056/NEJMoa2400001",
                    "title": "Example title",
                    "journal": "New England Journal of Medicine",
                    "journal_abbrev": "N Engl J Med",
                    "year": "2024",
                    "volume": "390",
                    "issue": "1",
                    "pages": "12-18",
                    "authors": ["Smith John", "Doe Alice"],
                    "authors_full": [
                        {"last_name": "Smith", "fore_name": "John"},
                        {"last_name": "Doe", "fore_name": "Alice"},
                    ],
                }
            ]
        )

        result = await self.service.verify_reference(
            "Smith J, Doe A. Example title. N Engl J Med. 2024;390(1):12-18. doi:10.1056/NEJMoa2400001 PMID:12345678",
            index=1,
        )

        assert result["status"] == "verified"
        assert result["resolution_method"] == "pmid"
        assert result["matched_article"]["pmid"] == "12345678"
        assert "doi" in result["matched_fields"]

    @pytest.mark.asyncio
    async def test_verify_reference_uses_ecitmatch_when_no_pmid(self):
        self.searcher.find_by_citation = AsyncMock(return_value="23456789")
        self.searcher.fetch_details = AsyncMock(
            return_value=[
                {
                    "pmid": "23456789",
                    "doi": "",
                    "title": "Another title",
                    "journal": "Journal of the American Medical Association",
                    "journal_abbrev": "JAMA",
                    "year": "2023",
                    "volume": "330",
                    "issue": "4",
                    "pages": "44-50",
                    "authors": ["Doe Alice"],
                    "authors_full": [{"last_name": "Doe", "fore_name": "Alice"}],
                }
            ]
        )

        result = await self.service.verify_reference(
            "Doe A. Another title. JAMA. 2023;330(4):44-50.",
            index=1,
        )

        assert result["status"] == "verified"
        assert result["resolution_method"] == "ecitmatch"
        assert result["comparison"]["journal"] is True
        assert result["comparison"]["first_page"] is True

    @pytest.mark.asyncio
    async def test_verify_reference_list_uses_batch_ecitmatch_workflow(self):
        self.searcher.verify_references = AsyncMock(
            return_value=[
                {
                    "journal": "JAMA",
                    "year": "2023",
                    "volume": "330",
                    "first_page": "44",
                    "author": "Doe",
                    "title": "Another title",
                    "pmid": "23456789",
                    "verified": True,
                }
            ]
        )
        self.searcher.find_by_citation = AsyncMock(side_effect=AssertionError("batch ECitMatch should be reused"))
        self.searcher.fetch_details = AsyncMock(
            return_value=[
                {
                    "pmid": "23456789",
                    "doi": "",
                    "title": "Another title",
                    "journal": "Journal of the American Medical Association",
                    "journal_abbrev": "JAMA",
                    "year": "2023",
                    "volume": "330",
                    "issue": "4",
                    "pages": "44-50",
                    "authors": ["Doe Alice"],
                    "authors_full": [{"last_name": "Doe", "fore_name": "Alice"}],
                }
            ]
        )

        result = await self.service.verify_reference_list("Doe A. Another title. JAMA. 2023;330(4):44-50.")

        assert result["success"] is True
        assert result["summary"]["verified"] == 1
        assert result["results"][0]["resolution_method"] == "ecitmatch"
        self.searcher.verify_references.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_verify_reference_is_unresolved_when_no_candidate_found(self):
        self.searcher.search_page = AsyncMock(return_value=_pubmed_page([], total=0))

        result = await self.service.verify_reference(
            "Unstructured reference with no matchable metadata",
            index=1,
        )

        assert result["status"] == "unresolved"
        assert result["matched_article"] is None
        assert result["review_required"] is True
        # Nothing was matched, so no field was compared and no notice was looked up.
        assert result["mismatched_fields"] == []
        assert result["integrity"]["status"] == "not_checked"

    @pytest.mark.asyncio
    async def test_upstream_failure_is_not_reported_as_unresolved(self):
        self.searcher.fetch_details = AsyncMock(side_effect=RuntimeError("upstream failed"))

        report = await self.service.verify_reference_list("PMID:12345")

        assert report["success"] is False
        assert report["status"] == "source_unavailable"
        assert report["summary"]["source_unavailable"] == 1
        assert report["summary"]["unresolved"] == 0
        assert report["results"][0]["status"] == "source_unavailable"
        assert report["results"][0]["source_errors"] == [
            {"source": "PubMed article details", "error": "upstream source unavailable"}
        ]

    @pytest.mark.asyncio
    async def test_mixed_upstream_outcome_returns_explicit_partial_report(self):
        async def fetch_details(pmids):
            if len(pmids) > 1:
                return []
            if pmids == ["12345"]:
                return [{"pmid": "12345", "authors": ["PMID"]}]
            raise RuntimeError("upstream failed")

        self.searcher.fetch_details = AsyncMock(side_effect=fetch_details)

        report = await self.service.verify_reference_list("PMID:12345\nPMID:67890")

        assert report["success"] is True
        assert report["status"] == "partial"
        assert report["partial"] is True
        assert report["assessed_count"] == 1
        assert report["not_assessed_count"] == 1
        assert [row["status"] for row in report["results"]] == ["verified", "source_unavailable"]

    @pytest.mark.asyncio
    async def test_total_timeout_marks_unfinished_rows_not_checked(self):
        async def slow_fetch(_pmids):
            await asyncio.sleep(1)
            return []

        self.searcher.fetch_details = AsyncMock(side_effect=slow_fetch)
        service = ReferenceVerificationService(self.searcher, total_timeout_seconds=0.01)

        report = await service.verify_reference_list("PMID:12345")

        assert report["success"] is False
        assert report["status"] == "timeout"
        assert report["timed_out"] is True
        assert report["summary"]["not_checked"] == 1
        assert report["summary"]["unresolved"] == 0

    @pytest.mark.asyncio
    async def test_single_reference_timeout_returns_not_checked(self, monkeypatch: pytest.MonkeyPatch):
        async def slow_verify(_parsed: object, **_: object) -> dict[str, object]:
            await asyncio.sleep(1)
            return {}

        service = ReferenceVerificationService(self.searcher, total_timeout_seconds=0.01)
        monkeypatch.setattr(service, "_verify_parsed_reference", slow_verify)

        result = await service.verify_reference("PMID:12345", index=1)

        assert result["status"] == "not_checked"
        assert result["review_required"] is True
        assert "time budget" in result["notes"][0]

    @pytest.mark.asyncio
    async def test_reference_workers_respect_concurrency_cap(self):
        active = 0
        max_active = 0

        async def fetch_details(pmids):
            nonlocal active, max_active
            if len(pmids) > 1:
                return []
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.005)
            active -= 1
            return [{"pmid": pmids[0], "authors": ["PMID"]}]

        self.searcher.fetch_details = AsyncMock(side_effect=fetch_details)
        service = ReferenceVerificationService(self.searcher, max_concurrency=3)
        references = "\n".join(f"PMID:{10000 + index}" for index in range(10))

        report = await service.verify_reference_list(references, limit=10)

        assert report["summary"]["verified"] == 10
        assert max_active == 3

    @pytest.mark.asyncio
    async def test_title_search_strips_embedded_quotes_without_year_filter(self):
        self.searcher.search_page = AsyncMock(return_value=_pubmed_page([], total=0))

        await self.service.verify_reference(
            'Smith J. Alpha "beta" gamma trial results. N Engl J Med. 2024;390(1):12-18.',
            index=1,
        )

        title_call = self.searcher.search_page.await_args_list[0]
        # The original title of a paper in another language is searched under a tag of its own.
        words = ("alpha", "beta", "gamma", "trial", "results")
        both = (" AND ".join(f"{word}[{tag}]" for word in words) for tag in ("ti", "tt"))
        assert title_call.args[0] == "(({}) OR ({}))".format(*both)
        assert "min_year" not in title_call.kwargs
        assert "max_year" not in title_call.kwargs


class TestReferenceVerificationTool:
    def test_registers_verify_reference_list(self):
        searcher = MagicMock()
        tools = _capture_tools(register_reference_verification_tools, searcher)

        assert "verify_reference_list" in tools

    @pytest.mark.asyncio
    async def test_verify_reference_list_tool_returns_json_report(self):
        searcher = MagicMock()
        searcher.fetch_details = AsyncMock(
            return_value=[
                {
                    "pmid": "12345678",
                    "doi": "10.1056/NEJMoa2400001",
                    "title": "Example title",
                    "journal": "New England Journal of Medicine",
                    "journal_abbrev": "N Engl J Med",
                    "year": "2024",
                    "volume": "390",
                    "issue": "1",
                    "pages": "12-18",
                    "authors": ["Smith John"],
                    "authors_full": [{"last_name": "Smith", "fore_name": "John"}],
                }
            ]
        )
        tools = _capture_tools(register_reference_verification_tools, searcher)

        result = json.loads(
            await tools["verify_reference_list"](
                reference_text="Smith J. Example title. N Engl J Med. 2024;390(1):12-18. PMID:12345678",
                source_name="references.txt",
                output_format="json",
            )
        )

        assert result["success"] is True
        assert result["source_name"] == "references.txt"
        assert result["summary"]["verified"] == 1
        assert result["results"][0]["status"] == "verified"

    @pytest.mark.asyncio
    async def test_verify_reference_list_tool_uses_safe_structured_errors(self):
        tools = _capture_tools(register_reference_verification_tools, MagicMock())

        result = json.loads(
            await tools["verify_reference_list"](
                reference_text="Reference",
                source_name="unsafe\nname",
                output_format="json",
            )
        )

        assert result["success"] is False
        assert result["tool"] == "verify_reference_list"
        assert "single-line" in result["error"]

    @pytest.mark.asyncio
    async def test_verify_reference_list_tool_sanitizes_generic_failures(self, monkeypatch):
        async def fail_verify(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("api_key=private-reference")

        monkeypatch.setattr(ReferenceVerificationService, "verify_reference_list", fail_verify)
        tools = _capture_tools(register_reference_verification_tools, MagicMock())

        result = json.loads(await tools["verify_reference_list"](reference_text="Reference", output_format="json"))

        assert result["success"] is False
        assert result["error"] == "Reference verification could not be completed"
        assert "private-reference" not in json.dumps(result)


@pytest.mark.parametrize(
    ("text", "entries"),
    [
        ("10.1000/a\n10.1000/b", ["10.1000/a", "10.1000/b"]),
        ("1. 10.1000/a\n2) 10.1000/b\n[3] Lee", ["10.1000/a", "10.1000/b", "Lee"]),
        ("References:\n1. Lee\nwrapped\n2. Wu", ["Lee wrapped", "Wu"]),
        # One odd line does not turn the lines after it into one entry.
        ("Lee\n2. Wu\nHo", ["Lee", "2. Wu", "Ho"]),
        ("Lee\n   wrapped\n\nWu\n   wrapped\n", ["Lee wrapped", "Wu wrapped"]),
        # Neither blank lines nor an indent alone say that lines belong together.
        ("Lee\nWu\n\nHo", ["Lee", "Wu", "Ho"]),
        ("Lee\n   Wu\n   Ho", ["Lee", "Wu", "Ho"]),
        ("References\n\n", []),
        # A title or an unknown heading does not stop a numbered list from being one.
        ("Tranexamic acid: a trial\n\n1. Lee\nwrapped\n2. Wu", ["Lee wrapped", "Wu"]),
        # But a work cited before the first number is kept.
        ("Ho A. Title. BMJ. 2018;3:4.\n[1] Lee\n[2] Wu", ["Ho A. Title. BMJ. 2018;3:4.", "Lee", "Wu"]),
        ("Lee\nWu\n3. Ho\n4. Li", ["Lee", "Wu", "3. Ho", "4. Li"]),
        # A wrapped PMID, year, page or term at a line start does not continue the count.
        ("1. Lee. PMID:\n34354587.\n2. Wu", ["Lee. PMID: 34354587.", "Wu"]),
        (
            "1. Lee. BMJ.\n2020. Epub.\n2. Wu, phase\n1056) and\n3. Ho",
            ["Lee. BMJ. 2020. Epub.", "Wu, phase 1056) and", "Ho"],
        ),
        ("[1] Lee\n[2] Wu. PMID:\n345. Epub", ["Lee", "Wu. PMID: 345. Epub"]),
        # Excerpts, a second part, repeated and unordered numbers are all kept.
        ("3. Lee\nwrapped\n7. Wu\n12. Ho", ["Lee wrapped", "Wu", "Ho"]),
        ("1. Lee\n2. Wu\n1. Ho\n2. Li\n3. Du", ["Lee", "Wu", "Ho", "Li", "Du"]),
        ("1. Lee\n1. Wu\n1. Ho", ["Lee", "Wu", "Ho"]),
        ("1. Lee\n2. Wu\n2. Ho\n3. Li", ["Lee", "Wu", "Ho", "Li"]),
        ("5. Lee\n3. Wu\n9. Ho", ["Lee", "Wu", "Ho"]),
        ("**1.** Lee\n**2.** Wu", ["Lee", "Wu"]),
        ("(1) Lee\n(2) Wu", ["Lee", "Wu"]),
        # A numbered title above a list without numbers does not hold the whole list.
        (
            "7. Included studies\nLee A. One. BMJ. 2018;3:4.\nWu B. Two. BMJ. 2019;4:5.",
            ["7. Included studies", "Lee A. One. BMJ. 2018;3:4.", "Wu B. Two. BMJ. 2019;4:5."],
        ),
        # A book above the first number has a year and is kept.
        ("Ho A. Manual. Boston: Press; 2014.\n1. Lee\n2. Wu", ["Ho A. Manual. Boston: Press; 2014.", "Lee", "Wu"]),
    ],
)
def test_a_list_is_split_without_hiding_an_entry(text: str, entries: list[str]) -> None:
    from pubmed_search.application.reference_verification.reference_list import split_reference_list

    assert split_reference_list(text) == entries


@pytest.mark.parametrize(
    "heading",
    [
        "## References",
        "**References**",
        "REFERENCES (40)",
        "Literature Cited",
        "**Works cited:**",
        "參考文獻：",
        "7. References",
        "7 References",
        "# 7.1. References",
        "References and notes",
        "Références",
        "References\n==========",
    ],
)
def test_a_heading_is_no_reference(heading: str) -> None:
    from pubmed_search.application.reference_verification.reference_list import split_reference_list

    assert split_reference_list(f"{heading}\n\n1. Lee\n   wrapped\n2. Wu") == ["Lee wrapped", "Wu"]
    assert split_reference_list(f"{heading}\nLee\nWu") == ["Lee", "Wu"]


@pytest.mark.parametrize("mark", ["{}. ", "[{}] ", "{}) "])
def test_a_wrapped_numbered_list_is_split_at_its_numbers_at_any_width(mark: str) -> None:
    from textwrap import wrap

    from pubmed_search.application.reference_verification.reference_list import split_reference_list

    references = [
        f"Lee {letter}, Wu B. Remimazolam (CNS 7056) in adults aged 65. J Anesth. 2020 Aug;34({number}):54{number}-553. "
        f"doi: 10.1007/s00540-020-0278{number}. PMID: 3241797{number}."
        for number, letter in enumerate("ABCDEFGHI", start=1)
    ]
    for width in range(30, 130):
        text = "\n".join("\n".join(wrap(mark.format(n) + item, width)) for n, item in enumerate(references, 1))
        entries = ["".join(entry.split()) for entry in split_reference_list(text)]
        assert entries == ["".join(item.split()) for item in references], width


def test_a_study_group_before_the_first_author_is_no_error() -> None:
    from pubmed_search.application.reference_verification.matching import build_comparison
    from pubmed_search.application.reference_verification.parsing import parse_reference_text

    article = {
        "pmid": "20554319",
        "authors_full": [{"collective_name": "CRASH-2 trial collaborators"}, {"last_name": "Shakur"}],
    }
    for author, agrees in (("Shakur H", True), ("Roberts I", False)):
        parsed = parse_reference_text(f"{author}. Effects of tranexamic acid. Lancet. 2010;376:23-32.", index=1)
        assert build_comparison(parsed, article)["first_author"] is agrees
