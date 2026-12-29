"""Everything that users can call or set, and proof that none of it goes missing without a word.

``scripts/public_surface.list`` has one line for each tool, parameter, fixed value, resource, prompt, shell command,
option, column, program, extra and setting that any release offered since 0.5.17. A line is never deleted:

* something new is added with ``uv run --frozen python scripts/public_surface.py --add``;
* something taken away stays in the list, and ``scripts/removed_features.yaml`` says since when and what to use.

``tests/test_public_surface.py`` fails for a line that is neither offered now nor explained there.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

ROOT = Path(__file__).resolve().parents[1]
EVER = ROOT / "scripts/public_surface.list"
REMOVED = ROOT / "scripts/removed_features.yaml"
_READ_FROM_ENVIRONMENT = re.compile(
    r"(?:environ(?:\.get)?\s*[\[(]|getenv\(|env\w*\(|_ENV\w*\s*(?::[^=\n]+)?=)\s*[\"']([A-Z][A-Z0-9_]{3,})[\"']"
)


def _parameters(schema: Any, definitions: dict[str, Any], path: str = "", seen: tuple[str, ...] = ()) -> Iterator[str]:
    """``name`` and ``name=value`` of each parameter; one inside an object is ``object.name``."""
    if not isinstance(schema, dict):
        return
    name = schema.get("$ref", "").rsplit("/", 1)[-1]
    if name and name not in seen:
        yield from _parameters(definitions.get(name, {}), definitions, path, (*seen, name))
    if path:
        yield from (
            f"{path}={value}" for value in [*schema.get("enum", []), *([schema["const"]] if "const" in schema else [])]
        )
    for key, form in schema.get("properties", {}).items():
        inner = f"{path}.{key}" if path else key
        yield inner
        yield from _parameters(form, definitions, inner, seen)
    for form in [*schema.get("anyOf", []), *schema.get("oneOf", []), *schema.get("allOf", []), schema.get("items")]:
        yield from _parameters(form, definitions, path, seen)


def tool_lines(name: str, schema: dict[str, Any]) -> Iterator[str]:
    yield f"tool {name}"
    yield from (f"tool {name} {line}" for line in _parameters(schema, schema.get("$defs", {})))


async def _served() -> list[str]:
    from mcp.client import Client

    from pubmed_search.presentation.mcp_server import create_server

    with tempfile.TemporaryDirectory() as data:
        async with Client(create_server(data_dir=data, default_tool_profile="full")) as client:
            tools = (await client.list_tools()).tools
            resources = (await client.list_resources()).resources
            templates = (await client.list_resource_templates()).resource_templates
            prompts = (await client.list_prompts()).prompts
    return [
        *(line for tool in tools for line in tool_lines(tool.name, tool.input_schema)),
        *(f"resource {resource.uri}" for resource in resources),
        *(f"resource {template.uri_template}" for template in templates),
        *(f"prompt {prompt.name}" for prompt in prompts),
    ]


def _shell() -> Iterator[str]:
    from pubmed_search.presentation.cli.options import build_parser

    actions: Any = build_parser("0")._actions  # noqa: SLF001 - argparse has no public way to list its options
    for name, command in next(action.choices for action in actions if action.dest == "command").items():
        yield f"shell {name}"
        for action in command._actions:  # noqa: SLF001
            for option in action.option_strings:
                yield f"shell {name} {option}"
                yield from (f"shell {name} {option}={value}" for value in action.choices or ())


def _columns() -> Iterator[str]:
    """The columns that --fields offers: of records, trials, headings and checked references."""
    from pubmed_search.presentation.cli import fields, options, trial_options

    yield from (f"column records {name}" for name in fields.MEANINGS)
    for module, tables in (
        (options, {"GREP_FIELDS": "grep", "REFERENCE_FIELDS": "check-refs", "MESH_FIELDS": "mesh"}),
        (
            trial_options,
            {
                "TRIAL_FIELDS": "trials",
                "PAIR_FIELDS": "trials --papers",
                "ADVERSE_FIELDS": "trials --adverse",
                "EVENT_FIELDS": "trials --event",
                "OUTCOME_FIELDS": "trials --outcomes",
            },
        ),
    ):
        yield from (
            f"column {table} {name}" for constant, table in tables.items() for name in getattr(module, constant)
        )


def _installed() -> Iterator[str]:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib  # type: ignore[no-redef, unused-ignore]

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    yield from (f"program {name}" for name in project["scripts"])
    yield from (f"extra {name}" for name in project["optional-dependencies"])


def _settings() -> Iterator[str]:
    """The settings of ``AppSettings`` and the names that other modules read from the environment."""
    from pubmed_search.infrastructure.sources.service_status import default_values

    names = set(default_values())
    for path in (ROOT / "src/pubmed_search").rglob("*.py"):
        names.update(_READ_FROM_ENVIRONMENT.findall(path.read_text(encoding="utf-8")))
    yield from (f"setting {name}" for name in names)


def offered() -> set[str]:
    """What the code offers now."""
    return {*asyncio.run(_served()), *_shell(), *_columns(), *_installed(), *_settings()}


def read_ever(path: Path = EVER) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def read_removed(path: Path = REMOVED) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return entries


def unexplained(ever: Iterable[str], now: set[str], removed: list[dict[str, Any]]) -> list[str]:
    """The lines of *ever* that are gone although nothing says so; a pattern also covers what belongs to it."""
    patterns = [pattern for entry in removed for pattern in entry["what"]]
    return [
        line
        for line in ever
        if line not in now
        and not any(fnmatchcase(line, pattern) or re.match(re.escape(pattern) + r"[ =.]", line) for pattern in patterns)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare what is offered now with everything ever offered.")
    parser.add_argument("--add", action="store_true", help="add what is new to the list")
    add = parser.parse_args().add
    ever, now = read_ever(), offered()
    new, gone = sorted(now - set(ever)), unexplained(ever, now, read_removed())
    if add and new:
        EVER.write_text("\n".join(sorted({*ever, *new})) + "\n", encoding="utf-8")
    for line in new:
        print(f"new: {line}{'' if add else '   (add it with --add)'}")
    for line in gone:
        print(f"GONE without an entry in {REMOVED.name}: {line}")
    return 1 if gone or (new and not add) else 0


if __name__ == "__main__":
    sys.exit(main())
