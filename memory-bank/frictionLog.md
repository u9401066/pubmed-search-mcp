# Agent Friction Log

What agents actually hit when they use this server, kept so a later session
(with no memory of this one) can continue. Each entry is evidence first, then
the hypothesis, the fix and the re-measurement that decides whether the fix
worked. A self-report from the model that built the tool is not evidence; a
transcript count is.

## How entries are produced

- Run the Claude Code harness (`scripts/benchmark_claude_code_harness.py`),
  then `scripts/analyze_claude_code_harness.py --run ... --output summary.json`.
- The summary's `friction` section classifies every tool call with fixed rules
  (`friction_trace`): `error`, `spilled` (the host saved the result to a file),
  `spill_read`, `wasted_repeat`, `empty`, `web_fallback` (web calls in a run
  that also used this server), plus `large_results` and server-tool adoption
  per cell.
- An entry closes only when a re-run of the same cell moves its number.

## Entries

### F1 - chronicle structure spilled to a file (closed)

- **Evidence:** R3 S10 P-guided, 5 runs: 1.0 `spilled` and 2.6 `spill_read`
  per run; 8.2 calls per run. The structure reply was 74,977 characters.
- **Hypothesis:** a third of the reply was artifact locator text.
- **Fix:** 0.17.0 compact artifact reference and budgeted JSON.
- **Re-measured:** R3 S10 P-guided after the fix, 5 runs: 0 friction of any
  kind, 5.2 calls per run.

### F2 - get_article_references returns nothing for most papers (fix in 0.19.0)

- **Evidence:** R3 S10 P (no guidance), 5 runs: 9.2 `empty` results per run,
  all from `get_article_references`, and 11.0 `web_fallback` calls per run
  (Opus fetched E-utilities and iCite by hand instead).
- **Hypothesis:** the tool reads PubMed elink `pubmed_pubmed_refs`, which only
  has references deposited in PMC; iCite has references for far more papers.
- **Fix:** fall back to iCite references when elink has none, and say which
  source answered.
- **Re-measure:** R5 adoption arm (S10 P): `empty` and `web_fallback` per run.

### F3 - Opus does not pick the chronicle or the ledger by itself (open)

- **Evidence:** R3 S10 P and S11 P, 10 runs: no run called
  `build_research_chronicle` or `evidence_ledger`.
- **Hypothesis (information scent):** the tool descriptions lead with storage
  ("persisted, versioned") instead of the tasks they answer (who was first,
  who built on whom, screening a large set).
- **Fix:** lead the descriptions and server instructions with the tasks.
- **Re-measure:** R5 adoption arm: share of runs using each tool unprompted.

### F4 - single-agent ledger screening is expensive (open)

- **Evidence:** R3 S11 P-guided, 5 runs: 34.8 calls and 14.0 `large_results`
  per run, $3.23 per run (5.6x the native arm) for 348 records. Every round
  is `next_batch` then `record`.
- **Hypothesis:** round trips, not the batch payload, dominate: each round
  re-sends the whole conversation.
- **Fix:** `record` can return the next batch in the same reply.
- **Re-measure:** calls and cost per run on S11 P-guided.

### F5 - ledger inputs that agents commonly write are refused (open)

- **Evidence:** R3 S11 P-guided: 2 `error` results, both `invalid_input`:
  newline-separated PMIDs as one string in `seed`, and `list` given a
  `ledger` field.
- **Fix:** accept comma- or whitespace-separated PMID strings where a PMID
  list is expected, and name the allowed fields of the chosen action.
- **Re-measure:** `error` per run on S11 P-guided.

### F6 - refusal reasons hidden behind a generic message (fix in 0.19.0)

- **Evidence:** code review (0.19.0) reproduced several tools turning a
  service's explicit refusal into "could not be completed": chronicle
  topic ambiguity, OpenURL preset without `base_url`, a pipeline `stop_at`
  typo. 0.18.0 had already fixed one instance (`ChronicleScopeError`).
- **Fix:** one shared `PublicRequestError`; tools show its message.
- **Re-measure:** no harness task triggers it yet; pinned by tests.
