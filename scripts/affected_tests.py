"""Choose the tests that a change needs, from the module map in scripts/test_modules.yaml.

A changed source file selects the tests of its module, every test file that names
the changed module (an import or a patched path), and the small `edge` tests across
modules. The whole suite is selected only when nothing smaller can be right: a new
version, other locked packages, or a changed tests/conftest.py.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
MODULE_MAP = "scripts/test_modules.yaml"
#: Everything runs against these, so no part of the suite stands for the rest.
WHOLE_SUITE = ("tests/conftest.py", "uv.lock")
_NO_COMMIT = re.compile(r"0+")


@dataclass(frozen=True)
class Selection:
    """The tests to run and why."""

    tests: tuple[str, ...]
    reason: str
    changed: bool = True

    @property
    def everything(self) -> bool:
        return self.tests == ("tests/",)


def load_map(root: Path = ROOT) -> dict[str, Any]:
    layout: dict[str, Any] = yaml.safe_load((root / MODULE_MAP).read_text(encoding="utf-8"))
    return layout


def owner(path: str, modules: dict[str, Any]) -> str | None:
    """The module of a file: a listed test, else the longest matching path."""
    for name, module in modules.items():
        if path in module["tests"]:
            return str(name)
    matches = [
        (len(prefix), str(name))
        for name, module in modules.items()
        for prefix in module["paths"]
        if path.startswith(prefix)
    ]
    return max(matches)[1] if matches else None


def module_tests(names: list[str], root: Path = ROOT) -> Selection:
    modules = load_map(root)["modules"]
    if unknown := sorted(set(names) - set(modules)):
        raise SystemExit(f"Unknown module: {', '.join(unknown)}. Known: {', '.join(modules)}")
    return Selection(tuple(sorted({test for name in names for test in modules[name]["tests"]})), ", ".join(names))


def _git(root: Path, *args: str) -> str | None:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    return result.stdout if result.returncode == 0 else None


def _version(text: str | None) -> str | None:
    match = re.search(r'^version = "([^"]+)"', text or "", re.MULTILINE)
    return match[1] if match else None


def pushed_changes(root: Path = ROOT, mainline: str = "origin/master") -> tuple[list[str], str | None]:
    """Files that the push adds to what the remote has, and the commit compared with.

    A file that equals the mainline is not a change of this branch: merging the
    mainline back asks for no test of what was tested before it was merged.
    """
    base = os.environ.get("PRE_COMMIT_FROM_REF", "")
    if not base or _NO_COMMIT.fullmatch(base) or _git(root, "cat-file", "-e", f"{base}^{{commit}}") is None:
        base = (_git(root, "merge-base", mainline, "HEAD") or "").strip()
    if not base:
        return [], None
    changed = set((_git(root, "diff", "--name-only", "--no-renames", base, "HEAD") or "").splitlines())
    if (beside := _git(root, "diff", "--name-only", "--no-renames", mainline, "HEAD")) is not None:
        changed &= set(beside.splitlines())
    return sorted(changed), base


def select(changed: list[str], *, new_version: bool = False, root: Path = ROOT) -> Selection:
    """The smallest honest set of test files for these changed files."""
    if not changed:
        return Selection((), "nothing that the remote does not have", changed=False)
    if new_version:
        return Selection(("tests/",), "a new version is released from here")
    if whole := [path for path in changed if path in WHOLE_SUITE]:
        return Selection(("tests/",), f"{whole[0]} changed")
    layout = load_map(root)
    modules = layout["modules"]
    known = [test for module in modules.values() for test in module["tests"] if (root / test).exists()]
    owners = {name for path in changed if not path.startswith("tests/") and (name := owner(path, modules))}
    tests = {test for name in owners for test in modules[name]["tests"]} | set(changed).intersection(known)
    names = []
    for path in map(Path, changed):
        if path.parts[:2] == ("src", "pubmed_search"):
            tests.update(layout["edge"])
            names.append(re.escape(".".join(path.with_suffix("").parts[1:]).removesuffix(".__init__")) + r"\b")
        elif path.parts[0] in {"tests", "scripts"} and str(path) not in known:
            names.append(rf"\b{re.escape(path.stem)}\b")  # a fixture, helper or script by its name
    if names:
        named = re.compile("|".join(names))
        tests.update(test for test in known if named.search((root / test).read_text(encoding="utf-8")))
    tests = {test for test in tests if (root / test).exists()}
    return Selection(tuple(sorted(tests)), f"changed: {', '.join(sorted(owners)) or 'no module'}")


def for_push(root: Path = ROOT) -> Selection:
    changed, base = pushed_changes(root)
    if base is None:
        return Selection(("tests/",), "no commit to compare with")
    # Compared with the mainline, not with the last push: a fix pushed later to a release is part of that release.
    released = _version(
        _git(root, "show", "origin/master:pyproject.toml") or _git(root, "show", f"{base}:pyproject.toml")
    )
    current = _version((root / "pyproject.toml").read_text(encoding="utf-8"))
    ships = any(path == "pyproject.toml" or path.startswith("src/") for path in changed)
    return select(changed, new_version=ships and released != current, root=root)
