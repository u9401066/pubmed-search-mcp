# Active Context

## Release record — v0.27.0 (2026-12-29)

Each part had an author, a reviewer with other records, and a repair; every
review found real errors. Where NCBI and Europe PMC hold the same article their
XML differs: formulas, keywords, book editors. The service catalog test found an
unregistered module at the first merge after it was written. Plugins up to
0.26.1 never started the MCP server in Claude Code, so earlier findings on
unprompted use there concern the command and the skills only.

## Working record — R9 large screening with a shell (2026-12-28)

The R5 advantage was not detectable for an agent with a shell: guided F2 +0.031 (-0.026
to +0.088), 3 runs per arm, $22.84. That agent keeps the records in files, so
they need not fit its context. No score gain has been measured for Opus with a
shell in R6, R8 or R9; every measured gain is from agents without one (R1, R5).
Next candidates: hosts without a shell and smaller models, with the user's
approval of the cost. Evidence: `docs/reports/screening_shell_2026-12-28.md`.

## Release record — v0.26.0 two arms (2026-12-27)

With and without the plugin, 39 tasks come out the same (0.9995 and 0.9978). A
saving needs a check against the tasks that did not use the tool: they were as
much cheaper, so the 8.5% is not ours. The writer and the verifier of a key can
share an error (a wrong date field), so disputed cells go to blind judges. The
rating stays at 84-85. Next needs tasks at which an agent alone clearly fails, and
the user's approval of the cost. Evidence:
`docs/reports/noninferiority_duel_2026-12-27.md`.

## Release record — v0.25.0 gate-2 last batch (2026-12-26)

The command stays at 84-85 although every release fixed what was found: each new
batch meets other gaps. Right answers no longer separate the arms (nearly
all are right, also without our tools), so the next step compares cost and time with a control
arm. An identifier from one source is a claim, not a fact: Europe PMC gave 38 of
67 older papers the DOI of another article. A repair needs a reviewer who
chooses other records than the author. Evidence:
`docs/reports/noninferiority_gate2c_2026-12-26.md`.

## Release record — v0.24.0 gate-2 second batch (2026-12-26)

Read transcripts, not only ratings: the agent never complains about a missing
column, it writes its own API call. Count use only when data came from the
command. A second review of a repair is needed when the repair changes how text
is read: reading `2015;350(g7594)` as an issue passed the first review and broke
every journal that cites a page in brackets. Evidence:
`docs/reports/noninferiority_gate2b_2026-12-26.md`.

## Release record — v0.23.0 gate-2 first batch (2026-12-25)

Twenty harder tasks on 0.22.0 were all right after two blind judges settled five
cells: three answer keys were wrong, so a miss is first a question about the
key. Rules that came out of the repairs: do not infer structure from spacing or
wording (parents of table rows, versions of tables, author names); quote what
the source shows and say no more; a search must still match what people type
after text is annotated (`BRAFV600E`); a weak agreement (online year, missing
subtitle) counts only when no other record fits. Evidence:
`docs/reports/noninferiority_gate2a_2026-12-25.md`.

## Release record — v0.22.0 gate-1 deductions (2026-12-25)

R8 gate 1 (20 new tasks on 0.21.0) was perfect; its survey gave the fixes. Rules
that came out of the repairs: compare every parser change row by row with the
released version, because two regressions passed the authors' own tests; a rule
that guesses (chapter or article, protocol or report) may lower a claim but not
replace what PubMed confirms; a reading that was not made is named, never shown
as "none". Gate tasks are spent: the next gate needs new, harder ones. Evidence:
`docs/reports/noninferiority_gate1_2026-12-25.md`.

## Release record — v0.21.0 unprompted use and corrections (2026-12-24)

`presentation/mcp_server/instructions.py` holds the text clients resend with
every request (limit 1,900 characters, tested); the long guide is the resource
`pubmed://guide`. Benchmark tasks that produced a fix are spent: measure again
on new ones. Evidence: `docs/reports/noninferiority_pilot_2026-12-24.md` (pilot
and satisfaction) and `docs/reports/tool_vs_script_2026-12-24.md` (600 probes).

## Release record — v0.20.0 shell command (2026-12-24)

`presentation/cli/` is a thin argparse layer over the application services the
MCP tools use; it never imports the MCP server and writes no tenant state.
Shared pieces moved to `application/records.py` (record rows, iCite counts,
citation order) and `application/search/complete_set.py` (sets above 9,999).
Design: `docs/design/SHELL_COMMAND.md`. Evidence:
`docs/reports/tool_preference_2026-12-24.md` (preference) and
`docs/reports/recall_completion_2026-12-23.md` (R6, no measurable gain).

## Release record — v0.19.1 provider format corrections (2026-12-24)

Audit of nine provider groups against live responses: 116 findings, 114
confirmed, fixed in two waves with adversarial review on live data. Rules that
came out of it: a value that is not a PMCID is no identity; source record
numbers never veto a DOI/PMID merge; PubMed is the citation authority in
`UnifiedArticle.merge_from`; when a parser cannot tell, it returns nothing
instead of a guess. `tests/test_provider_contracts_live.py` runs weekly in
`provider-contracts.yml` (offline tests skip it).

## Current focus — capability amplifier framing (2026-12-22)

Manuscript `docs/publication/main.tex` rewritten for v0.19.0 (amplifier thesis;
R1, R3, R4, R5, replays, refuted hypotheses). `scripts/build_publication.py`
parses the pinned R1 report table and generates the figure (pgfplots), tables
and prose macros; Tectonic from conda-forge compiles it in cloud containers.
Second-look probe: `docs/reports/second_look_2026-12-22.md`. Next work, in
order, is the table at the top of `ROADMAP.md`; R6 (title-only first pass,
fresh-context batches) is first and has not started.

## Release record — v0.19.0 Stopping rules, structure review, R5 (2026-12-18)

`application/deciders/stopping.py`: `stop_signal(decisions, candidates)` over
first-decision order (`LedgerState.screening_sequence()`): `budget` (>=75%
screened, or knee slope ratio >=6 with >=10*N/includes screened) and
`consecutive_excludes` (100 after an include); version `screening-stop/1`.
Ledger `next_batch` adds `stopping` only when prioritized. Tool
`evidence_ledger`: `record.next_limit` (1-50) returns the next batch after a
clean record; `_pmid_list` accepts PMID text (`[\s,;]+`). Tool descriptions
and `SERVER_INSTRUCTIONS` lead with tasks. Structure review (three agents):
`shared/locking.py` (`InterprocessLock`, `LockGroup`), session reload under
lock with a 15-minute search-run lease, pipeline scope `.lock`;
`PublicRequestError` (shared/exceptions) shown verbatim by tools and raised by
the pipeline executor's validation; `resolve_pmid_selection`; budgeted
discovery/citation/pipeline JSON; iCite reference fallback; typed
`SourceBrokerPort`; pipeline search only through source runners;
`pipeline_config_errors`; `PUBMED_SCOPE_FILTERS`; copy-on-write step results.
Harness: `ScreeningTopic` (S11 CD010542, S12 CD007431 2,074 candidates),
friction trace in the analyzer, `memory-bank/frictionLog.md` (F1-F7).
R5 report `docs/reports/beyond_context_r5_2026-12-18.md`, data
`docs/reports/r5-2026/`. Releases tag and publish on merge (`release-tag.yml`).

