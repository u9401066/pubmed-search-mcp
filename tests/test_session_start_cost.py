"""The instructions every session starts with stay short and name only what exists."""

from __future__ import annotations

import argparse
import ast
import re
import shlex
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from pubmed_search import __version__
from pubmed_search.domain.services.publication_integrity import CAUTION_STATUSES
from pubmed_search.presentation.cli.options import FIELDS, build_parser
from pubmed_search.presentation.mcp_server import create_server
from pubmed_search.presentation.mcp_server.agent_guide import AGENT_GUIDE
from pubmed_search.presentation.mcp_server.instructions import (
    PUBLISHED_COMMAND,
    local_shell_command,
    server_instructions,
)
from pubmed_search.presentation.mcp_server.tool_registry import TOOL_CATEGORIES, TOOL_PROFILES
from pubmed_search.presentation.mcp_server.tools.agent_output import set_published_tools
from tests.fixtures.release_support import smoke_env

MAX_INSTRUCTIONS = 1_900

EVERY_TOOL = {tool for category in TOOL_CATEGORIES.values() for tool in category["tools"]}
INSTRUCTIONS = {"full": server_instructions("full"), "core": server_instructions("core")}

[_SUBCOMMANDS] = [
    action.choices for action in build_parser(__version__)._actions if isinstance(action, argparse._SubParsersAction)
]
_ARGUMENTS = r"'?QUERY\b|ID\b|NCT\b|TERM\b|FILE\b|--"
#: "fields" needs no argument.
_NAMED_SUBCOMMAND = re.compile(rf"(?<![-\w])(?!or )([a-z][a-z-]*)(?: (?={_ARGUMENTS})|(?<=\bfields)(?=:))")


def _shell_lines(text: str) -> list[str]:
    """The run line and the list of subcommands: everything a reader takes for part of the command."""
    lines = [line.strip().removeprefix(f"{PUBLISHED_COMMAND} ") for line in text.splitlines()]
    return [line.removeprefix("- ") for line in lines if line.startswith(("- ", "search "))]


@pytest.mark.parametrize("profile", INSTRUCTIONS)
def test_instructions_are_short(profile: str) -> None:
    assert len(INSTRUCTIONS[profile]) <= MAX_INSTRUCTIONS


@pytest.mark.parametrize("profile", INSTRUCTIONS)
def test_instructions_name_only_tools_the_profile_publishes(profile: str) -> None:
    published = set(TOOL_PROFILES[profile] or EVERY_TOOL)
    snake_case = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", INSTRUCTIONS[profile]))
    assert snake_case & published
    assert snake_case - published - set(FIELDS) - CAUTION_STATUSES - {"none_found"} == set()


@pytest.mark.parametrize("profile", INSTRUCTIONS)
def test_instructions_name_only_subcommands_and_options_that_exist(profile: str) -> None:
    lines = _shell_lines(INSTRUCTIONS[profile])
    assert len(lines) > 5
    for line in lines:
        named = _NAMED_SUBCOMMAND.findall(line)
        assert named, f"no subcommand recognised in {line!r}"
        assert line.startswith(named[0])
        assert set(named) <= _SUBCOMMANDS.keys(), line
        known = {option for name in named for option in _SUBCOMMANDS[name]._option_string_actions}
        assert set(re.findall(r"(?<!\w)--?[a-z]+", line)) <= known, line


@pytest.mark.parametrize("profile", INSTRUCTIONS)
def test_every_subcommand_is_named_where_an_agent_chooses(profile: str) -> None:
    named = {name for line in _shell_lines(INSTRUCTIONS[profile]) for name in _NAMED_SUBCOMMAND.findall(line)}
    assert named == set(_SUBCOMMANDS)
    skill = Path(__file__).parents[1] / ".claude/skills/pubmed-mcp-tools-reference/SKILL.md"
    [listed] = [line for line in skill.read_text(encoding="utf-8").splitlines() if line.startswith("其他子指令：")]
    assert {*re.findall(r"`([a-z][a-z-]*)`", listed), "search"} == set(_SUBCOMMANDS)


@pytest.mark.parametrize("profile", INSTRUCTIONS)
def test_the_line_to_run_reuses_the_running_version(profile: str) -> None:
    assert f"pubmed-search-mcp@{__version__} pubmed-search" in PUBLISHED_COMMAND
    [line] = [line for line in INSTRUCTIONS[profile].splitlines() if PUBLISHED_COMMAND in line]
    arguments = build_parser(__version__).parse_args(shlex.split(line.partition(PUBLISHED_COMMAND)[2]))
    assert arguments.command == "search"
    assert arguments.all


