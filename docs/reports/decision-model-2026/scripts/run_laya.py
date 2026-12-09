"""Bulk in-process laya inference (one Router.predict call per record per question set).

Usage: venv/bin/python -I run_laya.py <eval_root> design|screening [--limit-per-topic N]
Writes data/laya_<mode>.jsonl (resumable) and data/laya_<mode>_info.json.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
MODE = sys.argv[2]
sys.path.insert(0, str(ROOT / "scripts"))
from laya_common import (  # noqa: E402
    FAMILY_DESCRIPTIONS, design_question, load_router, maxrss_mb, record_state, screening_questions,
)

OUT = ROOT / "data" / f"laya_{MODE}.jsonl"


def done_keys() -> set:
    keys = set()
    if OUT.exists():
        for line in OUT.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                keys.add(r["key"])
    return keys


def run_one(router, state, qs):
    t0, c0 = time.perf_counter(), time.process_time()
    out = router.predict(state, qs, model="english")
    return out, time.perf_counter() - t0, time.process_time() - c0


def main() -> None:
    router, info = load_router()
    info["mode"] = MODE
    done = done_keys()
    f = OUT.open("a")
    n_new = 0
    if MODE == "design":
        truth = {(r["topic"], r["pmid"]): r for r in json.loads((ROOT / "data" / "design_truth.json").read_text())["rows"]}
        present = {r["truth_family"] for r in truth.values() if r["truth_indexed"]}
        families = [fam for fam in FAMILY_DESCRIPTIONS if fam in present]
        qs = design_question(families)
        info["families"] = families
        info["question"] = qs
        data = json.loads((ROOT / "data" / "design_records.json").read_text())
        for topic, block in data["topics"].items():
            for rec in block["records"]:
                key = f"{topic}|{rec['pmid']}"
                if key in done:
                    continue
                out, wall, cpu = run_one(router, record_state(rec["title"], rec["abstract"]), qs)
                a = out["answers"]["design"]
                f.write(json.dumps({"key": key, "topic": topic, "pmid": rec["pmid"], "choice": a["choice"],
                                    "probabilities": a["probabilities"], "confidence": a.get("confidence"),
                                    "answer_confidence": a.get("answer_confidence"), "usage": out["usage"],
                                    "wall_s": wall, "cpu_s": cpu}) + "\n")
                n_new += 1
                if n_new % 50 == 0:
                    f.flush()
                    print(f"design {n_new} done, last wall {wall:.3f}s", flush=True)
    else:
        clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
        eval_t = clef["meta"]["chosen"]
        cal_t = clef["meta"]["calibration_topics"]
        info["phases"] = [["p1_include", eval_t], ["p2_relevant_study", eval_t], ["p1_include", cal_t],
                          ["p2_relevant_study", cal_t]]
        info["questions_example"] = screening_questions("<review title>")
        for phr, topics in info["phases"]:
            for t in topics:
                topic = clef["topics"][t]
                qs = screening_questions(topic["title"])[phr]
                for c in topic["candidates"]:
                    key = f"{phr}|{t}|{c['pmid']}"
                    if key in done:
                        continue
                    out, wall, cpu = run_one(router, record_state(c["title"], c["abstract"]), qs)
                    a = out["answers"]["inc"]
                    f.write(json.dumps({"key": key, "phrasing": phr, "topic": t, "pmid": c["pmid"], "p": a["noul"],
                                        "usage": out["usage"], "wall_s": wall, "cpu_s": cpu}) + "\n")
                    n_new += 1
                    if n_new % 100 == 0:
                        f.flush()
                        print(f"screening {phr} {t} n_new={n_new} last wall {wall:.3f}s", flush=True)
    f.close()
    info["maxrss_mb_end"] = maxrss_mb()
    info["n_new"] = n_new
    (ROOT / "data" / f"laya_{MODE}_info.json").write_text(json.dumps(info, indent=1, default=str))
    print("finished", MODE, n_new, flush=True)


if __name__ == "__main__":
    main()
