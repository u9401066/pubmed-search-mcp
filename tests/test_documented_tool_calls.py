"""Every tool call that a skill or guide shows is one that the server accepts."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from mcp.client import Client

from pubmed_search.presentation.mcp_server import create_server

ROOT = Path(__file__).resolve().parents[1]
PAGES = [
    *sorted((ROOT / ".claude/skills").glob("*/SKILL.md")),
    *sorted((ROOT / "docs/guides").glob("*.md")),
    ROOT / ".github/copilot-instructions.md",
    ROOT / "README.md",
    ROOT / "README.zh-TW.md",
]
_CODE = re.compile(r"```(?:python|py)\n(.*?)```|(?<!`)`([^`\n]+)`(?!`)", re.DOTALL)
_OPEN = object()


def _value(node: ast.expr) -> Any:
    """The literal value, or ``_OPEN`` for a variable or placeholder that the reader fills in."""
    try:
        value = ast.literal_eval(node)
    except ValueError:
        return _OPEN
    return _OPEN if re.search(r"\.\.\.|…|Ellipsis|<", repr(value)) else value


def _statements(code: str) -> list[ast.stmt]:
    try:
        return ast.parse(code).body
    except SyntaxError:
        return []


def _calls(text: str) -> list[tuple[str, ast.Call]]:
    found = []
    for block, inline in _CODE.findall(text):
        for statement in _statements(block or inline):
            found += [
                (node.func.id, node)
                for node in ast.walk(statement)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            ]
    return found


@pytest.fixture
async def schemas(tmp_path: Path) -> dict[str, Any]:
    async with Client(create_server(data_dir=str(tmp_path), default_tool_profile="full")) as client:
        return {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}


def _problems(call: ast.Call, schema: dict[str, Any]) -> list[str]:
    known = schema.get("properties", {})
    problems = [f"no parameter {word.arg}" for word in call.keywords if word.arg is not None and word.arg not in known]
    for word in call.keywords:
        value = _value(word.value)
        if word.arg in known and value is not _OPEN:
            form = {**known[word.arg], "$defs": schema.get("$defs", {})}
            problems += [
                f"{word.arg}: {error.message[:200]}" for error in Draft202012Validator(form).iter_errors(value)
            ]
    return problems


async def test_calls_in_skills_and_guides_match_the_published_schemas(schemas):
    checked, wrong = 0, []
    for page in PAGES:
        for name, call in _calls(page.read_text(encoding="utf-8")):
            if name in schemas:
                checked += 1
                wrong += [f"{page.relative_to(ROOT)}: {name}: {problem}" for problem in _problems(call, schemas[name])]

    assert not wrong, "\n".join(wrong)
    assert checked > 100
