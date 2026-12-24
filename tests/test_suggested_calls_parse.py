"""Every tool call the server spells out for an agent must be a call the agent can copy."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import pubmed_search

SOURCE = Path(pubmed_search.__file__).parent
TOOLS = sorted(
    {
        node.name
        for path in (SOURCE / "presentation" / "mcp_server" / "tools").glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(ast.unparse(decorator).startswith("mcp.tool") for decorator in node.decorator_list)
    }
)
_CALL = rf"(?:{'|'.join(TOOLS)})\("


def _spelled_calls(text: str) -> list[str]:
    """Strings that are one call, and calls quoted in backticks."""
    quoted = re.findall(rf"`({_CALL}[^`]*\))`", text)
    whole = [text] if re.fullmatch(rf"{_CALL}[^`\n]*\)", text) else []
    return [*whole, *quoted]


def _rendered(node: ast.JoinedStr) -> str:
    """The f-string with a stand-in for every value; an optional extra argument renders as nothing."""
    text = ""
    for part in node.values:
        if isinstance(part, ast.Constant):
            text += str(part.value)
        elif text.count('"') % 2 or text.endswith(("=", "(", "[", "{", ",", ":", " ")):
            text += "x"
    return text


def _literals() -> list[tuple[str, str]]:
    calls = []
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.JoinedStr):
                text = _rendered(node)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            calls.extend(
                (f"{path.name}:{node.lineno}", call)
                for call in _spelled_calls(text)
                if "=<" not in call  # a template with an unquoted <placeholder>, not a call to copy
            )
    return calls


def test_the_scan_sees_the_screening_queue_call() -> None:
    assert len(_literals()) > 50
    assert any(name.startswith("unified_full_set.py") for name, _call in _literals())


@pytest.mark.parametrize(("where", "call"), _literals())
def test_suggested_call_is_valid_syntax(where: str, call: str) -> None:
    if "..." in call:
        call = re.sub(r"=\.\.\.", "=None", call).replace(", ...", "").replace("(...", "(")
    for single in call.split("; "):
        ast.parse(single, mode="eval")
