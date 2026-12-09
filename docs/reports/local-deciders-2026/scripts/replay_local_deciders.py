"""Replay evidence-ledger screening with the shipped local deciders (rank_screening) on CLEF TAR topics.

Each step ranks the open records with the same function next_batch uses, takes
one batch, and reveals its labels as the agents' decisions. Reports WSS@95 and
recall after 10% / 20% screened. Policies: insertion order (deciders off),
lexical only, learned only (insertion order until both labels exist), the
shipped default lexical -> learned, and lexical+model -> learned with recorded
zero-shot laya scores as the model prior.

Usage: uv run python replay_local_deciders.py <work dir> [batch] [--abstract-qrels <qrel_abs_test.txt>]
  <work dir>/data/clef_topics.json and laya_screening.jsonl come from fetch_data.py and run_laya.py.
  With --abstract-qrels the decisions revealed are abstract-level (what a screener decides);
  WSS@95 is still computed against the content-level includes.
"""
import json
import math
import sys
import time
from pathlib import Path

from pubmed_search.application.deciders.screening import ScreeningDeciders, rank_screening

args = sys.argv[1:]
abstract_qrels = None
if "--abstract-qrels" in args:
    index = args.index("--abstract-qrels")
    abstract_qrels = Path(args[index + 1])
    del args[index : index + 2]
ROOT = Path(args[0])
BATCH = int(args[1]) if len(args) > 1 else 15
clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
topics = {topic_id: clef["topics"][topic_id] for topic_id in clef["meta"]["chosen"]}  # evaluation topics only
laya = {}
for line in (ROOT / "data" / "laya_screening.jsonl").read_text().splitlines():
    row = json.loads(line)
    if row.get("phrasing") == "p1_include" and row.get("p") is not None:
        laya[(row["topic"], str(row["pmid"]))] = float(row["p"])
revealed_level = {}
if abstract_qrels is not None:
    for line in abstract_qrels.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 4:
            revealed_level[(parts[0], parts[2])] = int(parts[3])


def wss95(order, truth):
    need = math.ceil(0.95 * sum(truth[p] for p in order))
    found = 0
    for rank, pmid in enumerate(order, 1):
        found += truth[pmid]
        if found >= need:
            return (len(order) - rank) / len(order) - 0.05
    return -0.05


def recall_at(order, truth, fraction):
    k = max(1, round(fraction * len(order)))
    return sum(truth[p] for p in order[:k]) / max(1, sum(truth[p] for p in order))


def replay(topic_id, topic, policy):
    candidates = topic["candidates"]
    truth = {c["pmid"]: int(c["label"]) for c in candidates}
    revealed = {c["pmid"]: revealed_level.get((topic_id, c["pmid"]), 0) for c in candidates} if revealed_level else truth
    texts = {c["pmid"]: f"{c.get('title') or ''} {c.get('abstract') or ''}" for c in candidates}
    open_items = list(truth)
    labels, order, seconds = {}, [], 0.0
    deciders = ScreeningDeciders.parse(
        {"insertion": "off", "lexical only": "lexical", "learned only": "learned"}.get(policy, "lexical,learned")
    )
    scores = {p: laya[(topic_id, p)] for p in truth if (topic_id, p) in laya} if policy == "lexical+model -> learned" else None
    while open_items:
        started = time.perf_counter()
        ranking = rank_screening(texts, open_items, labels, topic["title"], deciders, model_scores=scores)
        seconds += time.perf_counter() - started
        ranked = ranking.order if ranking is not None else open_items
        batch = ranked[:BATCH]
        order += batch
        for pmid in batch:
            labels[pmid] = revealed[pmid]
        taken = set(batch)
        open_items = [p for p in open_items if p not in taken]
    return wss95(order, truth), recall_at(order, truth, 0.1), recall_at(order, truth, 0.2), seconds


results = {}
for policy in ("insertion", "lexical only", "learned only", "lexical -> learned", "lexical+model -> learned"):
    rows = [replay(tid, t, policy) for tid, t in topics.items()]
    results[policy] = {
        "macro_wss95": round(sum(r[0] for r in rows) / len(rows), 3),
        "recall_10pct": round(sum(r[1] for r in rows) / len(rows), 3),
        "recall_20pct": round(sum(r[2] for r in rows) / len(rows), 3),
        "per_topic_wss95": [round(r[0], 3) for r in rows],
        "rank_seconds_total": round(sum(r[3] for r in rows), 1),
    }
    print(policy, results[policy])
level = "abstract" if revealed_level else "content"
out = ROOT / "data" / f"replay_local_deciders_{level}_b{BATCH}.json"
out.write_text(json.dumps({"batch": BATCH, "revealed_decisions": level, "topics": len(rows), "results": results}, indent=1))
print("wrote", out)