## Release record — v0.18.0 Research-gap candidates and seed expansion (2026-12-09)

`application/chronicle/seeds.py`: `expand_seeds` reads seeds' iCite links,
the references of up to 600 newest citers (co-citation) and the cited_by of
up to 400 seed references with <=1,000 citations (coupling), +1 per direct
link, keeps score >=2, top `seed_limit` (300, max 500). Service `build(...,
seed_pmids, seed_limit)`: mode `seeds`, no `as_of_year`, id from
`seeds:<sorted>`, `metadata.seed_expansion`. `application/chronicle/gaps.py`:
`line_pairs` (title TF-IDF minus topic terms >=30% and stopwords; cosine;
`cross_lift`), `is_unbridged` (sim >=0.2, lift <=0.25), `line_activity` /
`is_stalled` (6-year prior vs 3-year window, expected >=3, <=25%, >=3
citers), `stated_gap_sentences` (gap cues; further/future calls need a need
word and no preceding no/not), `gap_section` with `EVALUATION` from R4.
Claims `never_cocited` (iCite cited_by intersection by year) and
`no_study_before` (PubMed count of topic AND terms [design] by year; topic
chronicles only). `domain/value_objects/publication_types.py` holds the
secondary types shared by chronicle and ledger. R4 script and data in
`docs/reports/research-gaps-2026/`.

## Release record — v0.17.0 Local deciders, decision policies, R3 (2026-12-09)

`application/deciders/`: `text_models.py` (numpy-only tokenize, BM25, CSR
TF-IDF uni+bigrams, balanced logistic regression by Nesterov GD, mean rank),
`screening.py` (`rank_screening`: priors = BM25 vs ledger question [+ model
scores] fused by mean rank until >=1 include and >=1 exclude, then the learner
alone; `ScreeningDeciders` from `PUBMED_SCREENING_DECIDERS`, default
`lexical,learned`), `study_design.py` (`predict_designs`: one-vs-rest LR per
family >=5 records, >=100 training records, margin >=0.3; numpy imported
lazily so chronicle imports with `python -S`), `policies.py` (declared
policies, `effective_policies`, resource `pubmed://decisions/policies`).
Ledger `next_batch`: `_screening_priority` -> `_ScreeningOrder`; up to 4,000
open ranked, 4,000 decided trained; `priority_rank`, `prioritized_by`
(policy, basis, deciders, labels); model not asked once the learner ranks;
`decision.policy_applied` event per order (head 50 + sha256). Chronicle: knowledge
flow first (returns population PMIDs), then `_with_learned_study_designs`
(timeline indexed events + newest 300 population records via
`design_records.fetch_details`), then the model; label `[learned]`, basis
`local_classifier`, revision metadata `design_classifier`. Measured (report
`docs/reports/local_deciders_and_r3_2026-12-09.md`): CLEF replay WSS@95
insertion -0.002, default 0.647 (59% of includes in first 10%), with laya prior
0.693; design in-topic 30% filled at 96.4%, across topics 14.7% at 96.4%.
R3 tasks S10/S11 in `scripts/benchmark_claude_code_harness.py`.

## Release record — v0.16.0 Decision points, one source catalog, measured decision model (2026-12-09)

`application/unified/decisions.py`: `PlanDecision(point, value, decided_by,
basis, override)` on `UnifiedSearchPlan.decisions` (sources, year_range,
semantic_enhancement, deep_search, broadening, mesh_correction, ranking,
channel_weights); kept in the search-run journal and artifact query strategy.
`unified_search(dry_run=true)` -> `UnifiedSearchUseCase.plan` ->
`unified_plan_preview.py` (no source searched; journal `complete_dry_run`).
`application/decision_model.py` (`DecisionModelPort`, `NullDecisionModel`,
`ask_decision_model` records `decision.model_answered` events, reused by
`recorded_probabilities`) + `infrastructure/decision_model.py`
(`LayaDecisionModel`, `/v1/systemone/batch`, loopback only unless
ALLOW_REMOTE). Points: `screening_priority` (ledger `next_batch`, window
`max(64, 4*limit)`, `model_priority.score`, order only) default when URL set;
`study_design` opt-in, threshold 0.9 (`[model]`, only unclassified records).
Pipeline search steps use `source_runners` (same canonical runners; PubMed
runner forwards only set filters). `library` source
(`application/search/library_search.py`, registry tier `tenant`, bound per
tenant via `UnifiedSourceBroker(internal_search_functions=...)`, opt-in, not in
pipelines). Measured (report `docs/reports/decision_model_difference_2026-12-09.md`):
screening WSS@95 seed −0.002, BM25 0.332, laya p1 0.339, TF-IDF LR from
decisions 0.673; design on heuristic-abstain subset 27% (63% at ≥0.9).
Next: learn screening order from ledger decisions; harness-measure dry_run
amendments; local study-design classifier; more internal sources.

## Release record — v0.15.0 Chronicle branches, claim checks, event log (2026-12-08)

`application/chronicle/flow_branches.py`: deterministic Louvain (resolution 1.0,
ties by (year, PMID)) on the undirected direct-citation graph, communities split
into connected components; `min_papers = max(5, ceil(1% linked))`, ≤12 items,
id `flow-<hub pmid>`, `cohesion_lift` vs configuration model, 2 hubs,
`attachment` (main-path paper members cite most), `main_path_thread`,
`entry_papers`; server never names lines. Structure schema
`chronicle-knowledge-flow/v2`; projector adds `lexical_alignment`
(aligned ≥0.6 / spread / too_few_linked_papers); `diff.structure.branches`.
`claims.py` + `read_research_chronicle` `check` (≤25 claims; precedes,
builds_on, on_main_path, root, published_by, earliest_in_population; verdicts
supported/contradicted/not_supported/unverifiable; `after_cut`). Tenant event
log: domain `domain_events.py`, port `application/event_log.py`, adapter
`infrastructure/event_log.py` (`events.sqlite`, WAL, BEGIN IMMEDIATE,
dedupe_key, json_each read). Producers: chronicle build (revision + structure
retractions), ledger `check` (notable integrity). Consumers: chronicle `load`
`integrity_learned_elsewhere` (when before/after), ledger `summary`
`integrity_events`. `tests/test_architecture_layers.py` enforces layers and the
chronicle↔ledger boundary; 2 type-only ALLOWED exceptions (LiteratureSearcher
in timeline_builder and reference_verification). Live remimazolam: 1,572
papers, 9 branches, 1,480/1,482 assigned, dev line flow-22190555 holds the
first 7 main-path papers. Design: `docs/design/INTERNAL_EVENT_LOG.md`, first
principles §12. Next: phase C, namer/adjudicator roles and R3, scheduled
rebuild consumer, ports for the 2 exceptions. Release status: v0.13.0–v0.15.0
not tagged; PyPI has 0.12.0.

