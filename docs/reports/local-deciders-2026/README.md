# Local deciders and R3: data

Machine-readable results behind the
[local deciders and R3 report (繁中)](../local_deciders_and_r3_2026-12-09.md).

| File | Content |
| --- | --- |
| `replay_local_deciders_content_b15.json` | `evidence_ledger` screening replayed with the shipped `rank_screening` on 7 CLEF TAR 2017 topics, batches of 15, content-level decisions revealed: insertion, lexical only, learned only, lexical -> learned (default), lexical+model -> learned |
| `replay_local_deciders_abstract_b15.json` | The same with abstract-level decisions revealed (what a screener decides); WSS@95 against content-level includes |
| `replay_local_deciders_content_b50.json` | The same with batches of 50 |
| `learned_design.json` | Local study-design classifier: accuracy by margin threshold within a topic (five-fold) and across topics, by training size, and fills on records PubMed has not given a design |
| `r3/` | R3 harness runs (S10 research history, S11 full-set screening), Opus with native tools (A) and with this server and its skills (P): per-run scores, tool calls, tokens and cost |
| `scripts/` | `replay_local_deciders.py`, `eval_learned_design.py`; `bash scripts/run_all.sh <work dir>` reruns them |

The screening and design inputs are the 0.16.0 work directory
(`docs/reports/decision-model-2026/scripts/run_all.sh`): CLEF TAR candidates
with PubMed abstracts, recorded laya answers, and 900 PubMed records with their
publication types. The scripts run in the repository environment and use the
server's own deciders (`pubmed_search.application.deciders`), so a change to
those modules shows up as a change in these numbers.

The R3 runs come from `scripts/benchmark_claude_code_harness.py --tasks S10,S11`;
they cost money and call the Claude API, PubMed and iCite.

Retain these files unchanged; a new measurement belongs in a new dated report.