def _install(
    root: Path, monkeypatch: pytest.MonkeyPatch, direct_url: str | None, script: str = "pubmed-search"
) -> Path:
    """An installation on disk, as an installer leaves it, that ``importlib.metadata`` finds first."""
    info = root / "lib/site-packages/pubmed_search_mcp-9.9.9.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: pubmed-search-mcp\nVersion: 9.9.9\n", encoding="utf-8")
    (info / "RECORD").write_text(f"../../bin/pubmed-search-mcp,,\n../../bin/{script},,\n", encoding="utf-8")
    if direct_url is not None:
        (info / "direct_url.json").write_text(direct_url, encoding="utf-8")
    installed = root.resolve() / "bin" / script
    installed.parent.mkdir()
    installed.touch()
    monkeypatch.syspath_prepend(str(info.parent))
    return installed


def test_a_release_from_the_package_index_names_the_pinned_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, monkeypatch, direct_url=None)
    assert local_shell_command() == PUBLISHED_COMMAND


@pytest.mark.parametrize(
    "direct_url",
    [
        '{"url": "file:///work/checkout", "dir_info": {"editable": true}}',
        '{"url": "https://example.org/repo.git", "vcs_info": {"vcs": "git", "commit_id": "0"}}',
        '{"url": "file:///work/dist/pubmed_search_mcp-9.9.9-py3-none-any.whl", "archive_info": {}}',
    ],
)
@pytest.mark.parametrize("script", ["pubmed-search", "pubmed-search.exe"])
def test_an_unreleased_installation_names_its_own_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_url: str, script: str
) -> None:
    expected = _install(tmp_path / "my env", monkeypatch, direct_url, script)
    command = local_shell_command()
    assert shlex.split(command) == [expected.as_posix()]
    text = server_instructions("full", command)
    assert f"\n  {command} search 'QUERY' --all" in text
    assert "uvx" not in text
    assert "on PATH" not in text  # what is on PATH may be a release without this code


def test_a_source_tree_without_an_installation_names_the_published_version(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> metadata.Distribution:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "distribution", missing)
    assert local_shell_command() == PUBLISHED_COMMAND


async def test_the_command_a_stdio_client_is_told_runs_the_servers_own_code(tmp_path: Path) -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "pubmed_search.presentation.mcp_server"],
        cwd=tmp_path,
        env=smoke_env(tmp_path) | {"PUBMED_TOOL_PROFILE": "core"},
    )
    async with Client(stdio_client(server), read_timeout_seconds=30) as client:
        instructions = client.instructions or ""
    assert instructions == server_instructions("core", local_shell_command())
    [line] = re.findall(r"^  (.*) search 'QUERY'", instructions, flags=re.MULTILINE)
    if line != PUBLISHED_COMMAND:  # running that one would download the release
        completed = subprocess.run([*shlex.split(line), "--version"], capture_output=True, text=True, check=True)
        assert completed.stdout.strip() == f"pubmed-search {__version__}"


@pytest.mark.parametrize("profile", INSTRUCTIONS)
async def test_a_server_whose_client_may_be_elsewhere_sends_the_published_command_and_serves_the_guide_it_names(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    monkeypatch.setenv("PUBMED_TOOL_PROFILE", profile)
    try:
        async with Client(create_server()) as client:
            assert client.instructions == INSTRUCTIONS[profile]
            [uri] = re.findall(r"pubmed://\w+", INSTRUCTIONS[profile])
            [content] = (await client.read_resource(uri)).contents
    finally:
        set_published_tools(None)
    assert content.text.startswith(AGENT_GUIDE)  # type: ignore[union-attr]


async def test_calls_in_the_guides_code_blocks_match_the_published_schemas() -> None:
    schemas = {tool.name: tool.input_schema for tool in await create_server().list_tools()}
    calls = [
        node
        for block in re.findall(r"```\n(.*?)```", AGENT_GUIDE, flags=re.DOTALL)
        for node in ast.walk(ast.parse(block))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert len(calls) > 30
    for call in calls:
        assert isinstance(call.func, ast.Name)
        schema = schemas[call.func.id]
        arguments = dict(zip(schema["properties"], map(ast.literal_eval, call.args), strict=False))
        arguments |= {str(keyword.arg): ast.literal_eval(keyword.value) for keyword in call.keywords}
        errors = [error.message for error in Draft202012Validator(schema).iter_errors(arguments)]
        assert errors == [], ast.unparse(call)


#: Claude Code cuts the description of a tool that it loads at the start here, and its tool search reads no further.
MAX_DESCRIPTION = 4_096


async def test_hosts_show_every_tool_description_whole() -> None:
    async with Client(create_server()) as client:
        described = {tool.name: tool.description or "" for tool in (await client.list_tools()).tools}
    assert {name: len(text) for name, text in described.items() if len(text) > MAX_DESCRIPTION} == {}
    # Python before 3.13 leaves the indentation of the source in a docstring.
    assert [name for name, text in described.items() if text != text.strip() or "\n        Args:" in text] == []
