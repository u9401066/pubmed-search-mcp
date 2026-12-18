# R5: data

Machine-readable results behind the
[R5 beyond-context report (繁中)](../beyond_context_r5_2026-12-18.md).

| File | Content |
| --- | --- |
| `data/stopping_b25.json` | Stopping rules replayed on 12 CLEF TAR 2017 topics (64 to 5,220 records): batches of 25 ranked by the shipped `rank_screening`, abstract-level reviewer decisions revealed. Per topic and rule: records screened, fraction and recall of the final includes when the rule first held, and the oracle stop at 95% recall |
| `data/harness/runs.jsonl` | One graded harness run per line (S12 large-set screening A, P, P-guided; S11 P-guided; S10 P): scores, tool calls, tokens, time and cost; no transcripts. Model names are replaced by the family name |
| `data/harness/summary.json` | `scripts/analyze_claude_code_harness.py` over the same runs: per-cell means with 95% intervals, differences between arms, and the friction trace |
| `scripts/` | `fetch_large_topics.py` (titles and abstracts of the five large topics from PubMed), `replay_stopping.py`; `bash scripts/run_all.sh <work dir>` reruns the replay |

The replay reuses the 0.16.0 work directory
(`docs/reports/decision-model-2026/scripts/run_all.sh`) for the seven
evaluation topics and adds five large topics. It runs in the repository
environment and uses the server's own deciders and stopping rules
(`pubmed_search.application.deciders`), so a change to those modules shows up
as a change in these numbers.

The harness runs come from `scripts/benchmark_claude_code_harness.py` (16 runs,
$39.74) and were collected with
`docs/reports/local-deciders-2026/scripts/collect_r3.py`; they cost money and
call the Claude API, PubMed and iCite.

Retain these files unchanged; a new measurement belongs in a new dated report.