## Release record — v0.14.0 Chronicle knowledge flow and time (2026-12-04)

Chronicle builds compute `metadata.knowledge_flow` on the topic's whole PubMed
set (`application/chronicle/citation_source.py` → ESearch population and three
`[pt]` flag queries, iCite references; `knowledge_flow.py` pure functions:
DAG with backward edges dropped and same-year cycles broken by (year, PMID),
exact SPC main paths for all literature and primary studies, key routes, roots,
front by reference-set Jaccard, iCite triangle trajectory, retracted
`flow_share`, provisional tail inside the last two years). `output="structure"`
projects it with transaction time and entry links. `as_of_year` is valid time
(separate chronicle id, `scope_key="as_of:T"`, entries not citation-ranked);
`load` + `recorded_on` is transaction time; `diff.structure` and
`compare.main_paths` compare paths. Spatial index deferred (SQLite RTREE and
GEOPOLY available) until the triggers in
`docs/design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md` §4. Fixtures:
`tests/fixtures/chronicle_knowledge_flow/*.json.gz`. Next: phase B lines
(citation communities named by MeSH), phase C debate edges, R3 tasks.
Release status: neither v0.13.0 nor v0.14.0 is tagged; PyPI has 0.12.0.

## R1/R2 harness and the evidence hub (2026-12-01, same v0.13.0 release)

R1 (560 Claude Code runs, Haiku/Sonnet/Opus, 5 tasks, arms A/P and three
re-tested builds; report `docs/reports/claude_code_harness_r1_2026-12-01.md`):
the plugin lifts Haiku to large-model quality (S8 0.47→1.00, S9 0.52→0.99) at
lower cost; Sonnet/Opus score the same and paid 1.3–9× more because plugin
responses stay in context while WebFetch returns summaries. Shipped from it:
response budget (`PUBMED_RESPONSE_BUDGET_CHARS`), `options="all"` (Opus adopts
it, Sonnet 1/20), lean scans for >20 records (`options="list"`/`"summary"`),
`fetch_article_details(fields=...)` (Sonnet S7 $0.29→$0.05, S8 cheaper than
native), `evidence_check` (45th tool; shared `domain.services.quote_grounding`
with the graders, inline-markup bias fixed, `--regrade S8`), `evidence_ledger`
(46th tool; leases, idempotent submissions, write-time quote checks,
conflicts, closure, purpose recipes, `unified_search options="purpose:*"`),
shared PubMed record cache with coalescing (`PUBMED_RECORD_CACHE`). R2
(`scripts/benchmark_r2_hub.py`, n=1–2): native teams split screening through
files as well as the ledger at half the cost; purpose searches unused; cache
removes repeat upstream calls. Open: provenance/diagnostics opt-in for ≤20-record
responses (S9 cost), complete-set strategy for Sonnet, larger multi-team R2.

## Release record — v0.13.0 local MeSH vocabulary and search latency (2026-12-01)

MeSH lookups, MeSH correction and query-concept mapping now run against a local,
versioned NLM MeSH store (`infrastructure/mesh`: XML parser, SQLite store with
content-hash incremental updates, installation with atomic `current.json` and
the previous version kept, conditional-request updater, background maintenance,
`pubmed-search-mcp-mesh` CLI). `PUBMED_MESH_RESOLVER` = hybrid (default) / local /
network. Acceptance is NCBI's: a record must hold one of the phrase's searched
surface forms (the key index alone matched "multi-PLE" for "multiple"). Parity
108/110 Cochrane topics, ATM agreement 87.4%, 1.2 ms vs 635 ms. Every
`unified_search` reports `mesh_concept_agreement` against PubMed ATM.
Same release: PubTator3 parser fixed (live API returns arrays; prefix hits such
as ICU→AGO1 rejected), exact tier overlaps entity resolution, cooldown fail-fast,
keyless S2 single retry, Unpaywall 20 rps × 5, session O(n²) copy removed.
Merged from `exp/opus-breakthrough`: integrity notices (PubMed CommentsCorrections,
OpenAlex/Crossref retraction flags) and `verify_reference_list` `integrity_alerts`;
`PUBMED_TOOL_PROFILE=core` (10 tools, 63 KB vs 238 KB of definitions);
experimental `options="hybrid"` fusion, off by default (pilot did not beat default).
Cold live search 9.6 s → 2.6 s; cooldown case 27.6 s → 1.6 s.
Deferred: httpx E-utilities transport with keep-alive; embedding entity linker
for abbreviations (ICU, bispectral index); harder harness suites before any
tool-surface reduction (description ablation on easy tasks: equal scores,
shorter descriptions fewer tokens but less consistent tool choice).

## Release record — v0.12.0 fulltext acquisition and agent-facing fixes (2026-11-25)

Three branches merged into `release/v0.12.0`: fulltext acquisition (`pmc_html`
page source for explicit single-article reads, `fulltext_plan`,
`register_fulltext` → 44 tools / 16 categories), agent harness levers
(retryable transient failures with a repeat-call suggestion, summary records in
structured `unified_search` output with `options="full_records"`, PubMed
publication type / PMCID / OA mapping), and the harness evaluation docs. An
independent review of the fulltext branch found 1 high (event-loop DoS via
super-linear parsers in `register_fulltext`) and 6 medium issues; all were
fixed with failing-first tests before release. Deferred: a withdraw path for
registrations (needs a 45th tool or a request union; re-registering corrects,
`use_registered_fulltext=false` bypasses), placeholder `DEFAULT_EMAIL` still
sent by the `ncbi_pmc` E-utilities fallback when `NCBI_EMAIL` is unset, and
compact-mode records carrying no per-record detail marker. Downstream: Zotero
Keeper must pass `options="full_records"` in the same release that moves its
pin to 0.12.0 (prepared on its `feat/pubmed-summary-records` branch).

## Agent harness evaluation — R0 pilot (2026-11-25, `feature/agent-harness-eval`)

