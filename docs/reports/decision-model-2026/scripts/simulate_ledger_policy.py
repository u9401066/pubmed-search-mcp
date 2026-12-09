"""Replay evidence_ledger next_batch ordering with recorded laya P(include).

The shipped policy (application/evidence_ledger/service.py): each next_batch of
`limit` records scores at most SCREENING_SCORE_WINDOW not-yet-scored open
records (in insertion order), then hands out scored records by p descending,
then unscored ones in insertion order. When the open queue is no longer than
`limit`, no scoring happens. This differs from ranking the whole set at once.

Usage: python3 -I simulate_ledger_policy.py <eval_root> [phrasing]
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])
PHRASING = sys.argv[2] if len(sys.argv) > 2 else "p1_include"
WINDOW = 64
POLICIES = ((15, 64), (50, 64), (15, 32), (15, 60), (50, 200), (5, 64))


def wss95(order: list[str], labels: dict[str, int]) -> dict[str, float]:
    n = len(order)
    n_inc = sum(labels.values())
    need = math.ceil(0.95 * n_inc - 1e-9)
    found = 0
    n95 = n
    for index, pmid in enumerate(order, 1):
        found += labels[pmid]
        if found >= need:
            n95 = index
            break
    return {"wss95": (n - n95) / n - 0.05, "n_screened_95": n95, "n": n, "n_inc": n_inc}


def shipped_order(seed: list[str], p: dict[str, float], limit: int, window_size: int = WINDOW) -> tuple[list[str], int]:
    open_items = list(seed)
    known: dict[str, float] = {}
    order: list[str] = []
    calls = 0
    while open_items:
        if len(open_items) > limit:
            window = [pmid for pmid in open_items if pmid not in known][:window_size]
            if window:
                calls += 1
            for pmid in window:
                if pmid in p:
                    known[pmid] = p[pmid]
            scored = sorted((pmid for pmid in open_items if pmid in known), key=lambda x: -known[x])
            rest = [pmid for pmid in open_items if pmid not in known]
            ranked = scored + rest
        else:
            ranked = open_items
        batch = ranked[:limit]
        order.extend(batch)
        taken = set(batch)
        open_items = [pmid for pmid in open_items if pmid not in taken]
    return order, calls


def main() -> None:
    clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
    topics = clef["meta"]["chosen"]
    scores: dict[str, dict[str, float]] = {}
    for line in (ROOT / "data" / "laya_screening.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["phrasing"] == PHRASING:
            scores.setdefault(row["topic"], {})[row["pmid"]] = row["p"]
    out: dict[str, object] = {"phrasing": PHRASING, "window": WINDOW, "topics": {}}
    sums: dict[str, list[float]] = {}
    for topic in topics:
        cands = clef["topics"][topic]["candidates"]
        p = scores.get(topic, {})
        seed = [c["pmid"] for c in cands]
        if not all(pmid in p for pmid in seed):
            continue
        labels = {c["pmid"]: int(c["label"]) for c in cands}
        full = sorted(seed, key=lambda x: -p[x])
        row: dict[str, object] = {"seed_order": wss95(seed, labels), "full_ranking": wss95(full, labels)}
        for limit, window_size in POLICIES:
            order, calls = shipped_order(seed, p, limit, window_size)
            assert sorted(order) == sorted(seed)
            metrics = wss95(order, labels)
            metrics["model_calls"] = calls
            row[f"batch_{limit}_window_{window_size}"] = metrics
        out["topics"][topic] = row  # type: ignore[index]
        for arm, metrics in row.items():
            sums.setdefault(arm, []).append(metrics["wss95"])  # type: ignore[index]
    out["macro_wss95"] = {arm: sum(v) / len(v) for arm, v in sums.items()}
    out["n_topics"] = len(out["topics"])  # type: ignore[arg-type]
    print(json.dumps(out["macro_wss95"], indent=1), out["n_topics"])
    (ROOT / "data" / f"ledger_policy_replay_{PHRASING}.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
