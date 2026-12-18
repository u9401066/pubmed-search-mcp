"""Replay prioritized ledger screening on CLEF TAR 2017 topics and record where each stopping rule fires.

Usage: python replay_stopping.py <clef_topics.json> <large_topics.json> <qrel_abs_test.txt> <batch> <out.json>
Decisions revealed are abstract-level (what a screener decides); recall is against content-level includes.
"""
import json
import sys
import time

from pubmed_search.application.deciders.screening import ScreeningDeciders, rank_screening
from pubmed_search.application.deciders.stopping import knee, stop_signal


def knee_threshold(includes):
    return 156 - min(includes, 150)

small, large, abs_path, batch, out = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
abstract = {}
for line in open(abs_path):
    p = line.split()
    if len(p) >= 4:
        abstract[(p[0], p[2])] = int(p[3])
topics = {}
d = json.load(open(small))
for tid in d["meta"]["chosen"]:
    topics[tid] = d["topics"][tid]
topics.update(json.load(open(large))["topics"])
deciders = ScreeningDeciders.parse("lexical,learned")


def rules(gains, n, s):
    found = gains[-1]
    _, rho = knee(gains)
    since = 0
    for k in range(len(gains) - 1, 0, -1):
        if gains[k] != gains[k - 1]:
            break
        since += 1
    out = {}
    out["knee150"] = rho is not None and s >= 150 and rho >= knee_threshold(found)
    out["knee1000"] = rho is not None and s >= 1000 and rho >= knee_threshold(found)
    out["budget"] = s >= 0.75 * n or (rho is not None and rho >= 6 and found > 0 and s >= 10 * n / found)
    for k in (50, 100, 200):
        out[f"run{k}"] = found > 0 and since >= k
    out["knee150_or_run100"] = out["knee150"] or out["run100"]
    out["budget_or_knee150"] = out["budget"] or out["knee150"]
    decisions = [gains[0]] + [gains[i] - gains[i - 1] for i in range(1, len(gains))]
    out["shipped"] = bool(stop_signal(decisions, n).met)
    return out


results = {}
for tid, topic in topics.items():
    cands = topic["candidates"]
    final = {c["pmid"]: int(c["label"]) for c in cands}
    revealed = {c["pmid"]: abstract.get((tid, c["pmid"]), 0) for c in cands}
    texts = {c["pmid"]: f"{c.get('title') or ''} {c.get('abstract') or ''}" for c in cands}
    open_items, labels, order, gains = list(final), {}, [], []
    stops = {}
    n = len(open_items)
    started = time.time()
    while open_items:
        ranking = rank_screening(texts, open_items, labels, topic["title"], deciders)
        ranked = ranking.order if ranking is not None else open_items
        chosen = ranked[:batch]
        for pmid in chosen:
            labels[pmid] = revealed[pmid]
            order.append(pmid)
            gains.append((gains[-1] if gains else 0) + revealed[pmid])
        taken = set(chosen)
        open_items = [p for p in open_items if p not in taken]
        for name, met in rules(gains, n, len(order)).items():
            if met and name not in stops and open_items:
                stops[name] = len(order)
    total_final = sum(final.values())
    def at(k):
        return {"screened": k, "fraction": round(k / n, 3), "recall": round(sum(final[p] for p in order[:k]) / total_final, 3) if total_final else None}
    need95 = next(i + 1 for i in range(n) if sum(final[p] for p in order[: i + 1]) >= 0.95 * total_final) if total_final else None
    results[tid] = {
        "candidates": n,
        "final_includes": total_final,
        "abstract_includes": sum(revealed.values()),
        "oracle_95": at(need95) if need95 else None,
        "stops": {name: at(k) for name, k in stops.items()},
        "seconds": round(time.time() - started, 1),
    }
    print(tid, json.dumps(results[tid]), flush=True)
json.dump({"batch": batch, "topics": results}, open(out, "w"), indent=1)
