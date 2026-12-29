"""In-memory MCP protocol tests against the real MCPServer instance."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from mcp.client import Client

from pubmed_search.application.research_workspace import ResearchWorkspaceService
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.infrastructure.research_workspace import SQLiteResearchWorkspaceStore
from pubmed_search.infrastructure.sources import unified_broker
from pubmed_search.presentation.mcp_server import create_server
from pubmed_search.presentation.mcp_server.server import build_asgi_app
from pubmed_search.presentation.mcp_server.tenancy import build_tenancy_middleware
from pubmed_search.presentation.mcp_server.tool_contracts import MAX_MCP_TEXT_RESPONSE_CHARS, PubMedMCPServer
from pubmed_search.presentation.mcp_server.tool_registry import TOOL_CATEGORIES
from pubmed_search.presentation.mcp_server.tools import chronicle as chronicle_tools
from pubmed_search.presentation.mcp_server.tools import unified as unified_tools
from pubmed_search.shared.source_contracts import SourceAdapterResult
from pubmed_search.shared.tenancy import TenantIdentity, bind_tenant, current_tenant


@pytest.mark.asyncio
async def test_in_memory_protocol_lists_tools_resources_and_prompts():
    async with Client(create_server()) as client:
        tool_result = await client.list_tools()
        unified_tool = next(tool for tool in tool_result.tools if tool.name == "unified_search")
        assert unified_tool.description
        assert "experimentalTaskSupport" not in str(unified_tool.meta or {})

        analyze_result = await client.call_tool(
            "analyze_search_query",
            arguments={"query": "remimazolam ICU sedation"},
        )
        assert analyze_result.is_error is False
        assert any("Query Analysis" in block.text for block in analyze_result.content if hasattr(block, "text"))

        resources_result = await client.list_resources()
        age_group_resource = next(
            resource for resource in resources_result.resources if str(resource.uri) == "pubmed://filters/age_group"
        )
        session_resource = next(
            resource for resource in resources_result.resources if str(resource.uri) == "session://last-search"
        )

        assert age_group_resource.title == "Age Group Filters"
        assert age_group_resource.mime_type == "application/json"
        assert age_group_resource.meta["pubmedSearch"]["category"] == "filters"
        assert session_resource.meta["pubmedSearch"]["dynamic"] is True

        read_result = await client.read_resource("pubmed://filters/age_group")
        assert read_result.contents[0].mime_type == "application/json"
        assert "newborn" in read_result.contents[0].text

        policies = json.loads((await client.read_resource("pubmed://decisions/policies")).contents[0].text)["policies"]
        assert [policy["point"] for policy in policies] == ["screening_priority", "study_design"]
        screening = {decider["name"]: decider["enabled"] for decider in policies[0]["deciders"]}
        assert screening == {"lexical": True, "model": False, "learned": True}

        services = json.loads((await client.read_resource("pubmed://sources")).contents[0].text)
        assert {"pubmed", "unpaywall", "openurl"} <= {service["key"] for service in services["services"]}
        assert services["fulltext_order"][1] == {
            "step": "pmc_open_access",
            "on": True,
            "services": ["pmc_open_data"],
            "asked_with": ["pmcid"],
            "only_for_its_own_dois": False,
        }

        prompt_result = await client.list_prompts()
        assert any(prompt.name == "quick_search" for prompt in prompt_result.prompts)

        quick_search_prompt = await client.get_prompt("quick_search", {"topic": "remimazolam"})
        assert any(
            "unified_search" in message.content.text
            for message in quick_search_prompt.messages
            if hasattr(message.content, "text")
        )


@pytest.mark.asyncio
async def test_unified_search_reports_progress_and_persists_session(monkeypatch):
    async def _fake_search_pubmed_adapter(*args, **kwargs):
        del args, kwargs
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=[UnifiedArticle(title="Mock Article", primary_source="pubmed", pmid="12345")],
            total_count=1,
            metadata={
                "total_available": 1,
                "physical_query": "diabetes",
                "query_executed": True,
            },
        )

    monkeypatch.setattr(unified_broker, "_search_pubmed_adapter", _fake_search_pubmed_adapter)

    progress_updates: list[tuple[float, float | None, str | None]] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        progress_updates.append((progress, total, message))

    async with Client(create_server()) as client:
        result = await client.call_tool(
            "unified_search",
            {"query": "diabetes", "limit": 1, "sources": "pubmed"},
            progress_callback=on_progress,
        )

        assert result.is_error is False
        assert any("Mock Article" in block.text for block in result.content if hasattr(block, "text"))
        assert progress_updates, "unified_search should emit MCP progress updates"

        session_resource = await client.read_resource("session://last-search")
        assert "diabetes" in session_resource.contents[0].text


@pytest.mark.asyncio
async def test_registered_tools_match_the_declared_registry():
    """Catch a whole category silently failing to register, in either direction."""
    declared = {name for category in TOOL_CATEGORIES.values() for name in category["tools"]}

    async with Client(create_server()) as client:
        live = {tool.name for tool in (await client.list_tools()).tools}

    assert live - declared == set(), "tool registered but missing from TOOL_CATEGORIES"
    assert declared - live == set(), "tool declared in TOOL_CATEGORIES but never registered"


@pytest.mark.asyncio
async def test_every_tool_exposes_a_usable_contract():
    async with Client(create_server()) as client:
        tools = (await client.list_tools()).tools

    assert [tool.name for tool in tools if not tool.description] == []
    assert [tool.name for tool in tools if not tool.input_schema] == []
    assert [tool.name for tool in tools if tool.annotations is None] == []
    assert [tool.name for tool in tools if not tool.meta] == []
    assert [tool.name for tool in tools if tool.output_schema is not None] == []

    by_name = {tool.name: tool for tool in tools}
    assert by_name["unified_search"].annotations.read_only_hint is False
    assert by_name["unified_search"].annotations.open_world_hint is True
    # Hosts run read-only tools side by side and may skip the confirmation; a lost idempotent call is repeated.
    assert by_name["get_fulltext"].annotations.read_only_hint is True
    assert by_name["unified_search"].annotations.idempotent_hint is True
    preview = by_name["analyze_search_query"].annotations
    assert preview.open_world_hint is True
    assert preview.read_only_hint is True
    assert preview.idempotent_hint is True
    assert preview.destructive_hint is False
    assert by_name["validate_pico_plan"].annotations.open_world_hint is False
    assert by_name["list_resolver_presets"].annotations.open_world_hint is False
    assert by_name["schedule_pipeline"].annotations.open_world_hint is True
    assert by_name["read_session"].annotations.open_world_hint is False
    workspace = by_name["research_workspace"].annotations
    assert workspace.open_world_hint is False
    assert workspace.read_only_hint is False
    assert workspace.idempotent_hint is True
    assert workspace.destructive_hint is False
    assert by_name["delete_pipeline"].annotations.destructive_hint is True
    assert by_name["delete_pipeline"].annotations.read_only_hint is False
    assert by_name["build_research_chronicle"].annotations.idempotent_hint is False
    assert by_name["save_pipeline"].annotations.idempotent_hint is False
    assert by_name["unified_search"].meta["pubmed-search"]["contractVersion"] == 4
    assert [tool.name for tool in tools if tool.input_schema.get("additionalProperties") is not False] == []


@pytest.mark.asyncio
async def test_unknown_tool_arguments_fail_closed():
    async with Client(create_server()) as client:
        result = await client.call_tool("analyze_search_query", {"query": "abc", "TYPO": "ignored-before"})

    assert result.is_error is True


@pytest.mark.asyncio
async def test_workspace_records_are_owned_by_the_authenticated_principal(tmp_path):
    server = create_server(data_dir=str(tmp_path))
    owner = TenantIdentity.for_principal("researcher-a", source="auth")
    other = TenantIdentity.for_principal("researcher-b", source="auth")
    ephemeral = TenantIdentity.for_principal("client-session-id", source="transport")
    create = {"request": {"action": "create", "workspace_id": "review", "question": "Owner's study question"}}
    read = {"request": {"action": "read", "workspace_id": "review"}}

    with bind_tenant(owner):
        assert not (await server.call_tool("research_workspace", create)).is_error
    with bind_tenant(other):
        missing = await server.call_tool("research_workspace", read)
        assert missing.is_error
        assert "Owner's study question" not in str(missing.content)
        isolated = {**create["request"], "question": "Second user's question"}
        assert not (await server.call_tool("research_workspace", {"request": isolated})).is_error
    with bind_tenant(owner):
        existing = await server.call_tool("research_workspace", read)
        assert json.loads(existing.content[0].text)["question"] == "Owner's study question"
    with bind_tenant(ephemeral):
        for request in (read, create, {"request": {"action": "list"}}):
            denied = await server.call_tool("research_workspace", request)
            assert denied.is_error
            assert "authenticated" in denied.content[0].text


@pytest.mark.asyncio
async def test_large_workspace_handoffs_keep_complete_json_records_and_resumption_cursors(tmp_path):
    workspace_id = "large-handoff"
    service = ResearchWorkspaceService(SQLiteResearchWorkspaceStore(tmp_path))
    service.create(workspace_id, "Which documents still need a closer reading?")
    refs = [f"doi:10.1234/{index}/{'x' * 440}" for index in range(32)]
    for i in range(16):
        service.record(
            workspace_id, f"paper-{i}", "expand", "Inspect related papers", source_refs=refs, next_action="Read"
        )
    assert len(json.dumps(service.read(workspace_id))) > MAX_MCP_TEXT_RESPONSE_CHARS

    async with Client(create_server(data_dir=str(tmp_path))) as client:

        async def read_page(**page):
            result = await client.call_tool(
                "research_workspace", {"request": {"action": "read", "workspace_id": workspace_id, **page}}
            )
            assert not result.is_error
            text = result.content[0].text
            assert len(text) <= MAX_MCP_TEXT_RESPONSE_CHARS
            return json.loads(text)

        latest = await read_page(limit=100)
        assert latest["page_limited_by_transport"]
        assert latest["records"][-1]["sequence"] == 16
        assert latest["next_after"] is None
        after = open_offset = 0
        history = []
        actions = []
        while after is not None or open_offset is not None:
            page = await read_page(
                after=16 if after is None else after, open_offset=16 if open_offset is None else open_offset
            )
            history.extend(r["sequence"] for r in page["records"])
            actions.extend(r["sequence"] for r in page["open_actions"])
            for record in page["records"]:
                assert record["source_refs"] == refs
                assert len(record["source_handoffs"]) == len(refs)
            after, open_offset = page["next_after"], page["next_open_offset"]
        assert history == actions == list(range(1, 17))


@pytest.mark.asyncio
async def test_workspace_listing_pages_oversized_json_without_losing_workspace_ids(tmp_path):
    service = ResearchWorkspaceService(SQLiteResearchWorkspaceStore(tmp_path))
    names = [f"project-{i:02}" for i in range(50)]
    for name in names:
        service.create(name, "Transcription " + "\x1b" * 1900)
    assert len(json.dumps(service.list_workspaces(limit=100))) > MAX_MCP_TEXT_RESPONSE_CHARS
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        returned = []
        offset = 0
        while offset is not None:
            result = await client.call_tool(
                "research_workspace", {"request": {"action": "list", "limit": 100, "offset": offset}}
            )
            assert not result.is_error
            page = json.loads(result.content[0].text)
            returned.extend(w["workspace_id"] for w in page["workspaces"])
            offset = page["next_offset"]
        assert returned == names


@pytest.mark.asyncio
async def test_pipeline_identity_and_tags_are_strict_machine_readable_contracts():
    async with Client(create_server()) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        invalid_name = await client.call_tool(
            "save_pipeline",
            {"name": "My Pipeline", "config": "template: comprehensive", "tags": ["review"]},
        )
        csv_tags = await client.call_tool(
            "save_pipeline",
            {"name": "my_pipeline", "config": "template: comprehensive", "tags": "review,weekly"},
        )

    properties = tools["save_pipeline"].input_schema["properties"]
    assert properties["name"]["pattern"] == r"^[a-z0-9](?:[a-z0-9_-]{0,63})$"
    tag_array = next(branch for branch in properties["tags"]["anyOf"] if branch.get("type") == "array")
    assert tag_array["maxItems"] == 20
    assert tag_array["items"]["pattern"] == r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,63})$"
    assert invalid_name.is_error is True
    assert csv_tags.is_error is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments", "secret_marker"),
    [
        (
            "analyze_search_query",
            {"query": "abc", "TYPO": "schema-extra-secret-marker"},
            "schema-extra-secret-marker",
        ),
        (
            "analyze_search_query",
            {"query": ["wrong-scalar-secret-marker"]},
            "wrong-scalar-secret-marker",
        ),
        (
            "get_fulltext",
            {"source": {"kind": "pmid", "value": {"nested": "wrong-nested-secret-marker"}}},
            "wrong-nested-secret-marker",
        ),
    ],
)
async def test_argument_validation_does_not_expose_rejected_values(tool_name, arguments, secret_marker, caplog):
    async with Client(create_server()) as client:
        result = await client.call_tool(tool_name, arguments)

    rendered = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert rendered.startswith("Invalid tool arguments.")
    assert "input_value" not in rendered
    assert secret_marker not in rendered
    assert secret_marker not in caplog.text


@pytest.mark.asyncio
async def test_formatted_service_failures_use_native_mcp_error_channel(monkeypatch):
    class BrokenAnalyzer:
        def analyze(self, _query):
            raise RuntimeError("private-upstream-sentinel")

    monkeypatch.setattr(unified_tools, "QueryAnalyzer", BrokenAnalyzer)
    async with Client(create_server()) as client:
        result = await client.call_tool("analyze_search_query", {"query": "abc"})

    rendered = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert "private-upstream-sentinel" not in rendered


@pytest.mark.asyncio
async def test_global_execution_boundary_redacts_unhandled_exception_details(caplog):
    server = PubMedMCPServer("redaction-test")

    @server.tool(name="analyze_search_query")
    def unexpected_failure() -> str:
        raise RuntimeError("token=secret https://user:pass@example.test/private/path")

    async with Client(server) as client:
        result = await client.call_tool("analyze_search_query", {})

    rendered = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert rendered == "Tool execution failed. Retry later or use a narrower request."
    assert "secret" not in rendered
    assert "example.test" not in rendered
    assert "/private/path" not in rendered
    assert "secret" not in caplog.text
    assert "example.test" not in caplog.text
    assert "/private/path" not in caplog.text


@pytest.mark.asyncio
async def test_global_transport_budget_rejects_oversized_tool_text():
    server = PubMedMCPServer("bounded-test")

    @server.tool(name="analyze_search_query")
    def oversized_result() -> str:
        return "x" * (MAX_MCP_TEXT_RESPONSE_CHARS + 1)

    async with Client(server) as client:
        result = await client.call_tool("analyze_search_query", {})

    rendered = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert "transport budget" in rendered
    assert len(rendered) < 500


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("unified_search", {"query": "abc", "limit": "10.5"}),
        ("read_session", {"request": {"action": "summary", "include_history": "yes"}}),
        ("build_research_chronicle", {"topic": "abc", "max_events": "10.5"}),
    ],
)
async def test_tool_arguments_do_not_coerce_schema_invalid_scalar_types(tool_name, arguments):
    async with Client(create_server()) as client:
        result = await client.call_tool(tool_name, arguments)

    assert result.is_error is True


@pytest.mark.asyncio
async def test_read_session_exposes_one_strict_discriminated_request():
    async with Client(create_server()) as client:
        tool = next(tool for tool in (await client.list_tools()).tools if tool.name == "read_session")
        unrelated_field = await client.call_tool(
            "read_session",
            {"request": {"action": "summary", "pmid": "12345"}},
        )
        missing_required_field = await client.call_tool(
            "read_session",
            {"request": {"action": "article"}},
        )
        flat_legacy_shape = await client.call_tool(
            "read_session",
            {"action": "summary"},
        )

    assert tool.input_schema.get("required") == ["request"]
    assert set(tool.input_schema.get("properties", {})) == {"request"}
    assert unrelated_field.is_error is True
    assert missing_required_field.is_error is True
    assert flat_legacy_shape.is_error is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("validate_pico_plan", {"description": "ICU sedation", "sources": '["not-a-source"]'}),
        (
            "prepare_figure_search",
            {"source": '{"kind":"base64","data":"YWJj"}'},
        ),
    ],
)
async def test_decoded_containers_still_require_valid_contents(tool_name, arguments):
    async with Client(create_server()) as client:
        result = await client.call_tool(tool_name, arguments)

    assert result.is_error is True


@pytest.mark.asyncio
async def test_pico_sources_accept_a_json_array_string():
    async with Client(create_server()) as client:
        result = await client.call_tool("validate_pico_plan", {"description": "ICU sedation", "sources": '["pubmed"]'})
    assert result.is_error is False
    assert json.loads(result.content[0].text)["sources"] == ["pubmed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "encoded_request",
    [
        '{"action":"summary","action":"list"}',
        '{"action":"summary",}',
        '{"action":"summary","include_history":"no"}',
        '{"action":"summary","secret-unknown-field":"secret-value"}',
        '{"action":"secret-discriminator"}',
        '{"action":"summary","include_history":NaN}',
        "[]",
        "null",
    ],
)
async def test_encoded_requests_fail_closed_without_echoing_input(encoded_request, caplog):
    async with Client(create_server()) as client:
        result = await client.call_tool("read_session", {"request": encoded_request})
    text = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert text.startswith("Invalid tool arguments.")
    assert "secret-" not in text
    assert "secret-" not in caplog.text


@pytest.mark.asyncio
async def test_every_tool_rejects_unknown_fields_with_a_safe_hint():
    async with Client(create_server()) as client:
        listed = (await client.list_tools()).tools
        for tool in listed:
            assert "inputNormalization" in tool.meta["pubmed-search"]
            result = await client.call_tool(tool.name, {"secret-unknown-field": "secret-value"})
            text = " ".join(block.text for block in result.content if hasattr(block, "text"))
            assert result.is_error is True, tool.name
            assert text.startswith("Invalid tool arguments."), tool.name
            assert "secret-" not in text, tool.name


@pytest.mark.asyncio
async def test_an_unknown_argument_is_named_with_an_example_that_validates():
    async with Client(create_server()) as client:
        result = await client.call_tool("get_article_references", {"pmid": "30883058"})
        text = result.content[0].text
        assert "unknown field pmid; did you mean pmids?" in text
        example = result.structured_content["recovery"]["example_arguments"]
        assert list(example) == ["pmids"] and f"Example: get_article_references {json.dumps(example)}" in text
        pasted = await client.call_tool("get_article_references", {"ghp_16C7e42F292c6912E7710c838347Ae17": "x"})
        assert "unknown field (name not shown)" in pasted.content[0].text and "16C7e42F" not in pasted.content[0].text


@pytest.mark.asyncio
async def test_container_normalization_preserves_json_looking_free_text():
    server = PubMedMCPServer("free-text-test")

    @server.tool(name="analyze_search_query")
    def echo_query(query: str) -> str:
        """Return text verbatim to detect unintended transport coercion."""
        return query

    async with Client(server) as client:
        for value in ['["123"]', '{"limit": 10}', '{"invalid":', "true", "10", "  [literal text]  "]:
            result = await client.call_tool("analyze_search_query", {"query": value})
            assert result.is_error is False
            assert result.content[0].text == value


@pytest.mark.asyncio
async def test_container_limits_and_scalar_hints_remain_effective():
    async with Client(create_server()) as client:
        oversized = await client.call_tool("fetch_article_details", {"pmids": json.dumps(["123"] * 1001)})
        invalid_limit = await client.call_tool("unified_search", {"query": "cancer", "limit": "10.5"})
        invalid_flag = await client.call_tool(
            "read_session", {"request": '{"action":"summary","include_history":"no"}'}
        )
        oversized_json = await client.call_tool("read_session", {"request": '{"action":"summary"}' + " " * 1_000_000})
    for result in (oversized, invalid_limit, invalid_flag, oversized_json):
        assert result.is_error is True
    assert "pmids" in oversized.content[0].text
    assert "limit: expected a JSON integer" in invalid_limit.content[0].text
    assert "/request/include_history: expected JSON true or false" in invalid_flag.content[0].text
    assert "input size limit" in oversized_json.content[0].text


@pytest.mark.asyncio
async def test_institutional_tools_require_exact_discriminated_sources():
    async with Client(create_server()) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        legacy_link = await client.call_tool("get_institutional_link", {"pmid": "12345"})
        wrong_link_kind = await client.call_tool(
            "get_institutional_link",
            {"source": {"kind": "pmcid", "value": "PMC12345"}},
        )
        legacy_diagnosis = await client.call_tool(
            "diagnose_institutional_access",
            {"doi": "10.1000/example"},
        )

    link_schema = tools["get_institutional_link"].input_schema
    diagnosis_schema = tools["diagnose_institutional_access"].input_schema
    assert link_schema["required"] == ["source"]
    assert diagnosis_schema["required"] == ["source"]
    assert set(link_schema["properties"]) == {"source"}
    assert set(diagnosis_schema["properties"]) == {"source", "try_direct", "try_ezproxy"}
    assert set(link_schema["properties"]["source"]["anyOf"][0]["discriminator"]["mapping"]) == {
        "doi",
        "metadata",
        "pmid",
    }
    assert set(diagnosis_schema["properties"]["source"]["anyOf"][0]["discriminator"]["mapping"]) == {
        "doi",
        "pmid",
    }
    assert legacy_link.is_error is True
    assert wrong_link_kind.is_error is True
    assert legacy_diagnosis.is_error is True


@pytest.mark.asyncio
async def test_unified_search_accepts_pipeline_without_query():
    async with Client(create_server()) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        result = await client.call_tool(
            "unified_search",
            {
                "pipeline": "template: comprehensive\ntemplate_params:\n  query: CRISPR gene therapy\n",
                "dry_run": True,
            },
        )

    assert "query" not in tools["unified_search"].input_schema.get("required", [])
    assert result.is_error is False


@pytest.mark.asyncio
async def test_consolidated_timeline_tools_stay_removed():
    """The chronicle tools replaced these; re-adding them would split the surface again."""
    async with Client(create_server()) as client:
        live = {tool.name for tool in (await client.list_tools()).tools}

    assert live.isdisjoint({"build_research_timeline", "compare_timelines", "analyze_timeline_milestones"})


@pytest.mark.asyncio
async def test_chronicle_read_is_reachable_over_the_protocol():
    async with Client(create_server()) as client:
        result = await client.call_tool(
            "read_research_chronicle",
            {"request": {"action": "list"}},
        )

    assert result.is_error is False


@pytest.mark.asyncio
async def test_chronicle_read_rejects_legacy_and_cross_action_arguments_over_protocol():
    async with Client(create_server()) as client:
        tool = next(tool for tool in (await client.list_tools()).tools if tool.name == "read_research_chronicle")
        flat_legacy = await client.call_tool(
            "read_research_chronicle",
            {"action": "list"},
        )
        unrelated_field = await client.call_tool(
            "read_research_chronicle",
            {"request": {"action": "list", "chronicle_id": "not-valid-for-list"}},
        )
        missing_diff_revision = await client.call_tool(
            "read_research_chronicle",
            {"request": {"action": "diff", "chronicle_id": "chronicle-1"}},
        )
        scalar_compare_values = await client.call_tool(
            "read_research_chronicle",
            {
                "request": {
                    "action": "compare",
                    "selection": {"kind": "topics", "values": "topic-a,topic-b"},
                }
            },
        )

    assert tool.input_schema["required"] == ["request"]
    assert set(tool.input_schema["properties"]) == {"request"}
    assert flat_legacy.is_error is True
    assert unrelated_field.is_error is True
    assert missing_diff_revision.is_error is True
    assert scalar_compare_values.is_error is True


@pytest.mark.asyncio
async def test_in_memory_caller_is_the_default_tenant_and_may_persist():
    """stdio and in-memory callers are one local user, so nothing should be withheld."""
    seen: list[str] = []
    original = chronicle_tools.durable_storage_denied

    def record(tool_name: str, *, output_format: str = "markdown") -> str | None:
        seen.append(current_tenant().source)
        return original(tool_name, output_format=output_format)

    chronicle_tools.durable_storage_denied = record
    try:
        async with Client(create_server()) as client:
            with bind_tenant(TenantIdentity.for_principal("sess-1", source="transport")):
                result = await client.call_tool(
                    "read_research_chronicle",
                    {"request": {"action": "list"}},
                )
    finally:
        chronicle_tools.durable_storage_denied = original

    assert seen == ["stdio"], "middleware must rebind each request, not inherit the caller's context"
    assert result.is_error is False


@pytest.mark.asyncio
async def test_transport_session_caller_is_refused_through_the_middleware():
    """The header -> tenant -> guard chain must actually withhold durable writes."""
    middleware = build_tenancy_middleware(isolation_enabled=True, max_concurrency=0)
    request = SimpleNamespace(headers={"mcp-session-id": "sess-1"})
    ctx = SimpleNamespace(method="tools/call", request=request, request_context=SimpleNamespace(request=request))

    async def call_next(_ctx: object) -> str | None:
        return chronicle_tools.durable_storage_denied("build_research_chronicle")

    refusal = await middleware(ctx, call_next)

    assert refusal is not None
    assert "PUBMED_AUTH_TOKENS" in refusal


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_asgi_app_builds_for_each_http_transport(transport):
    app = build_asgi_app(create_server(), transport, host="127.0.0.1")
    assert app.routes


def test_asgi_app_rejects_an_unknown_transport():
    with pytest.raises(ValueError, match="transport"):
        build_asgi_app(create_server(), "carrier-pigeon")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        '{"status":"error","message":"Provider unavailable"}',
        "tool: x\nstatus: failed\nmessage: unavailable",
        "tool: x\nsuccess: false",
        "type: pipeline_result\nstatus: failed",
        '{"tool":"unified_search","search_status":{"state":"failed"}}',
    ],
)
async def test_encoded_json_error_is_native_mcp_error(payload):
    server = PubMedMCPServer("json-error-test")

    @server.tool(name="analyze_search_query")
    def failed_analysis() -> str:
        return payload

    async with Client(server) as client:
        result = await client.call_tool("analyze_search_query", {})
    assert result.is_error is True


@pytest.mark.asyncio
async def test_prompt_query_example_preserves_quotes_and_newlines(tmp_path):
    import ast
    import re

    topic = '"heart failure" AND therapy\nfollow-up'
    async with Client(create_server(data_dir=str(tmp_path))) as client:
        prompt = await client.get_prompt("quick_search", {"topic": topic})
    text = "\n".join(message.content.text for message in prompt.messages if hasattr(message.content, "text"))
    command = re.search(r"Call `(.*?)`", text, re.DOTALL).group(1)
    call = ast.parse(command, mode="eval").body
    assert ast.literal_eval(call.keywords[0].value) == topic


@pytest.mark.asyncio
async def test_an_unpublished_tool_name_is_called_unknown_not_a_failure_to_retry():
    async with Client(PubMedMCPServer("unknown-tool-test")) as client:
        result = await client.call_tool("read_session", {"request": {"action": "list"}})

    rendered = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert result.is_error is True
    assert "Unknown tool" in rendered and "Retry" not in rendered


@pytest.mark.parametrize("options", [None, "all,pmids"])
async def test_a_query_with_a_line_number_is_refused_not_answered_with_zero(monkeypatch, options):
    """PubMed answers "Wrong subquery #1" with a count of zero, which would read as an empty result."""
    from pubmed_search.infrastructure.ncbi.base import Entrez

    monkeypatch.setattr(Entrez, "esearch", lambda **_: pytest.fail("PubMed was asked"))
    arguments = {"query": "#1 OR remimazolam[tiab]", "sources": "pubmed"}
    async with Client(create_server()) as client:
        result = await client.call_tool(
            "unified_search", arguments=arguments | ({"options": options} if options else {})
        )
    text = "\n".join(block.text for block in result.content)
    assert "#1 is a line number of a search history" in text
    assert "complete set" not in text and "(failed)" in text and "PubMed total" not in text


@pytest.mark.parametrize(
    ("query", "valid"),
    [
        ("#1 OR sepsis", False),
        ('"#1"[tiab] AND sepsis', False),
        ("sepsis NOT #12[tiab]", False),
        ("#MeToo", True),
        ("C#12 AND sepsis", True),
    ],
)
def test_only_what_pubmed_reads_as_a_line_number_is_refused(query, valid):
    from pubmed_search.application.search.query_validator import validate_query

    assert validate_query(query).is_valid is valid
