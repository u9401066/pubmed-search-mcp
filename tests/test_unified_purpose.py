"""unified_search(options="purpose:<name>") seeds an evidence ledger with logged searches."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from mcp.client import Client

from pubmed_search.application.unified.request import normalize_unified_search_request
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.presentation.mcp_server import create_server
from pubmed_search.presentation.mcp_server.tools.unified_purpose import purpose_ledger_name

if TYPE_CHECKING:
    from pathlib import Path


def test_purpose_options_parse_and_refuse_incompatible_modes() -> None:
    request = normalize_unified_search_request(query="hydroxychloroquine covid", options="purpose:counter")
    assert request.purpose == "counter"
    for options, sources in (("purpose:counter,all", None), ("purpose:counter,purpose:conflict", None)):
        with pytest.raises(ValueError, match=r"purpose|combined"):
            normalize_unified_search_request(query="q", options=options, sources=sources)
    with pytest.raises(ValueError, match="searches PubMed"):
        normalize_unified_search_request(query="q", options="purpose:consensus", sources="openalex")


def test_the_ledger_name_is_stable_per_query_and_years() -> None:
    assert purpose_ledger_name("counter", "q", None, None) == purpose_ledger_name("counter", "q", None, None)
    assert purpose_ledger_name("counter", "q", 2010, None) != purpose_ledger_name("counter", "q", None, None)


@pytest.mark.asyncio
async def test_counter_purpose_runs_every_arm_into_the_named_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queries: list[str] = []

    async def esearch_snapshot(self: Any, query: str, *, retmax: int, **_: Any) -> dict[str, Any]:
        queries.append(query)
        empty = "retraction of publication" in query
        return {"count": 0 if empty else 2, "pmids": [] if empty else ["111", "222"], "query_translation": None}

    monkeypatch.setattr(LiteratureSearcher, "esearch_snapshot", esearch_snapshot)
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        result = await client.call_tool(
            "unified_search",
            {"query": "hydroxychloroquine AND covid-19", "options": "purpose:counter", "output_format": "json"},
        )
        payload = json.loads(result.content[0].text)
        ledger = payload["ledger"]
        read = await client.call_tool("evidence_ledger", {"request": {"action": "read", "ledger": ledger}})

    assert payload["mode"] == "purpose" and ledger.startswith("purpose-counter-")
    assert [row["arm"] for row in payload["searches"]] == ["negative_results", "commentary", "notices", "stopped_early"]
    assert next(row for row in payload["searches"] if row["arm"] == "notices")["total"] == 0
    assert payload["records"] == 2 and "next_batch" in payload["next"]["screen"]
    assert len(queries) == 4
    assert len(json.loads(read.content[0].text)["searches"]) == 4


@pytest.mark.asyncio
async def test_purpose_output_honours_toon_and_refuses_profiles_without_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import toons

    from pubmed_search.presentation.mcp_server.tools import agent_output

    async def esearch_snapshot(self: Any, query: str, *, retmax: int, **_: Any) -> dict[str, Any]:
        return {"count": 1, "pmids": ["111"], "query_translation": None}

    monkeypatch.setattr(LiteratureSearcher, "esearch_snapshot", esearch_snapshot)
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        args = {"query": "melatonin AND delirium", "options": "purpose:consensus", "output_format": "toon"}
        payload = toons.loads((await client.call_tool("unified_search", args)).content[0].text)
        assert payload["mode"] == "purpose" and payload["records"] == 1

        monkeypatch.setattr(agent_output, "_PUBLISHED_TOOLS", frozenset({"unified_search"}))
        refused = (await client.call_tool("unified_search", {**args, "output_format": "json"})).content[0].text
        assert "evidence_ledger" in refused and "does not publish" in refused
