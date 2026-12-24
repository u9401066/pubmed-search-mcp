---
name: pubmed-evidence-ledger
description: "Shared evidence ledger for one research question, worked by one or several agents. Use when a set of included studies must be complete (finding studies the search missed), when screening a candidate set too large to read in one pass (hundreds to thousands of records), screening with a team of agents, building an evidence table that must cover every study, or looking for counter-evidence, conflicting results, consensus, evidence gaps or what changed. Triggers: 漏掉的研究, missed studies, snowballing, citation searching, 補漏, 篩選, 分工, 多個 agent, team screening, evidence table, counter-evidence, 反證, 衝突, consensus, 共識, gap map, 證據缺口"
---

# Evidence ledger

`evidence_ledger(request={"action": ...})` keeps one research question's evidence on the server: claims, candidate records, include/exclude decisions, findings (a direction per study and claim with a verbatim quote) and every search that found records. Agents judge; the server keeps the books, hands out work so agents working at the same time never duplicate it, checks quotes, and refuses to close while anything is open.

## Lead agent

1. Create the ledger with the question and the claims to judge:
   `{"action":"create","ledger":"iqcode-dementia","question":"...","claims":["IQCODE detects dementia in secondary care"]}`.
   Use `"reviews_per_record": 2` for independent dual screening.
2. Seed it from one source per call:
   - `"pmids": [...]` (a list you already have, up to 10,000);
   - `"pipeline": "<name>"` (`unified_search(..., sources="pubmed", options="all")` saves the complete PubMed set as a pipeline);
   - `"purpose": "counter" | "conflict" | "consensus" | "evolution"` with `"query"`; `"related"` with `"seed_pmids"`; `"gap"` with `"query"`, `"rows"` and `"columns"` (`{label: PubMed clause}`).
   Every purpose search is logged with its count; "searched, none found" is a result to report.
   A `gap` grid also counts each non-empty cell's reviews and other secondary papers: cells carry `secondary` and `primary_estimate`, and `review_only_cells` lists cells with reviews but no primary study (reviewed often, studied rarely). A cell in `split_unavailable_cells` has no split because PubMed ignored part of the type filter; do not call it review-only. For gaps in how a field developed (research lines that do not cite each other, stalled lines, gaps stated in recent reviews) use the chronicle's `output="structure"` `gaps` instead.
   To bring in records that were screened elsewhere, add `"decision"`: import the includes first (`"pmids": [...], "decision": "include"`), then the rest of the search (`"pipeline": "<name>", "decision": "exclude"`). A decision the ledger already holds is never overridden.
3. Tell the team the ledger name and to use their own `agent` label.

## Every agent (screeners, extractors)

Loop until `next_batch` returns no items, or until you stop early on a met stopping rule (below):

```text
evidence_ledger(request={"action":"next_batch","ledger":"iqcode-dementia","agent":"screener-2","kind":"screen"})
evidence_ledger(request={"action":"record","ledger":"iqcode-dementia","agent":"screener-2","next_limit":25,
  "dispositions":[{"pmid":"12345678","decision":"include","reason":"IQCODE vs clinical diagnosis, memory clinic"}]})
```

- `next_limit` on `record` returns your next batch in the same reply (when nothing was rejected), so each batch costs one call. Seed `pmids` may be a list or one string separated by commas, semicolons or line breaks.

- When most of a batch goes out for one reason, list only the others under `dispositions` and add `"exclude":"456,789","reason":"not a diagnostic study"`: the PMIDs you name are excluded with that reason, a PMID in both keeps the decision under `dispositions`, and a PMID in neither list stays undecided.

