"""Interpretation text for summary.md. Numbers are pulled from the result files so the prose
cannot drift from the tables; the judgement calls (wording, caveats) are the evaluator's."""
from __future__ import annotations


def _g(d, *path, default=None):
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return default
        d = d[p]
    return d


def f3(x):
    return "n/a" if x is None else f"{x:.3f}"


def notes(scr: dict | None, des: dict | None, lat: dict | None, serve: dict | None) -> str:
    L: list[str] = []
    L += ["Offline evaluation of `convaiinnovations/laya` (English ModernBERT-large checkpoint, laya 0.5.13, CPU) "
          "as an optional reorder/fallback model at two decision points. Everything below was run end to end by "
          "`run_all.sh`; all numbers are in `results.json`.", ""]
    if scr:
        m = scr["macro"]
        p1 = m.get("laya_zero_shot_p1_include", {})
        p2 = m.get("laya_zero_shot_p2_relevant_study", {})
        bm = m.get("bm25_title", {})
        al = m.get("tfidf_lr_active", {})
        sd = m.get("seed_order", {})
        rd = m.get("random", {})
        fu = m.get("extra_meanrank_bm25_laya_p1", {})
        pw = scr["paired_wss95"]
        cal = scr.get("laya_calibration_pooled_eval", {})
        L += ["## Key findings", "",
              "### A. Screening prioritization",
              "",
              f"- **laya reorders the queue completely, and the new order is much better than today's seed order** "
              f"(macro WSS@95 {f3(p1.get('wss95'))} for the main phrasing vs {f3(sd.get('wss95'))} for seed order "
              f"and {f3(rd.get('wss95'))} for random; ROC AUC {f3(p1.get('roc_auc'))} vs {f3(sd.get('roc_auc'))}). "
              f"It is uncorrelated with seed order (Spearman {f3(p1.get('spearman'))}) and changes "
              f"{p1.get('first25_changed', float('nan')):.1f} of the first 25 items on average.",
              f"- **It is no better than a zero-shot BM25 of the review title** (macro WSS@95 {f3(bm.get('wss95'))}, "
              f"ROC AUC {f3(bm.get('roc_auc'))}). Paired by topic, laya p1 beats BM25 on WSS@95 in "
              f"{_g(pw, 'laya_zero_shot_p1_include__vs__bm25_title', 'topics_better')}/"
              f"{_g(pw, 'laya_zero_shot_p1_include__vs__bm25_title', 'topics')} topics "
              f"(mean difference {_g(pw, 'laya_zero_shot_p1_include__vs__bm25_title', 'mean_wss95_diff', default=0):+.3f}). "
              f"With 7 topics the two are statistically indistinguishable; the per-topic spread is large in both directions. "
              f"So the model card's 'near chance zero-shot' warning does not hold for this ranking task (the signal is "
              f"real), but the signal is no stronger than lexical overlap with the review title.",
              f"- **Phrasing matters.** The alternative phrasing gives macro WSS@95 {f3(p2.get('wss95'))} and ROC AUC "
              f"{f3(p2.get('roc_auc'))} (both phrasings are reported; neither was tuned on the eval topics).",
              f"- **A cheap active-learning baseline dominates every zero-shot arm**: TF-IDF + logistic regression "
              f"retrained every 10 screened records reaches macro WSS@95 {f3(al.get('wss95'))} and recall "
              f"{f3(al.get('recall_at_30pct'))} after 30% screened (laya p1: {f3(p1.get('recall_at_30pct'))}). "
              f"It uses the screener's own decisions, which the ledger already collects.",
              f"- Extra (not requested; added after seeing interim p1 results, no tuning): mean-rank fusion of BM25 and laya p1 gives macro WSS@95 "
              f"{f3(fu.get('wss95'))}, ROC AUC {f3(fu.get('roc_auc'))}; laya and BM25 rankings correlate only moderately, "
              f"so they carry partly different signal.",
              ]
        c1 = _g(cal, "p1_include", "raw")
        if c1:
            ts = _g(cal, "p1_include", "temperature_scaled") or {}
            pl = _g(cal, "p1_include", "platt_reference") or {}
            L += [f"- **P(include) is badly over-confident.** Pooled over the eval topics the prevalence of includes is "
                  f"{f3(c1['prevalence'])} but laya's mean P(include) is {f3(c1['mean_p'])}, {f3(c1['share_p_ge_0_5'])} of "
                  f"records get P >= 0.5, ECE {f3(c1['ece_10bin'])}, Brier {f3(c1['brier'])}. laya's own temperature fit on "
                  f"three held-out topics (applied on top of the shipped temperature: T = "
                  f"{f3(_g(scr, 'laya_temperatures', 'p1_include', 'temperature'))}, unclamped optimum "
                  f"{f3(_g(scr, 'laya_temperatures', 'p1_include', 'temperature_unclamped'))}, laya clamps to [0.5, 5]) "
                  f"only moves ECE to {f3(ts.get('ece_10bin'))} (for p2 the optimum is "
                  f"{_g(scr, 'laya_temperatures', 'p2_relevant_study', 'temperature_unclamped', default=float('nan')):.0f}, "
                  f"i.e. 'flatten everything to 0.5', clamped to 5): a temperature cannot shift the "
                  f"intercept, so it cannot fix a 2.5% base rate. A 2-parameter Platt fit on the same held-out topics "
                  f"(reference only) gives ECE {f3(pl.get('ece_10bin'))}. Ranking metrics of `laya_calibrated` are identical "
                  f"to the zero-shot arm because temperature is monotone. Do not show P(include) to users as a probability."]
        L += [""]
    if des:
        a = des["arms"]
        h, lz, tf, lo = a.get("heuristic", {}), a.get("laya_zero_shot", {}), a.get("tfidf_lr", {}), a.get(
            "tfidf_lr_leave_one_topic_out", {})
        dv = des.get("difference_vs_heuristic", {})
        un = des.get("unindexed_records_no_truth", {})
        curve = {c["threshold"]: c for c in lz.get("coverage_accuracy_curve", [])}
        L += ["### B. Study-design fallback", "",
              f"- **Today's heuristic is precise but abstains often**: accuracy on covered records "
              f"{f3(h.get('accuracy_on_covered'))} at coverage {f3(h.get('coverage'))} (overall accuracy "
              f"{f3(h.get('accuracy'))}, macro-F1 {f3(h.get('macro_f1'))}, abstentions scored as errors).",
              f"- **laya zero-shot answers everything but is right about half the time**: accuracy {f3(lz.get('accuracy'))}, "
              f"macro-F1 {f3(lz.get('macro_f1'))}, below the heuristic's {f3(h.get('macro_f1'))} (majority class 'review': accuracy "
              f"{f3(_g(des, 'majority_class_baseline', 'accuracy'))}). Where the heuristic abstains (the only place a fallback "
              f"model would act) laya is right {f3(dv.get('laya_accuracy_where_heuristic_abstains'))} of the time. "
              f"Its dominant error is calling narrative reviews 'evidence_synthesis' and observational studies 'trial' "
              f"or 'evidence_synthesis' (confusion matrix in results.json).",
              f"- **Replacing the heuristic with laya would lower accuracy on the records the heuristic labels today**: "
              f"{f3(dv.get('laya_accuracy_on_heuristic_covered'))} vs {f3(dv.get('heuristic_accuracy_on_its_covered'))}; "
              f"laya agrees with the heuristic on {f3(dv.get('laya_agree_on_heuristic_covered'))} of them.",
              f"- **Confidence**: answer_confidence is over-confident (ECE {f3(lz.get('ece_10bin_answer_confidence'))}, mean "
              f"{f3(lz.get('mean_answer_confidence'))} vs accuracy {f3(lz.get('accuracy'))}), but it does rank: "
              f"accuracy on covered rises to {f3(_g(curve, 0.7, 'accuracy_on_covered'))} at threshold 0.7 "
              f"(coverage {f3(_g(curve, 0.7, 'coverage'))}) and {f3(_g(curve, 0.9, 'accuracy_on_covered'))} at 0.9 "
              f"(coverage {f3(_g(curve, 0.9, 'coverage'))}). Even at 0.9 it stays below the heuristic's "
              f"{f3(h.get('accuracy_on_covered'))}. (The `confidence` field of a choice answer is a normalized entropy, "
              f"not a probability; its ECE against correctness happens to be {f3(lz.get('ece_10bin_confidence_field'))}.)",
              f"- **TF-IDF + logistic regression** reaches accuracy {f3(tf.get('accuracy'))} under pooled 5-fold CV "
              f"(macro-F1 {f3(tf.get('macro_f1'))}, it never predicts the rare families), but only {f3(lo.get('accuracy'))} "
              f"when a whole query topic is held out, so most of its edge is topic leakage. It needs labelled data the "
              f"server does not ship.",
              f"- Extra (not requested): keeping the heuristic and calling laya only where it abstains gives accuracy "
              f"{f3(_g(a, 'extra_heuristic_then_laya', 'accuracy'))} (macro-F1 {f3(_g(a, 'extra_heuristic_then_laya', 'macro_f1'))}) "
              f"vs {f3(h.get('accuracy'))} for the heuristic alone, but the added labels are only "
              f"{f3(dv.get('laya_accuracy_where_heuristic_abstains'))} accurate, i.e. most of them are wrong.",
              ]
        if un:
            L += [f"- **On the records the fallback actually serves** (PubMed has no design for them; n={un['n']}, no "
                  f"ground truth) the heuristic labels {f3(un['heuristic_coverage'])}; laya labels all of them, mostly "
                  f"'evidence_synthesis' and 'trial' ({un['laya_distribution']}). A manual spot check of 22 such records "
                  f"(PMIDs listed in the caveats) found them to be mostly laboratory/animal or pharmacology papers, i.e. "
                  f"'other' or reviews, so these labels would mostly be wrong; laya also disagreed with all "
                  f"{round(un['heuristic_coverage'] * un['n'])} heuristic labels there (two scoping-review protocols "
                  f"called 'evidence_synthesis', one meta-analysis called 'protocol')."]
        L += [""]
    if lat:
        L += ["### Cost", "",
              f"- One `Router.predict` per record on {lat['logical_cpus']} CPU threads: noul "
              f"{lat['noul_threads4']['wall_s']['mean']:.3f} s mean / {lat['noul_threads4']['wall_s']['p95']:.3f} s p95 wall; "
              f"choice (9 options) {lat['choice_threads4']['wall_s']['mean']:.3f} s / {lat['choice_threads4']['wall_s']['p95']:.3f} s. "
              f"One thread: noul {lat['noul_threads1']['wall_s']['mean']:.2f} s, choice {lat['choice_threads1']['wall_s']['mean']:.2f} s. "
              f"Batching did not help on CPU ({lat['noul_batch8_threads4_per_record_s']:.3f} s per record at batch 8).",
              f"- Load {lat['load_seconds_warm_disk_cache']:.1f} s with weights on disk (first run, including the ~0.8 GB "
              f"weight download: ~14 s here); RSS {lat['rss_mb_after_load']:.0f} MB after load, peak {lat['peak_rss_mb']:.0f} MB.",
              f"- For a 1,000-record screening set that is roughly {lat['noul_threads4']['wall_s']['mean'] * 1000 / 60:.1f} "
              f"minutes of wall time on 4 threads per question phrasing; BM25 scored a 981-record topic in 0.05 s.", ""]
    L += ["## Recommendation (evaluator's reading)", "",
          "- A: reordering by laya is a large change versus seed order and a real improvement over it, but it buys "
          "nothing that BM25 against the review title does not already give at a tiny fraction of the cost, and both "
          "are far behind feedback-driven prioritization. If a reorder is wanted, BM25 (or TF-IDF/LR active learning "
          "once a few decisions exist) is the cheaper default. The only place laya added measurable value was as a "
          "second signal fused with BM25 (post-hoc extra arm, see above), which is weak evidence from 7 topics; even "
          "then it stays far behind active learning. Its P(include) must not be presented as a probability.",
          "- B: laya should not replace the heuristic, and as a fallback where the heuristic abstains it mostly adds wrong "
          "labels. Keeping `unspecified` is more honest than laya's zero-shot answer. If a model is wanted here, it "
          "would have to be fitted on labelled records (laya's own `fit`, or the fine-tuned checkpoint path) and "
          "re-evaluated on unindexed-like records.", "",
          "## Caveats", "",
          "- CLEF TAR 2017 topics are all diagnostic test accuracy reviews; only 7 topics met the selection rule "
          "(<= 1,500 candidates, >= 5 includes), totalling 3,584 candidates rather than ~4,000. Content-level qrels "
          "leave 8-19 includes per topic, so 95% recall requires every include and WSS@95 equals WSS@100 + 0.05 here; "
          "it is driven by the last include found and is noisy. ROC AUC and recall@k% are steadier.",
          "- `seed_order` is the qrels file order, a stand-in for the ledger's insertion order. Real insertion order "
          "follows the search results (for example PubMed Best Match), which may already be better than the qrels order "
          "(macro ROC AUC 0.48, i.e. no signal).",
          "- The tfidf_lr_active arm starts from one random include and one random exclude, i.e. it assumes one known "
          "include; it is interactive, so it is not directly comparable to the zero-shot static arms.",
          "- laya reads at most 512 tokens (state + question); long abstracts were truncated (share per topic in "
          "results.json). Its probabilities are rounded to 4 decimals, so some scores tie; ties keep seed order.",
          "- laya's temperature map ships an out-of-range value for 11+-option choice questions (clamped, warning logged); "
          "our questions had 2 (noul) and 9 options, so that bucket was not used.",
          "- Study-design truth is PubMed indexing passed through the repo classifier (pubtypes + MeSH, no title), so "
          "records indexed only as 'Review' count as 'review' even when they are systematic reviews; the 195 "
          "'Journal Article'-only records, which are exactly the population the fallback serves, have no truth and "
          "are excluded from scoring. The 'other' family in truth is mostly Comparative/Validation/Evaluation/Multicenter "
          "pubtypes, a family the heuristic cannot emit.",
          "- `laya.calibrate.fit_one_temperature(pairs)` silently returns the neutral 1.0 when given fewer than "
          "`MIN_BUCKET_N` = 2000 pairs; the temperature here was fitted with `min_n=MIN_TYPE_N` (10), the floor laya "
          "uses for type-level fits, on 504 calibration records (11 includes), which is thin.",
          "- ESearch relevance order changes over time; the exact PMIDs used are in results.json.",
          "- The spot check of unindexed records is the evaluator's reading of titles, not a metric. PMIDs: 41382166, "
          "40312166, 40053437, 34061128, 38504555, 38523539, 38472553, 38561232, 34999964, 34061162, 38677787, 38818914, "
          "34610201, 38992570 (laya: evidence_synthesis); 39322063, 41015373, 38290569, 39322086, 38230783, 38113966, "
          "38702024, 28333705 (laya: trial).",
          "- Latency was measured on a shared cloud VM; the bulk-run per-record times (in results.json) overlapped "
          "with other evaluation jobs and are slightly higher than the clean run.",
          "- The repository changed while this evaluation ran (by another process, not by this evaluation): HEAD moved "
          "from ad15356 to cbbd4fc and study_design.py gained additive code (BASIS_MODEL, with_model_design, "
          "MODEL_FAMILY_DESCRIPTIONS). classify_study_design itself is unchanged: truth and heuristic were computed at "
          "ad15356 and recomputed at cbbd4fc with identical rows (data/design_truth_recheck_head.json).",
          "- `with_model_design` in the repo fills only designs nothing else classified, which is the "
          "`extra_heuristic_then_laya` arm here, and its MODEL_FAMILY_DESCRIPTIONS match the criteria text evaluated "
          "here word for word. In this evaluation the labels that arm adds are right 27% of the time on hidden-indexing "
          "records, and look mostly wrong on genuinely unindexed ones (spot check).",
          ""]
    if serve:
        L += ["## laya-serve wire samples", "",
              "`serve_samples.json` holds one real `POST /v1/systemone` request/response per question type (noul, choice) "
              "and `GET /health` before and after, from `laya-serve` started with "
              f"{', '.join(f'{k}={v}' for k, v in serve.get('server_env', {}).items())}. Note that the noul sample "
              "response reports `truncated: true` and `truncated_questions` for a long abstract, and that over HTTP a choice "
              "answer carries an extra `x_jev_confidence` field that the in-process `Router.predict` result does not. The "
              "HTTP answers were identical to the in-process bulk-run answers for the same records (noul 0.7769 both; "
              "all nine choice probabilities equal).", ""]
    return "\n".join(L)
