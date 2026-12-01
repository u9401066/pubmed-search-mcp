# Claude Code harness R1 — 2026-12-01

R1 asks whether Claude Code with pubmed-search-mcp produces better literature
work than Claude Code without it, on tasks chosen where the two should differ
by construction. It extends the [R0 pilot](claude_code_harness_pilot_2026-11-25.md),
whose tasks were lookups that native tools also handle. The plan is in
[AGENT_HARNESS_EVAL.md](../design/AGENT_HARNESS_EVAL.md).

<!-- RESULTS: summary paragraph filled in after the matrix -->

## Setup

- **Host:** Claude Code 2.1.333, headless (`claude -p`), subscription login, default effort.
- **Models:** `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`; 10 repeats per model × task × arm.
- **Arms:** **A** native tools only (WebSearch, WebFetch, ToolSearch, Read, Glob, Grep; S9 adds Write and Edit);
  **P** the plugin as a Claude Code user installs it: the MCP server with shipped tool descriptions plus the
  packaged skills (`--plugin-dir plugins/pubmed-search`). **P+fix** is P after the completeness change below.
- **Server:** this repository at `e801984` (P) and `3ae3fc5` (P+fix), from separate git worktrees so code
  changed during the run could not leak into either arm. Local MeSH vocabulary installed (hybrid mode).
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

<!-- table of smoke scores filled from the run log -->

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

<!-- RESULTS: matrix tables, P vs A differences, P+fix vs P, loss stages, cost -->

## Limitations

- Two recall topics, both diagnostic test accuracy reviews indexed before 2015.
- The leak count is a floor, and training-data memory of included studies cannot be removed.
- Keyless NCBI with a shared egress address: rate-limit errors affect both arms and are part of the result.
- S8 does not grade whether extracted values or effect directions are correct, only whether they are covered and grounded.
- One host (Claude Code); the plugin's skills were loaded in P, so P measures tools and skills together.
