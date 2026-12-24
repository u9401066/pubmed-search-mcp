<!-- Generated from README.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# PubMed Search MCP

<!-- mcp-name: io.github.u9401066/pubmed-search-mcp -->

[繁體中文](#/overview-zh) · [Documentation site](https://u9401066.github.io/pubmed-search-mcp/) · [Release history](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md)

An agent plugin for biomedical literature research. The host agent chooses a search strategy, follows citations and records what it read. The MCP server queries providers and keeps identifiers, search runs and evidence artifacts. A colleague using the same research workspace can pick up the outstanding reading.

The PubMed search code can be traced to November 25, 2025 in `med-paper-assistant`. GitHub records December 2, 2025 as the creation date of this repository. The first PyPI distribution followed on December 8. [Project history and primary records](#/publication#project-history)

![How an agent explores, expands, examines and explains a literature question](images/research-workflow.svg)

## Quick install

| Choose a version | Start here |
| --- | --- |
| Published v0.20.0 | Configure the client's stdio command as `uvx`, with `pubmed-search-mcp@0.20.0` as its argument. Set `NCBI_EMAIL` to your research contact. The stdio command publishes 14 core research tools; set `PUBMED_TOOL_PROFILE=full` for all **46 MCP Tools**, including a persistent research workspace and `register_fulltext`. On first start it downloads NLM's MeSH (about 65 MB) in the background for local MeSH lookups. |
| Development checkout | Build the plugin from this checkout with the command below to test local changes. |

```sh
uv run --frozen python scripts/build_agent_plugin.py --dev-output build/pubmed-research-plugin
```

Select the generated directory in your agent's plugin installer. Keep the checkout available. The generated launcher uses this source tree. The version-pinned launcher in `plugins/pubmed-search/` uses the published package. [Client configurations and plugin installation](#/troubleshooting)

Four blinded review cases tested whether MeSH previews improve search decisions. [Methods, screening costs and results](#/mesh-preflight)

## What's new in v0.20.0

v0.20.0 is built for agents that could also write their own scripts. Eight blind evaluators worked through real literature tasks with this server, the native PubMed connector and their own code, and reported 56 problems with this server; this release answers most of them.

In a blind re-test with ten new tasks, all ten evaluators chose the new shell command first and rated it 90 of 100, against 63 for their own scripts, 75 for this server's MCP tools and 33 for the native connector. That is preference, not proof of better results. [Report (繁中)](reports/tool_preference_2026-12-24.md)

- **A shell command, `pubmed-search`**: the same services as the MCP tools, one record per line with study type, retraction status and citations, never shortened, and a separate exit code when a result is incomplete. See [From a shell](#from-a-shell).
- **Complete sets describe themselves**: `options="all"` opens with counts by publication type, retracted papers and the most cited records.
- **Whole articles**: `get_fulltext` returns a normal article with its abstract and every table; what does not fit is named first, with the call that returns it.
- **Citations at a glance**: citing articles, references and similar articles come one per line with the true total, and `get_article_references` shows what a whole set of papers builds on.
- **Find what the search missed**: `evidence_ledger` `expand` ranks candidates from the studies you included. It beat a broader query on 40 replayed reviews, but gave Opus with a shell no measurable gain. [Report (繁中)](reports/recall_completion_2026-12-23.md)
- **Breaking**: the stdio command publishes 14 core tools; set `PUBMED_TOOL_PROFILE=full` for all 46. Several replies changed shape; see the [changelog](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md).

v0.19.1 corrected what the server reads from its data providers. An audit compared every parser with live responses and confirmed 114 defects, many of them formats the providers had changed while the tests still used old samples. The ones most likely to have affected your results:

- **Local MeSH**: new installations could not download the vocabulary after NLM moved the 2026 files; they can again.
- **Duplicates**: the same paper from several sources is merged again, and a merged record takes its citation from the PubMed copy.
- **Exports**: official RIS and MEDLINE export work again, and PubMed books are exported as books.
- **Full text**: tables and lists placed directly in a section are no longer dropped, and merged table cells stay under the right headers.
- **ClinVar**: clinical significance, review status and conditions are no longer empty.
- **Preprints**: medRxiv and bioRxiv are searched by keyword instead of one page of recent postings.
- **Unpaywall** needs a real contact address and now says so when none is set.

If you exported or merged records with an earlier version, consider repeating that step. A weekly workflow now checks the live formats.

v0.19.0 added stopping rules for screening and the R5 measurement:

- **Know when to stop screening**: prioritized `evidence_ledger` batches now carry a `stopping` block with two rules from the screening literature (a gain-curve budget and 100 consecutive excludes). Replayed on 12 CLEF TAR reviews of 64 to 5,220 records, stopping at the first rule met screened 38% of the records on average (18% on sets of 1,600 or more) and kept at least 98% of the final includes. Stopping stays the review team's call: nothing is excluded or closed for you, and records left unscreened are reported. [Report (繁中)](reports/beyond_context_r5_2026-12-18.md)
- **Fewer calls per batch**: `record(next_limit=...)` returns your next batch in the same reply, and a seed takes PMIDs pasted as text.
- **R5: a task too large for one context**: screening 2,074 candidates for 15 final includes, ledger screening with the workflow named reached F2 0.651 and recall 0.91, against 0.536 and 0.82 for Opus alone. It took 5 minutes instead of 14 and cost 2.6 times as much. No include was lost to the stopping rules: every miss was a record the agent had read and excluded. Unprompted, Opus chose a title-only pass with `fetch_article_details` instead of the ledger, which is the next thing to fix.
- **Tools named by the task they answer**: after the chronicle and ledger descriptions were rewritten to lead with their tasks, Opus built a research chronicle unprompted in 5 of 5 history tasks (0 of 5 before), in 8 calls and 60 s instead of 21 calls and 166 s alone, at the same score.
- **Structure review fixes**: processes sharing a data directory no longer lose each other's session updates or cut each other's searches short; refusals reach the agent in their own words; citation, discovery and pipeline replies stay within the response budget; filters a source cannot apply are disclosed; and the legacy pipeline search path is gone.

v0.18.0 added seed maps and research-gap candidates:

- **Start a research map from papers you already know**: `build_research_chronicle(seed_pmids=[...])` takes 1–20 papers and adds their most related papers by co-citation, shared references and direct citation (iCite), then computes the usual main paths, research lines and front on that neighbourhood. One remimazolam trial expanded to 1,814 related papers in under a second; a two-seed build took 6.9 s. [Design (繁中)](design/RESEARCH_GAPS.md)
- **Research-gap candidates with the counts behind them**: every chronicle structure now has a `gaps` section: pairs of research lines that use the same words but rarely cite each other, lines whose primary studies slowed to a quarter of their earlier pace while still being cited, and gap sentences quoted verbatim from recent reviews. The server proposes; the agent judges and names. `check` gains `never_cocited` and `no_study_before`, and the `evidence_ledger` gap grid separates reviews from primary studies, so a cell full of reviews and no trials stands out.
- **Measured before it was recommended (R4)**: seven topics were rebuilt as they stood in 2015 and 2018 and followed for seven years. 15 of 17 "unbridged" line pairs were cited together later, most within a year, against half of equally unlinked pairs without shared words; read them as where a field is about to converge, not as holes nobody fills. Stalled lines never appeared in those growing fields and are marked unvalidated. [Report (繁中)](reports/research_gaps_r4_2026-12-09.md)
- **Fixes**: the harness no longer downloads S11 data unless S11 runs, guided arms must be requested and are checked before any paid run, and ledger screening asks the decision model, when one is configured, if the learned classifier abstains.

v0.17.0 added local deciders and the R3 measurement:

- **Screening order learned from your own decisions**: `evidence_ledger` `next_batch` now puts likely includes first without any service: word overlap with the ledger question until the agents have recorded one include and one exclude, then a classifier retrained on their decisions. Replayed on seven CLEF TAR reviews, the screening needed to find 95% of the includes fell by about two thirds (WSS@95 0.647; insertion order −0.002). Nothing is excluded, and `PUBMED_SCREENING_DECIDERS=off` restores insertion order. [Report (繁中)](reports/local_deciders_and_r3_2026-12-09.md)
- **More chronicle study designs, labelled `[learned]`**: a classifier trained on the topic's own PubMed-indexed records names the design of papers that indexing and text patterns leave open, only when it is confident (96% correct on indexed papers with their types hidden). `pubmed://decisions/policies` shows which deciders answer each decision point and in what order.
- **R3: does this server make Opus better?** On a research history and a 348-record screening, Opus alone already scored 0.75–0.97, and the server did not raise accuracy. With the chronicle and `check`, wrong "builds on" claims fell from 6.4 per history to none and the task took 46 s instead of 166 s, but Opus did not choose the chronicle or the ledger unprompted. Chronicle replies now fit the host's inline limit (a remimazolam structure fell from 74,977 to 34,513 characters).

v0.16.0 added a decision table for every search, one source catalog and a measured optional decision model:

- **See and change every choice a search makes**: `unified_search(dry_run=true)` returns the plan without searching: the sources, the strategies and a decision table that names each choice (sources, years, broadening, ranking, …), who made it and the argument that changes it. Every normal search keeps the same table in its journal and artifact. [Design (繁中)](design/QUERY_BROKER_AND_DECISIONS.md)
- **One source catalog**: pipeline search steps now call the same source runners as `unified_search`, and `sources="pubmed,library"` searches the full text you registered with `register_fulltext` beside PubMed, merged by PMID/DOI.
- **An optional decision model, measured before it was switched on**: a local laya-serve endpoint can order `evidence_ledger` screening work (order only, nothing excluded). On seven CLEF TAR reviews it cut screening to 95% recall about as much as plain BM25 on the review title (WSS@95 0.339 vs 0.332, against −0.002 without ordering); learning from the agents' own decisions reached 0.673. Naming the design of papers whose design neither PubMed indexing nor text patterns give was right only 63% of the time even at confidence ≥ 0.9, so that point is opt-in. The model stays off by default. [Report (繁中)](reports/decision_model_difference_2026-12-09.md)

v0.15.0 added citation-community research lines (`branches`), `check` for historical claims, and a tenant event log through which chronicles and evidence ledgers share retraction facts. [First principles §12 (繁中)](design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md) · [internal event log (繁中)](design/INTERNAL_EVENT_LOG.md)
v0.14.0 computed the chronicle's citation structure on the topic's whole PubMed set (main paths, roots outside the query, the research front and retracted papers on a path) and added two time axes, `as_of_year` and `recorded_on`. [Spike](reports/chronicle_knowledge_flow_spike_2026-12-03.md) · [time and space design (繁中)](design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md)
v0.13.0 added a local MeSH vocabulary (about 1 ms per lookup), phrase-level concept mapping, searches about four times faster, retraction and correction notices on every record, `evidence_check`, `evidence_ledger`, and an opt-in `core` tool profile. [Local MeSH](#/troubleshooting#local-mesh-vocabulary) · [performance round](reports/performance_round_2026-12-01.md)
v0.12.0 added fulltext beyond PMC XML, `fulltext_plan`, `register_fulltext` and compact JSON search records (import `articles` wholesale with `options="full_records"`).

Details: [CHANGELOG](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md).

## Start with a research question

For example, ask the agent to trace the early development of cochlear implants and leave the next paper to read for a colleague. Choose a workflow before memorizing 46 tool names.

| Research task | What the agent can do |
| --- | --- |
| Define the scope | Expand MeSH and synonyms, validate agent-supplied PICO, or compare which papers a Boolean condition excludes. [PubMed combination example](#/tools-usage-guide#compare-pubmed-concept-blocks) |
| Search and extend | Search several providers, inspect per-source failures, then follow related papers, references or citing articles. [User guide](#/user-guide) |
| Read and verify | Inspect an abstract, an available full-text passage, figures or bibliography matches. Use `diagnose_institutional_access` for a configured resolver. Record the source and what was actually read. [Tool guide](#/tools-usage-guide) |
| Reuse a review strategy | Save a PICO or citation-expansion pipeline, retrieve the complete PubMed set, export PRISMA-S records and RIS/CSV, analyse each concept block's contribution and log screening decisions for PRISMA 2020 counts. Eligibility judgements and statistical pooling remain researcher tasks. [Pipeline tutorial](#/pipeline-tutorial) |
| Explore research history | Review dated Chronicle branches, landmarks, earlier alternatives and revision differences. [Historical case and workspace handoff](#/advanced-workflows) |
| Share results | Export citations or notes, record source identifiers and leave an open action. The host can cross-check an authorized local Zotero library. [Capability inventory and evidence](#/documentation-map#capability-inventory) |

For each of the 16 registry categories, see the implementation evidence and remaining limits in the [inventory](#/documentation-map#capability-inventory). The [tool-by-tool audit](#/tool-quality-audit) and [generated index](#/quick-reference) give individual contracts.

## From a shell

The package also installs `pubmed-search`, for agents and people who save, filter and join data themselves. It calls the same services as the MCP tools and writes one record per line, never truncated; an incomplete result exits with code 3.

```bash
uvx --from pubmed-search-mcp pubmed-search search 'remimazolam AND delirium' --all --type rct,meta -o hits.tsv
cut -f1 hits.tsv | uvx --from pubmed-search-mcp pubmed-search fetch - --fields pmid,title,abstract --format jsonl
```

Other commands: `count`, `citing`, `refs`, `similar`, `shared`, `expand`, `fulltext`, `check-refs`, `check-quotes`. [Command guide](#/tools-usage-guide#the-pubmed-search-shell-command)

## Search limits and recovery

Generic literature discovery uses exactly one MCP entry point, `unified_search`. Deep search is precision-first: your query gets each source's full result budget, and lower-precision strategies only fill missing slots, disclosed in `broadening`. Inspect `search_status` and the run artifact before interpreting a small or empty result. OA identifiers, authorized institutional access and local copies determine which full-text passages can be read.

The `search-run/v1` journal also covers inline, `saved:<name>`, or `dry_run=true` pipeline execution. Use `read_session(request={"action":"replay_search","run_id":"..."})` to recover the original credential-free arguments. There is no public cursor-resume parameter yet. Submitting the recovered request starts a new search. A reply with `search_run.status="history_unavailable"` has no guaranteed durable replay. [Recovery and artifact formats](#/tools-usage-guide)

## Configuration

| Runtime | State and access |
| --- | --- |
| stdio or loopback HTTP | Trusted single-user deployment with a durable `default` tenant. The HTTP entry point is `pubmed-search-mcp-http --mode local --host 127.0.0.1`. |
| Authenticated service | `--mode service` fails closed without a bearer principal. Authenticated callers cannot load `file:` pipelines or choose a server-host note path. The service Compose scheduler is disabled. [Deployment](#/deployment) |
| Copilot Studio | Set `PUBMED_AUTH_TOKENS` and an assigned `NGROK_DOMAIN` before using `scripts/start-copilot-studio.sh --with-ngrok`. The local smoke launcher exercises the same canonical 46-tool strict registry. [Copilot integration](https://github.com/u9401066/pubmed-search-mcp/blob/master/copilot-studio/README.md) |

Modern 2026-07-28 clients use MCP SDK v2 requests. Python applications can call `pubmed_search.api` directly. The optional `pubmed-browser-fetch-broker` runs on a machine with an authorized browser session. [Integration guide](#/troubleshooting) · [Python facade](#/python-sdk-http-cli-design)

## Skills and development

**Usage Skills (13)** are shipped with the release plugin. **Development Skills (15)** stay in the repository for contributors. [Plugin skills](https://github.com/u9401066/pubmed-search-mcp/tree/master/plugins/pubmed-search/skills) · [Architecture](#/architecture) · [Testing](#/testing) · [Contributing](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md)

## Citation and license

We welcome patches, reproducible search cases, historically sourced Chronicle corrections and documentation updates. Include the version or commit you used and the observation you want someone else to reproduce. [Contribution guide](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md) · [Issues](https://github.com/u9401066/pubmed-search-mcp/issues)

The software is distributed under Apache License 2.0. When redistributing it, include the license, retain applicable notices and mark files you change. Articles, figures and datasets retrieved through the tools remain subject to their source terms. [License text](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)

Cite the software version used, and the commit for a branch experiment. Cite original papers for research claims. The manuscript is a working draft. [Software citation](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff) · [Manuscript and evaluation](#/publication) · [Apache License 2.0](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)