- To skim many records first, ask for titles: `{"action":"next_batch","ledger":"iqcode-dementia","agent":"screener-2","titles_only":true,"limit":200}`. Record the clear excludes, then call `next_batch` without `titles_only` for the abstracts of the ones you still hold. Decisions taken when the ledger had shown you only the title are marked and counted in `progress.decided_on_title_only`; report them as title screening, never as abstracts read.
- A batch is leased to you (15 minutes by default). Submit what you were given; asking again returns your held items first.
- Screening batches are ordered, likely includes first: each item carries `priority_rank` and the batch says `prioritized_by` (`basis`, `deciders`, `labels`). Until the ledger holds one include and one exclude the order comes from word overlap with the ledger question; from then on a classifier retrained on the decisions already recorded ranks the queue, so record decisions promptly and the order improves. When the server also runs an optional decision model, items may carry `model_priority.score` before the classifier takes over. Neither the rank nor the score is a probability of inclusion: never exclude or include on them. Nothing is excluded by the order. Never stop because one batch looks irrelevant.
- Prioritized screen batches carry `stopping`: the rules met (`budget`, Cormack and Grossman 2016; `consecutive_excludes`, 100 excludes since the last include), `screened`, `unscreened` and `since_last_include`. In replays on 12 CLEF TAR 2017 reviews, stopping at the first rule met screened 38% of records on average and kept at least 98% of the final includes (with the reviewers' own decisions). Stopping early is a decision for the person running the review: if you stop, `close` with `"force": true` and a note naming the rule and the records left unscreened, and report that number. When missing a study is unacceptable, screen everything.
- Extraction items (`"kind":"extract"`) list the claims still needing a finding. Record one finding per claim:
  `{"pmid":"<report quoted>","claim_id":"c1","direction":"supports|refutes|no_difference|mixed|not_addressed","effect":"...","quote":"<verbatim from the abstract>"}`.
  The server rejects a quote that is not verbatim in the title or abstract; copy it exactly, or set `"quote_field":"full_text"` (kept as unverified).
- Add a `submission_id` when you may retry; a retry is then a replay, never a double count.

## Find what the searches missed

An agent cannot know what its query missed, but the includes point at it. After screening:

```text
evidence_ledger(request={"action":"expand","ledger":"iqcode-dementia","agent":"lead","min_year":2010,"max_year":2024})
```

- The server collects every paper the includes cite, every paper citing them and PubMed's similar articles, ranks them by how closely they are tied to the includes, and adds the best 50 that the ledger does not hold. The reply lists them best first: `pmid | year | score | tie to your includes | title`. Nothing is included automatically.
- Exclude what the title rules out, screen the rest with `next_batch` (they come first), then call `expand` again: new includes become seeds. `recall` reports each round's yield. Stop after two rounds without an include (`finished: true`).
- `min_year` and `max_year` keep to a publication window; `max_year` keeps out records later than the review's search date.
- In a replay of 40 published reviews that started from one Boolean query each, this raised mean recall from 0.90 to 0.97 (25 diagnostic reviews, about 150 records read) and from 0.68 to 0.84 (15 other reviews, about 310 read); a broader query with the same reading reached 0.92 and 0.70. The replay decided with the reviewers' own inclusion lists, so expect less from an agent's judgments: in a six-review test, agents read and excluded most of the extra studies that `expand` surfaced. When a candidate fits the question but its abstract is missing or silent on a criterion, read the full text (`get_fulltext`) before you exclude it. Some studies share no link with the includes and stay missed.
- Report the rounds, records screened and studies recovered with the search strategy (PRISMA 2020 counts them as records found by other methods).

## With a shell

`uvx --from pubmed-search-mcp pubmed-search expand --included included.tsv --screened screened.tsv -o more.tsv` ranks the same candidates (same code, untruncated) without a ledger. Use it when one agent keeps its own files; use the ledger when several agents share the work or the decisions must stay on record.

## Finish

- Conflicts (agents disagree): `next_batch` with `"kind":"adjudicate"`, then `{"action":"adjudicate","resolutions":[{"conflict":"screen:<pmid>","resolution":"include"}]}`.
- Several reports of one trial: `{"action":"link","study":"<primary pmid>","reports":["<pmid>", ...]}`.
- `summary`: directions per claim, by study design, with quotes, conflicts and the search log. `integrity_events` lists retractions or expressions of concern about included reports that the tenant's event log holds (from a research chronicle build or an earlier `check`) but the ledger's stored records do not show; say so when you report those studies.
- `check`: re-matches every quote against fresh PubMed records and reads retraction status fresh. Run it before delivering.
- `close`: refused while records, findings or conflicts are open; `"force": true` with a `note` records the ledger as incomplete.

Report directions as the agents' judgments with their quotes, and say which searches found nothing. A ledger does not decide what the evidence means.
