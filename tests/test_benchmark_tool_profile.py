"""Description-ablation profiles change only the text agents read, never the tool set."""

from __future__ import annotations

import pytest
from mcp import Client
from scripts.benchmark_tool_profile import (
    COMPACT_MAX_CHARS,
    apply_profile,
    compact_description,
    headline,
    strip_parameter_descriptions,
)

from pubmed_search.presentation.mcp_server.server import create_server

MANUAL = """
🔍 Unified Search - Single entry point for multi-source academic search.

Automatically analyzes your query and searches the best sources.

═══════════════════════════════════
EXAMPLES:
═══════════════════════════════════
    unified_search("remimazolam ICU sedation")

Args:
    query: search text
"""


def test_compact_keeps_the_summary_and_drops_the_manual() -> None:
    compact = compact_description(MANUAL)

    assert compact.startswith("🔍 Unified Search - Single entry point")
    assert "Automatically analyzes your query" in compact
    assert "EXAMPLES" not in compact
    assert "Args:" not in compact


def test_compact_is_capped_at_a_line_boundary() -> None:
    long_summary = "\n".join(f"line {index} " + "x" * 80 for index in range(40))

    compact = compact_description(long_summary)

    assert len(compact) <= COMPACT_MAX_CHARS
    assert compact.endswith("x")


def test_headline_skips_blank_lines_and_banners() -> None:
    assert headline("\n═══════\n  Verify a reference list.\nMore text") == "Verify a reference list."


def test_schema_profile_strips_every_nested_description() -> None:
    schema = {
        "type": "object",
        "description": "top",
        "properties": {
            "query": {"type": "string", "description": "search text"},
            "description": {"type": "string", "description": "a parameter named description"},
        },
        "$defs": {"Item": {"anyOf": [{"type": "string", "description": "nested"}]}},
    }

    stripped = strip_parameter_descriptions(schema)

    assert stripped["properties"] == {"query": {"type": "string"}, "description": {"type": "string"}}
    assert "top" not in str(stripped)
    assert "nested" not in str(stripped)
    assert schema["properties"]["query"]["description"] == "search text"


@pytest.mark.parametrize("profile", ["compact", "schema"])
async def test_profiles_shrink_tools_list_without_changing_the_tool_set(tmp_path, profile) -> None:
    full_server = create_server(email="benchmark@example.invalid", data_dir=str(tmp_path / "full"), mode="local")
    profiled_server = create_server(email="benchmark@example.invalid", data_dir=str(tmp_path / "p"), mode="local")
    apply_profile(profiled_server, profile)

    async with Client(full_server) as client:
        full = {tool.name: tool for tool in (await client.list_tools()).tools}
    async with Client(profiled_server) as client:
        profiled = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert profiled.keys() == full.keys()
    assert sum(len(tool.description or "") for tool in profiled.values()) < sum(
        len(tool.description or "") for tool in full.values()
    )
    assert all(tool.description for tool in profiled.values())
    for name, tool in profiled.items():
        assert set(tool.input_schema.get("properties", {})) == set(full[name].input_schema.get("properties", {}))
        assert tool.input_schema.get("required") == full[name].input_schema.get("required")


def test_unknown_profile_is_rejected(tmp_path) -> None:
    server = create_server(email="benchmark@example.invalid", data_dir=str(tmp_path), mode="local")
    with pytest.raises(ValueError, match="Unknown description profile"):
        apply_profile(server, "tiny")
