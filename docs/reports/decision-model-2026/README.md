# Decision model difference: data

Machine-readable results behind the
[decision model difference report (繁中)](../decision_model_difference_2026-12-09.md).

| File | Content |
| --- | --- |
| `results_design.json` | Study-design arms on 705 PubMed-indexed records: accuracy, macro-F1, coverage, confusion, per topic |
| `design_heuristic_abstain_curve.json` | Zero-shot answers on the 373 records the text patterns leave unlabelled, by confidence threshold |
| `ledger_policy_replay_p1_include.json` | Replay of `evidence_ledger` `next_batch` ordering with recorded scores, by batch size and scoring window |
| `serve_samples.json` | Recorded laya-serve requests and responses (`/health`, `noul`, `choice`) |

Retain these files unchanged; a new measurement belongs in a new dated report.
