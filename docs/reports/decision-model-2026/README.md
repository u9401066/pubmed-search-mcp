# Decision model difference: data

Machine-readable results behind the
[decision model difference report (繁中)](../decision_model_difference_2026-12-09.md).

| File | Content |
| --- | --- |
| `results_design.json` | Study-design arms on 705 PubMed-indexed records: accuracy, macro-F1, coverage, confusion, per topic |
| `design_heuristic_abstain_curve.json` | Zero-shot answers on the 373 records the text patterns leave unlabelled, by confidence threshold |
| `ledger_policy_replay_p1_include.json` | Replay of `evidence_ledger` `next_batch` ordering with recorded scores, by batch size and scoring window |
| `results_screening.json` | Screening arms on 7 CLEF 2017 TAR topics: macro and per-topic metrics, paired comparisons, calibration, temperatures |
| `ledger_policy_replay_p2_relevant_study.json` | The same replay with the second question phrasing |
| `latency.json` | Load time, memory and per-record latency of laya on a 4-vCPU CPU |
| `serve_samples.json` | Recorded laya-serve requests and responses (`/health`, `noul`, `choice`) |
| `scripts/` | Fetch, inference, evaluation and replay scripts; `bash scripts/run_all.sh <work dir>` reruns everything |

The scripts need their own environment with laya, torch (CPU), scikit-learn
and rank-bm25; they are not dependencies of this package. Data fetching uses
NCBI E-utilities at no more than 3 requests per second and sends an email
address only if `NCBI_EMAIL` is already set.

Retain these files unchanged; a new measurement belongs in a new dated report.
