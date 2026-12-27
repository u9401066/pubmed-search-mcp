"""fetch_article_details(fields=...) returns one small row per record."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from pubmed_search.presentation.mcp_server.tools.discovery import parse_article_fields, register_discovery_tools


class Searcher:
    async def fetch_details(self, pmids: list[str], **_: Any) -> list[dict[str, Any]]:
        return [
            {
                "pmid": pmid,
                "title": f"Trial {pmid} | arm",
                "year": 2020,
                "abstract": "A long abstract " * 50,
                "publication_types": ["Randomized Controlled Trial"]
                + (["Retracted Publication"] if pmid == "2" else []),
            }
            for pmid in pmids
            if pmid != "9"
        ]


def _fetch_tool() -> Any:
    tools: dict[str, Any] = {}
    mcp = MagicMock()

    def _tool(*_args: Any, **_kwargs: Any) -> Any:
        def _decorator(func: Any) -> Any:
            tools[func.__name__] = func
            return func

        return _decorator

    mcp.tool = _tool
    register_discovery_tools(mcp, Searcher())
    return tools["fetch_article_details"]


async def test_projection_returns_only_the_requested_fields() -> None:
    tool = _fetch_tool()
    payload = json.loads(
        await tool(pmids="1,2,9", output_format="json", fields="publication_types,integrity,marks,design")
    )

    assert payload["fields"] == ["publication_types", "integrity", "marks", "design"]
    assert payload["missing_pmids"] == ["9"]
    assert payload["articles"][1] == {
        "pmid": "2",
        "publication_types": ["Randomized Controlled Trial", "Retracted Publication"],
        "integrity": "retracted",
        "marks": ["retracted (PubMed names no notice)"],
        "design": "trial",
    }
    assert "abstract" not in json.dumps(payload)


async def test_markdown_projection_is_a_table_and_pages_within_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "1500")
    tool = _fetch_tool()
    text = await tool(pmids=",".join(str(n) for n in range(10, 60)), fields="title,year")

    first_line = text.splitlines()[0]
    assert first_line.startswith("**Showing ") and "of 50 articles" in first_line
    assert 'fetch_article_details(pmids="' in first_line and 'fields="title,year")' in first_line
    assert first_line.split('",')[0].endswith(",59")
    assert "| 10 | Trial 10 \\| arm | 2020 |" in text  # a pipe in a title cannot break the table
    assert len(text) <= 1500


async def test_unknown_fields_are_refused_with_the_vocabulary() -> None:
    with pytest.raises(ValueError, match="choose from"):
        parse_article_fields("title,impact_factor")
    assert parse_article_fields(" ") is None
    text = await _fetch_tool()(pmids="1", fields="impact_factor", output_format="json")
    assert "impact_factor" in text and "publication_types" in text


async def test_design_tells_a_registered_secondary_analysis_that_pubmed_has_not_tagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = {
        "pmid": "1",
        "title": "Pressure and choice: a post-hoc analysis of SPRINT.",
        "abstract": "We used the data of SPRINT, a trial of two targets.",
        "publication_types": ["Journal Article"],
    }

    async def fetch(_self: Any, _pmids: list[str], **_: Any) -> list[dict[str, Any]]:
        return [record]

    monkeypatch.setattr(Searcher, "fetch_details", fetch)
    tool = _fetch_tool()

    async def design() -> str:
        return json.loads(await tool(pmids="1", output_format="json", fields="design"))["articles"][0]["design"]

    without = await design()
    record["databank_entries"] = ["ClinicalTrials.gov NCT01206062"]
    assert await design() == "secondary_analysis?" != without