Goal: with this package, any agent host (Claude Code, Cline, OpenCode, Codex)
must score better than the same host without it. Claude Code + Haiku 5.5 /
Sonnet 5.5 comes first (headless `claude -p`, structured output, stream-json
transcripts). Pilot (5 tasks, native vs MCP, Haiku 5.5, 0.11.0): equal quality
(0.804 vs 0.807), zero hallucinated or ungrounded IDs in both arms, MCP arm 58%
fewer tool calls at a third of the cost. Lever priority from transcripts: retryable
error semantics (a transient NCBI failure was reported as non-retryable and the
agent abandoned its boolean query), compact JSON output (165–254 KB for 30
records), return-N completion contract (3 and 5 of 15 returned), validate
strategies before answering, 0.12.0 full-text path. Tool discovery via
ToolSearch was not a problem. Plan: [design](../docs/design/AGENT_HARNESS_EVAL.md);
evidence: [pilot report](../docs/reports/claude_code_harness_pilot_2026-11-25.md).
Next: R1 suites S1–S6 (harder, bilingual, train/test), arms A/B/C0/C1, cost
estimate to the maintainer before the full matrix.

## Release record — v0.11.0 systematic-review records and evidence quality (2026-11-25)

A field benchmark (PACU processed-EEG question; native agent with E-utilities vs
this server) showed the MCP lost on reference checking, MeSH mapping, expert
queries diluted by broadening, fulltext status and Chronicle labels. Seven
branches were merged into `release/v0.11.0`: reference-verification corrections,
exact MeSH phrase mapping, precision-first deep strategy with broadening
disclosure, NCBI PMC fulltext fallback, meta-analysis pipelines (exhaustive
retrieval, PRISMA-S, block analysis, `pipeline_screening`, delete guard),
Chronicle evidence quality, and MeSH auto-correction (unified_search automatic,
pipelines suggest-only) plus the `CLAUDE_PROJECT_DIR` workspace fallback.
Tool surface: 43 tools / 16 categories. Open follow-ups: AND-preserving
`broad_tiab` for expert queries; PRISMA "other methods" branch and report-to-study
grouping; QueryTranslation for bounded PubMed steps already added via diagnostics;
publisher-restricted PMC records (e.g. JAMA) stay `front_matter_only` by design.

## Team preview and current documentation

