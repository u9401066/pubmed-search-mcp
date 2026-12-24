# Evidence ledger, purpose modules and the shared hub

Status: 2026-12-01. All five phases are implemented; phases 3 to 5 await their
R2 acceptance runs ([Phasing](#phasing-and-acceptance)). Evidence for the decisions below
comes from the [R1 harness report](../reports/claude_code_harness_r1_2026-12-01.md).

## Why: five levels from first principles

| Level | Question | Answer | Consequence for the design |
|---|---|---|---|
| 0 | Why search the literature? | To decide or support a claim under uncertainty | The product is a decision-ready evidence state, not an article list |
| 1 | What does a decision need? | Consensus, strength, conflicts, counter-evidence, gaps, recent change | Purpose modules: consensus, related, conflict, counter-evidence, gap, evolution |
| 2 | What is the unit of evidence? | A **claim** (population, intervention or exposure, comparator, outcome) and a **finding** (one study's direction and verbatim source text on that claim) | Claim, study and finding entities; several reports of one trial are one study |
| 3 | What makes evidence usable? | Complete coverage, independent studies, design, size, integrity, recency, and every finding traceable to verbatim text | Mostly deterministic signals the server computes better than a model |
| 4 | Who does what? | The agent judges meaning (does this study address the claim, in which direction, is this a real disagreement); the server enumerates, keeps the books, counts and verifies | Every module is server signals → agent judgment → server checks |
| 5 | What compounds? | A claim–evidence record that persists, is shared by several agents and is reused by the next question | The server is a hub: each use makes the ledger more complete and the next request cheaper |

Agents, like people, search for support. The costliest synthesis error is not a
missed supporting study but a missed contradicting one. The server runs and
records the counter-evidence search that agents do not run on their own.

## What R1 says

- **Weak models gain capability.** Haiku with the plugin matched the native
  large models on the grounded evidence table and on resuming a screening
  project at a fraction of the cost; native Haiku could not quote verbatim
  (WebFetch returns a summary) and could not identify records.
- **Strong models gain nothing yet, at higher cost.** Sonnet and Opus reach the
  same scores natively through E-utilities, and the plugin's large outputs made
  them several times more expensive.
- **Recall needs the complete set, and guidance does not change behaviour.**
  The best native strategy is ESearch plus ESummary over the full result set.
  A three-call recipe for the complete set was seen and ignored. The fixes are
  structural: responses within the host's inline budget, and
  `unified_search(options="all")`.

So the hub must be cheaper to use than doing the work natively, and its value
must be what native tools cannot give: shared state across agents and
sessions, checks, and the searches agents skip.

## Architecture

### Lanes into the hub

| Lane | Call | Returns |
|---|---|---|
| Ranked | `unified_search(query)` | the best records, within the host's inline budget |
| Complete | `unified_search(query, sources="pubmed", options="all")` | every PubMed record in pages, persisted as an exhaustive pipeline with a screening queue |
| Purpose | `unified_search(query, options="purpose:<name>")` | a ledger seeded by the purpose's searches, with its search log and the calls that work it |
| Check | `evidence_check(items, expected_pmids)` | verdicts on an answer's PMIDs, quotes, numbers and coverage |

### Evidence ledger

One ledger per research question, owned by the tenant, in one SQLite file per
tenant (`<tenant data dir>/evidence_ledgers.sqlite`) with the journal pattern
of the screening log and the research workspace: one transaction per command,
`BEGIN IMMEDIATE` for writes, so several agents and processes can share it.

| Table | Holds |
|---|---|
| `ledgers` | id, question, reviews per record (1 or 2), lease seconds, created, closed, close status and note |
| `claims` | claim id, text, optional population, intervention, comparator, outcome |
| `records` | PMID, title, year, journal, design family, integrity status, and every search arm that found it |
| `searches` | each seed search: purpose, arm, PubMed query, total count, records added, time — the search log |
| `dispositions` | append-only include or exclude per record, with reason, agent and an idempotency key |
| `findings` | append-only direction per study and claim, effect text, quote, quote field, verified flag, agent, idempotency key |
| `links` | a report PMID and the study it belongs to (several reports of one trial) |
| `adjudications` | the resolution of a screening or finding conflict |
| `leases` | work items held by an agent until an expiry time |

Directions are `supports`, `refutes`, `no_difference`, `mixed` and
`not_addressed`. A study is keyed by its primary PMID; `link` attaches further
reports to it, and only the agent links (the server never merges silently).

### Work queue for several agents

- **Items.** A record needs `reviews_per_record` dispositions from distinct
  agents (screen items). An included study needs a finding for every claim
  (extract items). Disagreeing dispositions, or findings with different
  directions on the same study and claim, are conflicts (adjudicate items).
- **Leases.** `next_batch` leases up to 15 items of one kind to an agent for
  `lease_seconds` (default 900) and returns them with title and abstract.
  Another agent's `next_batch` skips leased items; an expired lease returns the
  item to the queue, so a stalled agent does not block the others. Submitting
  an item leased to another agent is refused until the lease expires.
- **Idempotency.** Each disposition and finding carries a client
  `submission_id`; a retried call is a replay, never a double count, and a
  reused id with different content is refused.
- **Checks at write time.** A finding's quote must be verbatim in the record's
  title or abstract (`domain.services.quote_grounding`); a quote from full text
  is accepted only when declared (`quote_field: "full_text"`) and stays marked
  unverified in every summary.
- **Closure.** `close` refuses while a record lacks its dispositions, an
  included study lacks a finding for a claim, or a conflict is open, and lists
  the blockers. `force: true` with a note closes it as incomplete, and the
  status says so.

Typical team: a planner (Sonnet or Opus) creates the ledger, states the claims,
seeds it and adjudicates; several screeners (Haiku) loop `next_batch` and
`record` in parallel; the server keeps the books.

### Recall completion

An agent can judge what it reads, but it cannot know what its query missed. The
includes point at the missing studies, and the ledger already holds the
includes. `expand` (`recall-expand/1`) adds one round of candidates:

1. **Seeds** are the ledger's effective includes (at most 500).
2. **Neighbours** are each seed's references and citing papers (iCite, plus
   PubMed's links where iCite lists no references) and PubMed's 100 most similar articles with their scores.
3. **Rank.** A candidate's citation score is the sum over the seeds it is linked
   to of 1 / √(size of that seed's neighbourhood), so a link to a paper cited by
   thousands counts less. Its similarity score is the sum of the seeds'
   normalized similarity. Reciprocal rank fusion (k = 60) joins the two orders.
4. **Round.** The best 50 records the ledger does not hold are added with
   `found_by: expand:round-N` and logged as a search. `next_batch` hands them
   out before anything else.
5. **Stop.** After two fully screened rounds without an include the plan is
   finished; `next_batch` and `close` report it. The server neither includes nor
   closes on its own.

Records of a round do not enter the stopping rules of the first-pass queue,
which reason about one ranked list. `seed` with `decision` imports a screening
done elsewhere, so a finished review can be completed without screening it
again; imported decisions stay out of those rules for the same reason.

The ranking was designed on 25 CLEF reviews and tested unchanged on 15 SYNERGY
reviews ([report, 繁中](../reports/recall_completion_2026-12-23.md)). It cannot
find a study with no citation or similarity link to any include. In R6, Opus
with a shell recovered as many missed studies without the plugin as with it:
it follows citations with its own scripts, and most studies that `expand`
surfaced beyond that were read and excluded.

### Service desk: checks before delivery

`evidence_check` (shipped) applies the R1 graders as a product check: cited
PMIDs exist, quotes are verbatim in the title or abstract, reported numbers are
inside their quotes, retracted records and notices cited as studies are
flagged, and an expected set is covered exactly once. The ledger's `check`
runs it over every recorded finding with fresh PubMed records, so a retraction
published after the finding was recorded is caught.

### Shared cache and request coalescing

PubMed records are public. The server keeps one cache of `fetch_details`
records by PMID for every tenant and agent
(`<data dir>/public/records.sqlite`), each entry with `fetched_at`.
Concurrent requests for the same PMID share one upstream call (in-flight
coalescing), which matters when a team of agents works one set under NCBI's
three requests per second. Entries older than `PUBMED_RECORD_CACHE_TTL_HOURS`
(24) are refetched, and checks that depend on integrity status (`evidence_check`,
the ledger's `check`) always read fresh records. Hits, misses and coalesced
requests are counted for the harness. Ledgers, decisions and queries stay
inside the tenant; only PMIDs reach the shared store, and
`PUBMED_RECORD_CACHE=off` disables it.

### Purpose modules

Each purpose is a retrieval recipe (server), deterministic signals (server), a
judgment protocol (agent) and an output with guarantees (server). Recipes are
PubMed queries built from the claim or query (`base`); each arm's query, count
and added records go into the search log, so "searched, none found" is a
recorded result, not an omission.

| Purpose | Recipe arms (PubMed) | Signals | Agent judges | Output and guarantee |
|---|---|---|---|---|
| `counter` | `base AND` negated-result terms (no effect, no difference, not significant, failed, harm, increased risk, adverse); `base AND` Comment, Letter or Editorial; `base AND` retraction, expression of concern or erratum; `base AND` stopped early or terminated | comment links, integrity, design | whether each item disputes the claim | the counter-evidence log by arm, each disputing finding with its quote |
| `conflict` | `base AND` primary-study designs (randomized trials, cohort, case-control), up to 500 records | design, size, year | direction and population of each study | conflict pairs: opposite directions on one claim, both quotes |
| `consensus` | `base AND` systematic review, meta-analysis or guideline; `base AND` randomized trial | design level, recency | each review's conclusion direction | direction counts by design, the newest review, studies published after it |
| `gap` | count-only `base AND row AND column` over a grid | counts per cell | which empty cells matter | an evidence gap map; zero cells listed |
| `related` | PubMed similar articles, citing articles and references of seed PMIDs | the relation that found each record | relevance | a de-duplicated neighbourhood with reasons |
| `evolution` | `base` by publication year | records per year, records since a date | whether a change reverses a conclusion | what appeared since the last review |

The server never decides consensus or conflict by itself; it computes the
structure the agent's judgment fills and checks what the agent writes.

## MCP surface

- `unified_search` options: `all` (shipped) and `purpose:<name>` for
  `counter`, `conflict`, `consensus`, `evolution`. A purpose search creates or
  reuses the ledger `purpose-<name>-<hash of query and years>`, seeds it and
  returns the search log with the calls to add claims, screen and summarize.
- `evidence_ledger(request={"action": ...})`, in the style of
  `pipeline_screening` and `research_workspace`:

| Action | Does |
|---|---|
| `create` | a ledger with a question, claims, reviews per record and lease seconds |
| `seed` | add records from PMIDs, a saved pipeline's latest run, or a purpose recipe (`purpose`, `query`, optional `rows`/`columns` for `gap`, `pmids` for `related`); `decision` imports PMIDs or a pipeline as already screened |
| `expand` | add one ranked round of records linked to the includes (`limit`, `max_year`) |
| `next_batch` | lease the next items of a kind (`screen`, `extract`, `adjudicate` or `auto`) to an `agent` |
| `record` | submit dispositions and findings for leased items |
| `adjudicate` | resolve a conflict |
| `link` | attach report PMIDs to a study |
| `summary` | progress, claim × direction counts by design, conflicts, search log, integrity flags |
| `check` | `evidence_check` over every finding with fresh records |
| `close` | close when complete, or force with a note |
| `list` / `read` | ledgers of the tenant; one ledger's claims and search log |

- `evidence_check` (shipped), usable without a ledger.

The tool count rises by one, to 46. R1 found tool discovery is not the
bottleneck; per-call output size is, and every action returns a budgeted page.

## R2 harness tasks

R2 runs in `scripts/benchmark_r2_hub.py`, which reuses the R1 runner. A task is
one or more Claude Code sessions; multi-agent tasks start the screeners in
parallel. The plugin arm shares one server data directory across the sessions
of a run; the native arm shares one working directory and may coordinate
through files. Gold is fixed in the script and checked live against PubMed at
grading time; no model judges.

A third arm, `P-hub`, adds one system sentence naming the ledger and the
purpose searches. R1 showed agents rarely adopt a tool from its description
alone, so `P-hub` measures the hub's value once agents know it exists and is
reported apart from the blind `A` and `P` arms.

| Task | Sessions | Measures | Gold |
|---|---|---|---|
| `R2-screen` | planner, then three screeners in parallel, then planner | include/exclude of every candidate of a CLEF TAR 2017 topic against abstract-level judgments; every record decided; cost and wall time per correct decision | CLEF abstract qrels (pinned commit and SHA-256, like R1) |
| `R2-counter` | one | for claims later contradicted, whether the contradicting trials appear in the answer as disputing | landmark contradicting PMIDs |
| `R2-conflict` | one | for claims with a documented reversal, both sides' landmark PMIDs with opposite directions | landmark pairs |
| `R2-consensus` | one | the latest high-level review is cited and its direction stated | review PMIDs and directions |
| `R2-gap` | one | the zero cells of a population × intervention grid | PubMed counts at grading time |
| `R2-repeat` | two in sequence, related questions | upstream requests and time of the second session; identical answers | cache counters in the shared data directory |

## Phasing and acceptance

Outcomes so far are in the [R1 report](../reports/claude_code_harness_r1_2026-12-01.md):
phase 1 is met for S8 and nearly for S7 once scans became lean and records
projectable, not yet for S9 or S2; phase 2 is met; R2 (n=1–2) ran phases 3 and
4 end to end. Agents told about the ledger screened through it completely and
without duplicates but did not close it, and native teams split the same work
through files at half the cost; the cache removed every upstream call of a
repeat session without changing token cost; purpose searches were not used.

1. **Fast and complete lanes** (shipped): response budget; `options="all"`.
   Accept: Sonnet with the plugin costs no more than native Sonnet per R1 task,
   and its S2 recall is not lower (R1 re-test).
2. **Service desk** (shipped): `evidence_check`. Accept: reproduces every R1
   grader verdict on the R1 answers — met for all 36 graded S8 answers once
   the grader folded inline markup.
3. **Ledger and queue** (implemented: `evidence_ledger`). Accept: `R2-screen` runs end to end with a closure
   guarantee and no item decided twice by one agent.
4. **Shared cache and coalescing** (implemented: `PUBMED_RECORD_CACHE`). Accept: `R2-repeat` shows fewer upstream
   requests with identical answers and recorded `fetched_at`.
5. **Purpose modules** (implemented as ledger seeds and `unified_search`
   options): counter-evidence and conflict first, then consensus, gap, related
   and evolution. Accept: each purpose's R2 task beats the native
   arm for Sonnet without a cost increase.
