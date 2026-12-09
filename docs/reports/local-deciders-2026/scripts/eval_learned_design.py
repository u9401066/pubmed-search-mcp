"""Local study-design classifier: train on a topic's PubMed-indexed records, predict the records
the text heuristic cannot classify (publication types hidden), and count fills on unindexed records.

Usage: uv run python eval_learned_design.py <work dir> <out json> [min records per family]
  <work dir>/data/design_records.json and design_truth.json come from the 0.16.0 run
  (docs/reports/decision-model-2026/scripts/run_all.sh). The classifier is the same TF-IDF
  logistic regression the server uses (application.deciders.text_models).
"""
import json
import random
import sys
from collections import Counter

import numpy as np
from pubmed_search.application.deciders.text_models import tokenize, tfidf_matrix, fit_logistic, predict_logistic

root, out_path = sys.argv[1], sys.argv[2]
records = json.load(open(f"{root}/data/design_records.json"))["topics"]
rows = json.load(open(f"{root}/data/design_truth.json"))["rows"]
text = {}
for topic, block in records.items():
    for r in block["records"]:
        text[(topic, r["pmid"])] = f"{r.get('title') or ''} {r.get('abstract') or ''}"
MIN_CLASS = int(sys.argv[3]) if len(sys.argv) > 3 else 5

def train_predict(train, test):
    fams = Counter(r["truth_family"] for r in train)
    classes = sorted(f for f, n in fams.items() if n >= MIN_CLASS)
    docs = [tokenize(text[(r["topic"], r["pmid"])]) for r in [*train, *test]]
    m = tfidf_matrix(docs)
    X_tr, X_te = m.take(range(len(train))), m.take(range(len(train), len(train) + len(test)))
    scores = []
    for c in classes:
        model = fit_logistic(X_tr, [int(r["truth_family"] == c) for r in train])
        scores.append(predict_logistic(X_te, model))
    S = np.vstack(scores).T  # n_test x n_classes
    out = []
    for i in range(len(test)):
        order = np.argsort(-S[i])
        top, second = S[i][order[0]], (S[i][order[1]] if len(order) > 1 else 0.0)
        share = top / S[i].sum()
        out.append({"pred": classes[order[0]], "top": float(top), "margin": float(top - second), "share": float(share)})
    return out

results = {"min_class": MIN_CLASS, "settings": {}}
for setting in ("in_topic_5fold", "leave_one_topic_out"):
    preds = []
    if setting == "in_topic_5fold":
        for topic in records:
            topic_rows = [r for r in rows if r["topic"] == topic and r["truth_indexed"]]
            for fold in range(5):
                train = [r for i, r in enumerate(topic_rows) if i % 5 != fold]
                test = [r for i, r in enumerate(topic_rows) if i % 5 == fold and not r["heuristic_family"]]
                if test:
                    for r, p in zip(test, train_predict(train, test)):
                        preds.append({**p, "truth": r["truth_family"], "topic": topic})
    else:
        for topic in records:
            train = [r for r in rows if r["topic"] != topic and r["truth_indexed"]]
            test = [r for r in rows if r["topic"] == topic and r["truth_indexed"] and not r["heuristic_family"]]
            for r, p in zip(test, train_predict(train, test)):
                preds.append({**p, "truth": r["truth_family"], "topic": topic})
    n = len(preds)
    block = {"n": n, "accuracy_all": round(sum(p["pred"] == p["truth"] for p in preds) / n, 3),
             "majority_baseline": round(Counter(p["truth"] for p in preds).most_common(1)[0][1] / n, 3),
             "truth": dict(Counter(p["truth"] for p in preds)), "curves": {}}
    for key in ("top", "margin", "share"):
        curve = []
        for th in (0.0, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7):
            cov = [p for p in preds if p[key] >= th]
            ok = sum(p["pred"] == p["truth"] for p in cov)
            curve.append({"threshold": th, "filled": len(cov), "coverage": round(len(cov) / n, 3),
                          "accuracy": round(ok / len(cov), 3) if cov else None})
        block["curves"][key] = curve
    errs = Counter(f"{p['truth']}->{p['pred']}" for p in preds if p["pred"] != p["truth"] and p["share"] >= 0.5)
    block["top_errors_share_0.5"] = errs.most_common(5)
    results["settings"][setting] = block
    print(setting, json.dumps({k: block[k] for k in ("n", "accuracy_all", "majority_baseline")}))
    for key in ("top", "share", "margin"):
        print(" ", key, [(c["threshold"], c["coverage"], c["accuracy"]) for c in block["curves"][key]])
size_curve = []
for size in (40, 80, 150):
    preds = []
    for topic in records:
        topic_rows = [r for r in rows if r["topic"] == topic and r["truth_indexed"]]
        for fold in range(5):
            pool = [r for i, r in enumerate(topic_rows) if i % 5 != fold]
            random.Random(fold).shuffle(pool)
            train = pool[:size]
            test = [r for i, r in enumerate(topic_rows) if i % 5 == fold and not r["heuristic_family"]]
            for r, p in zip(test, train_predict(train, test)):
                preds.append({**p, "truth": r["truth_family"]})
    cov = [p for p in preds if p["margin"] >= 0.3]
    size_curve.append({"train_size": size, "accuracy_all": round(sum(p["pred"] == p["truth"] for p in preds)/len(preds), 3),
        "margin_0.3_coverage": round(len(cov)/len(preds), 3), "margin_0.3_accuracy": round(sum(p["pred"] == p["truth"] for p in cov)/len(cov), 3) if cov else None})
    print(size_curve[-1])
results["train_size_in_topic"] = size_curve
# The real target: records PubMed has not given a design type, which the heuristic cannot classify.
unindexed = {}
for topic in records:
    train = [r for r in rows if r["topic"] == topic and r["truth_indexed"]]
    targets = [r for r in rows if r["topic"] == topic and not r["truth_indexed"] and not r["heuristic_family"]]
    preds = train_predict(train, targets) if targets else []
    filled = [p for p in preds if p["margin"] >= 0.3]
    unindexed[topic] = {"n": len(targets), "filled_margin_0.3": len(filled), "families": dict(Counter(p["pred"] for p in filled))}
results["unindexed_fill"] = unindexed
print("unindexed", unindexed)
json.dump(results, open(out_path, "w"), indent=1)
