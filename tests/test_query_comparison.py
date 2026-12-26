"""Per-block PubMed counts, known-paper checks, provider failure and recoverable evidence."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from mcp.client import Client

from pubmed_search.application.search import query_comparison
from pubmed_search.application.search.query_comparison import QueryComparison, compare_queries
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
from pubmed_search.presentation.mcp_server.server import create_server
from pubmed_search.presentation.mcp_server.tools import agent_output
from pubmed_search.shared.exceptions import APIError
from pubmed_search.shared.tenancy import ANONYMOUS_HTTP_TENANT

if TYPE_CHECKING:
    from pathlib import Path


def observation(count: int, *pmids: str, warnings: list[str] | None = None) -> dict[str, Any]:
    return {"count": count, "pmids": list(pmids), "translation": "PubMed translation", "warnings": warnings or []}


class PubMed:
    """Answers Boolean probes over a small literature: ``{pmid: the clauses it matches}``."""

    def __init__(self, records: dict[str, str], warnings: dict[str, str] | None = None) -> None:
        self.records, self.warnings = records, warnings or {}
        self.queries: list[str] = []
        self.failures: dict[str, int] = {}

    async def __call__(self, query: str, limit: int) -> dict[str, Any]:
        self.queries.append(query)
        for part, left in self.failures.items():
            if part in query and left:
                self.failures[part] -= 1
                raise APIError("unavailable")
        required, _, excluded = query.partition(" NOT ")
        names = {name for name in "ABCD" if f"({name.lower()}lause)" in required}
        dropped = {name for name in "ABCD" if f"({name.lower()}lause)" in excluded}
        seeds = {part.strip("() ").removesuffix("[uid]") for part in query.split(" OR ")} if "[uid]" in query else None
        if seeds is not None:
            seeds = {item.split(" AND (")[-1] for item in seeds}
        found = [
            pmid
            for pmid, matched in self.records.items()
            if names <= set(matched) and not dropped & set(matched) and (seeds is None or pmid in seeds)
        ]
        warnings = [text for name, text in self.warnings.items() if name in names]
        return observation(len(found), *found[:limit], warnings=warnings)


BLOCKS = {"A": "alause", "B": "blause", "C": "clause"}


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(query_comparison, "RETRY_DELAY", 0)


async def test_every_block_reports_its_count_the_running_total_and_the_effect_of_dropping_it():
    pubmed = PubMed({"1": "ABC", "2": "AB", "3": "AB", "4": "AC", "5": "BC", "6": "A"})
    summary, files = await compare_queries(None, QueryComparison(blocks=BLOCKS), pubmed)

    assert summary["status"] == "ok" and summary["total"] == 1
    assert [(row["block"], row["count"], row["cumulative"], row["added_if_dropped"]) for row in summary["blocks"]] == [
        ("A", 5, 5, 1),
        ("B", 4, 3, 1),
        ("C", 3, 1, 2),
    ]
    assert summary["blocks"][2]["sample_added"] == ["2", "3"]
    assert files["drop-B.json"]["relaxed_query"] == "(alause) AND (clause)"
    assert files["plan.json"]["baseline"]["query"] == "(alause) AND (blause) AND (clause)"


async def test_missed_seeds_are_titled_and_name_each_block_that_loses_them():
    pubmed = PubMed({"1": "ABCD", "2": "ABD", "3": "D", "4": "ABC"})

    async def titles(pmids: list[str]) -> dict[str, str]:
        return {pmid: f"Paper {pmid}" for pmid in pmids if pmid != "9"}

    spec = QueryComparison(blocks=BLOCKS, seed_pmids=["1", "2", "3", "4", "9"])
    summary, _ = await compare_queries("dlause", spec, pubmed, titles=titles)

    assert summary["seeds"] == {
        "found": 1,
        "of": 5,
        "missed": [
            {"pmid": "2", "lost_by": ["C"], "title": "Paper 2"},
            {"pmid": "3", "lost_by": ["A", "B", "C"], "title": "Paper 3"},
            {"pmid": "4", "lost_by": ["scope"], "title": "Paper 4"},
            {"pmid": "9", "lost_by": ["scope", "A", "B", "C"], "title": "(PubMed returned no record)"},
        ],
    }


async def test_a_failed_count_is_retried_inside_the_call():
    pubmed = PubMed({"1": "ABC"})
    pubmed.failures = {"NOT (blause)": 2}
    summary, _ = await compare_queries(None, QueryComparison(blocks=BLOCKS), pubmed)
    assert summary["status"] == "ok" and "not_counted" not in summary
    assert summary["blocks"][1]["added_if_dropped"] == 0


async def test_an_unanswered_count_is_unknown_not_zero_and_says_to_repeat():
    pubmed = PubMed({"1": "ABC", "2": "AB"})
    pubmed.failures = {"NOT (blause)": 99, "(clause) AND (1[uid]": 99}
    spec = QueryComparison(blocks=BLOCKS, seed_pmids=["1", "2"])
    summary, _ = await compare_queries(None, spec, pubmed)
    assert summary["status"] == "partial"
    assert summary["not_counted"] == ["B:added_if_dropped", "C:seeds"]
    assert summary["blocks"][1]["added_if_dropped"] is None
    assert summary["seeds"]["found"] is None
    assert "Repeat this call" in summary["reason"]

    expired, _ = await compare_queries(None, QueryComparison(blocks=BLOCKS), pubmed, timeout=0)
    assert expired["total"] is None and "time limit" in expired["reason"]


async def test_a_pubmed_warning_is_shown_with_the_block_that_causes_it():
    pubmed = PubMed({"1": "ABC"}, warnings={"B": 'QuotedPhraseNotFound: "beta x"[tiab]'})
    summary, _ = await compare_queries(None, QueryComparison(blocks=BLOCKS), pubmed)
    assert summary["warnings"] == {"B": ['QuotedPhraseNotFound: "beta x"[tiab]']}


@pytest.mark.parametrize(
    "blocks",
    [
        {"B": "beta", "C": "Beta "},
        {"B": "beta", "b": "gamma"},
        {"B": "(beta", "C": "gamma"},
        {"Scope": "beta", "C": "gamma"},
    ],
)
async def test_invalid_blocks_fail_before_network(blocks):
    probe = AsyncMock()
    with pytest.raises(ValueError):
        await compare_queries("alpha", QueryComparison(blocks=blocks), probe)
    probe.assert_not_awaited()


async def test_the_scope_is_optional_and_a_long_block_fits(tmp_path, monkeypatch):
    probe = AsyncMock(return_value=observation(0))
    monkeypatch.setattr(SearchStrategyGenerator, "probe_query", probe)
    long_block = " OR ".join(f'"synonym {n}"[tiab]' for n in range(175))
    assert 3_500 < len(long_block) <= 4_000
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        response = await client.call_tool(
            "analyze_search_query", {"comparison": {"blocks": {"drug": long_block, "rct": "trial[ti]"}}}
        )
    assert not response.is_error
    assert json.loads(response.content[0].text)["total"] == 0
    assert probe.await_args_list[0].args[0] == f"({long_block}) AND (trial[ti])"


@pytest.mark.parametrize("reason", ["anonymous tenant", "profile without read_session"])
async def test_no_artifact_is_written_or_named_when_nothing_could_read_it(tmp_path, monkeypatch, reason):
    from pubmed_search.presentation.mcp_server.tools import unified

    persist = AsyncMock()
    monkeypatch.setattr(SearchStrategyGenerator, "probe_query", AsyncMock(return_value=observation(1, "7")))
    monkeypatch.setattr(unified, "persist_tool_artifact", persist)
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        if reason == "anonymous tenant":
            monkeypatch.setattr(unified, "current_tenant", lambda: ANONYMOUS_HTTP_TENANT)
        else:
            monkeypatch.setattr(agent_output, "_PUBLISHED_TOOLS", frozenset({"analyze_search_query"}))
        response = await client.call_tool(
            "analyze_search_query", {"query": "alpha", "comparison": {"blocks": {"B": "beta", "C": "gamma"}}}
        )
    assert "artifact" not in response.content[0].text
    assert json.loads(response.content[0].text)["blocks"][0]["sample_added"] == ["7"]
    persist.assert_not_awaited()


def test_provider_probe_rejects_malformed_counts_and_distinguishes_real_empty():
    raw = {
        "Count": "0",
        "IdList": [],
        "QueryTranslation": "beta",
        "WarningList": {"OutputMessage": ["No items found."], "QuotedPhraseNotFound": ['"x y"[tiab]']},
    }
    assert SearchStrategyGenerator._parse_probe(raw, 3) == observation(
        0, warnings=['QuotedPhraseNotFound: "x y"[tiab]']
    ) | {"translation": "beta"}
    with pytest.raises(ValueError):
        SearchStrategyGenerator._parse_probe({**raw, "Count": "1"}, 3)
    with pytest.raises(KeyError):
        SearchStrategyGenerator._parse_probe({"IdList": []}, 3)


async def test_public_table_and_artifact_resume_after_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    probe = AsyncMock(return_value=observation(5, "4", "5", "6"))
    monkeypatch.setattr(SearchStrategyGenerator, "probe_query", probe)
    monkeypatch.setattr(LiteratureSearcher, "fetch_details", AsyncMock(return_value=[{"pmid": "9", "title": "Lost"}]))
    args = {
        "query": "Cochlear Implants[mh]",
        "comparison": {
            "blocks": {"C": "Speech Intelligibility[mh]", "B": "Speech Perception[mh]"},
            "seed_pmids": ["4", "9"],
        },
    }
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        local = await client.call_tool(
            "analyze_search_query", {"query": "Cochlear Implants[mh] AND Speech Perception[mh]"}
        )
        assert "comparison.blocks" in local.content[0].text
        probe.assert_not_awaited()
        response = await client.call_tool("analyze_search_query", args)
        assert not response.is_error
        payload = json.loads(response.content[0].text)
        assert payload["seeds"]["missed"] == [{"pmid": "9", "lost_by": ["scope", "C", "B"], "title": "Lost"}]
        assert payload["read_with"].startswith("read_session(")
    async with Client(create_server(data_dir=str(tmp_path))) as resumed:
        read = await resumed.call_tool(
            "read_session",
            {
                "request": {
                    "action": "artifact",
                    "locator": {"kind": "artifact_uri", "value": payload["artifact_uri"]},
                    "artifact_file": "drop-B.json",
                }
            },
        )
        assert not read.is_error
        evidence = json.loads(json.loads(read.content[0].text)["content"])
        assert evidence["difference"]["pmids"] == ["4", "5", "6"]
        assert evidence["relaxed_query"] == "(Cochlear Implants[mh]) AND (Speech Intelligibility[mh])"


async def test_an_author_pubmed_searched_by_initials_alone_is_not_counted() -> None:
    async def probe(query: str, _limit: int) -> dict[str, Any]:
        unknown = "Oduya" in query
        return {
            "count": 13,
            "pmids": [],
            "translation": "LC[Author]" if unknown else "sepsis[Title]",
            "warnings": ["PhraseNotFound: Oduya"] if unknown else [],
        }

    with pytest.raises(ValueError, match=r'"Oduya LC"\[au\]'):
        await compare_queries(None, QueryComparison(blocks={"a": "Oduya LC[au]", "b": "sepsis[ti]"}), probe)


async def test_a_line_number_is_refused_before_any_count() -> None:
    pubmed = PubMed({})
    with pytest.raises(ValueError, match="#1 is a line number"):
        await compare_queries(None, QueryComparison(blocks={"a": "#1", "b": "sepsis[ti]"}), pubmed)
    assert pubmed.queries == []


@pytest.mark.parametrize("operator", ["NOT", "not"])
async def test_a_leading_not_is_spelled_out_so_pubmed_cannot_drop_it(operator: str):
    """PubMed ignores a NOT that opens a bracket, in either case, and counts the excluded records instead."""
    pubmed = PubMed({"1": "AB"})
    await compare_queries(
        f"{operator} (animals[mh] NOT humans[mh])",
        QueryComparison(blocks={"A": "alause", "B": f"{operator} review[pt]"}),
        pubmed,
    )
    assert any("animals" in query for query in pubmed.queries)
    assert all(query.count("animals") == query.count("(all[sb] " + operator + " (animals") for query in pubmed.queries)
    assert all(query.count("review") == query.count(f"(all[sb] {operator} review[pt])") for query in pubmed.queries)


@pytest.mark.parametrize(
    ("block", "warnings", "translation"),
    [
        ("alause", ["NOT"], "x"),
        ("(not alause)", ["not"], "x"),
        ("alause or", ["or"], "x"),
        ("Not alause", [], '"Not"[All Fields] AND "alause"[MeSH Terms]'),
        ("x[tiab] and pacu[tiab]", [], '"x"[Title/Abstract] AND "and pacu"[Title/Abstract]'),
        ("alause[tiab] and not cancer[tiab]", ["PhraseIgnored: and"], "alause[tiab] and not cancer[tiab]"),
    ],
)
async def test_a_count_whose_operator_pubmed_did_not_read_is_refused(block: str, warnings: list[str], translation: str):
    async def probe(query: str, limit: int) -> dict[str, Any]:
        return {**observation(5, *"123"[:limit], warnings=warnings), "translation": translation}

    with pytest.raises(ValueError, match="operator"):
        await compare_queries(None, QueryComparison(blocks={"A": block, "B": "blause"}), probe)


async def test_an_ignored_lowercase_and_or_a_quoted_operator_is_harmless():
    async def probe(query: str, limit: int) -> dict[str, Any]:
        found = observation(5, *"123"[:limit], warnings=["PhraseIgnored: and"])
        return {**found, "translation": '"not invented here"[Title]' if "invented" in query else "asthma AND child"}

    blocks = {"A": "asthma and child", "B": '"not invented here"[ti]'}
    summary, _ = await compare_queries(None, QueryComparison(blocks=blocks), probe)
    assert (summary["status"], summary["total"]) == ("ok", 5)
