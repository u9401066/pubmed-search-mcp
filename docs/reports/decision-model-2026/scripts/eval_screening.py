"""Decision point A: screening prioritization arms and metrics.

Usage: venv/bin/python -I eval_screening.py <eval_root>
Reads data/clef_topics.json and data/laya_screening.jsonl; writes data/results_screening.json.
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi
from scipy.stats import kendalltau, spearmanr
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

ROOT = Path(sys.argv[1]).resolve()
RANDOM_SEEDS = list(range(10))
AL_SEEDS = list(range(5))
AL_BATCH = 10
FIRST_BATCH = 25
RECALL_AT = (0.1, 0.2, 0.3)
PHRASINGS = ("p1_include", "p2_relevant_study")
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in ENGLISH_STOP_WORDS and len(t) > 1]


def doc_text(c: dict) -> str:
    return f"{c['title']} {c['abstract']}".strip()


# ---------------------------------------------------------------- metrics
def ranking_metrics(order: np.ndarray, labels: np.ndarray) -> dict:
    """order: candidate indices in screening order; labels: 0/1 per candidate index."""
    n = len(order)
    n_inc = int(labels.sum())
    found = np.cumsum(labels[order])

    def n_to(r: float) -> int:
        need = math.ceil(r * n_inc - 1e-9)
        return int(np.searchsorted(found, need) + 1)

    n95, n100 = n_to(0.95), n_to(1.0)
    out = {
        "n": n,
        "n_inc": n_inc,
        "wss95": (n - n95) / n - 0.05,
        "n_screened_95": n95,
        "n_screened_100": n100,
        "frac_screened_95": n95 / n,
        "frac_screened_100": n100 / n,
    }
    for p in RECALL_AT:
        k = math.ceil(p * n)
        out[f"recall_at_{int(p * 100)}pct"] = float(found[k - 1] / n_inc)
    return out


def difference_metrics(order: np.ndarray, ref: np.ndarray) -> dict:
    n = len(order)
    pos = np.empty(n, int)
    pos[order] = np.arange(n)
    ref_pos = np.empty(n, int)
    ref_pos[ref] = np.arange(n)
    k10 = math.ceil(0.1 * n)
    kb = min(FIRST_BATCH, n)
    return {
        "spearman": float(spearmanr(pos, ref_pos).statistic),
        "kendall": float(kendalltau(pos, ref_pos).statistic),
        "top10pct_overlap": len(set(order[:k10]) & set(ref[:k10])) / k10,
        "first25_changed": kb - len(set(order[:kb]) & set(ref[:kb])),
    }


def order_from_scores(scores: np.ndarray) -> np.ndarray:
    """Descending score; ties keep seed (insertion) order, as a stable reorder would."""
    return np.argsort(-scores, kind="stable")


def mean_dicts(ds: list[dict]) -> dict:
    keys = [k for k in ds[0] if isinstance(ds[0][k], (int, float)) and not isinstance(ds[0][k], bool)]
    return {k: float(np.mean([d[k] for d in ds])) for k in keys}


# ---------------------------------------------------------------- arms
def bm25_scores(cands: list[dict], query: str) -> np.ndarray:
    corpus = [tokenize(doc_text(c)) or ["__empty__"] for c in cands]
    bm = BM25Okapi(corpus)
    return np.asarray(bm.get_scores(tokenize(query)), float)


def tfidf_active(cands: list[dict], labels: np.ndarray, seed: int) -> tuple[np.ndarray, int]:
    texts = [doc_text(c) or "empty" for c in cands]
    X = TfidfVectorizer(sublinear_tf=True, stop_words="english", min_df=2, ngram_range=(1, 2)).fit_transform(texts)
    rng = np.random.RandomState(seed)
    pos0 = int(rng.choice(np.flatnonzero(labels == 1)))
    neg0 = int(rng.choice(np.flatnonzero(labels == 0)))
    screened = [pos0, neg0]
    remaining = np.ones(len(cands), bool)
    remaining[screened] = False
    n_fits = 0
    while remaining.any():
        idx = np.flatnonzero(remaining)
        clf = LogisticRegression(C=1.0, class_weight="balanced", solver="liblinear", max_iter=1000)
        clf.fit(X[screened], labels[screened])
        n_fits += 1
        s = clf.decision_function(X[idx])
        take = idx[np.argsort(-s, kind="stable")[:AL_BATCH]]
        screened.extend(int(i) for i in take)
        remaining[take] = False
    return np.asarray(screened), n_fits


# ---------------------------------------------------------------- calibration
def ece(p: np.ndarray, y: np.ndarray, bins: int = 10) -> float:
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    total = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            total += m.sum() / len(p) * abs(p[m].mean() - y[m].mean())
    return float(total)


def logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def calib_report(p: np.ndarray, y: np.ndarray) -> dict:
    return {"n": int(len(p)), "prevalence": float(y.mean()), "mean_p": float(p.mean()), "ece_10bin": ece(p, y),
            "brier": float(np.mean((p - y) ** 2)),
            "nll": float(-np.mean(y * np.log(np.clip(p, 1e-6, 1)) + (1 - y) * np.log(np.clip(1 - p, 1e-6, 1)))),
            "share_p_ge_0_5": float((p >= 0.5).mean())}


def main() -> None:
    t_start = time.time()
    clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
    eval_topics = clef["meta"]["chosen"]
    cal_topics = clef["meta"]["calibration_topics"]
    laya: dict = {}
    usage: dict = {}
    lat = []
    path = ROOT / "data" / "laya_screening.jsonl"
    for line in path.read_text().splitlines() if path.exists() else []:
        r = json.loads(line)
        laya[(r["phrasing"], r["topic"], r["pmid"])] = r["p"]
        usage[(r["phrasing"], r["topic"], r["pmid"])] = r["usage"]
        lat.append((r["wall_s"], r["cpu_s"]))

    def laya_vec(phr: str, t: str) -> np.ndarray | None:
        cands = clef["topics"][t]["candidates"]
        vals = [laya.get((phr, t, c["pmid"])) for c in cands]
        return None if any(v is None for v in vals) else np.asarray(vals, float)

    # ---- temperature fitted with laya's own fitter on the held-out calibration topics
    from laya.calibrate import MIN_TYPE_N, _fit_unclamped_temperature, fit_one_temperature
    import torch

    temps = {}
    for phr in PHRASINGS:
        pc, yc = [], []
        for t in cal_topics:
            v = laya_vec(phr, t)
            if v is None:
                continue
            pc.append(v)
            yc.append(np.array([c["label"] for c in clef["topics"][t]["candidates"]], float))
        if not pc:
            continue
        pc, yc = np.concatenate(pc), np.concatenate(yc)
        z = logit(pc)
        pairs = [(torch.tensor([0.0, float(zi)]), torch.tensor([1.0 - yi, yi])) for zi, yi in zip(z, yc)]
        # min_n: laya's default floor is MIN_BUCKET_N (2000), below which it silently returns 1.0;
        # its type-level fits use MIN_TYPE_N, which is what a 504-record calibration set needs.
        T = fit_one_temperature(pairs, min_n=MIN_TYPE_N)
        T_raw = _fit_unclamped_temperature(pairs, min_n=MIN_TYPE_N)
        # reference only: 2-parameter Platt scaling (temperature cannot move the intercept)
        platt = LogisticRegression(C=1e6, max_iter=1000).fit(z.reshape(-1, 1), yc)
        temps[phr] = {"temperature": T, "temperature_unclamped": T_raw, "min_n": MIN_TYPE_N, "n_calibration_records": int(len(pc)), "n_calibration_includes": int(yc.sum()),
                      "calibration_topics": cal_topics, "fit_fn": "laya.calibrate.fit_one_temperature",
                      "platt_coef": float(platt.coef_[0, 0]), "platt_intercept": float(platt.intercept_[0]),
                      "calibration_topic_auc": float(roc_auc_score(yc, pc)) if 0 < yc.sum() < len(yc) else None}

    per_topic: dict = {}
    pooled: dict = {phr: {"p": [], "y": []} for phr in PHRASINGS}
    for t in eval_topics:
        topic = clef["topics"][t]
        cands = topic["candidates"]
        labels = np.array([c["label"] for c in cands])
        n = len(cands)
        seed = np.arange(n)
        arms: dict = {}
        orders: dict = {}

        arms["seed_order"] = ranking_metrics(seed, labels)
        arms["seed_order"]["roc_auc"] = float(roc_auc_score(labels, -seed))
        orders["seed_order"] = seed

        rnd = []
        for s in RANDOM_SEEDS:
            o = np.random.RandomState(1000 + s).permutation(n)
            m = ranking_metrics(o, labels)
            m["roc_auc"] = float(roc_auc_score(labels, -np.argsort(o)))
            m.update(difference_metrics(o, seed))
            rnd.append(m)
        arms["random"] = mean_dicts(rnd)
        arms["random"]["n_seeds"] = len(RANDOM_SEEDS)

        bm = bm25_scores(cands, topic["title"])
        o = order_from_scores(bm)
        arms["bm25_title"] = ranking_metrics(o, labels)
        arms["bm25_title"]["roc_auc"] = float(roc_auc_score(labels, bm))
        arms["bm25_title"]["n_tied_scores"] = int(n - len(np.unique(bm)))
        orders["bm25_title"] = o

        for phr in PHRASINGS:
            v = laya_vec(phr, t)
            name = f"laya_zero_shot_{phr}"
            if v is None:
                arms[name] = {"missing": True}
                continue
            o = order_from_scores(v)
            arms[name] = ranking_metrics(o, labels)
            arms[name]["roc_auc"] = float(roc_auc_score(labels, v))
            arms[name]["n_tied_scores"] = int(n - len(np.unique(v)))
            arms[name]["calibration_raw"] = calib_report(v, labels)
            us = [usage[(phr, t, c["pmid"])] for c in cands]
            arms[name]["share_state_truncated"] = float(np.mean([u.get("truncated", False) for u in us]))
            arms[name]["mean_state_tokens_dropped"] = float(np.mean([u.get("state_tokens_dropped", 0) for u in us]))
            orders[name] = o
            pooled[phr]["p"].append(v)
            pooled[phr]["y"].append(labels)
            if phr in temps:
                T = temps[phr]["temperature"]
                pc = 1 / (1 + np.exp(-logit(v) / T))
                cal = ranking_metrics(order_from_scores(pc), labels)
                cal["roc_auc"] = float(roc_auc_score(labels, pc))
                cal["calibration"] = calib_report(pc, labels)
                cal["note"] = "monotone transform of laya_zero_shot; ranking identical up to ties from 4-dp rounding"
                arms[f"laya_calibrated_{phr}"] = cal

        # extra (not requested, fixed a priori, no tuning): mean-rank fusion of bm25_title and laya p1
        if "laya_zero_shot_p1_include" in orders:
            rb = np.empty(n)
            rb[orders["bm25_title"]] = np.arange(n)
            rl = np.empty(n)
            rl[orders["laya_zero_shot_p1_include"]] = np.arange(n)
            fused = -(rb + rl) / 2.0
            o = order_from_scores(fused)
            name = "extra_meanrank_bm25_laya_p1"
            arms[name] = ranking_metrics(o, labels)
            arms[name]["roc_auc"] = float(roc_auc_score(labels, fused))
            orders[name] = o

        al = []
        fits = 0
        for s in AL_SEEDS:
            o, nf = tfidf_active(cands, labels, s)
            fits += nf
            m = ranking_metrics(o, labels)
            m.update(difference_metrics(o, seed))
            al.append(m)
        arms["tfidf_lr_active"] = mean_dicts(al)
        arms["tfidf_lr_active"]["per_seed"] = al
        arms["tfidf_lr_active"]["n_seeds"] = len(AL_SEEDS)
        arms["tfidf_lr_active"]["retrains_per_seed_mean"] = fits / len(AL_SEEDS)

        for name, o in orders.items():
            if name != "seed_order":
                arms[name].update(difference_metrics(o, seed))
        # extra pairwise differences between non-trivial static arms
        extra = {}
        names = [k for k in orders if k != "seed_order"]
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                d = difference_metrics(orders[a], orders[b])
                extra[f"{a}__vs__{b}"] = {"spearman": d["spearman"], "top10pct_overlap": d["top10pct_overlap"]}
        per_topic[t] = {"title": topic["title"], "n": n, "n_inc": int(labels.sum()),
                        "n_missing_abstract": topic["n_missing_abstract"], "arms": arms, "pairwise": extra}

    # macro averages
    arm_names = sorted({a for v in per_topic.values() for a in v["arms"]})
    metric_keys = ["wss95", "recall_at_10pct", "recall_at_20pct", "recall_at_30pct", "roc_auc", "n_screened_95",
                   "n_screened_100", "frac_screened_95", "frac_screened_100", "spearman", "kendall",
                   "top10pct_overlap", "first25_changed"]
    macro = {}
    for a in arm_names:
        rows = [v["arms"][a] for v in per_topic.values() if a in v["arms"] and not v["arms"][a].get("missing")]
        if len(rows) < len(per_topic):
            macro[a] = {"incomplete_topics": len(per_topic) - len(rows)}
            if not rows:
                continue
        macro.setdefault(a, {})
        for k in metric_keys:
            vals = [r[k] for r in rows if k in r]
            if vals:
                macro[a][k] = float(np.mean(vals))
        macro[a]["n_topics"] = len(rows)
    # paired wins vs comparators
    wins = {}
    for a in arm_names:
        for ref in ("seed_order", "bm25_title", "tfidf_lr_active"):
            if a == ref:
                continue
            ws = [(v["arms"][a]["wss95"] - v["arms"][ref]["wss95"]) for v in per_topic.values()
                  if a in v["arms"] and "wss95" in v["arms"][a]]
            if ws:
                wins[f"{a}__vs__{ref}"] = {"mean_wss95_diff": float(np.mean(ws)), "topics_better": int(sum(w > 0 for w in ws)),
                                           "topics_worse": int(sum(w < 0 for w in ws)), "topics": len(ws)}
    calib_pooled = {}
    for phr in PHRASINGS:
        if pooled[phr]["p"]:
            p, y = np.concatenate(pooled[phr]["p"]), np.concatenate(pooled[phr]["y"])
            calib_pooled[phr] = {"raw": calib_report(p, y)}
            if phr in temps:
                T = temps[phr]["temperature"]
                calib_pooled[phr]["temperature_scaled"] = calib_report(1 / (1 + np.exp(-logit(p) / T)), y)
                pl = 1 / (1 + np.exp(-(temps[phr]["platt_coef"] * logit(p) + temps[phr]["platt_intercept"])))
                calib_pooled[phr]["platt_reference"] = calib_report(pl, y)
            calib_pooled[phr]["pooled_roc_auc"] = float(roc_auc_score(y, p))
    wall = np.array([w for w, _ in lat])
    cpu = np.array([c for _, c in lat])
    out = {
        "eval_topics": eval_topics,
        "calibration_topics": cal_topics,
        "config": {"random_seeds": [1000 + s for s in RANDOM_SEEDS], "al_seeds": AL_SEEDS, "al_batch": AL_BATCH,
                   "al_model": "TfidfVectorizer(sublinear_tf, stop_words=english, min_df=2, ngram=(1,2)) fit on all topic "
                               "candidates + LogisticRegression(C=1, class_weight=balanced, liblinear); start = 1 random "
                               "include + 1 random exclude (np.random.RandomState(seed)); retrain after every 10 screened",
                   "bm25": "rank_bm25.BM25Okapi defaults (k1=1.5, b=0.75, eps=0.25); doc = title+abstract; query = review "
                           "title; lowercase alnum tokens minus sklearn English stop words",
                   "tie_break": "stable sort: ties keep qrels (seed) order",
                   "wss95": "(N - n95)/N - 0.05, n95 = records screened until ceil(0.95*n_inc) includes found",
                   "difference_vs": "seed_order"},
        "laya_temperatures": temps,
        "per_topic": per_topic,
        "macro": macro,
        "paired_wss95": wins,
        "laya_calibration_pooled_eval": calib_pooled,
        "laya_bulk_latency_during_run": {
            "n_calls": int(len(wall)),
            "wall_mean_s": float(wall.mean()) if len(wall) else None,
            "wall_p95_s": float(np.percentile(wall, 95)) if len(wall) else None,
            "cpu_mean_s": float(cpu.mean()) if len(cpu) else None,
            "cpu_p95_s": float(np.percentile(cpu, 95)) if len(cpu) else None,
            "note": "process CPU time summed over 4 intra-op threads; other eval jobs may have shared the CPU"},
        "eval_seconds": time.time() - t_start,
    }
    (ROOT / "data" / "results_screening.json").write_text(json.dumps(out, indent=1))
    for a in arm_names:
        m = macro.get(a, {})
        print(f"{a:40s} " + " ".join(f"{k}={m[k]:.3f}" for k in ("wss95", "recall_at_10pct", "recall_at_30pct", "roc_auc",
                                                                   "spearman", "top10pct_overlap", "first25_changed")
                                         if k in m), m.get("incomplete_topics", ""))


if __name__ == "__main__":
    main()
