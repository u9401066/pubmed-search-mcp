"""Clean latency / load / RAM measurement for laya (run when nothing else is using the CPU).

Usage: venv/bin/python -I latency.py <eval_root>
Writes data/latency.json.
"""
from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path

T0 = time.perf_counter()
ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT / "scripts"))
import numpy as np  # noqa: E402
import torch  # noqa: E402

import laya_common as lc  # noqa: E402

T_IMPORT = time.perf_counter() - T0
N_SAMPLE = 100
N_ONE_THREAD = 30


def rss_now_mb() -> float:
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return float("nan")


def stats(xs) -> dict:
    a = np.asarray(xs, float)
    return {"n": int(len(a)), "mean": float(a.mean()), "p50": float(np.percentile(a, 50)),
            "p95": float(np.percentile(a, 95)), "max": float(a.max())}


def time_calls(router, items):
    wall, cpu = [], []
    for state, qs in items:
        t0, c0 = time.perf_counter(), time.process_time()
        router.predict(state, qs, model="english")
        wall.append(time.perf_counter() - t0)
        cpu.append(time.process_time() - c0)
    return wall, cpu


def main() -> None:
    rss_before = rss_now_mb()
    router, info = lc.load_router()
    rss_loaded = rss_now_mb()
    clef = json.loads((ROOT / "data" / "clef_topics.json").read_text())
    pool = []
    for t in clef["meta"]["chosen"]:
        topic = clef["topics"][t]
        qs = lc.screening_questions(topic["title"])["p1_include"]
        pool.extend((lc.record_state(c["title"], c["abstract"]), qs) for c in topic["candidates"])
    step = max(1, len(pool) // N_SAMPLE)
    noul_items = pool[::step][:N_SAMPLE]
    design = json.loads((ROOT / "data" / "design_records.json").read_text())
    dinfo = json.loads((ROOT / "data" / "laya_design_info.json").read_text())
    qd = lc.design_question(dinfo["families"])
    recs = [r for b in design["topics"].values() for r in b["records"]]
    choice_items = [(lc.record_state(r["title"], r["abstract"]), qd) for r in recs[:N_SAMPLE]]

    time_calls(router, noul_items[:2])  # warm-up
    res = {"import_seconds": T_IMPORT, "load_seconds_warm_disk_cache": info["load_seconds"],
           "rss_mb_before_load": rss_before, "rss_mb_after_load": rss_loaded, "checkpoint": {
               k: info[k] for k in ("checkpoint_repo", "checkpoint_revision", "laya_version", "torch_version", "n_params")},
           "cpu": open("/proc/cpuinfo").read().split("model name")[1].split("\n")[0].strip(": ").strip(),
           "logical_cpus": __import__("os").cpu_count(),
           "sample": f"noul: every {step}th candidate of the pooled eval topics (first {N_SAMPLE}); "
                     f"choice: first {N_SAMPLE} design records in file order; 2 warm-up calls; one predict per record"}
    for threads, n in ((4, N_SAMPLE), (1, N_ONE_THREAD)):
        torch.set_num_threads(threads)
        w, c = time_calls(router, noul_items[:n])
        res[f"noul_threads{threads}"] = {"wall_s": stats(w), "process_cpu_s": stats(c)}
        w, c = time_calls(router, choice_items[:n])
        res[f"choice_threads{threads}"] = {"wall_s": stats(w), "process_cpu_s": stats(c)}
    torch.set_num_threads(4)
    t0 = time.perf_counter()
    router.predict_batch([{"state": s, "questions": q, "model": "english"} for s, q in noul_items], batch_size=8,
                         sort_by_length=True)
    res["noul_batch8_threads4_per_record_s"] = (time.perf_counter() - t0) / len(noul_items)
    res["rss_mb_after_inference"] = rss_now_mb()
    res["peak_rss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    (ROOT / "data" / "latency.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