The feature branch adds research workspace handoff and bounded PubMed concept comparisons. See the [capability inventory](../docs/README.md#capability-inventory) for test evidence and the [roadmap](../ROADMAP.md) for open evaluations. The notes below record earlier release work.

## Release record — v0.9.0 Chronicle historical evidence (2026-11-20)

Chronicle maps expose dated candidates for investigating research forks,
earlier alternatives and documentary sources to read. Milestones include a
reading representative for each branch with resolved evidence. Revision
comparisons preserve records for newly recognized links between older papers.
The three-paper cochlear implant case records which historical claims the
available sources support. See the [review and reproduction](../docs/reports/chronicle_historical_method_2026-11-20.md)
and the [release changelog](../CHANGELOG.md).

## v0.8.0 automation and release documentation (2026-10-20)

- Release date: 2026-10-20; branch `feat/automation-0.8`. Version is already 0.8.0;
  preserve existing version metadata changes. No commit or publication requested.
- Verified portable Agent Plugin and MCP Registry metadata/workflow, multi-seed
  `snowball`, session `exclude_seen`, scheduled diffs/local notification summaries,
  Chronicle predecessor summaries, and docs-site empty-query escaping in code.
- Release rigor: pinned/checksum-verified registry validation and plugin drift check
  before PyPI; registry publication afterward via GitHub OIDC. Exact-wheel smoke
  checks ownership METADATA and the installed 41-tool registry environment contract.
- Synchronized bilingual README/guides, source skills, harness instructions and
  generated copies. Tool sync: 41 tools/16 categories; Cline/frontmatter/evolution/
  tool-sync/layout checks pass (847/847 paths; four informational hook-version
  warnings). Existing instruction fingerprint is current; no refresh was needed.
- Documentation suite: 114 passed after updating the website cache key to
  `20261020-v080`; no tests changed. Website generation updates packaged pipeline
  references, so reran the plugin generator afterward; final drift check passes.
- Full `uv run pytest -q`: 4,957 passed, 50 skipped, two upstream MCP logging
  deprecation warnings (138.49 s). Ruff lint passes; 486 files pass format check.
  No live-provider, hosted publication/OIDC, or container deployment was attempted.
- Deferred: systematic-review template (PRISMA contract first); elicitation/sampling
  (uneven client support); default iCite (output/network change); MCP Tasks
  (protocol/persistence scope); export auto-verification (bibliography verifier
  does not validate exported records). Latest-revision corruption remains fatal;
  only predecessor change-summary reads degrade.

- Implemented opt-in saved-report diffs in the application layer; scheduler
  forwards its existing `diff_mode` while manual runs retain their report format.
- Schedule entries persist notification run IDs/counts, load legacy JSON defaults,
  and clear summaries when notification is disabled. Partial/error runs cannot
  claim removals; list output exposes new-article summaries without new tools.
- Focused pipeline regressions: 211 passed; Ruff lint/format, mypy (443 files),
  and async consistency pass. Full regression: 4,871 passed, 19 skipped,
  31 deselected, with two upstream MCP logging deprecation warnings.
- The earlier implementation pass left guides/generated assets unchanged; this
  release-documentation pass now synchronizes them. No commits, branches or pushes.

## Current Focus — v0.7.7 test/CI renovation, published and verified

- Updated from master before editing. Replaced mock-only E2E with actual loopback
  HTTP/provider parsing and MCP/search/fulltext/notes/session behavior. Production
  entrypoint smoke covers one-retry repair, restart, isolation and deletion.
- Removed 64 reviewed weak/obsolete cases; retained regressions are mapped in the
  [ledger](../docs/reports/test_renovation_removals_v077.json). Full local gate:
  4,861 passed, 19 skipped, 31 deselected; 442 files pass mypy. Fifteen runtime
  smoke cases pass; altered-wheel, broken-startup and stale-distribution probes
  fail as required.
- `pretest` aliases full; reports never bypass execution. CI focuses on Ubuntu/
  Windows smoke. Tag verification tests the exact distribution pair and real
  non-root container after successful mainline CI; full regressions stay local.
- PR #24 merged six focused commits at `8247af2`; annotated tag `v0.7.7` points
  there. Final clean-tree pre-push and PR/master CI passed. Ubuntu and Windows
  each passed 15 smoke cases; Windows also passed 13 real PowerShell hook cases.
- Release run `36851174140` passed exact-distribution smoke, real container
  HTTP/MCP verification and both publication jobs. PyPI/GitHub wheel and sdist
  downloads match each other and the local build. Website/Wiki deployment and
  public content verified. Docker was tested in the hosted runner, not locally.
- The [publication receipt](../docs/reports/release_v077_2026-10-01.json) records
  completed evidence. This docs-only follow-up leaves the tag/artifacts fixed.
  No live literature APIs or paid benchmark runs were performed.
- [Phased review](../docs/reports/release_v077_2026-10-01.md) records scope and limits;
  full-suite timing is essentially unchanged, so no local speedup is claimed.


## Previous Focus — v0.7.6 published and verified (2026-10-01)

- User authorized the focused refactor, merging all work for this feature and
  publishing the next patch, v0.7.6. PR #22 includes the original prefetch changes
  and this follow-up; unrelated PRs are outside this scope. Master was current
  at `c0f30ad` when this review began. All seven feature/review/release commits
  merged through PR #22; verified release tag `v0.7.6` points to master `e219ecd`.
- Retain opt-in top-three bounded XML prefetch and shared demand cache. Queued
  speculation becomes foreground work when requested; running XML is joined.
  Provider budgets, deadlines, tenant isolation and cancellation ownership remain.
- Extracted application `SectionSelection`: missing body titles expose available
  titles, never substitute abstracts and never cause another download. A single
  corrected read reuses XML. Abstract-only documents retain normal fallback.
- Search rows provide native `read_request` arguments and actual candidate limit;
  the thin tool adapter constructs one request for all identifier kinds.
- [Assessment](../docs/design/FULLTEXT_PREFETCH.md) and
  [release review](../docs/reports/release_v076_2026-10-01.md) explain changes,
  bounds and evidence. New fixed-delay measurements preserve the historical
  experiment and do not claim WAN, token or agent-performance gains.
- Focused regressions: 114 passed; all-tool real transport suite: 7 passed;
  mypy: 440 files clean. Full gate: 4,914 passed, 23 skipped, 30 deselected
  (123.23 s); docs/skills and wheel/sdist build pass. PR/master CI and release
  workflow `36844790649` passed; Python 3.13: 4,927 passed, 10 skipped, 30 deselected.
- PyPI and GitHub wheel/sdist downloads match each other and local SHA-256 values.
  Website and Wiki deploys passed; public content verified. The
  [publication receipt](../docs/reports/release_v076_2026-10-01.json) preserves
  the evidence; this docs-only follow-up does not change the fixed release tag.

## Previous Focus — v0.7.5 published and verified (2026-10-01)

- User authorized a final review, remaining fixes, documentation/website/MEM
  updates, segmented commits, push and publication of the agreed v0.7.5 patch.
  PR #20 merged four focused release commits (maximum 27 paths each); branch,
  PR and master CI passed before the annotated `v0.7.5` tag at `2431374`.
- All 41 tools share schema-derived correction of declared containers, numeric
  strings, explicit boolean text and unambiguous enum spelling. Shared typed
  PMID/PMCID/DOI/NCBI contracts validate identifiers before tool execution.
- Structured input errors use safe JSON Pointers, exact codes/constraints and
  `executed: false` only at argument validation. Errors inside tools cannot
  imply that writes did not execute. Bad batches never execute partially.
- Follow-up review preserved JSON parser error codes through typed batch
  validators, fixed numeric unions and protected free-text union semantics.
  Input-contract regressions are now included in ordinary CI smoke.
- Plan/contract: [agent input contract](../docs/design/AGENT_INPUT_CONTRACT.md).
  User formats: [usage guide](../docs/guides/TOOLS_USAGE_GUIDE.zh-TW.md#輸入格式與防呆).
- Final release full gate: **4,882 passed, 23 skipped, 30 live tests deselected**
  (134.54 s), plus lint/format/async/layout/publication/mypy checks. Wheel/sdist
  build, skills and generated documentation checks pass.
- Release run `36833096189` passed verification, PyPI and GitHub Release jobs.
  Python 3.13 passed **4,895 tests, 10 skipped, 30 deselected** (169.26 s), including
  13 PowerShell hook cases skipped locally; wheel and container smoke passed.
  Wheel/sdist downloaded from both services match each other and local SHA-256
  values. Website and Wiki content were fetched and verified after deployment.
  [Publication receipt](../docs/reports/release_v075_2026-10-01.json) and MEM updates
  are a documentation-only follow-up; the release tag and artifacts remain fixed.
- This release also includes the nine already-committed September documentation/
  publication-organization changes inherited by this branch. Historical source
  review ledgers and benchmark results remain historical; this focused patch
  does not claim a new whole-core semantic review or agent efficacy benchmark.
- This checkout is standalone (no Git superproject); no parent submodule pointer
  or downstream extension pin is changed as part of this package release.

## Previous Focus — repository classification and manuscript overhaul (2026-09-21)

- User requested whole-repo file organization and a complete revision of the
  planned citation/arXiv paper; confirmed original author and affiliation:
  Tz-Ping Gau / Kaohsiung Medical University Hospital.
- Canonical docs now live in `docs/guides/`, `development/`, `architecture/`,
  `providers/`, `research/`, `design/` and `publication/`. The move map records
  36 relocations. Existing website routes/Wiki names remain stable; raw document
  paths change. Root configuration and established script paths remain stable.
- `docs/repository-layout.json` plus `scripts/check_repository_layout.py` cover
  every Git-visible path. This is placement coverage, not semantic review.
- One current manuscript: `docs/publication/main.tex`; reviewed references,
  evidence map/hash manifest and proposed A/B/C evaluation live alongside it.
  Four historical publication originals are preserved with checksums. Software
  citation uses the confirmed name; no fabricated arXiv identifier or paper DOI.
- Local builder generates tables from immutable records, validates citations and
  creates an 8-page PDF plus self-contained TeX ZIP in ignored `build/publication/`.
  Native/full-package advantage remains unproven; the three-pair pilot tied.
- Source runtime and provider budgets are unchanged. Installed user-owned harness
  files are preserved; only repository-owned documentation references were updated.
- No costly benchmark, live API load test, arXiv submission or software release
  was started. v0.7.4 remains the published release. The user authorized segmented
  commits and push on 2026-09-21; delivery branch: `docs/repository-publication-overhaul`.
- Verification details: [organization/publication report](../docs/reports/repository_publication_overhaul_2026-09-21.md).
- Final local full gate: 4,764 passed, 23 skipped, 30 live integrations deselected;
  lint/format/async/mypy pass. All 805 Git-visible files have unique categories.
  Desktop/mobile publication navigation and isolated arXiv source compilation pass.

## Previous Focus — v0.7.4 published and verified (2026-09-18)

- User authorized completing the follow-up fixes and publishing the patch release.
  v0.7.4 is published on PyPI and GitHub. PR #18 merged five focused commits
  (maximum 15 paths each) at `2d4c5bb`; branch, PR and master CI passed before
  tagging. Release run `35338527013` passed all three jobs, including container
  verification. Downloaded wheel/sdist from both services match each other and
  local build SHA-256 values. Website and Wiki content were fetched and verified.
  Receipt: [v0.7.4 publication](../docs/reports/release_v074_2026-09-18.json).
- First priority is upstream API protection; request-rate quotas were not raised.
  Dependency-ready pipeline scheduling removes unrelated waits, preserves branch
  isolation, deterministic output ordering, budgets and owned-task cancellation.
- Shared transport uses concurrency before rate admission. Service capacity only
  tightens across callers, uses FIFO reservations and refunds cancelled admissions.
  Atomic full cooldown survives the initiating caller's expired time budget.
- Entrez cancellation context crosses to_thread: queued cancelled work does not
  start, late response handles close, and late 429s still update the owning loop.
  NCBI has one shared operation slot; BaseAPIClient defaults to two per service.
- These guards are event-loop-local. Do not raise worker counts without external
  quota coordination; an already sent request or running thread cannot be recalled.
- Historical offline measurements remain in the [scheduling report](../docs/reports/search_execution_2026-09-18.md).
  Staggered executor p50 202.067 → 121.889 ms; in-memory MCP 391.957 → 314.257 ms,
  with identical final PMIDs and four operations. The fixture bypasses live
  throttling and does not measure model tokens, WAN latency or retrieval quality.
- Additional review and current release status: [v0.7.4 review](../docs/reports/release_v074_2026-09-18.md).
  No paid benchmark or live API load test was started. Python 3.10 and 3.13 full
  gates each pass 4,758 tests, 23 skipped, 30 deselected; 3.13 requires real MCP
  Mermaid rendering. All 121 standalone diagrams render, wheel/sdist build, and
  an independent wheel install imports 0.7.4 and runs HTTP CLI help. The tag
  runner passed 4,771 tests, 10 skipped, 30 deselected; its PowerShell installation
  executes 13 hook cases unavailable locally. Publication records are a separate
  documentation-only follow-up; the release tag and distributions remain fixed.
- Current core: 224 Python files, 458 classes and 2,456 functions/methods/nested
  functions = 2,914 definitions. Review completion passes with zero core pending,
  stale, follow-up or orphan entries; unchanged bodies retain authored provenance.
- Documentation map: `docs/README.md`; archives: `docs/archive/phases/`; old paths
  remain pointers. Scripts/reports have indexes and website payloads are generated.
  User-owned installed harness directories/settings are preserved.

## Previous Focus — v0.7.3 published and verified (2026-09-15)

- Completed all ten core-review phases in order. Scope: every Python file in
  `src/pubmed_search/`, including package roots, wrappers, models and evaluation
  support. Published v0.7.3 inventory: **223 files, 456 classes, 2,445 functions/methods/
  nested functions = 2,901 definitions**, all reviewed with authored reasons,
  evidence and current file SHA-256. No core pending/follow-up/stale/orphan entries.
  Tests/scripts are inventoried but are not all semantically reviewed.
- Canonical evidence: [core review report](../docs/reports/core_review_2026-09-15.md)
  and [per-definition ledger](../docs/reports/code_review_ledger.json).
  `uv run python scripts/perf/symbol_inventory.py --require-reviewed src/` passes.
  Source changes expire affected reviews; re-read changed behavior before updating
  hashes. AST inventories and test success are not authored semantic review.
- Final full local gate: **4,736 passed, 23 skipped, 30 deselected** (111.85 s),
  including real source stdio, HTTP and fresh-wheel acceptance for all 41 tools.
  Lint, formatting, async consistency and mypy pass. After docs/site generation,
  smoke passes **165 tests** (13.78 s). DDD, vulture, deptry, Bandit medium/high
  and diff whitespace checks pass; see the core report for scope and minor tool notices.
- The review fixed reproduced identity, ranking, source-failure, persistence,
  cancellation, tenant, fulltext, export and diagram issues; phase 9 repaired
  native MCP failure reporting and presentation guidance. Phase 10 validates
  benchmark budgets/IDs/checkpoints, uses shared atomic persistence, hides SDK
  credentials from repr and rejects differing frozen adapters before execution.
  The report preserves each phase's findings and regression evidence.
- Consolidated duplicate policy in application/shared layers and removed weak
  declaration/coverage mirrors while keeping meaningful failure, cancellation,
  tenant, persistence and all-tool protocol tests. Product scope remains academic
  search/evidence integration; autonomous planning belongs to the host.
- Local pre-push uses one full shared gate; ordinary CI has one independent smoke
  job. Extended platform/container/rendering checks remain opt-in or release gates.
  Research-skill installation preserves existing whole user skill directories and
  settings; no automatic overwrite of user harness customizations.
- **v0.7.3 is published and verified.** PR #16 merged all 16 focused commits
  (maximum 29 paths each) at `fbbaaca`; the annotated tag points to that tested
  master commit. Branch, PR and master CI passed. Release run `34945446025`
  passed verification (including container smoke), PyPI publication and GitHub
  Release creation. Wheel/sdist were downloaded from both services and SHA-256
  values match. Website and Wiki content were fetched and verified.
- Release-local validation: Python 3.13 full gate **4,736 passed, 23 skipped,
  30 deselected**, with real MCP Mermaid rendering required; Python 3.10 full
  pre-push gate passed. 121 standalone diagrams rendered to SVG. An independent
  wheel environment imported v0.7.3 and ran the HTTP CLI without Git requirements.
- Publication evidence: [release verification](../docs/reports/release_v073_2026-09-15.json).
  README, source docs, generated website, changelog and review reports are shipped.
  The subsequent documentation-only commit records verified publication; it does
  not move the release tag or change the published artifacts.
- Academic evaluation remains setup/validation-only. Do not launch the 5,000-query
  model run without a new execution budget. Retain the `dbcf0c8` product snapshot
  and historical reports; evaluator/lockfile changes require a new manifest.
  Local regression success is not a measured product retrieval-score improvement.
- Previous v0.7.2 publication records remain historical; the published release
  for this review is v0.7.3. Earlier boundary sections below preserve contracts.

## Previous Published Boundary

- v0.7.1 established the preceding published boundary and complete MCP protocol regression
  gate for the canonical **41 tools in 16 registry categories**; removed public
  aliases, legacy wrappers, and alternate Copilot tool registries are not
  compatibility surfaces.
- The v0.7.1 source passes 4,475 tests with 53 intentional skips, Ruff, format
  checking, mypy across 413 source files, the async-test audit, and all three
  complete MCP acceptance paths. Hosted CI repeated the cross-platform,
  container, wheel, documentation, and actual MCP-returned Mermaid render gates
  before the tagged artifacts were published.
- Preserve DDD boundaries: MCP tools adapt strict requests and delegate to
  application/domain services; source clients and outbound transport remain
  infrastructure concerns.

## Complete MCP Protocol Acceptance Contract

- Acceptance uses the official MCP client and real server processes. It must
  execute `tools/list` plus `tools/call` for all 41 public tools instead of
  importing or invoking tool functions directly.
- Each deterministic run performs 60 protocol calls so discriminated
  `read_session` and `read_research_chronicle` actions, repeat Chronicle
  revisions, saved-pipeline execution, and both Chronicle/citation Mermaid
  render paths are exercised in the same owning server process.
- Required paths are source-tree stdio, source-tree Streamable HTTP on loopback,
  and stdio from a freshly built and independently installed wheel.
- External-provider boundaries are replaced in the child process. Registry/schema
  validation, presentation adapters, application services, sessions, artifacts,
  note files, Chronicle revisions, pipelines, and scheduling stay real. A
  socket/DNS guard blocks and records any missed outbound dependency; the parent
  test fails on the sentinel even if the application catches the provider error.
- MCP-returned Mermaid source is checked against its declared digest and size.
  Opt-in extended CI and release gates pass those exact Chronicle and citation sources to pinned Mermaid 11.16.1
  and requires successful SVG rendering.
- A separate real-stdio rejection pass protects the intentional breaking
  boundary: retired tool names, flat action bags, wrong scalar types, and
  stringified arrays/objects must remain rejected by the protocol server.
- Deterministic protocol acceptance is a PR CI/release gate; opt-in live-provider
  probes remain a separate availability and credential check.

## v0.7.0 Breaking Contract

- `read_session` accepts one action-discriminated `request` object. Removed
  session-reader aliases must not be restored.
- `read_research_chronicle` likewise accepts one discriminated `request` object
  for list/load/diff/narrative/milestones/compare operations.
- Topic Chronicle retrieval records `ranking_requested`, effective `ranking`,
  and `citation-metrics-coverage/v1`; an iCite ordering claim requires at least
  one validated citation count actually applied.
- Pipeline configuration has one canonical `output` contract and template
  pipelines have exactly one parameter field, `template_params`. The former
  `execution` shape, top-level template `params`, and loose PMID strings are
  rejected. An explicit pipeline `kind` is caller intent and is never
  overwritten by mode inference; it is inferred only when omitted, so a
  contradictory discriminator fails at the strict union boundary.
- Pipeline action/template names, step/dependency identifiers, enums, and every
  action-specific parameter use exact contracts. Unknown fields, wrong runtime
  types, fuzzy names, aliases, scalar-to-array conversion, string-to-number
  conversion, and other convenience coercion fail closed. Omitted fields may
  still receive documented defaults, and bounded safety limits remain explicit
  policy rather than caller-input repair.
- `unified_search` and every source path use typed adapter outcomes. Expected
  source/operation identity, runtime value types, status/items/errors
  coherence, nested error provenance, and
  `total_count >= len(items) >= 0` are validated fail-closed.
- Search-run inspect/replay handoffs return the exact nested
  `{"request": {...}}` arguments required by the canonical tool schema.
- Tool output is globally bounded and Markdown/code-span content is sanitized
  at the shared response boundary.
- Persisted session reads accept only `research-session/v1` and
  `research-session-index/v1`. Search runs are first-class records; legacy
  history projection, article-cache payload warmup, and unknown nested fields
  are not migrated.
- Pipeline execution has one aggregate wall-clock deadline and external-call
  quota for the complete DAG. Validation reports errors only; there is no
  auto-fix path that rewrites caller input.
- Full-text discovery has one immutable typed result with links,
  attempted/completed canonical source keys, sanitized source errors, and
  `complete`/`partial`/`unavailable` coverage. Partial success remains visible
  through download, extraction, tool output, and artifacts. Only HTTP 204/404
  or a successfully parsed zero-link response is absence; outage or parse
  failure yields sanitized `partial`/`unavailable` coverage.
- `generate_search_queries` keeps successful unchanged spelling, zero MeSH
  matches, and genuine zero-result query analysis distinct from outages. Its
  spelling, MeSH, and query-analysis stages expose
  `completed`/`partial`/`failed` coverage plus generic warnings.
- Authenticated note responses use tenant-relative locators and disclose no
  host paths. OpenURL bases reject queries/credentials, PMID-to-DOI diagnosis
  distinguishes `not_found` from `error`, and one corrupt selected pipeline
  run record fails the complete history read.
- PubMed EFetch plus NCBI Extended ESearch/ESummary/ELink accept only validated
  provider envelopes and requested rows. Explicit ClinicalTrials.gov adjuncts
  run for Markdown/JSON/TOON and expose `clinical-trials-adjunct/v1` coverage
  across immediate output, source errors, and artifacts.
- Open-i image aggregation consumes only strict provider results and exposes
  `completed`/`empty`/`partial`/`failed` source coverage; failed sources have
  unknown totals and never appear in `sources_used` or as false no-results.
- The local browser broker requires an explicitly provisioned bearer token of
  at least 32 characters. It never generates or logs a secret; invalid token
  configuration aborts before the HTTP server starts.

## Unified Search Application Boundary

- Normal search orchestration is owned by `application/unified`: request
  normalization lives beside `UnifiedSearchUseCase`, which coordinates
  planning, source execution, enrichment, and the typed `UnifiedSearchOutcome`
  through explicit planner, executor, source-broker, source-registry,
  enrichment, progress, and plan-observer ports.
- `presentation/mcp_server/tools/unified_runner.py` is an MCP adapter only. It
  owns rejected-input handling, SearchRun journaling, host progress, response
  formatting, artifact persistence, and recovery hints around the application
  outcome; none of those concerns belongs inside the use case.
- `PubMedSearchClient.unified_search()` composes the same application use case
  directly and returns typed articles, per-source coverage, sanitized source
  errors, and result-filter counts. It does not import presentation code or
  create MCP strings, SearchRun records, sessions, or artifacts as a side
  effect.
- `UnifiedSourceBroker` and `UnifiedEnrichmentAdapter` are infrastructure
  implementations of application ports. Crossref, journal-metrics, and
  Unpaywall work produces immutable typed patches; patches apply in fixed
  provider/article order and final ranking runs after enrichment, so concurrent
  provider completion order cannot change the result.
- Provider failure is never authoritative emptiness. `BaseAPIClient` has no
  `strict_errors` switch, mutable last-error channel, second rate limiter, or
  raw-reason logging; duplicate CORE/Europe PMC search/getter and
  Crossref/Unpaywall lookup facades are removed in favor of the runtime-owned
  package boundary and typed source envelopes.
- ICD/MeSH validation, curated mappings, and lookups live in
  `application/search/icd.py`; the MCP registrar only selects a direction and
  formats the result. Biomedical image search depends on the application-level
  `ImageSourceAdapter`/`OpenIClientPort`, while the server composition root
  injects an Open-i factory backed by its own `SourceRuntime`.

## Tool Schema Audit

- The runtime-derived audit covers all **41 unique tool owners** in **16
  categories**, with no missing, extra, or duplicate registry owner.
- All **74 object schemas** are recursively closed, all **215 primitive/array
  schema nodes** have explicit bounds, and all **10 tagged unions** have an
  exact required discriminator and constant variant mapping.
- Required/default coherence and behavior annotations are checked from the
  registered runtime rather than maintained as a parallel hand-written list.

## Server and Source Runtime

- Each `PubMedMCPServer` owns its `ToolSessionRuntime`, tenant registry,
  session manager, strategy registry, application container, pipeline runtime,
  source contacts, and source-client lifecycle. Constructing or closing server
  B must not replace or close server A's state.
- `SourceRuntime` owns provider/full-text/preprint/figure/browser clients,
  PubTator and semantic-cache values, citation exporters, plus one
  `SharedAsyncClientRuntime`. Saved scheduler jobs bind that same runtime around
  the complete pipeline DAG, including semantic expansion and alternate-source
  work.
- `PubMedSearchClient` lazily owns an independent `SourceRuntime`; callers use
  `async with PubMedSearchClient(...)` or call `await client.aclose()` during
  shutdown. SDK calls bind both the source runtime and its shared HTTP pool
  around `unified_search`.
- Context-local injection is an execution bridge, not a process-global source
  of truth. Tool code obtains dependencies from the owning server runtime.
- Source-client instances and connection pools are reused only within their
  owning runtime. Provider rate limits, circuit breakers, and bulkheads remain
  explicitly event-loop/provider scoped policy; mutable contacts, caches,
  clients, exporters, and pools may not leak across servers or SDK clients.
- `ToolSessionRuntime` owns both host-callback and citation-expansion task
  supervisors. They share the reusable `BoundedTaskSupervisor` lifecycle
  primitive but keep independent capacities: 32 pending host callbacks and 128
  pending citation tasks. Server shutdown closes and reaps both owners.

## Canonical HTTP and Profiling Surface

- The environment-dependent profiling monkeypatch and hidden
  `get_performance_metrics` tool are deleted; environment configuration cannot
  silently change the 41-tool registry.
- The orphan standalone FastAPI presentation app and stdio background-HTTP
  launcher are deleted. Stdio never opens an HTTP listener.
- `pubmed-search-mcp-http` is the supported HTTP process. Its authenticated or
  loopback companion cache/session routes belong to the same canonical server,
  tenant/auth boundary, and runtime; they are not a second MCP registry or
  shadow application.

## Bounded Best-Effort Task Contract

- Progress, log, and resource-update callbacks are scheduled through the
  owning server's `HostCallbackRuntime` and observed with `asyncio.wait` under
  a hard deadline.
- At the deadline the callback is cancelled and control is yielded once; a
  cancellation-resistant callback is quarantined in the server-owned
  supervisor instead of blocking the tool. The quarantine is capped at 32
  tasks, and a full supervisor rejects and disposes each new callback.
- Host timeout/failure does not fail core tool work, while cancellation of the
  enclosing tool still propagates. Server lifespan shutdown invokes
  `HostCallbackRuntime.aclose()` to cancel owned callbacks and give cooperative
  callbacks bounded grace to exit.
- Citation expansion uses the same ownership/reaping primitive through a thin
  `CitationTaskSupervisor`, capped at 128 pending tasks and closed from the
  owning server lifespan. It does not maintain a second detached-task
  implementation.

## Safe Outbound Contract

- Full-text, figure, institutional-access, and other URL-following paths use the
  shared safe-outbound boundary.
- URL schemes, credentials, DNS results, private/local/reserved addresses, every
  redirect hop, response byte limits, and total deadlines are checked. DNS
  rebinding or a public-to-private redirect fails closed.
- Provider failures remain sanitized diagnostics; they do not become fabricated
  empty evidence or paper records.

## Research Chronicle Contract

- Chronicle is the durable, auditable research-evolution record. Its canonical
  `mermaid` projection is a left-to-right year-anchor spine with thematic
  branches and nested sub-branches. Each child retains its own chronological
  year anchor while parent-to-child edges expose thematic lineage.
- Date precision governs complete and within-branch ordering. Equal-time ties
  retain stable input order without implying `PRECEDES`; undated evidence is
  explicit and sorted last.
- Branch membership is observational. `PRECEDES` requires definite chronology;
  the system does not infer `SUPERSEDES`, causal descent, or scientific
  retirement from absence in a later revision.
- Chronicle revision JSON remains immutable and authoritative. The index is a
  rebuildable cache; empty or failed retrieval cannot publish an evidence-free
  revision.

## Mermaid Reliability Contract

- Chronicle and other Mermaid-producing features share the structured graph
  kernel rather than assembling untrusted syntax independently.
- Labels, identifiers, topology, cycles, orphan edges, malformed data,
  Unicode/control characters, and node/byte limits are normalized and repaired
  deterministically.
- Rendering degrades through auditable `rich -> safe -> minimal` tiers.
  Corrections, warnings, omissions, validation state, and selected fallback
  tier remain visible instead of returning a blank diagram.
- Pinned real-render smoke coverage must parse generated runtime fixtures and
  selected repository/documentation Mermaid blocks to SVG.

## Documentation and Release Notes

- README, bilingual handbook sources, generated website content, tool index,
  Copilot/Cline guidance, architecture inventory, and quality audit must all
  describe the same 41-tool strict registry.
- `docs/architecture/UNIFIED_SEARCH_ARCHITECTURE.md` inventories every class/function reached
  by unified search and documents the execution flow and improvement seams.
- `docs/research/TOOL_QUALITY_AUDIT.md` records every public tool, shared primitives,
  eliminated duplicate surfaces, and remaining architectural opportunities.
- Preserve unrelated user workspace files and changes during release commits.

## Historical Release Status — v0.7.0 / v0.7.1

- v0.7.0 is merged at `459eb28`, tagged, and published from the canonical
  `origin/master` history.
- v0.7.1 was merged by PR #11 at `4237ed0`, tagged at that commit, and published
  by GitHub Actions run `33483446706`. The GitHub Release is public and contains
  the wheel plus source distribution; PyPI's version-specific JSON endpoint
  returns `0.7.1` with both files.
- The release contains segmented production-fix, real-MCP acceptance, docs/MEM,
  and release-metadata commits. PR push and pull-request check suites were both
  green across Linux Python 3.10-3.13, macOS Python 3.13, Windows Python 3.13,
  container smoke, package smoke, and pinned Mermaid rendering.
- Deterministic provider seams prove repository integration without credentials.
  Opt-in external API probes were intentionally skipped in ordinary CI, so the
  release does not claim that every third-party provider was live-tested.

---

*Last updated: 2026-09-18 — v0.7.4 release preparation and provider-safety follow-up*
