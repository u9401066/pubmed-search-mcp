"""Stdio evaluation launcher: the production server with a tool-description profile.

Used by agent-harness arms that ablate how much guidance tool definitions carry.
It is never registered as a product server; tools, behavior and upstreams are
unchanged. Only the text an agent reads in ``tools/list`` differs:

* ``full``    -- descriptions and parameter schemas as shipped.
* ``compact`` -- each description up to its first manual section (``Args:``,
  ``Returns:``, ``EXAMPLES``, a ``═══`` banner, ...), capped at 1,200
  characters. A mechanical proxy for hand-written "when to use + contract"
  descriptions; parameter schemas unchanged.
* ``schema``  -- the one-line headline only, and no parameter descriptions.

Run ``--report`` to print per-profile ``tools/list`` sizes without serving.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import sys
import tempfile
from typing import Any

PROFILES = ("full", "compact", "schema")
COMPACT_MAX_CHARS = 1200
_SECTION_MARKER = re.compile(
    r"^\s*(?:═{3,}|={3,}|-{3,}|Args:|Arguments:|Parameters:|Returns:|Raises:|Examples?:|EXAMPLES|Scope:|Usage:|Notes?:)",
    re.MULTILINE,
)


def headline(description: str) -> str:
    """First non-empty line, without decorative emoji or banner characters."""
    for line in description.splitlines():
        text = line.strip().strip("═=-").strip()
        if text:
            return text
    return ""


def compact_description(description: str) -> str:
    """Keep the summary before the first manual section, capped in length."""
    text = description.strip()
    marker = _SECTION_MARKER.search(text)
    if marker is not None:
        text = text[: marker.start()].rstrip()
    if len(text) > COMPACT_MAX_CHARS:
        cut = text.rfind("\n", 0, COMPACT_MAX_CHARS)
        text = text[: cut if cut > 0 else COMPACT_MAX_CHARS].rstrip()
    return text or headline(description)


def strip_parameter_descriptions(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a JSON schema without ``description`` annotations.

    Keys of ``properties``-like maps are parameter names, not keywords: a
    parameter that is itself called ``description`` must survive.
    """
    name_maps = {"properties", "patternProperties", "$defs", "definitions"}

    def strip(node: Any) -> Any:
        if isinstance(node, list):
            return [strip(item) for item in node]
        if not isinstance(node, dict):
            return node
        result: dict[str, Any] = {}
        for key, value in node.items():
            if key == "description":
                continue
            if key in name_maps and isinstance(value, dict):
                result[key] = {name: strip(child) for name, child in value.items()}
            else:
                result[key] = strip(value)
        return result

    stripped: dict[str, Any] = strip(copy.deepcopy(schema))
    return stripped


def apply_profile(server: Any, profile: str) -> None:
    """Rewrite registered tool text in place for one ablation profile."""
    if profile not in PROFILES:
        msg = f"Unknown description profile: {profile}"
        raise ValueError(msg)
    if profile == "full":
        return
    for tool in server._tool_manager.list_tools():  # noqa: SLF001 - SDK has no public description setter
        description = tool.description or ""
        if profile == "compact":
            tool.description = compact_description(description)
        else:
            tool.description = headline(description)
            tool.parameters = strip_parameter_descriptions(tool.parameters)


async def profile_sizes() -> dict[str, dict[str, int]]:
    from mcp import Client

    from pubmed_search.presentation.mcp_server.server import create_server

    sizes: dict[str, dict[str, int]] = {}
    for profile in PROFILES:
        with tempfile.TemporaryDirectory(prefix="pubmed-profile-") as state:
            server = create_server(email="benchmark@example.invalid", data_dir=state, mode="local")
            apply_profile(server, profile)
            async with Client(server) as client:
                tools = (await client.list_tools()).tools
        payload = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
        sizes[profile] = {
            "tools": len(tools),
            "tools_list_bytes": len(json.dumps(payload, ensure_ascii=False).encode()),
            "description_chars": sum(len(tool.description or "") for tool in tools),
        }
    return sizes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", choices=PROFILES, default="full")
    parser.add_argument("--state-dir", help="durable data directory for this run (default: a temporary one)")
    parser.add_argument("--report", action="store_true", help="print tools/list sizes for every profile and exit")
    args = parser.parse_args()
    if args.report:
        print(json.dumps(asyncio.run(profile_sizes()), indent=2))
        return

    from pubmed_search.presentation.mcp_server.server import create_server

    state_dir = args.state_dir or tempfile.mkdtemp(prefix="pubmed-profile-")
    email = os.environ.get("NCBI_EMAIL", "").strip() or "benchmark@example.invalid"
    server = create_server(
        email=email, api_key=os.environ.get("NCBI_API_KEY") or None, data_dir=state_dir, mode="local"
    )
    apply_profile(server, args.profile)
    print(f"pubmed-search benchmark profile={args.profile} state={state_dir}", file=sys.stderr)
    server.run()


if __name__ == "__main__":
    main()
