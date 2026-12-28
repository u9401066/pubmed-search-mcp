# Claim-to-evidence map

Reviewed December 24, 2026. This map separates measured observations from
implementation descriptions and proposed work. The [machine manifest](evidence.json)
pins the evidence files; the [builder](../../scripts/build_publication.py) verifies
those bytes, then generates the tables, the figure and the main numbers in the text.

| Manuscript claim | Evidence and scope | Limits |
| --- | --- | --- |
| The gain and cost of the plugin depend on the model (R1) | [R1 report](../reports/claude_code_harness_r1_2026-12-01.md), result table, arms A and P; five tasks, three models, ten runs per cell | Published as rounded means and intervals; transcripts are not in the repository. Interval half-widths are combined in quadrature. No multiplicity correction. Five of ten native Haiku S2a runs reached the source review |
| Opus gained on the 2,074-record screen when guided (R5) | [Report](../reports/beyond_context_r5_2026-12-18.md), [summary](../reports/r5-2026/data/harness/summary.json), [runs](../reports/r5-2026/data/harness/runs.jsonl) | One topic; three runs per arm (two unguided); 2.6 times the cost; no arm had a shell, and the gain did not reappear with one (next row) |
| With a shell in every arm, guided use on the same screen is not detectably better: F2 +0.031 (-0.026 to 0.088) | [Report](../reports/screening_shell_2026-12-28.md), [protocol](../reports/screening-shell-2026/protocol.md), [runs](../reports/screening-shell-2026/runs.json) | Numbers copied from the report. One topic, three runs per arm, v0.26.0; other model version than R5 |
| No measurable gain once every arm had a shell (R6) | [Report](../reports/recall_completion_2026-12-23.md), [runs](../reports/recall-completion-2026/data/r6_runs.json), [protocol](../reports/recall-completion-2026/r6-protocol.md) | Six reviews, one complete pass of two planned; only large effects would show. "Shown" means the PMID appeared in tool output, not that the agent read the record |
| Agents with a shell chose the shell command first (blind ratings) | [Report](../reports/tool_preference_2026-12-24.md), [baseline](../reports/tool-preference-2026/data/baseline.json), [re-test](../reports/tool-preference-2026/data/retest.json) | Preference, not outcome. One evaluator per task, same model family as the developers' agents; servers called through a wrapper; some reported problems were fixed after the re-test and not measured again |
| Unprompted use of the command rose from 0 to 10 of 10 tasks when the session-start text was shortened | [Pilot report](../reports/noninferiority_pilot_2026-12-24.md), [first run](../reports/noninferiority-pilot-2026/runs.json) | Numbers copied from the report. One run per task and arm, the same ten tasks twice, nearly all scored perfect |
| Unprompted use in 19 of 20 new tasks, all scored perfect (gate 1) | [Gate-1 report](../reports/noninferiority_gate1_2026-12-25.md), [runs](../reports/noninferiority-gate1-2026/runs.json), [ratings](../reports/noninferiority-gate1-2026/satisfaction.json) | Numbers copied from the report. One run per task, no control arm; ratings by the same model family, five ratings for the MCP tools |
| Unprompted use in 16 of 20 harder tasks; 15 perfect with the first keys, 20 after a blind ruling on five cells (gate 2, first batch) | [Report](../reports/noninferiority_gate2a_2026-12-25.md), [runs](../reports/noninferiority-gate2a-2026/runs.json), [ratings](../reports/noninferiority-gate2a-2026/satisfaction.json), [rulings](../reports/noninferiority-gate2a-2026/disputes.json) | Numbers copied from the report. One run per task, no control arm; only disputed cells were examined again; ratings by the same model family |
| Data taken from the command unprompted in 17 of 20 further tasks, in 11 of them beside own API calls; 19 perfect with the first keys, 20 after a blind ruling on one cell; 26 verified obstacles (gate 2, second batch) | [Report](../reports/noninferiority_gate2b_2026-12-26.md), [runs](../reports/noninferiority-gate2b-2026/runs.json), [ruling](../reports/noninferiority-gate2b-2026/disputes.json) | Numbers copied from the report. One run per task, no control arm, no ratings; use counted by reading the transcripts |
| Data taken from the command unprompted in 14 of the last 20 tasks, command rated 84 (16 ratings), own API calls 83 (39 ratings); 19 perfect with the first keys, 20 after a blind ruling; no wrong answer in 60 tasks after rulings (gate 2, third batch) | [Report](../reports/noninferiority_gate2c_2026-12-26.md), [runs](../reports/noninferiority-gate2c-2026/runs.json), [ratings](../reports/noninferiority-gate2c-2026/satisfaction.json), [ruling](../reports/noninferiority-gate2c-2026/disputes.json) | Numbers copied from the report. One run per task, no control arm; ratings by the same model family |
| Not worse with the plugin in 39 tasks run in both arms: difference 0.002 (-0.003 to 0.006) after a blind ruling on 23 cells; cost ratio 0.915, 0.904 where the tools were not used; time ratio 0.839; command rated 85 (11 ratings) | [Report](../reports/noninferiority_duel_2026-12-27.md), [runs](../reports/noninferiority-duel-2026/runs.json), [ratings](../reports/noninferiority-duel-2026/satisfaction.json), [ruling](../reports/noninferiority-duel-2026/disputes.json) | Numbers recomputed from the runs. One run per task and arm; one of 40 tasks not run; use counted by reading the transcripts, not randomized; tasks, keys, agents and judges from the same model family |
| Recall completion recovers missed studies in a replay | [Results](../reports/recall-completion-2026/results.json) | Assumes the review's own decisions and one unrevised query; SYNERGY gains are concentrated in three reviews |
| R1 to R5 had no shell in any arm, and skills could not be opened | [R6 report](../reports/recall_completion_2026-12-23.md), checked in 51 retained R3 and R5 transcripts | R1 transcripts were not retained; its arm definition lists the tools |
| No detectable difference on S10 and S11 (R3) | [Report](../reports/local_deciders_and_r3_2026-12-09.md), [summary](../reports/local-deciders-2026/r3/summary.json) | Both tasks fit in Opus's context |
| Checked histories had no wrong links | Same R3 records | The check and the grader both read iCite |
| Task-led descriptions raised unguided chronicle use from 0/5 to 5/5 | R3 and R5 records | One task; other changes shipped in the same release |
| Learned order and stopping rules reduce screening | [Order](../reports/local-deciders-2026/replay_local_deciders_content_b15.json), [stopping](../reports/r5-2026/data/stopping_b25.json) | Replays with reviewers' decisions; diagnostic-accuracy reviews only |
| Unbridged pairs are usually bridged later | [R4 report](../reports/research_gaps_r4_2026-12-09.md), [summary](../reports/research-gaps-2026/r4/summary.json) | 17 candidates in seven topics; measures convergence, not importance |
| Doubtful exclusions can be ranked | [Report](../reports/second_look_2026-12-22.md), [results](../reports/second-look-2026/results.json) | Three distinct missed studies; whether an agent would change its decision is untested; not released |
| Refuted hypotheses | R1 (notice, team coordination), R5 (round trips), [decision-model report](../reports/decision_model_difference_2026-12-09.md) (untrained model) | R2 team runs: one or two per arm |
| Lexical ranking and scheduling (appendix) | [Lexical JSON](../reports/academic_retrieval_benchmark_2026-09-09.json); scheduling [before](../reports/search_execution_2026-09-18_before.json), [after](../reports/search_execution_2026-09-18_after.json) | Components of earlier revisions; no agent, no live latency |
| 46 tools / 16 registry categories; host and service separation | [Registry](../../src/pubmed_search/presentation/mcp_server/tool_registry.py), [architecture](../../ARCHITECTURE.md) | An implemented interface, not evidence that more tools help |
| Table 1 (limits a better model does not remove) | Argument from design; R1 and R5 test scale, state and verifiability in part | Freshness, completeness and access were not measured against native tools |
| Table 6 (directions) | Proposed work | Not executed |

