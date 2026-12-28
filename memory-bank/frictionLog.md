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

### F2 - get_article_references returns nothing for most papers (closed)

- **Evidence:** R3 S10 P (no guidance), 5 runs: 9.2 `empty` results per run,
  all from `get_article_references`, and 11.0 `web_fallback` calls per run
  (Opus fetched E-utilities and iCite by hand instead).
- **Hypothesis:** the tool reads PubMed elink `pubmed_pubmed_refs`, which only
  has references deposited in PMC; iCite has references for far more papers.
- **Fix:** fall back to iCite references when elink has none, and say which
  source answered.
- **Re-measured:** R5 S10 P, 5 runs: 0 `empty`, 0 `web_fallback` per run.
  Mostly because Opus now builds a chronicle instead (F3); only one run
  called `get_article_references`, and it returned references.

### F3 - Opus does not pick the chronicle or the ledger by itself (closed for the chronicle; see F7 for the ledger)

- **Evidence:** R3 S10 P and S11 P, 10 runs: no run called
  `build_research_chronicle` or `evidence_ledger`.
- **Hypothesis (information scent):** the tool descriptions lead with storage
  ("persisted, versioned") instead of the tasks they answer (who was first,
  who built on whom, screening a large set).
- **Fix:** lead the descriptions and server instructions with the tasks.
- **Re-measured:** R5 S10 P, 5 runs: `build_research_chronicle` in 5/5
  (R3: 0/5), 8.0 calls per run (R3: 31.6), same score (0.973). R5 S12 P,
  2 runs: both loaded the `evidence_ledger` definition and chose
  `fetch_article_details` with `fields=title` instead; that is F7, not scent.

### F4 - single-agent ledger screening is expensive (open; first hypothesis refuted)

- **Evidence:** R3 S11 P-guided, 5 runs: 34.8 calls and 14.0 `large_results`
  per run, $3.23 per run (5.6x the native arm) for 348 records. Every round
  is `next_batch` then `record`.
- **Hypothesis:** round trips, not the batch payload, dominate: each round
  re-sends the whole conversation.
- **Fix:** `record` can return the next batch in the same reply.
- **Re-measured:** R5 S11 P-guided, 3 runs: 20.0 calls per run (R3: 34.8)
  but $3.18 per run (R3: $3.23). Round trips were not the cost.
- **New hypothesis:** every abstract read stays in the context and is
  re-read on each later turn (about 44k characters per batch, 1.01M input
  tokens per run), so cost grows with records read times turns remaining.
  S12 P-guided: 2.27M input tokens per run, 2.6x the native arm's cost.
