"""Decision point B: study-design fallback arms and metrics.

Usage: venv/bin/python -I eval_design.py <eval_root>
Reads data/design_records.json, data/design_truth.json, data/laya_design.jsonl;
writes data/results_design.json.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
from sklearn.model_selection import StratifiedKFold

ROOT = Path(sys.argv[1]).resolve()
ABSTAIN = "__abstain__"
THRESHOLDS = [0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99]
CV_SEED = 0


def ece(conf: np.ndarray, correct: np.ndarray, bins: int = 10) -> float:
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(conf, edges[1:-1]), 0, bins - 1)
    return float(sum((idx == b).sum() / len(conf) * abs(conf[idx == b].mean() - correct[idx == b].mean())
                     for b in range(bins) if (idx == b).any()))


def reliability(conf: np.ndarray, correct: np.ndarray, bins: int = 10) -> list:
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(conf, edges[1:-1]), 0, bins - 1)
    return [{"bin": f"{edges[b]:.1f}-{edges[b + 1]:.1f}", "n": int((idx == b).sum()),
             "mean_conf": float(conf[idx == b].mean()), "accuracy": float(correct[idx == b].mean())}
            for b in range(bins) if (idx == b).any()]


def scores(y: list, pred: list, labels: list) -> dict:
    y, pred = np.asarray(y, object), np.asarray(pred, object)
    covered = pred != ABSTAIN
    return {
        "n": int(len(y)),
        "accuracy": float((y == pred).mean()),
        "macro_f1": float(f1_score(y, pred, labels=labels, average="macro", zero_division=0)),
        "coverage": float(covered.mean()),
        "accuracy_on_covered": float((y[covered] == pred[covered]).mean()) if covered.any() else None,
        "n_covered": int(covered.sum()),
        "pred_distribution": dict(Counter(pred.tolist()).most_common()),
    }


def text(rec: dict) -> str:
    return f"{rec['title']} {rec['abstract']}"


def tfidf_lr_fit_predict(train_texts, train_y, test_texts):
    vec = TfidfVectorizer(sublinear_tf=True, stop_words="english", min_df=2, ngram_range=(1, 2))
    Xtr = vec.fit_transform(train_texts)
    clf = LogisticRegression(C=1.0, max_iter=3000)
    clf.fit(Xtr, train_y)
    proba = clf.predict_proba(vec.transform(test_texts))
    return clf.classes_[proba.argmax(1)], proba.max(1)


def main() -> None:
    recs = {}
    for topic, block in json.loads((ROOT / "data" / "design_records.json").read_text())["topics"].items():
        for r in block["records"]:
            recs[(topic, r["pmid"])] = r
    truth_doc = json.loads((ROOT / "data" / "design_truth.json").read_text())
    rows = truth_doc["rows"]
    laya = {}
    path = ROOT / "data" / "laya_design.jsonl"
    for line in path.read_text().splitlines() if path.exists() else []:
        r = json.loads(line)
        laya[(r["topic"], r["pmid"])] = r
    info = json.loads((ROOT / "data" / "laya_design_info.json").read_text()) if (ROOT / "data" / "laya_design_info.json").exists() else {}

    ev = [r for r in rows if r["truth_indexed"]]
    unidx = [r for r in rows if not r["truth_indexed"]]
    y = [r["truth_family"] for r in ev]
    labels = sorted(set(y))
    heur = [r["heuristic_family"] or ABSTAIN for r in ev]
    have_laya = all((r["topic"], r["pmid"]) in laya for r in ev)
    out = {"n_records_fetched": len(rows), "n_eval_indexed": len(ev), "n_unindexed_dropped": len(unidx),
           "truth_distribution": dict(Counter(y).most_common()),
           "truth_basis_distribution": dict(Counter(r["truth_basis"] for r in ev).most_common()),
           "per_topic_n": dict(Counter(r["topic"] for r in ev)),
           "families_in_laya_question": info.get("families"), "laya_question": info.get("question"),
           "repo_commit": truth_doc.get("repo_commit"), "arms": {}}
    out["majority_class_baseline"] = scores(y, [Counter(y).most_common(1)[0][0]] * len(y), labels)
    out["arms"]["heuristic"] = scores(y, heur, labels)

    # ---- tfidf_lr 5-fold stratified CV (pooled over topics) and leave-one-topic-out
    texts = np.array([text(recs[(r["topic"], r["pmid"])]) for r in ev], object)
    ya = np.array(y, object)
    pred_cv = np.empty(len(ev), object)
    conf_cv = np.zeros(len(ev))
    skf = StratifiedKFold(n_splits=5, shuffle=True, random_state=CV_SEED)
    for tr, te in skf.split(texts, ya):
        p, c = tfidf_lr_fit_predict(texts[tr], ya[tr], texts[te])
        pred_cv[te], conf_cv[te] = p, c
    out["arms"]["tfidf_lr"] = scores(y, pred_cv.tolist(), labels)
    out["arms"]["tfidf_lr"]["ece_10bin"] = ece(conf_cv, (pred_cv == ya).astype(float))
    out["arms"]["tfidf_lr"]["cv"] = f"StratifiedKFold(5, shuffle=True, random_state={CV_SEED}), pooled over topics"
    topics = np.array([r["topic"] for r in ev], object)
    pred_loto = np.empty(len(ev), object)
    for t in sorted(set(topics)):
        te = np.flatnonzero(topics == t)
        tr = np.flatnonzero(topics != t)
        pred_loto[te], _ = tfidf_lr_fit_predict(texts[tr], ya[tr], texts[te])
    out["arms"]["tfidf_lr_leave_one_topic_out"] = scores(y, pred_loto.tolist(), labels)

    if have_laya:
        lp = [laya[(r["topic"], r["pmid"])] for r in ev]
        pred_l = np.array([a["choice"] for a in lp], object)
        conf = np.array([a["answer_confidence"] for a in lp], float)
        conf2 = np.array([a["confidence"] if a["confidence"] is not None else np.nan for a in lp], float)
        correct = (pred_l == ya).astype(float)
        arm = scores(y, pred_l.tolist(), labels)
        arm["ece_10bin_answer_confidence"] = ece(conf, correct)
        arm["ece_10bin_confidence_field"] = ece(conf2, correct) if not np.isnan(conf2).any() else None
        arm["mean_answer_confidence"] = float(conf.mean())
        arm["reliability_answer_confidence"] = reliability(conf, correct)
        curve = []
        for th in THRESHOLDS:
            keep = conf >= th
            pred_th = np.where(keep, pred_l, ABSTAIN)
            curve.append({"threshold": th, "coverage": float(keep.mean()),
                          "accuracy_on_covered": float(correct[keep].mean()) if keep.any() else None,
                          "n_covered": int(keep.sum()),
                          "macro_f1_all": float(f1_score(ya, pred_th, labels=labels, average="macro", zero_division=0))})
        arm["coverage_accuracy_curve"] = curve
        # quantile thresholds (coverage 100/80/60/40/20 %)
        qcurve = []
        for cov in (1.0, 0.8, 0.6, 0.4, 0.2):
            th = float(np.quantile(conf, 1 - cov)) if cov < 1 else 0.0
            keep = conf >= th
            qcurve.append({"target_coverage": cov, "threshold": th, "coverage": float(keep.mean()),
                           "accuracy_on_covered": float(correct[keep].mean())})
        arm["coverage_accuracy_by_quantile"] = qcurve
        arm["confusion"] = {"labels": labels, "matrix_rows_truth_cols_pred": confusion_matrix(ya, pred_l, labels=labels).tolist()}
        arm["share_state_truncated"] = float(np.mean([a["usage"].get("truncated", False) for a in lp]))
        arm["truncated_questions_any"] = int(sum(bool(a["usage"].get("truncated_questions")) for a in lp))
        arm["mean_state_tokens_dropped"] = float(np.mean([a["usage"].get("state_tokens_dropped", 0) for a in lp]))
        out["arms"]["laya_zero_shot"] = arm

        # ---- difference vs today's heuristic
        h = np.array(heur, object)
        covered = h != ABSTAIN
        out["difference_vs_heuristic"] = {
            "laya_agree_on_heuristic_covered": float((pred_l[covered] == h[covered]).mean()),
            "laya_agree_overall_abstain_as_label": float((pred_l == h).mean()),
            "tfidf_agree_on_heuristic_covered": float((pred_cv[covered] == h[covered]).mean()),
            "n_heuristic_covered": int(covered.sum()),
            "laya_accuracy_where_heuristic_abstains": float(correct[~covered].mean()) if (~covered).any() else None,
            "tfidf_accuracy_where_heuristic_abstains": float((pred_cv[~covered] == ya[~covered]).mean()),
            "heuristic_accuracy_on_its_covered": float((h[covered] == ya[covered]).mean()),
            "laya_accuracy_on_heuristic_covered": float(correct[covered].mean()),
            "tfidf_accuracy_on_heuristic_covered": float((pred_cv[covered] == ya[covered]).mean()),
        }
        # ---- extra (not requested): heuristic first, model only where the heuristic abstains
        out["arms"]["extra_heuristic_then_laya"] = scores(y, np.where(covered, h, pred_l).tolist(), labels)
        out["arms"]["extra_heuristic_then_tfidf_lr"] = scores(y, np.where(covered, h, pred_cv).tolist(), labels)

        per_topic = {}
        for t in sorted(set(topics)):
            m = topics == t
            per_topic[t] = {
                "n": int(m.sum()),
                "heuristic": scores(ya[m].tolist(), h[m].tolist(), labels),
                "laya_zero_shot": scores(ya[m].tolist(), pred_l[m].tolist(), labels),
                "tfidf_lr": scores(ya[m].tolist(), pred_cv[m].tolist(), labels),
            }
            for k in per_topic[t]:
                if isinstance(per_topic[t][k], dict):
                    per_topic[t][k].pop("pred_distribution", None)
        out["per_topic"] = per_topic

        # ---- unindexed records: the population the fallback really serves (no ground truth)
        un_l = [laya.get((r["topic"], r["pmid"])) for r in unidx]
        if all(un_l):
            hu = np.array([r["heuristic_family"] or ABSTAIN for r in unidx], object)
            lu = np.array([a["choice"] for a in un_l], object)
            cu = hu != ABSTAIN
            out["unindexed_records_no_truth"] = {
                "n": len(unidx),
                "heuristic_coverage": float(cu.mean()),
                "heuristic_distribution": dict(Counter(hu.tolist()).most_common()),
                "laya_distribution": dict(Counter(lu.tolist()).most_common()),
                "laya_agree_on_heuristic_covered": float((lu[cu] == hu[cu]).mean()) if cu.any() else None,
                "laya_mean_answer_confidence": float(np.mean([a["answer_confidence"] for a in un_l])),
                "truth_basis_distribution": dict(Counter(r["truth_basis"] for r in unidx).most_common()),
            }
        allrows = [laya[k] for k in laya]
        wall = np.array([a["wall_s"] for a in allrows])
        cpu = np.array([a["cpu_s"] for a in allrows])
        out["laya_bulk_latency_during_run"] = {"n_calls": int(len(wall)), "wall_mean_s": float(wall.mean()),
                                               "wall_p95_s": float(np.percentile(wall, 95)),
                                               "cpu_mean_s": float(cpu.mean()), "cpu_p95_s": float(np.percentile(cpu, 95))}
    else:
        out["arms"]["laya_zero_shot"] = {"missing": True, "n_have": len(laya)}
    (ROOT / "data" / "results_design.json").write_text(json.dumps(out, indent=1, default=str))
    for k, v in out["arms"].items():
        if "accuracy" in v:
            print(f"{k:32s} acc={v['accuracy']:.3f} macroF1={v['macro_f1']:.3f} cov={v['coverage']:.3f} "
                  f"acc_cov={v['accuracy_on_covered']}")
    if "difference_vs_heuristic" in out:
        print(json.dumps(out["difference_vs_heuristic"], indent=1))


if __name__ == "__main__":
    main()
