#!/usr/bin/env python3
"""
Pre-commit hook: Detect potential instruction drift.

When MCP tool docstrings or parameters change, the hand-written sections
of agent_guide.py (resource pubmed://guide) may become stale. This hook compares
the signature and docstring of every @mcp.tool() function in tools/*.py with those
of the last commit, and prints a **warning** that names the changed tools. The
short instructions.py is checked by tests/test_session_start_cost.py.

It writes and stages nothing. It used to stage a fingerprint file; pre-commit could
then not put back unstaged edits of that file, and dropped every unstaged edit from
the working tree with it.

Exit codes:
    0 - Always (warning-only hook, never blocks).
"""

from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

# Force UTF-8 output on Windows
if sys.stdout.encoding and sys.stdout.encoding.lower().startswith("cp"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = ROOT / "src" / "pubmed_search" / "presentation" / "mcp_server" / "tools"
GUIDE_FILE = ROOT / "src" / "pubmed_search" / "presentation" / "mcp_server" / "agent_guide.py"


def sources_on_disk() -> dict[str, str]:
    """The tool modules as they are about to be committed."""
    return {path.name: path.read_text(encoding="utf-8") for path in TOOLS_DIR.glob("*.py")}


def sources_at_head() -> dict[str, str]:
    """The tool modules of the last commit; empty when there is none."""
    command = ["git", "archive", "--format=tar", "HEAD", TOOLS_DIR.relative_to(ROOT).as_posix()]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, check=False)
    if result.returncode != 0:
        return {}
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        return {
            Path(member.name).name: file.read().decode("utf-8")
            for member in archive
            if member.name.endswith(".py") and (file := archive.extractfile(member)) is not None
        }


def extract_tool_signatures(sources: dict[str, str]) -> dict[str, str]:
    """Name each @tool function with its parameters and the first 200 characters of its docstring."""
    signatures: dict[str, str] = {}

    for file_name, source in sorted(sources.items()):
        if file_name.startswith("_"):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                continue

            # Check if decorated with @mcp.tool or similar
            is_tool = False
            for decorator in node.decorator_list:
                dec_src = ast.dump(decorator)
                if "tool" in dec_src.lower():
                    is_tool = True
                    break

            if not is_tool:
                continue

            # Build signature: function_name(param1, param2, ...)
            args = node.args
            param_names = [a.arg for a in args.args if a.arg != "self"]
            sig = f"{file_name}::{node.name}({', '.join(param_names)})"

            # Extract docstring (first 200 chars)
            docstring = ast.get_docstring(node) or ""
            # Normalize whitespace for stable hashing
            docstring_normalized = re.sub(r"\s+", " ", docstring[:200]).strip()

            signatures[node.name] = f"{sig}|{docstring_normalized}"

    return signatures


def main() -> int:
    before = extract_tool_signatures(sources_at_head())
    now = extract_tool_signatures(sources_on_disk())
    changed = sorted(name for name in before.keys() | now.keys() if before.get(name) != now.get(name))
    if not before or not changed:
        return 0

    print(f"⚠️  instruction-drift: tool signatures or docstrings have changed: {', '.join(changed)}")
    print()
    print("   👉 Please review and update the hand-written sections of:")
    print(f"      {GUIDE_FILE.relative_to(ROOT)}")
    print()
    print("   The auto-synced tool list is handled by tool-count-sync,")
    print("   but strategy guides, usage examples, and feature descriptions")
    print("   in agent_guide.py must be updated manually.")
    print()
    print("   Also consider updating .github/copilot-instructions.md")

    # Always return 0 — this is a warning-only hook
    return 0


if __name__ == "__main__":
    sys.exit(main())
