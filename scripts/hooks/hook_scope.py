"""Which files the commit-stage hooks inspect.

Design:
    At commit time a hook judges the staged change (``git diff --cached``).
    The push gate (``scripts/check_repo.py full``) sets ``PUBMED_HOOK_SCOPE=all``
    so the same hooks judge every tracked file in the working tree. A violation
    committed without installed git hooks is then still found before a push;
    ``pre-commit run --all-files`` alone cannot do this for hooks that read the
    staged diff themselves (``pass_filenames: false``).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCOPE_ENV = "PUBMED_HOOK_SCOPE"


def whole_tree() -> bool:
    """Whether hooks run in the push gate's whole-tree scope."""
    return os.environ.get(SCOPE_ENV, "").strip().lower() == "all"


def candidate_file_listing() -> subprocess.CompletedProcess[str]:
    """Newline-separated paths to inspect, shaped like ``git diff --name-only`` output.

    Commit time: staged added, copied, renamed or modified files.
    Push gate: every tracked file that exists in the working tree.
    """
    if not whole_tree():
        return subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACRM"],
            capture_output=True,
            text=True,
            check=False,
        )
    listed = subprocess.run(["git", "ls-files", "-z"], capture_output=True, text=True, check=False)
    paths = [name for name in listed.stdout.split("\0") if name and Path(name).is_file()]
    return subprocess.CompletedProcess(listed.args, listed.returncode, "\n".join(paths) + "\n", listed.stderr)


def diff_revision() -> list[str]:
    """``git diff`` arguments for the lines under inspection.

    Commit time: the index against ``HEAD`` (``--cached``). Push gate: the empty
    tree against the working tree, so every tracked line counts as added.
    """
    if not whole_tree():
        return ["--cached"]
    empty_tree = subprocess.run(
        ["git", "hash-object", "-t", "tree", "--stdin"], input="", capture_output=True, text=True, check=True
    ).stdout.strip()
    return [empty_tree]
