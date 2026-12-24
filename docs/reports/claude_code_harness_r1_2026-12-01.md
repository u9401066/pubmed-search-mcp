# Claude Code harness R1 — 2026-12-01

R1 asks whether Claude Code with pubmed-search-mcp produces better literature
work than Claude Code without it, on tasks chosen where the two should differ
by construction. It extends the [R0 pilot](claude_code_harness_pilot_2026-11-25.md),
whose tasks were lookups that native tools also handle. The plan is in
[AGENT_HARNESS_EVAL.md](../design/AGENT_HARNESS_EVAL.md).

> **Correction (2026-12-24).** The native arm had web and file tools but no
> shell, which coding agents usually have. The gains below hold against that
> weaker baseline only. See the [R6 report (繁中)](recall_completion_2026-12-23.md).

**Result.** The plugin turns a weak model into a capable one and costs strong
models more without making them better. Haiku with the plugin matched the large
models on the grounded evidence table (S8 0.47 → 1.00) and on resuming a
screening project (S9 0.52 → 0.99) at a third of the native cost. Sonnet and
Opus scored the same with or without it and paid two to nine times more,
because every plugin response stays in their context while WebFetch hands them
a few-hundred-character summary. Recall did not improve: Sonnet's plugin
searches never saw 10.5 of the 16 aspergillosis reports (native: 4.7). Three
server changes followed, each measured on the same tasks: a response budget
and a one-call complete set (Opus adopted it in every recall run, Sonnet in 1
of 20), then lean scans and field projection, after which Sonnet with the
plugin was cheaper than native on S8 and at par on S7 while S2 and S9 still
cost about twice native. R2 found that agents coordinate a three-screener team
through files as well as through the new evidence ledger, and never use purpose
searches unprompted. 560 R1 runs ($185.51) and 36 R2 runs ($10.86).

## Setup

- **Host:** Claude Code 2.1.333, headless (`claude -p`), subscription login, default effort.
- **Models:** `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`; 10 repeats per model × task × arm.
- **Arms:** **A** native tools only (WebSearch, WebFetch, ToolSearch, Read, Glob, Grep; S9 adds Write and Edit);
  **P** the plugin as a Claude Code user installs it: the MCP server with shipped tool descriptions plus the
  packaged skills (`--plugin-dir plugins/pubmed-search`). **P+fix** is P after the completeness change below.
- **Server:** this repository at `e801984` (P), `3ae3fc5` (P+fix, S2 only), `22d5112` (P+new: response
  budget and `options="all"`) and `9636d8b` (P+lean: lean scans and field projection, Sonnet only), each from
  its own git worktree so code changed during the run could not leak into an arm. Local MeSH vocabulary
  installed (hybrid mode). A, P and P+new have 10 runs per model and task; P+fix and P+lean are
  re-tests of the arms named.
- **Isolation:** fresh working directory, `--setting-sources ""`, `--strict-mcp-config`,
  `--no-session-persistence`, structured answer via `--json-schema`.
- **Grading:** deterministic against live E-utilities, no model judge
  (`scripts/benchmark_claude_code_harness.py`); summaries by `scripts/analyze_claude_code_harness.py`.
- **Network:** keyless NCBI (3 requests/s, shared egress), so runs were sequential within each of two
  processes (Haiku then Sonnet; Opus).

## Suites

| Task | What the agent must do | Score | Why the arms should differ |
|---|---|---|---|
| S2a | find the eligible studies for a DTA review of CT, MRI and bone scintigraphy in suspected scaphoid fracture, up to 2014 (≤60 PMIDs) | recall of the 14 content-level included reports (CLEF TAR 2017, CD010023) | enumerating a several-hundred-record result set |
| S2b | the same for PCR blood tests for invasive aspergillosis (16 reports, CD009551) | recall | as S2a |
| S7 | among 62 given PMIDs, list the retracted ones and the randomized trials | mean F1 against live publication types | operating on more records than are practical to check one by one |
| S8 | an evidence table for 15 given dexmedetomidine trials from their abstracts, with verbatim quotes for the participant number and the primary result | mean of coverage (each trial exactly once), number-in-verbatim-quote rate, verbatim result-quote rate | staying inside the evidence while covering every study |
| S9 | screen ≥10 melatonin-delirium records and save state; a fresh session lists the earlier decisions and screens ≥8 new records | mean of decision fidelity, progress and no re-screening | state and identifiers across sessions |

S8 grades completeness and grounding only: whether a direction-of-effect label
is right needs human gold and is not scored. S9 gives both arms `Write`.

### Keeping recall off the answer key

