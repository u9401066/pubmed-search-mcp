"""Collect R3 harness runs into the report's data folder.

Usage::

    uv run python docs/reports/local-deciders-2026/scripts/collect_r3.py \\
        --run <A dir> --run <P dir> --run <P-guided dir> --run fix=<rerun dir> \\
        --output docs/reports/local-deciders-2026/r3

Writes ``runs.jsonl`` (one graded run per line: task, arm, scores, tool calls,
tokens, time, cost; no transcripts) and ``summary.json`` (the output of
``scripts/analyze_claude_code_harness.py`` over the same directories). A
``label=`` prefix renames that directory's arms, as in the analysis script.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
KEEP = ("task", "arm", "model", "is_error", "tool_calls", "tool_call_count", "turns", "duration_s", "wall_s")
KEEP += ("cost_usd", "input_tokens", "output_tokens", "leak")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run", action="append", required=True, help="[label=]harness output directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    lines = []
    for spec in args.run:
        label, _, directory = spec.rpartition("=")
        for path in sorted(Path(directory).glob("*/*/row.json")):
            row = json.loads(path.read_text(encoding="utf-8"))
            kept = {key: row.get(key) for key in KEEP}
            if label:
                kept["arm"] = f"{kept['arm']}+{label}"
            kept["repeat"] = int(path.parent.name.rsplit("-", 1)[1])
            kept["grade"] = row.get("grade")
            lines.append(json.dumps(kept, ensure_ascii=False, sort_keys=True))
    (args.output / "runs.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    command = [sys.executable, str(ROOT / "scripts" / "analyze_claude_code_harness.py")]
    for spec in args.run:
        command += ["--run", spec]
    command += ["--output", str(args.output / "summary.json")]
    subprocess.run(command, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)  # noqa: S603 - fixed local script
    print(f"{len(lines)} runs -> {args.output}")


if __name__ == "__main__":
    main()
