"""A push must run the tests that its changes can break, and no others."""

from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from functools import partial
from typing import TYPE_CHECKING

import pytest
from scripts import affected_tests

if TYPE_CHECKING:
    from pathlib import Path

ROOT = affected_tests.ROOT
SRC = "src/pubmed_search"


def test_every_source_and_test_file_has_one_owner() -> None:
    layout = affected_tests.load_map()
    modules = layout["modules"]
    sources = [path.relative_to(ROOT).as_posix() for path in (ROOT / SRC).rglob("*.py")]
    assert [path for path in sources if affected_tests.owner(path, modules) is None] == []

    listed = Counter(test for module in modules.values() for test in module["tests"])
    present = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("test_*.py")}
    # Add a new test file to its module in scripts/test_modules.yaml.
    assert sorted(present - set(listed)) == []
    assert sorted(set(listed) - present) == []
    assert [test for test, owners in listed.items() if owners > 1] == []
    assert set(layout["edge"]) <= present


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (f"{SRC}/presentation/cli/search.py", "tests/test_shell_command.py"),
        (f"{SRC}/application/reference_verification/service.py", "tests/test_reference_corpus.py"),
        # A module's test can be listed elsewhere; it is found because it names the module.
        (f"{SRC}/shared/async_utils.py", "tests/test_entrez_modules.py"),
        ("docs/guides/USER_GUIDE.md", "tests/test_docs_site_sync.py"),
        ("scripts/check_repo.py", "tests/test_check_repo.py"),
        ("tests/fixtures/reference_printers.py", "tests/test_reference_corpus.py"),
        ("tests/test_strategy.py", "tests/test_strategy.py"),
    ],
)
def test_a_change_selects_the_tests_that_cover_it(changed: str, expected: str) -> None:
    selection = affected_tests.select([changed])
    assert expected in selection.tests
    assert not selection.everything
    edge = set(affected_tests.load_map()["edge"])
    assert edge <= set(selection.tests) or not changed.startswith("src/")


def test_only_a_release_or_a_shared_base_runs_everything() -> None:
    documentation = affected_tests.select(["docs/guides/USER_GUIDE.md"])
    assert "tests/test_reference_corpus.py" not in documentation.tests
    assert affected_tests.select(["pyproject.toml"], new_version=True).everything
    assert affected_tests.select(["uv.lock"]).everything
    assert affected_tests.select(["tests/conftest.py"]).everything
    # No test covers these notes; the hooks still judge them.
    notes = affected_tests.select(["memory-bank/progress.md"])
    assert (notes.tests, notes.changed) == ((), True)


def _git(root: Path, *args: str) -> str:
    executable = shutil.which("git")
    assert executable is not None
    identity = ("-c", "user.name=Gate", "-c", "user.email=gate@example.org", "-c", "commit.gpgsign=false")
    return subprocess.run(
        [executable, *identity, *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit(root: Path, name: str, text: str) -> str:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "--no-verify", "-qm", name)
    return _git(root, "rev-parse", "HEAD")


def test_a_push_is_compared_with_what_the_remote_has(git_repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git, commit = partial(_git, git_repository), partial(_commit, git_repository)
    monkeypatch.delenv("PRE_COMMIT_FROM_REF", raising=False)
    first = commit("a.txt", "a")
    git("branch", "mainline")
    pushed = commit("b.txt", "b")
    commit("c.txt", "c")

    # A new branch has no pushed commit; everything since the mainline is new.
    assert affected_tests.pushed_changes(git_repository, "mainline") == (["b.txt", "c.txt"], first)
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "0" * 40)
    assert affected_tests.pushed_changes(git_repository, "mainline")[1] == first
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", pushed)
    assert affected_tests.pushed_changes(git_repository, "mainline") == (["c.txt"], pushed)

    # The mainline merged the same files: nothing is left to test.
    git("branch", "-f", "mainline", "HEAD")
    assert affected_tests.pushed_changes(git_repository, "mainline")[0] == []
    assert not affected_tests.select([]).changed


def test_a_fix_pushed_later_to_a_release_still_runs_everything(
    git_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = partial(_git, git_repository)
    _commit(git_repository, "pyproject.toml", 'version = "1.0.0"\n')
    git("update-ref", "refs/remotes/origin/master", "HEAD")
    released = _commit(git_repository, "pyproject.toml", 'version = "1.1.0"\n')
    _commit(git_repository, "src/pubmed_search/fix.py", "")
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", released)

    assert affected_tests.for_push(git_repository).everything


def test_an_unknown_module_name_lists_the_known_ones() -> None:
    with pytest.raises(SystemExit, match="fulltext"):
        affected_tests.module_tests(["full-text"])
    assert "tests/test_pdf_reader.py" in affected_tests.module_tests(["fulltext"]).tests
