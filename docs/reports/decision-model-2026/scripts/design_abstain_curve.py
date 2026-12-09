import json, sys
from collections import Counter
root = sys.argv[1]
rows = json.load(open(f"{root}/data/design_truth.json"))["rows"]
laya = {}
for line in open(f"{root}/data/laya_design.jsonl"):
    r = json.loads(line); laya[(r["topic"], r["pmid"])] = r
ev = [r for r in rows if r["truth_indexed"] and not r["heuristic_family"]]
print("heuristic-abstain indexed records:", len(ev), Counter(r["truth_family"] for r in ev).most_common())
out = {"n": len(ev), "truth": dict(Counter(r["truth_family"] for r in ev)), "curve": []}
for th in (0.0, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95):
    cov = [r for r in ev if laya[(r["topic"], r["pmid"])]["answer_confidence"] >= th]
    ok = sum(laya[(r["topic"], r["pmid"])]["choice"] == r["truth_family"] for r in cov)
    preds = Counter(laya[(r["topic"], r["pmid"])]["choice"] for r in cov)
    wrong = Counter((r["truth_family"], laya[(r["topic"], r["pmid"])]["choice"]) for r in cov if laya[(r["topic"], r["pmid"])]["choice"] != r["truth_family"])
    row = {"threshold": th, "filled": len(cov), "coverage": round(len(cov)/len(ev), 3), "accuracy_on_filled": round(ok/len(cov), 3) if cov else None, "correct": ok, "pred": dict(preds.most_common(4)), "top_errors": [f"{a}->{b}:{n}" for (a, b), n in wrong.most_common(3)]}
    out["curve"].append(row); print(row)
# unindexed (real target population): how much would be filled at each threshold
un = [r for r in rows if not r["truth_indexed"] and not r["heuristic_family"]]
out["unindexed"] = {"n": len(un), "filled_at": {str(th): sum(laya[(r["topic"], r["pmid"])]["answer_confidence"] >= th for r in un) for th in (0.5, 0.7, 0.8, 0.9)}}
print(out["unindexed"])
json.dump(out, open(f"{root}/data/design_heuristic_abstain_curve.json", "w"), indent=1)