Numbers in the prose that no pinned JSON holds (for example 6.4 wrong links per
run, 33–39% screened, 27% accuracy) were copied from the dated reports above and
need a manual check when those reports change.

## Revision identity

R1 pins its server commits in the report. R3 ran on 0.17.0, R4 on 0.18.0, R5 on
0.19.0, and R6 and the blind ratings on 0.20.0, each before release. The pilot ran on the released 0.20.0 and on 0.21.0 before release; gate 1 ran on the released 0.21.0 and the first batch of gate 2 on the released 0.22.0; the second batch ran on the released 0.23.0 and the third on the released 0.24.0. The comparison of two arms ran on the released 0.25.0. The lexical report's baseline commit starts `dbcf0c8`, and the
scheduling reports contain executor and script hashes. On December 22, 2026 the
model label in the R3 files was shortened to the family name before they were
pinned; no measurement changed.

## Claims removed from earlier drafts

- "Novel" BM25+/RRF/MMR algorithms: replaced with attribution to original work.
- An established research-maturity score, clinical evidence grade or scientific
  disruption detector: not supported by the available validation.
- Live API throughput or a guarantee against throttling: not tested by synthetic
  timing fixtures.
- Bibliography verification as proof of claim support: these are separate tasks.
- The three-question agent pilot and the v0.7.4 release receipt (September 2026
  version): superseded by R1 to R5. Their reports stay in `docs/reports/`.

The January 2026 sources are retained [as historical originals](../archive/publication/README.md).
Hash checking establishes input identity, not correctness of an experimental
design. Human scientific review remains necessary before submission.