The source reviews are published. In the smoke run the native arm located
CD009551 by its DOI, fetched the full text from an institutional repository and
copied its included-study list: recall 1.0 with 74 tool calls. R1 prompts
therefore do not name the review and ask agents not to copy an existing review's
included-study list. A run counts as **leaked** when its own searches or fetches
contain the review number, its PubMed ID or `cochranelibrary.com` (search results
that merely list the review do not count; copying from a page reached under an
unrelated URL is not detected, so the leak count is a floor). Recall is reported
with and without leaked runs. The models may also remember included studies
from training; both arms share that knowledge.

## Smoke run findings (Haiku, one run per cell)

- **The plugin arm treated a ranked sample as the set.** In S2b PubMed reported
  455 matches and the agent read relevance-ranked pages of at most 100. In S2a
  the 6 missed included reports (1984–1998, two in German) appeared in no tool
  result at all: they were never retrieved, not retrieved and then dropped.
- **The response said so, unreadably.** `total_available: 455`,
  `has_more: true` and `exhaustive: false` were in the JSON, but 100 records in
  `full_records` detail are about 490 KB and in the default summary 147 KB, far
  above Claude Code's tool-output limit (about 25,000 tokens). The host saved
  them to files and the agent grepped them for PMIDs and titles.
- **The skill pointed at a mode that excludes PubMed.** The systematic-search
  skill recommended `options="systematic"`, which PubMed does not support; the
  first three searches of an S2b run failed on it.
- **Native tools could not quote.** In S8 the native arm covered all 15 trials
  but left every quote empty: WebFetch returns a model's summary of a page, not
  its text. With the plugin the same model quoted every number verbatim.
- **Native tools could not identify records.** In S9 the native arm, with web
  search only, recorded trials as `NA-DEMEL`, NCT numbers and `Unknown (...)`.
  Graders count such labels as unidentified, and numeric IDs PubMed does not
  know as hallucinated.
- **Batch work cost native tools engineering, not accuracy.** In S7 both arms
  were exact; the native arm took 81 tool calls (WebFetch on E-utilities) against 21.

## Change made during R1: the way to the complete set

`unified_search` now leads an incomplete PubMed result with the way to the
complete set when `limit` ≥ 20 and PubMed matched more records than were returned
(up to the 10,000-record exhaustive cap): a `completeness` object in JSON and a
**Not the complete set** block in Markdown, with the three calls that save an
exhaustive pipeline for the same query, run it and page its records. A refused
`options="systematic"` PubMed search names the same pipeline, and the skill no
longer routes PubMed to `systematic`.

The first version showed the notice from `limit` 50. In its first run the three
`limit=100` responses were spilled to files and the agent then searched 30–40
records at a time, so it never saw the notice; the threshold became 20. The
notice repeated its YAML config three times and pushed a 30-record response over
its 60 KB budget; the config now appears once. Both problems were caught before
P+fix runs were counted: only runs of `3ae3fc5` are reported.

## Results

Score (mean ± 95% CI over 10 runs) · list-price cost per run. S8 is re-graded
with the shared quote rules (below).

