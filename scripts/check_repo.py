"""Run the local checks: what a push needs, one module, everything, or a smoke test.

`push` is the pre-push hook: hooks, lint, types and the tests of the changed modules.
`full` runs every offline test and belongs before a release; `push` does so by itself
when the version changes. Every invocation checks current files. Reports are evidence, never a cache or
permission to skip validation. Literature-provider network calls stay opt-in.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import affected_tests  # noqa: E402  (a script outside the package)

# Git hooks export paths for the invoking checkout. Validation also works in
# other repositories, whose indexes, object stores and refs must stay separate.
GIT_REPOSITORY_ENV = (
    "GIT_DIR",
    "GIT_COMMON_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_QUARANTINE_PATH",
    "GIT_GRAFT_FILE",
    "GIT_SHALLOW_FILE",
    "GIT_PREFIX",
    "GIT_NAMESPACE",
)
CHECK_PATHS = ("src/", "tests/", "scripts/", "run_server.py", "run_copilot.py")
# Commit-time guards judge the commit being made (target branch, staged file
# count), not the tree under validation. Every other pre-commit hook runs.
COMMIT_ONLY_HOOKS = ("no-commit-to-branch", "commit-size-guard")
SMOKE_TESTS = (
    "tests/test_release_transport_smoke.py",
    "tests/test_all_tools_mcp_acceptance.py",
    "tests/test_e2e_workflows.py",
)


def workers() -> str:
    """Test processes: at most four, and one for each 3 GB, because every process loads the package."""
    try:
        gigabytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        gigabytes = 8.0  # Windows has no sysconf
    return str(max(1, min(4, os.cpu_count() or 1, int(gigabytes // 3))))


def offline_tests(selection: affected_tests.Selection) -> tuple[str, ...]:
    return ("pytest", "-q", "-n", workers(), *selection.tests, "-m", "not integration and not container")


def commands(profile: str, modules: list[str] | None = None) -> list[tuple[str, ...]]:
    """Own the local/CI split in one place."""
    if profile == "module":
        return [offline_tests(affected_tests.module_tests(modules or []))]
    if profile == "container":
        return [("pytest", "-q", "tests/test_container_smoke.py")]
    if profile == "smoke":
        return [("pytest", "-q", *SMOKE_TESTS, "-m", "not integration")]
    if profile not in {"full", "push"}:
        raise ValueError(f"Unknown validation profile: {profile}")
    selection = affected_tests.Selection(("tests/",), "asked for") if profile == "full" else affected_tests.for_push()
    print(f"Tests: {'all' if selection.everything else len(selection.tests)} files ({selection.reason})", flush=True)
    if not selection.changed:
        return []
    return [
        # The pre-commit hooks first: they are fast and catch what CI never
        # checks. A fresh clone or cloud container has no installed git hooks.
        ("pre_commit", "run", "--all-files", "--show-diff-on-failure"),
        ("ruff", "check", *CHECK_PATHS),
        ("ruff", "format", "--check", *CHECK_PATHS),
        ("python", "scripts/check_async_tests.py"),
        ("python", "scripts/check_repository_layout.py"),
        ("python", "scripts/build_publication.py", "--prepare-only", "--output", "build/publication-preflight"),
        ("python", "scripts/perf/symbol_inventory.py"),
        ("mypy", "src/", "tests/"),
        *([offline_tests(selection)] if selection.tests else []),
    ]


def step_env(command: tuple[str, ...], base: dict[str, str]) -> dict[str, str]:
    """Environment for one gate step; hook settings never leak into other steps."""
    env = {key: value for key, value in base.items() if key != "PUBMED_HOOK_SCOPE"}
    if command[0] == "pre_commit":
        # Replace, never extend, an inherited SKIP: the gate must not be weakened by it.
        env["SKIP"] = ",".join(COMMIT_ONLY_HOOKS)
        # Hooks that read the staged diff themselves judge every tracked file
        # here, so a violation committed without installed hooks is still found.
        env["PUBMED_HOOK_SCOPE"] = "all"
    return env


def _git_output(*args: str, env: dict[str, str]) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=("push", "module", "full", "smoke", "container"), nargs="?", default="push")
    parser.add_argument("modules", nargs="*", help="With the module profile: names from scripts/test_modules.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without executing or writing a report")
    parser.add_argument(
        "--release-dist", type=Path, help="Test the supplied wheel/sdist pair instead of building again"
    )
    parser.add_argument("--container-image", help="Locally built image required by the container profile")
    parser.add_argument("--report", type=Path, help="JSON evidence path; defaults to build/validation/<profile>.json")
    args = parser.parse_args()
    if args.profile == "container" and not args.container_image:
        parser.error("container profile requires --container-image; it must not succeed by skipping")
    if args.profile != "container" and args.container_image:
        parser.error("--container-image requires the container profile")
    if args.profile == "container" and args.release_dist:
        parser.error("--release-dist does not apply to the container profile")
    if bool(args.modules) != (args.profile == "module"):
        parser.error("name one or more modules of scripts/test_modules.yaml with the module profile, and only there")
    checks = commands(args.profile, args.modules)
    pytest_args = ("--release-dist", str(args.release_dist.resolve())) if args.release_dist else ()
    if args.container_image:
        pytest_args += ("--container-image", args.container_image)
    report_path = args.report or ROOT / "build" / "validation" / f"{args.profile}.json"
    child_env = {key: value for key, value in os.environ.items() if key not in GIT_REPOSITORY_ENV}
    report: dict[str, Any] = {
        "schema_version": 1,
        "profile": args.profile,
        "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "commit": _git_output("rev-parse", "HEAD", env=child_env),
        "dirty": bool(_git_output("status", "--porcelain", env=child_env)),
        "steps": [],
    }

    def save_report() -> None:
        if not args.dry_run:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    save_report()  # Invalidate an earlier success before starting any checks.
    for planned in checks:
        command = (*planned, *pytest_args) if planned[0] == "pytest" else planned
        invocation = (sys.executable, *command[1:]) if command[0] == "python" else (sys.executable, "-m", *command)
        print(f"Checking: {shlex.join(command)}", flush=True)
        if args.dry_run:
            continue
        started = time.monotonic()
        try:
            result = subprocess.run(invocation, cwd=ROOT, env=step_env(planned, child_env), check=False)
            returncode = result.returncode
        except (OSError, KeyboardInterrupt) as exc:
            returncode = 130 if isinstance(exc, KeyboardInterrupt) else 1
        report["steps"].append(
            {"command": list(command), "returncode": returncode, "seconds": round(time.monotonic() - started, 3)}
        )
        if returncode:
            report["status"] = "failed"
            save_report()
            print(f"Validation failed; evidence: {report_path}", flush=True)
            return returncode
        save_report()
    if not args.dry_run:
        report["status"] = "passed"
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        save_report()
        print(f"Validation passed; evidence: {report_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
