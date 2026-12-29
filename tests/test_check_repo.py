"""The local gate must propagate failures and never pretend a dry run passed checks."""

from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

GATE = Path(__file__).resolve().parents[1] / "scripts/check_repo.py"


def test_push_gate_is_installed_and_cloud_does_not_duplicate_the_full_matrix() -> None:
    root = GATE.parents[1]
    hooks = yaml.safe_load((root / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    assert "pre-push" in hooks["default_install_hook_types"]
    push = [hook for repo in hooks["repos"] for hook in repo["hooks"] if "pre-push" in hook.get("stages", [])]
    assert len(push) == 1
    assert push[0]["entry"] == "uv run --frozen python scripts/check_repo.py push"
    assert push[0]["always_run"] is True
    gate = runpy.run_path(str(GATE))
    plans = gate["commands"]
    assert ("python", "scripts/perf/symbol_inventory.py") in plans("full")
    # Every pre-commit hook runs in the push gate (not only when git hooks are
    # installed), except the guards that judge a commit rather than the tree.
    assert plans("full")[0] == ("pre_commit", "run", "--all-files", "--show-diff-on-failure")
    hook_ids = {hook["id"] for repo in hooks["repos"] for hook in repo["hooks"]}
    assert set(gate["COMMIT_ONLY_HOOKS"]) == {"no-commit-to-branch", "commit-size-guard"} <= hook_ids
    assert not any(command[0] == "pre_commit" for command in plans("smoke"))
    full_tests = [command for command in plans("full") if command[0] == "pytest"]
    smoke_tests = [command for command in plans("smoke") if command[0] == "pytest"]
    assert len(full_tests) == len(smoke_tests) == 1
    assert "tests/" in full_tests[0]
    # Selecting the module includes its fresh-wheel test; exclude live APIs,
    # but never exclude "slow" and silently lose wheel acceptance.
    assert "tests/test_all_tools_mcp_acceptance.py" in smoke_tests[0]
    assert "tests/test_release_transport_smoke.py" in smoke_tests[0]
    assert "tests/test_e2e_workflows.py" in smoke_tests[0]
    assert not any(command[0] in {"ruff", "mypy"} for command in plans("smoke"))
    assert "slow" not in full_tests[0][-1] and "slow" not in smoke_tests[0][-1]
    assert "not integration" in full_tests[0][-1] and "not integration" in smoke_tests[0][-1]
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    # Ordinary CI checks the actual merge result and OS-dependent artifacts;
    # manual extended full matrices remain available without repeating each push.
    assert sum("workflow_dispatch" not in job["if"] for job in workflow["jobs"].values()) == 1
    platforms = workflow["jobs"]["quality-and-package"]["strategy"]["matrix"]["os"]
    # The local gate stands for Linux, except in a fork, whose author may have no hooks.
    assert "head.repo.fork" in platforms and platforms.endswith("""|| '["windows-latest"]') }}""")
    # PyYAML reads the bare key `on` as True. A merge starts no run of its own.
    triggers = workflow[True]
    assert set(triggers) == {"pull_request", "workflow_dispatch"}
    assert "ready_for_review" in triggers["pull_request"]["types"]  # a draft starts nothing until then
    assert {"src/**", "pyproject.toml", "uv.lock"} <= set(triggers["pull_request"]["paths"])
    assert not {"docs/**", "tests/**"} & set(triggers["pull_request"]["paths"])
    windows_steps = workflow["jobs"]["quality-and-package"]["steps"]
    assert any(
        step.get("if") == "runner.os == 'Windows'"
        and "test_copilot_hook_integration.py -k powershell" in step.get("run", "")
        for step in windows_steps
    )
    publish = yaml.safe_load((root / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    release_commands = "\n".join(step.get("run", "") for step in publish["jobs"]["verify"]["steps"])
    assert "check_repo.py smoke --release-dist dist" in release_commands
    assert "check_repo.py container --container-image" in release_commands
    assert "--help" not in release_commands
    # Registry metadata must fail the tag before the irreversible PyPI upload.
    assert "mcp-publisher validate server.json" in release_commands
    assert "build_agent_plugin.py --check" in release_commands
    assert publish["jobs"]["publish"]["needs"] == "verify"
    assert publish["jobs"]["mcp-registry"]["needs"] == "publish"
    registry_commands = "\n".join(step.get("run", "") for step in publish["jobs"]["mcp-registry"]["steps"])
    assert "sha256sum --check" in registry_commands
    assert "sha256sum --check" in release_commands
    for name in ("mermaid-rendering", "test-matrix", "container-smoke"):
        condition = workflow["jobs"][name]["if"]
        assert "github.event_name == 'workflow_dispatch'" in condition
        assert "inputs.run_extended_checks" in condition


def test_live_provider_probes_run_every_week_outside_the_release_gate() -> None:
    root = GATE.parents[1] / ".github/workflows"
    contracts = yaml.safe_load((root / "provider-contracts.yml").read_text(encoding="utf-8"))
    # PyYAML reads the bare key `on` as True.
    assert contracts[True]["schedule"] == [{"cron": "17 3 * * 1"}]
    job = contracts["jobs"]["live-contracts"]
    assert job["env"]["PUBMED_RUN_LIVE_TESTS"] == "1"
    assert any("pytest -q -m integration" in step.get("run", "") for step in job["steps"])
    # A provider outage must not block a pull request or a release.
    for name in ("ci.yml", "publish.yml"):
        assert "schedule" not in yaml.safe_load((root / name).read_text(encoding="utf-8"))[True]


def test_a_merged_version_bump_is_tagged_and_publishes_only_after_its_files_are_tested() -> None:
    root = GATE.parents[1]
    release = yaml.safe_load((root / ".github/workflows/release-tag.yml").read_text(encoding="utf-8"))
    # PyYAML reads the bare key `on` as True.
    assert release[True] == {"push": {"branches": ["master"], "paths": ["pyproject.toml"]}}
    job = release["jobs"]["tag"]
    assert job["permissions"] == {"contents": "write", "actions": "write"}
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    # An existing tag (pushed by hand or by an earlier run) is never moved.
    assert "git ls-remote --exit-code --tags origin" in commands
    assert "gh workflow run publish.yml" in commands
    tag_steps = [step for step in job["steps"] if "git tag -a" in step.get("run", "")]
    assert len(tag_steps) == 1 and tag_steps[0]["if"] == "steps.release.outputs.create == 'true'"

    publish = yaml.safe_load((root / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    assert "workflow_dispatch" in publish[True]
    assert publish[True]["push"] == {"tags": ["v*"]}
    # A dispatch on a branch never reaches the upload.
    assert publish["jobs"]["verify"]["if"] == "github.ref_type == 'tag'"
    assert publish["jobs"]["publish"]["environment"] == "pypi"
    # CI runs for pull requests only: a release that waited for its run on master would never be published.
    assert "push" not in yaml.safe_load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"))[True]
    assert "ci.yml" not in (root / ".github/workflows/publish.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("dry_run", [False, True])
def test_gate_stops_at_first_failed_child_or_only_previews_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    fail = tmp_path / "fail.py"
    later = tmp_path / "later.py"
    fail.write_text("from pathlib import Path\nPath('started').touch()\nraise SystemExit(17)\n", encoding="utf-8")
    later.write_text("from pathlib import Path\nPath('should-not-run').touch()\n", encoding="utf-8")
    main = runpy.run_path(str(GATE))["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", tmp_path)
    monkeypatch.setitem(main.__globals__, "commands", lambda *_: [("python", str(fail)), ("python", str(later))])
    monkeypatch.setattr(sys, "argv", [str(GATE), "full", *(["--dry-run"] if dry_run else [])])

    assert main() == (0 if dry_run else 17)
    assert (tmp_path / "started").exists() is not dry_run
    assert not (tmp_path / "should-not-run").exists()

    report = tmp_path / "build/validation/full.json"
    assert report.exists() is not dry_run
    if not dry_run:
        evidence = json.loads(report.read_text())
        assert evidence["status"] == "failed"
        assert len(evidence["steps"]) == 1
        assert evidence["steps"][0]["returncode"] == 17


def test_hook_settings_reach_only_the_pre_commit_step() -> None:
    """``SKIP=bandit git push`` must still run bandit; the whole-tree scope must not reach pytest."""
    step_env = runpy.run_path(str(GATE))["step_env"]
    inherited = {"SKIP": "bandit,ruff", "PUBMED_HOOK_SCOPE": "all", "PATH": "/bin"}

    hooks = step_env(("pre_commit", "run", "--all-files"), inherited)
    tests = step_env(("pytest", "-q", "tests/"), inherited)

    assert hooks["SKIP"] == "no-commit-to-branch,commit-size-guard"
    assert hooks["PUBMED_HOOK_SCOPE"] == "all"
    assert "PUBMED_HOOK_SCOPE" not in tests
    assert tests["PATH"] == "/bin"


def test_gate_reruns_after_success_and_replaces_stale_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    child = tmp_path / "check.py"
    child.write_text("raise SystemExit(0)\n")
    main = runpy.run_path(str(GATE))["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", tmp_path)
    monkeypatch.setitem(main.__globals__, "commands", lambda *_: [("python", str(child))])
    monkeypatch.setattr(sys, "argv", [str(GATE), "full"])
    assert main() == 0
    report = tmp_path / "build/validation/full.json"
    assert json.loads(report.read_text())["status"] == "passed"
    child.write_text("raise SystemExit(23)\n")
    assert main() == 23
    assert json.loads(report.read_text())["status"] == "failed"
    # A preview neither runs the failing child nor changes existing evidence.
    previous = report.read_bytes()
    monkeypatch.setattr(sys, "argv", [str(GATE), "full", "--dry-run"])
    assert main() == 0
    assert report.read_bytes() == previous


def test_container_gate_requires_explicit_image(monkeypatch: pytest.MonkeyPatch) -> None:
    main = runpy.run_path(str(GATE))["main"]
    monkeypatch.setattr(sys, "argv", [str(GATE), "container"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_hook_validation_stages_only_in_child_repository(git_repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git = shutil.which("git")
    assert git is not None
    caller = git_repository
    child = caller / "independent"
    child.mkdir()
    clean_env = os.environ.copy()

    def git_output(cwd: Path, *args: str) -> str:
        return subprocess.run(
            [git, *args], cwd=cwd, env=clean_env, capture_output=True, text=True, check=True
        ).stdout.strip()

    git_output(child, "init", "--quiet")
    (caller / "caller.txt").touch()
    git_output(caller, "add", "caller.txt")
    for checkout in (child, caller):
        (checkout / "fixture.txt").touch()
    # A clean child commit distinguishes the gate's evidence lookup from the
    # invoking repository's unborn branch. Keep user hooks and signing out of the fixture.
    git_output(
        child,
        "-c",
        "user.name=Gate",
        "-c",
        "user.email=gate@example.org",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={child / 'no-hooks'}",
        "commit",
        "--allow-empty",
        "-qm",
        "fixture",
    )
    for name, path in {
        "GIT_DIR": caller / ".git",
        "GIT_WORK_TREE": caller,
        "GIT_INDEX_FILE": caller / ".git/index",
        "GIT_COMMON_DIR": caller / ".git",
    }.items():
        monkeypatch.setenv(name, str(path))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "validation.marker")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "preserved")
    script = (
        "import subprocess, sys\n"
        "git = sys.argv[1]\n"
        "assert subprocess.check_output([git, 'config', 'validation.marker'], text=True).strip() == 'preserved'\n"
        "subprocess.run([git, 'add', 'fixture.txt'], check=True)\n"
    )
    main = runpy.run_path(str(GATE))["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", child)
    monkeypatch.setitem(main.__globals__, "commands", lambda *_: [("python", "-c", script, git)])
    monkeypatch.setattr(sys, "argv", [str(GATE), "full"])

    assert main() == 0
    report = json.loads((child / "build/validation/full.json").read_text())
    assert report["commit"] == git_output(child, "rev-parse", "HEAD")
    assert git_output(caller, "ls-files") == "caller.txt"
    assert git_output(child, "ls-files") == "fixture.txt"
