"""Staged-diff hooks still find committed violations in the push gate's whole-tree scope."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "scripts" / "hooks"


@pytest.fixture
def committed_repository(tmp_path: Path) -> Path:
    """A repository whose violations are committed and whose staged diff is empty."""
    git = shutil.which("git")
    assert git is not None
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def run(*args: str) -> None:
        subprocess.run([git, *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    run("init", "--quiet")
    module = tmp_path / "src" / "pubmed_search" / "domain" / "leak.py"
    module.parent.mkdir(parents=True)
    module.write_text('from __future__ import annotations\n\nprint("debug")\n', encoding="utf-8")
    (tmp_path / "notes.log").write_text("scratch\n", encoding="utf-8")
    mojibake = "Caf\u00e9".encode().decode("latin-1")  # UTF-8 bytes read as Latin-1
    (tmp_path / "README.md").write_text(mojibake + "\n", encoding="utf-8")
    run("add", ".")
    run(
        "-c", "user.name=Gate", "-c", "user.email=gate@example.org", "commit", "--quiet", "--no-verify", "-m", "fixture"
    )
    status = subprocess.run(
        [git, "diff", "--cached", "--name-only"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert status.stdout == ""
    return tmp_path


@pytest.mark.parametrize(
    ("hook", "finding"),
    [
        ("check_no_print.py", "leak.py"),
        ("check_file_hygiene.py", "notes.log"),
        ("check_unicode_mojibake.py", "README.md"),
    ],
)
def test_committed_violation_passes_at_commit_time_and_fails_in_the_push_gate(
    committed_repository: Path, hook: str, finding: str
) -> None:
    def run_hook(scope: str | None) -> subprocess.CompletedProcess[str]:
        env = {key: value for key, value in os.environ.items() if key != "PUBMED_HOOK_SCOPE"}
        if scope is not None:
            env["PUBMED_HOOK_SCOPE"] = scope
        # Run the script exactly as pre-commit does: by path, from the repository root.
        return subprocess.run(
            [sys.executable, str(HOOKS / hook)],
            cwd=committed_repository,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    at_commit = run_hook(None)
    in_gate = run_hook("all")

    assert at_commit.returncode == 0, at_commit.stdout + at_commit.stderr
    assert in_gate.returncode == 1, in_gate.stdout + in_gate.stderr
    assert finding in in_gate.stdout


def test_no_hook_stages_a_file() -> None:
    """What a hook stages, pre-commit cannot put back when it also has unstaged edits: it then drops them all."""
    staging = re.compile(r"""["']git["'],\s*["'](add|stash|checkout|restore|reset)["']""")
    assert [path.name for path in sorted(HOOKS.rglob("*.py")) if staging.search(path.read_text(encoding="utf-8"))] == []


def test_the_drift_hook_names_changed_tools_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hooks import check_instruction_drift as hook

    now = hook.sources_on_disk()
    assert hook.sources_at_head().keys() & now.keys()
    before = dict(now) | {"old.py": '@mcp.tool()\nasync def gone(a):\n    """Say."""\n'}
    monkeypatch.setattr(hook, "sources_at_head", lambda: before)
    monkeypatch.setattr(hook.Path, "write_text", lambda *_, **__: pytest.fail("the hook wrote a file"))
    assert hook.main() == 0
    assert "changed: gone\n" in capsys.readouterr().out