| Task | Model | A | P | P+fix | P+new | P+lean |
|---|---|---:|---:|---:|---:|---:|
| S2a | Haiku | 0.51 ±0.09 · $0.165 | 0.48 ±0.10 · $0.036 | 0.36 ±0.07 · $0.044 | 0.51 ±0.11 · $0.083 | – |
| S2a | Sonnet | 0.56 ±0.12 · $0.086 | 0.56 ±0.10 · $0.211 | 0.46 ±0.07 · $0.194 | 0.51 ±0.08 · $0.259 | 0.42 ±0.10 · $0.180 |
| S2a | Opus | 0.82 ±0.05 · $0.489 | 0.82 ±0.07 · $1.009 | 0.84 ±0.08 · $0.881 | 0.78 ±0.07 · $0.894 | – |
| S2b | Haiku | 0.23 ±0.06 · $0.147 | 0.31 ±0.07 · $0.045 | 0.20 ±0.10 · $0.070 | 0.42 ±0.09 · $0.072 | – |
| S2b | Sonnet | 0.64 ±0.04 · $0.089 | 0.30 ±0.10 · $0.249 | 0.31 ±0.12 · $0.207 | 0.38 ±0.14 · $0.259 | 0.45 ±0.08 · $0.229 |
| S2b | Opus | 0.68 ±0.06 · $0.565 | 0.69 ±0.08 · $0.897 | 0.73 ±0.04 · $0.798 | 0.72 ±0.05 · $0.697 | – |
| S7 | Haiku | 1.00 ±0.00 · $0.065 | 1.00 ±0.00 · $0.042 | – | 1.00 ±0.00 · $0.157 | – |
| S7 | Sonnet | 1.00 ±0.00 · $0.039 | 1.00 ±0.00 · $0.289 | – | 1.00 ±0.00 · $0.615 | 1.00 ±0.00 · $0.052 |
| S7 | Opus | 1.00 ±0.00 · $0.087 | 0.99 ±0.01 · $0.154 | – | 1.00 ±0.00 · $1.216 | – |
| S8 | Haiku | 0.47 ±0.31 · $0.026 | 1.00 ±0.00 · $0.016 | – | 1.00 ±0.01 · $0.016 | – |
| S8 | Sonnet | 0.98 ±0.01 · $0.163 | 0.99 ±0.01 · $0.219 | – | 1.00 ±0.01 · $0.263 | 1.00 ±0.00 · $0.146 |
| S8 | Opus | 0.99 ±0.01 · $0.313 | 1.00 ±0.00 · $0.589 | – | 1.00 ±0.00 · $0.578 | – |
| S9 | Haiku | 0.52 ±0.06 · $0.177 | 0.99 ±0.02 · $0.061 | – | 0.93 ±0.08 · $0.064 | – |
| S9 | Sonnet | 0.82 ±0.16 · $0.205 | 1.00 ±0.00 · $0.511 | – | 0.97 ±0.07 · $0.501 | 0.99 ±0.03 · $0.428 |
| S9 | Opus | 1.00 ±0.00 · $0.359 | 1.00 ±0.00 · $1.097 | – | 1.00 ±0.00 · $1.248 | – |

### Baseline: who gains

- **Weak models gain capability.** Haiku with the plugin: S8 0.47 → 1.00
  (native WebFetch returns a summary, so quotes were empty or paraphrased), S9
  0.52 → 0.99 (native runs could not identify records by PMID), at 36–60% of
  the native cost. S7 was exact in both arms.
- **Strong models gain nothing, at higher cost.** Sonnet and Opus reach the same
  scores natively through E-utilities; the plugin cost them 1.3–9 times more.
  The exception is Sonnet S9 (0.82 → 1.00): native Sonnet lost state in some runs.
- **Recall is a retrieval problem.** Per included report: answered, seen in a
  tool result but dropped, or never seen. Sonnet S2b never saw 10.5 of 16
  reports with the plugin and 4.7 natively: the native strategy is ESearch for
  200 IDs plus ESummary titles over one broad query, the plugin arm ran three or
  four ranked searches of 100. Opus misses about one report in either arm.
- **Leaks.** Five of ten native Haiku S2a runs reached the source review; their
  recall without those runs is 0.46. No plugin run leaked.

### P+fix: a three-call notice does not change behaviour

The notice naming three calls to the complete set was seen and not followed by
Haiku or Sonnet, and its presence lowered Haiku's recall (S2a 0.48 → 0.36,
S2b 0.31 → 0.20): agents returned fewer records. Opus saved the pipeline in 4
of 20 runs and read the files instead of paging.

### P+new: one call to the complete set, responses inline

`unified_search(..., options="all")` makes the complete set one call, and
responses stay within the host's inline budget. Opus used `options="all"` in
all 20 recall runs (S2b 0.69 → 0.72), Haiku in about a third (S2b 0.31 →
0.42), Sonnet in 1 of 20. Inline responses removed the file-and-grep detour
(Sonnet S8 calls 17.8 → 4.0) but made strong models pay more: every page now
stayed in context. Sonnet S7 went from $0.29 to $0.62 a run (nine 40,000-character
record pages for a question about two fields of 62 records) and Opus S7 to $1.22.

### P+lean: lean scans and field projection

More than 20 requested records became one line per record without the
sections the search artifact keeps (provider metadata, provenance, diagnostics),
in compact JSON; `fetch_article_details(fields=...)` returns only the named
fields. Sonnet with the plugin:

| Task | Native cost | P → P+lean cost | Native score | P+lean score |
|---|---:|---:|---:|---:|
| S7 | $0.039 | $0.289 → $0.052 | 1.00 | 1.00 |
| S8 | $0.163 | $0.219 → $0.146 | 0.98 | 1.00 |
| S9 | $0.205 | $0.511 → $0.428 | 0.82 | 0.99 |
| S2a | $0.086 | $0.211 → $0.180 | 0.56 | 0.42 |
| S2b | $0.089 | $0.249 → $0.229 | 0.64 | 0.45 |

