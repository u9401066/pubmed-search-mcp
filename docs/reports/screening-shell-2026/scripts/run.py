"""R9: screen 2,074 records in three arms that all have a shell, each round's arms at the same time.

uv run python docs/reports/screening-shell-2026/scripts/run.py --output DIR --model MODEL --plugin-dir DIR --hide DIR ...
"""

from __future__ import annotations

import argparse
import functools
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))

import benchmark_claude_code_harness as harness  # noqa: E402
from benchmark_noninferiority import plugin_server  # noqa: E402

ARMS = ("A-shell", "P-shell", "P-shell-guided")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--plugin-dir", type=Path, required=True)
    parser.add_argument("--hide", action="append", default=[])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--cap", type=float, default=40.0)
    args = parser.parse_args()
    # The server exactly as the published plugin configures it.
    harness.mcp_config = functools.partial(plugin_server, args.plugin_dir)

    def run(arm: str, number: int) -> dict:
        directory = args.output / f"S12-{arm}-{number}"
        if (done := directory / "row.json").exists():
            return json.loads(done.read_text(encoding="utf-8"))
        hide = [*args.hide, str(args.plugin_dir)] if arm.startswith("A-") else args.hide
        return harness.run_one(
            harness.TASKS["S12"], arm, args.model, directory, None, 3600, hide=hide, plugin_dir=args.plugin_dir
        )

    spent, dearest = 0.0, 0.0
    for number in range(args.rounds):
        if spent + dearest > args.cap:
            print(f"stopped before round {number}: ${spent:.2f} spent, the dearest round took ${dearest:.2f}")
            break
        with ThreadPoolExecutor(len(ARMS)) as pool:
            rows = list(pool.map(functools.partial(run, number=number), ARMS))
        cost = sum(row["cost_usd"] for row in rows)
        spent, dearest = spent + cost, max(dearest, cost)
        for row in rows:
            grade = row["grade"]
            print(
                f"round {number} {row['arm']}: F2 {grade['score']} recall {grade.get('recall')} "
                f"precision {grade.get('precision')} returned {grade.get('returned')} ${row['cost_usd']:.2f} "
                f"{row['wall_s']} s, {row['tool_call_count']} calls, leak {row['leak']}, spent ${spent:.2f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