- **Next fix (R6):** screen each batch in a fresh subagent context (the
  ledger's leases already support several agents), the coordinator keeping
  only counts and decisions.
- **Re-measure:** cost and recall per run on S11 and S12 P-guided.

### F5 - ledger inputs that agents commonly write are refused (closed)

- **Evidence:** R3 S11 P-guided: 2 `error` results, both `invalid_input`:
  newline-separated PMIDs as one string in `seed`, and `list` given a
  `ledger` field.
- **Fix:** accept comma- or whitespace-separated PMID strings where a PMID
  list is expected. `list` already named its allowed fields
  (`allowed_fields`), so it needed no change.
- **Re-measured:** R5 S11 P-guided, 3 runs: 0 `error` (R3: 0.4 per run).

### F6 - refusal reasons hidden behind a generic message (fix in 0.19.0)

- **Evidence:** code review (0.19.0) reproduced several tools turning a
  service's explicit refusal into "could not be completed": chronicle
  topic ambiguity, OpenURL preset without `base_url`, a pipeline `stop_at`
  typo. 0.18.0 had already fixed one instance (`ChronicleScopeError`).
- **Fix:** one shared `PublicRequestError`; tools show its message.
- **Re-measure:** no harness task triggers it yet; pinned by tests.

### F7 - no cheap first pass in the ledger, so Opus screens titles by hand (title pass shipped; not chosen by an agent with a shell)

- **Evidence:** R5 S12 P (no guidance, 2,074 candidates), 2 runs: both
  loaded the `evidence_ledger` definition, then fetched every title with
  `fetch_article_details` (`fields=title`, 6-7 calls, some lists re-fetched
  because replies are budgeted) and abstracts for 45-80 borderline records.
  F2 0.585, recall 0.77, $1.94, 3 minutes. Guided ledger screening reached
  recall 0.91 at $5.40. Every record missed in all 8 S12 runs had been shown
  to the agent: the losses were screening judgments, not stopping.
- **Hypothesis:** the ledger only offers abstract batches, the costliest
  first pass; Opus prefers a title pass when it pays for its own context.
- **Fix candidates:** a title-only first pass in `next_batch`, with
  abstracts only for records kept at the title stage; and/or F4's subagent
  screening.
- **Re-measured:** R9 with a shell and the title pass shipped since: ledger
  unprompted 0/3, guided recall 0.91 at $2.85 per run (alone 0.91 at $2.37).
  Other model version, so the change is not credited to the title pass
  (`docs/reports/screening_shell_2026-12-28.md`).

### F8 - screening losses are judgments the agent never revisits (open)

- **Evidence:** all 12 final includes missed in 11 guided ledger runs (R3 and
  R5) had been read and excluded. Ranking each run's exclusions by a
  cross-fitted learner put 9 of 12 in the first 20 (0.6 expected by chance);
  they are three distinct studies, and PMID 9877135 ranked 113-319.
- **Hypothesis:** showing at most 20 doubtful exclusions before closing
  recovers part of the loss at small cost.
- **Fix candidate:** a second-look list at close.
- **Re-measure:** S12 P-guided F2 and cost with and without the list
  (`docs/reports/second_look_2026-12-22.md`).

### F9 - recall completion surfaces studies that the agent then excludes (open)

- **Evidence:** R6 (six reviews, 48 missed studies, first full round). With
  guidance 34 of the missed PMIDs appeared in tool output against 26 for Opus
  alone with a shell, but 22 against 20 were returned. Most of the difference
  was read and excluded; several old records have no abstract.
- **Hypothesis:** reading the full text before excluding a doubtful record
  recovers part of it. Finding more candidates will not.
- **Fix candidate:** the skill now asks for that when an abstract is missing or
  silent on a criterion; the ledger itself only knows include and exclude.
- **Re-measure:** S13 P-shell-guided, returned out of surfaced.

### F10 - importing a finished screening costs a PMID paste (open)

- **Evidence:** R6: agents pasted lists of hundreds of excluded PMIDs into
  `seed`; guided runs cost 2.7 times the runs without the plugin.
- **Fix candidate:** import a PubMed query's whole result as screened in one
  call (`seed` with `pipeline` and `decision` needs a saved run first).
- **Re-measure:** S13 P-shell-guided cost.

### F11 - the command does not reach trial registries or MeSH (open)

- **Evidence:** blind re-test (2026-12-24, ten tasks). On the trial-watch task
  the command led own scripts by 1 point (84 against 83); on the other nine by
  23 to 39. The evaluator wrote code for ClinicalTrials.gov and for preprints
  outside PubMed. The strategy evaluator had to know the right MeSH heading.
- **Hypothesis:** a registry search with allocation, status, results and linked
  PMIDs, and a MeSH lookup, remove most of the remaining scripting.
- **Fix candidate:** `trials` and `mesh` subcommands over the existing services.
- **Re-measure:** the same two task types with new topics
  (`docs/reports/tool-preference-2026/`).

### F12 - nobody chose the MCP server first when a command was offered (open)

- **Evidence:** same re-test: first choice 10 of 10 for the command, 0 for the
  server, although the server scored above own scripts on 9 of 10 tasks. Two
  complaints recur: replies cut by size need several calls, and the ledger's
  schema has to be read before its first use.
- **Hypothesis:** in a host with a shell the server's part is state and checks
  (ledger, chronicle, `evidence_check`), not retrieval.
- **Re-measure:** unprompted adoption in a real host with only the plugin
  installed.

### F13 - an unprompted agent never runs the command, and the plugin costs more (adoption fixed, cost open)

- **Evidence:** R8 pilot (2026-12-24, ten tasks, both arms 10 of 10 perfect):
  $5.52 with the plugin, $4.28 without. No run used `pubmed-search` for data, one
  looked at `-h`, none opened a skill. MCP tools were used in 6 tasks, where one
  call answers. First request: +3,100 tokens for the server (full profile),
  +1,450 for skill descriptions, +2,900 because the baseline had no Skill tool.
- **Hypothesis:** the instructions have 24,257 characters and Claude Code reads
  4,096; the command is one line in the middle. Known APIs win over an unknown
  command unless its gain is stated first.
- **Fix candidate:** short instructions that lead with the command and what a raw
  API call misses; the long guide as a resource; shorter skill descriptions.
- **Fix:** instructions of 1,896 characters that lead with the command, the guide
  as `pubmed://guide`, skill descriptions halved (0.21.0).
- **Re-measured (same ten tasks, once per arm):** command used in 10 of 10; cost
  ratio 1.13 (0.94-1.34); start-up overhead 4,570 to 2,540 tokens.

### F14 - unreadable articles take 25 to 60 seconds, tables come one per call (fixed)

- **Evidence:** F13 re-run: an agent wrapped `fulltext` in `timeout 55` and lost
  the reason and the links; another asked four articles for tables 1 to 6 in 24
  calls. PMC2390935 took 51.5 s to report that PMC does not allow the text.
- **Fix candidate:** stop at an authoritative refusal; several tables per call.
- **Fix:** refusal after about 15 s with what was not waited for; `--table 1,3`
  or `all` in one read (0.21.0).
- **Re-measured:** 33010974 is refused in 13 s. In this container pages and PDFs
  stay unreadable by default, because the server connects to the address it has
  checked and the proxy refuses that; `PUBMED_TRUST_OUTBOUND_PROXY` opts in.

### F15 - deductions in the satisfaction survey (fixed, not yet rated again)

- **Evidence:** ten pilot tasks, rated by the session that finished them
  (`docs/reports/noninferiority-pilot-2026/satisfaction.json`). The command got
  76 to 94 and was the first choice for next time in 8 of 9 tasks; raw APIs got
  up to 100.
- **Fixed:** wrong fields hidden behind a retraction verdict, an unindexed phrase
  said to match nothing, no closest passage for a failed quote, reference-list
  hits in `--grep`, no source per citation link, no outcomes of a registration,
  long `get_fulltext` reply without a text.
- **Open:** posted registry results by arm; finding the source of a whole
  sentence.
- **Re-measure:** new tasks only; these ten are spent.

### F16 - deductions in the gate-1 survey (fixed, not yet rated again)

- **Evidence:** 20 new tasks on 0.21.0
  (`docs/reports/noninferiority-gate1-2026/satisfaction.json`): command 83.6
  (60 to 95), MCP tools 67.8 (42 to 88), own API calls 81.5. Lowest: a table of
  several panels printed only its first one without a word (60); papers cited by
  their Spanish title were "not found" (62); `get_fulltext` answered twelve
  unreadable papers at length (42 to 64).
- **Fix:** 0.22.0, list in `docs/reports/noninferiority_gate1_2026-12-25.md`.
  The first repairs broke two correct verdicts in reference checking; only a row
  by row comparison with the released version showed it.
- **Open:** posted registry results by arm; pictures over MCP; the source of a
  whole sentence.
- **Re-measure:** gate 2, new tasks only.

### F17 - deductions in the first batch of gate 2 (fixed, not yet rated again)

- **Evidence:** 20 harder tasks on 0.22.0
  (`docs/reports/noninferiority-gate2a-2026/satisfaction.json`): command 85.3
  (71 to 100), own API calls 89.8. Lowest: table rows from `--grep` without
  headings (71); 43 PMIDs in one argument failed with a wrong reason (77);
  reference lists without some cited books; an unknown author searched by the
  initials alone.
- **Fix:** 0.23.0, list in `docs/reports/noninferiority_gate2a_2026-12-25.md`.
  The first repairs again broke things that worked (a search for `BRAFV600E`
  found 7 instead of 136 passages), found only by comparison with the release.
- **Open:** three tasks did not use the command, from habit or doubt whether it
  has the dates; posted registry results by arm; supplements are named, not read.
- **Re-measure:** the other 40 tasks of gate 2.

### F18 - obstacles in the second batch of gate 2 (fixed, not yet measured again)

- **Evidence:** 20 transcripts on 0.23.0
  (`docs/reports/noninferiority-gate2b-2026/runs.json`). Data came from the
  command in 17 tasks, but 11 of these also called the raw APIs: written before
  the help was read (4), for columns we lacked (ORCID, received and accepted
  dates, MeSH years), or to check our links (3, no difference).
- **Fix:** 0.24.0, list in `docs/reports/noninferiority_gate2b_2026-12-26.md`.
- **Open:** supplements are named with their address, not read; status as of a
  date in `check-refs`; an agent that writes raw calls before reading any help.
- **Re-measure:** the last 20 tasks of gate 2.

### F19 - deductions in the last batch of gate 2 (fixed, not yet measured again)

- **Evidence:** 20 ratings and transcripts on 0.24.0
  (`docs/reports/noninferiority-gate2c-2026/satisfaction.json`). Command 84,
  own API calls 83. Largest deductions: no grants column (20), abstract only for
  articles PMC shows as a page (20 and 12), another journal passed as OK (12).
- **Fix:** 0.25.0, list in `docs/reports/noninferiority_gate2c_2026-12-26.md`.
- **Open:** journal lookup, batch lookup of genes and variants, records outside
  PubMed; three agents wrote raw calls from habit without reading any help. A
  `bin/` directory in the plugin would put the command on the PATH, but claude.ai
  and Cowork do not install a plugin that has one.
- **Re-measure:** the next benchmark step, when its cost is approved.

### F20 - deductions in the comparison of two arms (fixed, not yet measured again)

- **Evidence:** 39 transcripts and 11 ratings on 0.25.0
  (`docs/reports/noninferiority-duel-2026/satisfaction.json`). Command 85, own API
  calls 80 with the plugin and 83 without. 32 deductions, all reproduced, some twice.
- **Fix:** 0.26.0, list in `docs/reports/noninferiority_duel_2026-12-27.md`.
- **Open:** phrase search in open full texts, batch lookup of genes and variants,
  records outside PubMed, context width for `fulltext --grep`; an agent reads
  three to six help pages before it starts and fetches the same data twice to
  check ours.
