# Evidence and reports

Reports describe the revision and scope recorded inside them. A passing local
test suite is not a measured improvement on a public retrieval benchmark.

| Evidence | Start here |
| --- | --- |
| R8 gate 2, third batch and summary (2026-12-26) | [The last twenty tasks on 0.24.0 without mentioning the plugin, and the gate as a whole: all 60 right after blind rulings, 53 with the first keys; data taken from the command in 14 of the last 20, rated 84 of 100, own API calls 83; the deductions and what was done about them (繁中)](noninferiority_gate2c_2026-12-26.md), [data](noninferiority-gate2c-2026/runs.json) |
| R8 gate 2, second batch (2026-12-26) | [Twenty more tasks on 0.23.0 without mentioning the plugin: 19 perfect with the first keys, all 20 after a blind ruling on one cell; data taken from the command in 17, in 11 of them beside own API calls; 26 obstacles found in the transcripts and what was done about them (繁中)](noninferiority_gate2b_2026-12-26.md), [data](noninferiority-gate2b-2026/runs.json) |
| R8 gate 2, first batch (2026-12-25) | [Twenty harder tasks on 0.22.0 without mentioning the plugin: 15 perfect with the first keys, all 20 after a blind ruling on five cells; command used in 16 and rated 85 of 100, own API calls 90; the deductions and what was fixed (繁中)](noninferiority_gate2a_2026-12-25.md), [data](noninferiority-gate2a-2026/runs.json) |
| R8 gate 1 (2026-12-25) | [Twenty new tasks on 0.21.0 without mentioning the plugin: all perfect, tools used in 19; the command rated 84 of 100, own API calls 82, MCP tools 68; the deductions and what was fixed (繁中)](noninferiority_gate1_2026-12-25.md), [data](noninferiority-gate1-2026/runs.json) |
| Tool versus script (2026-12-24) | [Does the `pubmed-search` command return what an independent program gets from the raw APIs? 600 questions in 15 families, the defects found, and a check on fresh questions after the fixes (繁中)](tool_vs_script_2026-12-24.md), [programs and questions](tool-vs-script-2026/README.md) |
| R8 pilot (2026-12-24) | [Does an agent with a shell do as well with the plugin? Ten tasks, nearly all perfect; the command went from 0 to 10 of 10 tasks after the session-start text was cut, and the plugin arm still costs somewhat more (繁中)](noninferiority_pilot_2026-12-24.md), [data](noninferiority-pilot-2026/runs.json) |
| Tool preference (2026-12-24) | [Would an agent that can write scripts choose these tools? Blind ratings on 8 baseline tasks and 10 new ones, with the `pubmed-search` command (繁中)](tool_preference_2026-12-24.md), [data](tool-preference-2026/) |
| Recall completion and R6 (2026-12-23) | [Finding the studies a query missed from the ones already included: replay on 40 published reviews, and R6: Opus with a shell, alone vs with this server. No measurable gain in R6. Also corrects the baseline of R1 to R5 (繁中)](recall_completion_2026-12-23.md), [results and protocol](recall-completion-2026/) |
| Second look at exclusions (2026-12-22) | [Can the server point to included studies that a screening agent wrongly excluded? Replay of 11 real Opus screening runs (繁中)](second_look_2026-12-22.md), [data](second-look-2026/results.json) |
| Beyond-context screening R5 (2026-12-18) | [Stopping rules for prioritized screening replayed on 12 CLEF TAR reviews, and R5: Opus alone vs Opus with this server on a 2,074-record screening, unprompted tool adoption after task-led descriptions, and the re-measured friction log (繁中)](beyond_context_r5_2026-12-18.md), [results](r5-2026/), [friction log](../../memory-bank/frictionLog.md) |
| Research-gap candidates R4 (2026-12-09) | [Were the research-gap candidates of a 2015 or 2018 chronicle bridged or rebuilt within seven years, compared with lines and pairs not chosen? Pre-registered retrospective evaluation on seven topics plus an exploratory set of declining fields (繁中)](research_gaps_r4_2026-12-09.md), [results](research-gaps-2026/), [design](../design/RESEARCH_GAPS.md) |
| Local deciders and R3 (2026-12-09) | [Screening order learned from the ledger's own decisions, a local study-design classifier, decider policies, and R3: Opus alone vs Opus with this server on research history and full-set screening (繁中)](local_deciders_and_r3_2026-12-09.md), [results](local-deciders-2026/), [design §4a](../design/QUERY_BROKER_AND_DECISIONS.md) |
| Decision model difference (2026-12-09) | [Does an optional laya decision model change screening order or study-design labels, and is it better than no model? Offline CLEF TAR and PubMed-indexed measurement (繁中)](decision_model_difference_2026-12-09.md), [results](decision-model-2026/), [design](../design/QUERY_BROKER_AND_DECISIONS.md) |
| Chronicle knowledge-flow spike (2026-12-03) | [Full-population citation structure for two topics: main path, roots the query missed, citation communities, debate edges (繁中)](chronicle_knowledge_flow_spike_2026-12-03.md), [design proposal](../design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md) |
| Local MeSH vocabulary (2026-12-01) | [Parity with NCBI on 110 review topics, ATM agreement and latency (繁中)](mesh-vocabulary-2026/README.md), [corpus](mesh-vocabulary-2026/corpus.json), [evaluation](mesh-vocabulary-2026/evaluation.json) |
| Search latency, session cost and description ablation (2026-12-01) | [Performance round: cold live search 9.6 s to 2.6 s, PubTator3 and cooldown fixes, harness runner (繁中)](performance_round_2026-12-01.md), [offline before](unified_search_latency_2026-12-01_before.json), [after](unified_search_latency_2026-12-01_after.json) |
| Claude Code harness R1 (Haiku/Sonnet/Opus 5.5, native vs plugin) | [2026-12-01 R1: recall, batch, grounded evidence table and resume suites (in progress)](claude_code_harness_r1_2026-12-01.md) |
| Claude Code harness pilot (Haiku 5.5, native vs MCP) | [2026-11-25 pilot: equal quality, 58% fewer tool calls, error-semantics and under-delivery findings](claude_code_harness_pilot_2026-11-25.md), [evaluation plan](../design/AGENT_HARNESS_EVAL.md) |
| Hybrid search retrieval pilot (PubMed vs default vs channel fusion) | [2026-11-26 pilot: no recall gain from hybrid; default expansion about 4x PubMed on plain-language questions](hybrid_search_pilot_2026-11-26.md) |
| Blinded MeSH decisions, four completed reviews | [Frozen protocol, observed rankings, screening cost and offline replay](mesh-preflight-2017/README.md) |
| v0.10.0 capability and documentation inventory | [Registry families and limits](../README.md#capability-inventory), [Markdown ownership and sources](markdown-catalog.csv) |
| v0.8.0 renovation review, round 1 | [Chronicle branch experiment, reusable search strategies, service sizing and publication decisions (繁中)](renovation_review_2026-11-20.md) |
| Chronicle renovation, round 2 | [Recording newly recognized historical connections and finding evidence beyond abstracts (繁中)](chronicle_evidence_review_2026-11-20.md) |
| Chronicle renovation, round 3 | [Historical method, research forks and a three-paper cochlear implant case (繁中)](chronicle_historical_method_2026-11-20.md) |
| Test and CI renovation | [v0.7.7 phased review](release_v077_2026-10-01.md), [64 removals](test_renovation_removals_v077.json), [baseline and detector evidence](test_renovation_v077_2026-10-01.json) |
| Bounded background fulltext | [assessment and implementation](../design/FULLTEXT_PREFETCH.md), [offline wait/call comparison](fulltext_prefetch_2026-10-01.json) |
| Repository classification and manuscript overhaul | [2026-09-21 report](repository_publication_overhaul_2026-09-21.md), [publication workspace](../publication/README.md) |
| Current scheduling, provider safety and document organization | [2026-09-18 report](search_execution_2026-09-18.md), [before](search_execution_2026-09-18_before.json), [after](search_execution_2026-09-18_after.json) |
| Complete core semantic review | [ten-phase review](core_review_2026-09-15.md), [per-definition ledger](code_review_ledger.json) |
| Maintenance and renovation history | [maintenance audit](maintenance_audit_2026-09-15.md), [renovation plan](renovation_plan_2026-09-15.md) |
| Agent input contract and automatic correction | [v0.7.5 release review](release_v075_2026-10-01.md), [five-phase contract](../design/AGENT_INPUT_CONTRACT.md) |
| Fulltext integration release | [v0.7.6 review](release_v076_2026-10-01.md), [updated offline comparison](fulltext_prefetch_v076_2026-10-01.json) |
| Release follow-up | [v0.7.4 safety review](release_v074_2026-09-18.md) |
| Released artifact verification | [v0.7.7 publication](release_v077_2026-10-01.json), [v0.7.6 publication](release_v076_2026-10-01.json), [v0.7.5 publication](release_v075_2026-10-01.json), [v0.7.4 history](release_v074_2026-09-18.json), [v0.7.3 history](release_v073_2026-09-15.json) |
| Research Chronicle evaluation | [remimazolam evaluation](research_chronicle_remimazolam_evaluation_report.md) |

Retain dated reports and machine-readable evidence at their original paths.
New findings belong in a new dated report linked from this index; do not replace
old scores, release evidence or review counts with later measurements.
