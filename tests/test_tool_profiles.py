"""The ``core`` tool profile publishes a small research surface and keeps it consistent."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import toons
from mcp.client import Client

from pubmed_search.infrastructure.sources import unified_broker
from pubmed_search.presentation.mcp_server import create_server
from pubmed_search.presentation.mcp_server.instructions import CORE_SERVER_INSTRUCTIONS
from pubmed_search.presentation.mcp_server.tool_registry import TOOL_CATEGORIES, TOOL_PROFILES
from pubmed_search.presentation.mcp_server.tools.agent_output import (
    finalize_next_tools,
    note_unpublished_tools,
    set_published_tools,
)
from pubmed_search.shared.source_contracts import SourceAdapterResult

from .test_hybrid_search import _article

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CORE_TOOLS = TOOL_PROFILES["core"]
assert CORE_TOOLS is not None


@pytest.fixture
def core_profile(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("PUBMED_TOOL_PROFILE", "core")
    yield
    set_published_tools(None)


def test_core_profile_names_only_canonical_tools() -> None:
    canonical = {tool for category in TOOL_CATEGORIES.values() for tool in category["tools"]}
    assert set(CORE_TOOLS) <= canonical
    assert len(CORE_TOOLS) == len(set(CORE_TOOLS))


async def test_core_profile_lists_only_core_tools_with_short_instructions(core_profile: None) -> None:
    async with Client(create_server()) as client:
        tools = await client.list_tools()
        assert sorted(tool.name for tool in tools.tools) == sorted(CORE_TOOLS)
        instructions = client.instructions
    assert instructions == CORE_SERVER_INSTRUCTIONS
    assert len(CORE_SERVER_INSTRUCTIONS) < 3_000
    for tool in CORE_TOOLS:
        assert tool in CORE_SERVER_INSTRUCTIONS


async def test_core_profile_rejects_hidden_tools(core_profile: None) -> None:
    async with Client(create_server()) as client:
        result = await client.call_tool("prepare_export", arguments={"pmids": "12345678"})
    assert result.is_error is True


def test_next_tools_never_point_outside_the_published_profile() -> None:
    suggestions = [
        {"tool": "prepare_export", "reason": "export", "command": 'prepare_export(pmids="1")'},
        {"tool": "find_related_articles", "reason": "expand", "command": 'find_related_articles(pmid="1")'},
    ]
    try:
        set_published_tools(frozenset(CORE_TOOLS))
        tools, commands = finalize_next_tools(suggestions)
    finally:
        set_published_tools(None)
    assert [tool["tool"] for tool in tools] == ["find_related_articles"]
    assert commands == ['find_related_articles(pmid="1")']

    full_tools, _ = finalize_next_tools(suggestions)
    assert [tool["tool"] for tool in full_tools] == ["prepare_export", "find_related_articles"]


async def test_embedded_and_http_servers_publish_every_tool_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PUBMED_TOOL_PROFILE", raising=False)
    async with Client(create_server()) as client:
        tools = await client.list_tools()
    canonical = {tool for category in TOOL_CATEGORIES.values() for tool in category["tools"]}
    assert {tool.name for tool in tools.tools} == canonical


async def test_core_tool_list_stays_small(core_profile: None) -> None:
    """Hosts that load every definition pay this on each request; 0.19 spent 305 KB on 46 tools."""
    async with Client(create_server()) as client:
        tools = await client.list_tools()
    size = sum(len(tool.model_dump_json(by_alias=True, exclude_none=True)) for tool in tools.tools)
    assert size < 100_000


@pytest.mark.parametrize(("setting", "expected"), [(None, "core"), ("full", "full")])
def test_stdio_starts_with_core_unless_configured(
    monkeypatch: pytest.MonkeyPatch, setting: str | None, expected: str
) -> None:
    from pubmed_search.presentation.mcp_server import server as server_module

    if setting is None:
        monkeypatch.delenv("PUBMED_TOOL_PROFILE", raising=False)
    else:
        monkeypatch.setenv("PUBMED_TOOL_PROFILE", setting)
    monkeypatch.setattr("sys.argv", ["pubmed-search-mcp", "tests@example.com"])
    monkeypatch.setattr(server_module.PubMedMCPServer, "run", lambda _self: None)
    published: list[str] = []
    apply = server_module.apply_tool_profile
    monkeypatch.setattr(
        server_module, "apply_tool_profile", lambda mcp, profile: published.append(profile) or apply(mcp, profile)
    )
    try:
        server_module.main()
    finally:
        set_published_tools(None)
    assert published == [expected]


async def test_core_search_responses_do_not_point_at_hidden_tools(core_profile: None) -> None:
    from pubmed_search.presentation.mcp_server.tools.artifact_memory import artifact_markdown_note
    from pubmed_search.presentation.mcp_server.tools.search_run_journal import search_run_markdown_note

    create_server()
    assert artifact_markdown_note({"artifact_id": "a", "read_via_uri": "read_session(...)"}) == ""
    assert search_run_markdown_note({"run_id": "r", "status": "completed"}) == ""


UNPUBLISHED = sorted({tool for category in TOOL_CATEGORIES.values() for tool in category["tools"]} - set(CORE_TOOLS))


def _names_without_the_profile(reply: str) -> list[str]:
    return [] if "PUBMED_TOOL_PROFILE=full" in reply else [name for name in UNPUBLISHED if name in reply]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("unified_search", {"query": "statins", "filters": "yaer:2020-"}),
        ("unified_search", {"query": "statins", "sources": "pubmd"}),
        ("unified_search", {"query": "statins", "options": "relaxx"}),
        ("unified_search", {"query": "statins", "options": "all,full_records"}),
        ("unified_search", {"query": ""}),
        ("unified_search", {"query": "", "pipeline": "saved:nope"}),
        ("unified_search", {"query": "", "pipeline": "steps: ["}),
        ("generate_search_queries", {"topic": ""}),
        ("analyze_search_query", {"query": "ketamine[tiab] AND (OR review[pt])"}),
        ("fetch_article_details", {"pmids": "last"}),
        ("find_related_articles", {"pmid": "abc"}),
        ("find_citing_articles", {"pmid": "abc"}),
        ("get_article_references", {"pmid": "30883058"}),
        ("get_citation_metrics", {"pmids": "last"}),
        ("get_fulltext", {"source": {"kind": "pmid", "value": "x"}}),
        ("verify_reference_list", {"reference_text": ""}),
        ("evidence_check", {"request": {"action": "nope"}}),
        ("evidence_ledger", {"request": {"action": "status", "ledger": "nope"}}),
        ("get_pipeline_history", {"name": "nope"}),
        ("pipeline_screening", {"request": {"action": "status", "name": "nope", "run_id": "nope"}}),
    ],
)
async def test_core_error_replies_say_which_profile_an_unpublished_tool_needs(
    core_profile: None, tool: str, arguments: dict[str, object]
) -> None:
    async with Client(create_server()) as client:
        result = await client.call_tool(tool, arguments=arguments)
    reply = "\n".join(block.text for block in result.content if block.type == "text")
    assert result.is_error is True, reply
    assert _names_without_the_profile(reply) == []
    assert "read_session" not in reply


@pytest.mark.parametrize("output_format", ["markdown", "json", "indented", "toon"])
async def test_any_reply_that_names_an_unpublished_tool_says_which_profile_it_needs(
    core_profile: None, output_format: str
) -> None:
    """Advice is written in many modules; the server adds the note where every reply leaves, as one block."""
    name = "prepare_export"
    payload = {"next": f"{name}(...)", "rows": [{"a": 1, "b": 2}]}
    reply = {
        "markdown": f"Next: {name}(...)",
        "json": json.dumps(payload, separators=(",", ":")),
        "indented": json.dumps(payload, indent=2),
        "toon": toons.dumps(payload),
    }[output_format]
    server = create_server()
    tool = server._tool_manager.get_tool("get_citation_metrics")
    assert tool is not None
    tool.fn = lambda **_arguments: reply
    tool.is_async = False
    arguments = {"pmids": "31295471", **({"output_format": "toon"} if output_format == "toon" else {})}
    result = await server.call_tool("get_citation_metrics", arguments)
    [text] = [block.text for block in result.content]  # type: ignore[union-attr]
    note = f"Not published by this server: {name} (needs PUBMED_TOOL_PROFILE=full)."
    if output_format == "markdown":
        assert text == f"{reply}\n\n{note}"
    else:
        parsed = toons.loads(text) if output_format == "toon" else json.loads(text)
        assert parsed == {**payload, "unpublished_tools": note}


def test_only_unpublished_tools_are_noted(core_profile: None) -> None:
    create_server()
    for name in UNPUBLISHED:
        assert f"{name} (needs PUBMED_TOOL_PROFILE=full)" in note_unpublished_tools(f"Next: {name}(...)")
    for name in CORE_TOOLS or ():
        assert note_unpublished_tools(f"Next: {name}(...)") == f"Next: {name}(...)"


@pytest.mark.parametrize("local_paths", [False, True])
@pytest.mark.parametrize("limit", [3, 25])
@pytest.mark.parametrize("output_format", ["json", "toon"])
async def test_a_core_search_reply_is_one_block_that_parses_and_names_no_unpublished_tool(
    core_profile: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output_format: str,
    limit: int,
    local_paths: bool,
) -> None:
    monkeypatch.setenv("PUBMED_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS", str(local_paths).lower())

    async def pubmed(text: str, wanted: int, *_arguments: Any) -> SourceAdapterResult[Any]:
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=[_article(str(index), "pubmed") for index in range(1, wanted + 1)],
            total_count=350,
            metadata={"total_available": 350, "query_executed": True, "physical_query": text},
        )

    monkeypatch.setattr(unified_broker, "build_default_search_functions", lambda *_args, **_kwargs: {"pubmed": pubmed})
    arguments = {"query": "statins muscle pain", "sources": "pubmed", "limit": limit, "output_format": output_format}
    async with Client(create_server()) as client:
        result = await client.call_tool("unified_search", arguments=arguments)
    [block] = result.content
    assert block.type == "text"
    payload = json.loads(block.text) if output_format == "json" else toons.loads(block.text)
    assert len(payload["articles"]) == limit
    assert payload["search_run"]["run_id"]
    assert ("artifact" in payload) is local_paths
    assert [name for name in UNPUBLISHED if name in block.text] == []


async def test_every_core_prompt_resource_and_description_says_which_profile_an_unpublished_tool_needs(
    core_profile: None,
) -> None:
    async with Client(create_server()) as client:
        prompts = (await client.list_prompts()).prompts
        texts = {}
        for prompt in prompts:
            arguments = {argument.name: "31295471" for argument in prompt.arguments or []}
            [message] = (await client.get_prompt(prompt.name, arguments)).messages
            assert message.content.type == "text"
            texts[prompt.name] = message.content.text
        for resource in (await client.list_resources()).resources:
            [content] = (await client.read_resource(resource.uri)).contents
            texts[str(resource.uri)] = content.text  # type: ignore[union-attr]
            if content.mime_type == "application/json":
                json.loads(content.text)  # type: ignore[union-attr]
        tools = (await client.list_tools()).tools
    assert {name: found for name, text in texts.items() if (found := _names_without_the_profile(text))} == {}
    assert "validate_pico_plan (needs PUBMED_TOOL_PROFILE=full)" in texts["pico_search"]
    assert {"export_results", "gene_drug_research", "text_mining_workflow"}.isdisjoint(texts)
    for tool in tools:
        text = tool.model_dump_json(by_alias=True)
        assert "full profile" in " ".join(text.lower().replace("\\n", " ").split()) or not [
            name for name in UNPUBLISHED if name in text
        ], tool.name


def test_core_fulltext_plan_does_not_offer_to_register_text(core_profile: None) -> None:
    from pubmed_search.presentation.mcp_server.tools.fulltext_runtime import build_fulltext_access_context
    from pubmed_search.shared.settings import load_settings

    create_server()
    assert build_fulltext_access_context(load_settings(), article_page_enabled=True).registration_allowed is False
