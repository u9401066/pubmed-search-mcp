"""Architecture fitness: DDD layer and bounded-context boundaries hold in the source.

The rules (AGENTS.md: presentation -> application -> domain, infrastructure
behind them):

- ``domain`` imports no other layer of this package.
- ``application`` imports neither ``infrastructure`` nor ``presentation``.
  Adapters implement application ports, not the reverse.
- ``infrastructure`` does not import ``presentation``.
- ``shared`` imports no layer.
- The chronicle and evidence-ledger contexts do not import each other; they
  exchange facts through the tenant event log.

Type-only imports count too: a port typed against a concrete adapter still
couples the layers. The few existing exceptions are listed with their reason;
the list can only shrink, because an entry that no longer occurs fails the
test and must be removed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = "pubmed_search"
SOURCE = Path(__file__).resolve().parents[1] / "src" / PACKAGE

#: Layer -> layers it must not import.
FORBIDDEN_LAYERS: dict[str, frozenset[str]] = {
    "domain": frozenset({"application", "infrastructure", "presentation"}),
    "application": frozenset({"infrastructure", "presentation"}),
    "infrastructure": frozenset({"presentation"}),
    "shared": frozenset({"domain", "application", "infrastructure", "presentation"}),
}

#: Bounded contexts (module prefix -> prefixes it must not import).
FORBIDDEN_CONTEXTS: dict[str, frozenset[str]] = {
    "application.chronicle": frozenset({"application.evidence_ledger"}),
    "application.evidence_ledger": frozenset({"application.chronicle"}),
}

#: Known exceptions: (importing module, imported module) -> reason. Shrink only.
ALLOWED: dict[tuple[str, str], str] = {
    ("application.timeline.timeline_builder", "infrastructure.ncbi"): (
        "Type-only: TimelineBuilder is annotated with the concrete LiteratureSearcher instead of a port."
    ),
    ("application.reference_verification.service", "infrastructure.ncbi"): (
        "Type-only: reference verification is annotated with the concrete LiteratureSearcher instead of a port."
    ),
}


def _module_name(path: Path) -> str:
    relative = path.relative_to(SOURCE).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path: Path) -> list[tuple[int, str]]:
    """Return (line, module inside the package without its prefix) for every import in *path*."""
    module = _module_name(path)
    package_parts = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package_parts[: len(package_parts) - (node.level - 1)]
                names = [".".join([PACKAGE, *base, *([node.module] if node.module else [])])]
            elif node.module:
                names = [node.module]
        for name in names:
            if name == PACKAGE or name.startswith(f"{PACKAGE}."):
                found.append((node.lineno, name.removeprefix(PACKAGE).lstrip(".")))
    return found


def _violations() -> list[tuple[str, str, int]]:
    violations: list[tuple[str, str, int]] = []
    for path in sorted(SOURCE.rglob("*.py")):
        module = _module_name(path)
        layer = module.split(".")[0]
        forbidden_layers = FORBIDDEN_LAYERS.get(layer, frozenset())
        forbidden_contexts = next(
            (
                blocked
                for prefix, blocked in FORBIDDEN_CONTEXTS.items()
                if module == prefix or module.startswith(f"{prefix}.")
            ),
            frozenset(),
        )
        for line, imported in _imports(path):
            target_layer = imported.split(".")[0]
            crosses_context = any(
                imported == prefix or imported.startswith(f"{prefix}.") for prefix in forbidden_contexts
            )
            if target_layer in forbidden_layers or crosses_context:
                violations.append((module, imported, line))
    return violations


def _allowed(module: str, imported: str) -> bool:
    return any(
        module == source and (imported == target or imported.startswith(f"{target}.")) for source, target in ALLOWED
    )


def test_layers_and_contexts_import_only_inward():
    unexpected = [
        f"{module}:{line} imports {imported}"
        for module, imported, line in _violations()
        if not _allowed(module, imported)
    ]

    assert not unexpected, "Layer or context boundary crossed:\n" + "\n".join(unexpected)


def test_every_listed_exception_still_occurs():
    occurring = {(module, imported) for module, imported, _ in _violations()}

    stale = [
        f"{source} -> {target}"
        for source, target in ALLOWED
        if not any(
            module == source and (imported == target or imported.startswith(f"{target}."))
            for module, imported in occurring
        )
    ]

    assert not stale, "Remove fixed exceptions from ALLOWED:\n" + "\n".join(stale)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from pubmed_search.infrastructure.event_log import SQLiteEventLog\n", ["infrastructure.event_log"]),
        ("from ...infrastructure import ncbi\n", ["infrastructure"]),
        ("import pubmed_search.presentation.mcp_server\n", ["presentation.mcp_server"]),
        ("import json\nfrom typing import Any\n", []),
    ],
)
def test_the_scanner_resolves_absolute_and_relative_imports(tmp_path, monkeypatch, source, expected):
    package = tmp_path / PACKAGE / "application" / "chronicle"
    package.mkdir(parents=True)
    module = package / "probe.py"
    module.write_text(source, encoding="utf-8")
    monkeypatch.setattr(f"{__name__}.SOURCE", tmp_path / PACKAGE)

    assert [imported for _, imported in _imports(module)] == expected