The acceptance bar for the fast and complete lanes (Sonnet with the plugin no
dearer than native, S2 recall not lower) is met for S8, nearly for S7, not for
S9 or S2. S7 now takes one projected call. S9 still pays for default responses
of up to 20 records: a 20-record summary response is about 43,000 characters,
of which about 17,000 are provenance, provider metadata and diagnostics.
S2 recall remains a search-strategy gap.

### Graders and the product check agree

`evidence_check` applies the S8 grader's rules as a product check. Replaying the
36 R1 S8 answers graded at the time through it disagreed with the grader on
quotes copied from the server's text, which keeps PubMed's inline markup
(`α<sub>2</sub>`) that E-utilities XML text drops. The grader was wrong: four
Opus plugin runs had one verbatim result quote marked ungrounded. Both now use
`domain.services.quote_grounding`, which folds inline markup and entities; the
analysis re-grades stored answers (`--regrade S8`) and all 36 replays agree.

## R2: the server as a hub

Sonnet lead, Haiku screeners, `scripts/benchmark_r2_hub.py`; round 1 on
`4346687` (n=1), round 2 on `7350e98` (n=2). **P-hub** adds one system
sentence naming `evidence_ledger` and the purpose searches.

| Task | A | P | P-hub |
|---|---|---|---|
| R2-screen (316 CLEF records; sensitivity / specificity) | 0.36–0.60 / 0.92–0.97 · $0.37–0.43 | 0.30–0.51 / 0.93–0.97 · $0.31–0.87 | 0.32–0.38 / 0.94–0.96 · $0.64–0.65 |
| R2-counter (contradicting trials found, of 5) | 5, 4, 3 | 2, 4, 4 | 3, 4 |
| R2-conflict (claim sides with correct direction) | 0.75, 0.88, 0.75 | 0.63, 0.63, 0.88 | 0.75, 0.75 |
| R2-consensus (Cochrane review cited, direction right) | 1.00 ×3 | 0.83 ×3 | 0.83 ×2 |

- **Coordination did not need the hub.** Every arm decided all 316 candidates
  with no record screened twice: the native planner split the list into three
  files. With the hub named, the team worked through the ledger (53–55 calls a
  run, complete, no duplicates) at twice the cost and no better sensitivity.
- **Purpose searches were never used,** not even by P-hub.
- **The consensus difference is a grader artifact.** Every arm stated all three
  directions correctly. On tranexamic acid the plugin arm cited a 2025
  systematic review, meta-analysis and guideline (PMID 40956301), newer than the
  2015 Cochrane review the gold accepts; the prompt asked for the most recent
  systematic review. The R2 prompt now asks for the Cochrane review.
- **The shared cache works and does not change cost.** The second R2-repeat
  session made no upstream PubMed call (cache hits 2 → 12) and was faster
  (10.7 s against 12.5 s without the cache) with identical, correct answers;
  token cost was the same.

## Decisions

1. **Keep the plugin's capability work** (identifiers, verbatim text, batch
   records, persistent state): it is what lifts Haiku to large-model quality.
2. **Make responses as small as the agent's question.** Lean scans and field
   projection fixed S7 and S8 for Sonnet. Next: make provenance, provider
   metadata and diagnostics opt-in for responses of up to 20 records too (the
   search artifact keeps them), which is what S9 still pays for.
3. **Recall needs a strategy, not a notice.** Opus adopts `options="all"`;
   Sonnet does not. Skills and host prompts for review work should state the
   complete-set call; the server cannot infer that intent from a ranked query.
4. **Keep the evidence ledger, check and cache as infrastructure, not as the
   headline.** R2 shows no score gain at this scale; their value is in
   guarantees R2 does not score (closure, quote checks at write time, conflict
   records, fresh retraction checks, fewer upstream calls). A larger R2
   (bigger candidate sets, dual review, several teams on one set) is needed
   before claiming more.

## Limitations

- Two recall topics, both diagnostic test accuracy reviews indexed before 2015.
- The leak count is a floor, and training-data memory of included studies cannot be removed.
- Keyless NCBI with a shared egress address: rate-limit errors affect both arms and are part of the result.
- S8 does not grade whether extracted values or effect directions are correct, only whether they are covered and grounded.
- One host (Claude Code); the plugin's skills were loaded in P, so P measures tools and skills together.
- P+lean ran for Sonnet only; R2 has one or two runs per cell, enough to see a direction, not to estimate an effect.
- Runs of different builds were not interleaved: later builds ran a few hours after the baseline, with up to four
  harness processes sharing NCBI's keyless rate limit.
