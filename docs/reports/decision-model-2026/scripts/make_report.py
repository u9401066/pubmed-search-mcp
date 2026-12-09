"""Assemble results.json and summary.md from the per-part result files.

Usage: venv/bin/python -I make_report.py <eval_root>
summary.md = interpretation from scripts/summary_notes.py (numbers pulled from the result files) + generated tables.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
D = ROOT / "data"


def sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def load(name: str):
    p = D / name
    return json.loads(p.read_text()) if p.exists() else None


def f(x, nd=3):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def main() -> None:
    scr = load("results_screening.json")
    des = load("results_design.json")
    lat = load("latency.json")
    clef = load("clef_topics.json")
    serve = json.loads((ROOT / "serve_samples.json").read_text()) if (ROOT / "serve_samples.json").exists() else None
    info_s = load("laya_screening_info.json")
    info_d = load("laya_design_info.json")
    versions = {}
    for pkg in ("laya", "torch", "transformers", "scikit-learn", "rank-bm25", "numpy", "scipy", "vegaml", "fastapi",
                "uvicorn", "huggingface-hub"):
        try:
            versions[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            versions[pkg] = None
    versions["python_eval_venv"] = platform.python_version()
    repo = Path(os.environ.get("REPO", Path(__file__).resolve().parents[4]))
    sd = repo / "src/pubmed_search/domain/services/study_design.py"
    try:
        commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        commit = None
    own = ["clef_topics.json", "design_records.json", "design_truth.json", "design_truth_recheck_head.json",
           "laya_design.jsonl", "laya_design_info.json", "laya_screening.jsonl", "laya_screening_info.json",
           "latency.json", "results_screening.json", "results_design.json"]
    hashes = {name: sha(D / name) for name in own}
    hashes["serve_samples.json"] = sha(ROOT / "serve_samples.json")
    hashes["raw/qrel_content_test.txt"] = sha(D / "raw" / "qrel_content_test.txt")
    results = {
        "generated_by": "scripts/make_report.py",
        "versions": versions,
        "laya_checkpoint": {k: (info_s or info_d or {}).get(k) for k in
                            ("checkpoint_repo", "checkpoint_subfolder", "checkpoint_revision", "router_model", "vega",
                             "device", "torch_threads", "cfg", "n_params")},
        "repo": {"path": str(repo), "commit_at_report": commit, "study_design_py_sha256_at_report": sha(sd),
                 "truth_computed_at_commit": (load("design_truth.json") or {}).get("repo_commit"),
                 "truth_recheck_commit": (load("design_truth_recheck_head.json") or {}).get("repo_commit"),
                 "truth_recheck_identical": ((load("design_truth.json") or {}).get("rows")
                                             == (load("design_truth_recheck_head.json") or {}).get("rows"))
                 if load("design_truth_recheck_head.json") else None,
                 "note": "study_design.py imported via `uv run --frozen python` from the repo directory"},
        "data": {
            "clef_qrels_url": "https://raw.githubusercontent.com/CLEF-TAR/tar/dbc13d02bb3e2f8ebc90e62ff47f5eb591e5ca20/2017-TAR/testing/qrels/qrel_content_test.txt",
            "clef_topics_path": "2017-TAR/testing/topics/<n> at the same commit",
            "clef_selection": {k: clef["meta"][k] for k in ("selection_rule", "eligible", "chosen", "total_candidates",
                                                            "calibration_topics", "calibration_rule", "qrels_sha256")}
            if clef else None,
            "clef_topic_counts": {t: {**{k: v[k] for k in ("title", "topic_file", "n", "n_inc", "n_not_found",
                                                           "n_missing_abstract", "n_inc_missing_abstract", "role")},
                                      "missing_abstract_pmids": [c["pmid"] for c in v["candidates"]
                                                                 if c["found"] and not c["abstract"]],
                                      "not_found_pmids": [c["pmid"] for c in v["candidates"] if not c["found"]]}
                                  for t, v in clef["topics"].items()} if clef else None,
            "design_selection": ({k: v for k, v in load("design_records.json")["meta"].items()} |
                                 {"per_topic": {q: {k: b[k] for k in ("esearch_count", "n_ids", "n_skipped_no_abstract")}
                                                | {"n_kept": len(b["records"]),
                                                   "pmids_in_order": [r["pmid"] for r in b["records"]]}
                                                for q, b in load("design_records.json")["topics"].items()}})
            if load("design_records.json") else None,
            "ncbi": {"tool": "pubmed-search-mcp-eval", "email_sent": False, "max_rate": "<= 2.5 requests/s (0.4 s spacing)",
                     "efetch": "db=pubmed retmode=xml, 200 ids per POST", "esearch": "db=pubmed sort=relevance retmax=900"},
            "file_sha256": hashes,
        },
        "screening": scr,
        "study_design": des,
        "latency_clean_run": lat,
        "laya_serve": {"samples_file": str(ROOT / "serve_samples.json"),
                       "server_env": serve.get("server_env") if serve else None,
                       "server_ready_seconds": serve.get("server_ready_seconds") if serve else None},
        "laya_run_info": {"screening": info_s, "design": info_d},
    }
    (ROOT / "results.json").write_text(json.dumps(results, indent=1, default=str))

    L = ["# laya as an optional System 1 model: offline evaluation", ""]
    sys.path.insert(0, str(ROOT / "scripts"))
    from summary_notes import notes
    L += [notes(scr, des, lat, serve), ""]
    L += ["## Generated tables", ""]
    if scr:
        L += ["### A. Screening prioritization (CLEF TAR 2017, content-level qrels)", "",
              f"Eval topics: {', '.join(scr['eval_topics'])}; calibration-only topics: {', '.join(scr['calibration_topics'])}.", "",
              "Macro average over topics (random: mean of 10 seeds; tfidf_lr_active: mean of 5 seeds):", "",
              "| arm | WSS@95 | R@10% | R@20% | R@30% | ROC AUC | screened to 95% | screened to 100% | Spearman vs seed | Kendall vs seed | top-10% overlap w/ seed | first-25 changed |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        order = ["seed_order", "random", "bm25_title", "laya_zero_shot_p1_include", "laya_zero_shot_p2_relevant_study",
                 "laya_calibrated_p1_include", "laya_calibrated_p2_relevant_study", "tfidf_lr_active",
                 "extra_meanrank_bm25_laya_p1"]
        for a in order:
            m = scr["macro"].get(a)
            if not m:
                continue
            L.append(f"| {a} | {f(m.get('wss95'))} | {f(m.get('recall_at_10pct'))} | {f(m.get('recall_at_20pct'))} | "
                     f"{f(m.get('recall_at_30pct'))} | {f(m.get('roc_auc'))} | {f(m.get('n_screened_95'), 1)} | "
                     f"{f(m.get('n_screened_100'), 1)} | {f(m.get('spearman'))} | {f(m.get('kendall'))} | "
                     f"{f(m.get('top10pct_overlap'))} | {f(m.get('first25_changed'), 1)} |")
        L += ["", "ROC AUC is not reported for tfidf_lr_active (an interactive ranking, not a static score). "
              "Screened-to-95%/100% are macro means of record counts.", "",
              "Per topic WSS@95 / ROC AUC:", "",
              "| topic | N | incl | seed | random | bm25 | laya p1 | laya p2 | tfidf_lr_active |", "|---|---|---|---|---|---|---|---|---|"]
        for t, v in scr["per_topic"].items():
            a = v["arms"]

            def cell(k):
                m = a.get(k, {})
                if "wss95" not in m:
                    return "n/a"
                return f"{m['wss95']:.3f}" + (f" / {m['roc_auc']:.3f}" if "roc_auc" in m else "")
            L.append(f"| {t} | {v['n']} | {v['n_inc']} | {cell('seed_order')} | {cell('random')} | {cell('bm25_title')} | "
                     f"{cell('laya_zero_shot_p1_include')} | {cell('laya_zero_shot_p2_relevant_study')} | {cell('tfidf_lr_active')} |")
        L += ["", "Paired WSS@95 differences (per topic):", "", "| comparison | mean diff | topics better | topics worse |",
              "|---|---|---|---|"]
        for k, v in scr["paired_wss95"].items():
            if k.startswith(("laya", "bm25", "tfidf", "extra")):
                L.append(f"| {k} | {v['mean_wss95_diff']:+.3f} | {v['topics_better']}/{v['topics']} | {v['topics_worse']}/{v['topics']} |")
        L += ["", "laya P(include) calibration, pooled eval topics:", "",
              "| phrasing | variant | n | prevalence | mean p | ECE (10 bins) | Brier | NLL | share p>=0.5 |", "|---|---|---|---|---|---|---|---|---|"]
        for phr, v in scr["laya_calibration_pooled_eval"].items():
            for var in ("raw", "temperature_scaled", "platt_reference"):
                if var in v:
                    c = v[var]
                    L.append(f"| {phr} | {var} | {c['n']} | {f(c['prevalence'])} | {f(c['mean_p'])} | {f(c['ece_10bin'])} | "
                             f"{f(c['brier'])} | {f(c['nll'])} | {f(c['share_p_ge_0_5'])} |")
        L += ["", "Fitted temperatures (laya.calibrate.fit_one_temperature on calibration topics): " +
              "; ".join(f"{k}: T={v['temperature']:.3f} (n={v['n_calibration_records']}, includes={v['n_calibration_includes']}, "
                        f"calibration-topic AUC={f(v['calibration_topic_auc'])})" for k, v in scr["laya_temperatures"].items()), ""]
        pw = {}
        for t, v in scr["per_topic"].items():
            for k, d in v["pairwise"].items():
                pw.setdefault(k, []).append(d["spearman"])
        L += ["Mean Spearman between arm rankings (per topic, averaged):", ""]
        for k, vals in pw.items():
            if "laya" in k or "bm25" in k:
                L.append(f"- {k}: {sum(vals) / len(vals):.3f}")
        L.append("")
    if des:
        L += ["### B. Study-design fallback (records whose design PubMed has indexed; indexing hidden from the arms)", "",
              f"Records fetched: {des['n_records_fetched']}; evaluated (indexed design, not unspecified): {des['n_eval_indexed']}; "
              f"dropped as unindexed: {des['n_unindexed_dropped']}.", "",
              "Truth distribution: " + ", ".join(f"{k} {v}" for k, v in des["truth_distribution"].items()), "",
              "| arm | accuracy | macro-F1 | coverage | accuracy on covered | ECE |", "|---|---|---|---|---|---|"]
        mc = des["majority_class_baseline"]
        L.append(f"| majority class (reference) | {f(mc['accuracy'])} | {f(mc['macro_f1'])} | 1.000 | {f(mc['accuracy'])} | n/a |")
        for k, v in des["arms"].items():
            if "accuracy" not in v:
                continue
            e = v.get("ece_10bin_answer_confidence", v.get("ece_10bin"))
            L.append(f"| {k} | {f(v['accuracy'])} | {f(v['macro_f1'])} | {f(v['coverage'])} | {f(v['accuracy_on_covered'])} | {f(e)} |")
        lz = des["arms"].get("laya_zero_shot", {})
        if "coverage_accuracy_curve" in lz:
            L += ["", "laya coverage-accuracy by answer_confidence threshold:", "",
                  "| threshold | coverage | accuracy on covered | n covered |", "|---|---|---|---|"]
            for c in lz["coverage_accuracy_curve"]:
                L.append(f"| {c['threshold']} | {f(c['coverage'])} | {f(c['accuracy_on_covered'])} | {c['n_covered']} |")
            L += ["", "laya reliability (answer_confidence bins):", "", "| bin | n | mean conf | accuracy |", "|---|---|---|---|"]
            for b in lz["reliability_answer_confidence"]:
                L.append(f"| {b['bin']} | {b['n']} | {f(b['mean_conf'])} | {f(b['accuracy'])} |")
            L += ["", "laya predicted-label distribution: " + ", ".join(f"{k} {v}" for k, v in lz["pred_distribution"].items()),
                  "", "Difference vs today's heuristic:", ""]
            for k, v in des["difference_vs_heuristic"].items():
                L.append(f"- {k}: {f(v)}")
            if "unindexed_records_no_truth" in des:
                u = des["unindexed_records_no_truth"]
                L += ["", f"Unindexed records (no ground truth, n={u['n']}): heuristic coverage {f(u['heuristic_coverage'])}; "
                      f"laya distribution {u['laya_distribution']}; laya mean answer_confidence {f(u['laya_mean_answer_confidence'])}."]
            L += ["", "Per topic accuracy (heuristic / laya / tfidf_lr):", ""]
            for t, v in des["per_topic"].items():
                L.append(f"- {t} (n={v['n']}): {f(v['heuristic']['accuracy'])} / {f(v['laya_zero_shot']['accuracy'])} / "
                         f"{f(v['tfidf_lr']['accuracy'])}")
        L.append("")
    if lat:
        L += ["### Latency, load time and RAM (clean run, nothing else on the CPU)", "",
              f"CPU: {lat['cpu']} ({lat['logical_cpus']} logical CPUs). torch {lat['checkpoint']['torch_version']}, "
              f"laya {lat['checkpoint']['laya_version']}, {lat['checkpoint']['n_params']:,} parameters.", "",
              f"- import: {lat['import_seconds']:.2f} s; checkpoint load (weights already on disk): {lat['load_seconds_warm_disk_cache']:.2f} s",
              f"- RSS: {lat['rss_mb_before_load']:.0f} MB before load, {lat['rss_mb_after_load']:.0f} MB after load, "
              f"{lat['rss_mb_after_inference']:.0f} MB after inference, peak {lat['peak_rss_mb']:.0f} MB", "",
              "| question | threads | n | wall mean (s) | wall p95 (s) | process CPU mean (s) | process CPU p95 (s) |",
              "|---|---|---|---|---|---|---|"]
        for k in ("noul_threads4", "choice_threads4", "noul_threads1", "choice_threads1"):
            v = lat[k]
            L.append(f"| {k.split('_')[0]} | {k[-1]} | {v['wall_s']['n']} | {v['wall_s']['mean']:.3f} | {v['wall_s']['p95']:.3f} | "
                     f"{v['process_cpu_s']['mean']:.3f} | {v['process_cpu_s']['p95']:.3f} |")
        L += ["", f"predict_batch(batch_size=8, sort_by_length=True), 4 threads: {lat['noul_batch8_threads4_per_record_s']:.3f} s per record.",
              f"Sample: {lat['sample']}.", ""]
    L += ["### Versions", "", "```", json.dumps(results["versions"], indent=1), json.dumps(results["laya_checkpoint"], indent=1,
                                                                                         default=str), "```", ""]
    (ROOT / "summary.md").write_text("\n".join(L))
    print("wrote results.json and summary.md")


if __name__ == "__main__":
    main()
