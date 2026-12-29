<!-- Generated from docs/README.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# Documentation map / 文件分類

Start with current contracts and guides. Design proposals and dated reports
describe their own snapshots; they do not override the running tool registry.

| Category | Canonical entry | Ownership |
| --- | --- | --- |
| Install and operate | [README](#/overview), [integrations](#/troubleshooting), [deployment](#/deployment) | User-facing setup |
| Search and workflows | [user guide](#/user-guide), [tool usage](#/tools-usage-guide), [pipelines](#/pipeline-tutorial) | Current behavior; guides also have zh-TW editions |
| Architecture and contracts | [architecture](#/architecture), [search architecture](#/unified-search-architecture), [source contracts](#/source-contracts) | Implemented boundaries and provider protections |
| Development and checks | [contributing](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md), [developer guide](#/developer-guide), [testing policy](#/testing), [script map](https://github.com/u9401066/pubmed-search-mcp/blob/master/scripts/README.md) | Local validation and maintenance commands |
| Provider API contracts | [All external services](#/external-services) ([繁中](#/external-services-zh)), [OpenAlex](#/openalex-api), [Semantic Scholar](#/semantic-scholar-api), [ClinicalKey AI](#/clinicalkey-ai), [images](providers/IMAGE_SEARCH_API.md) | Access modes, limits and response boundaries |
| Evaluation and evidence | [benchmarks](#/academic-retrieval-benchmarks), [historical-methods case study](reports/chronicle_historical_method_2026-11-20.md), [report index](reports/README.md) | Reproducible methods, dated measurements and review ledger |
| Software citation and paper | [publication workspace](#/publication) | One current manuscript; evidence, bibliography and arXiv preparation |
| Design context | [pipeline persistence](archive/design/PIPELINE_PERSISTENCE_DESIGN.md), [fulltext registry](design/FULLTEXT_REGISTRY_REFACTOR.md), [background fulltext assessment](design/FULLTEXT_PREFETCH.md), [Chronicle specification](#/research-chronicle-rebuild-spec), [Chronicle first principles (繁中, phases A, B, D and the E check implemented)](design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md), [Chronicle time and space (繁中)](design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md), [internal event log (繁中)](design/INTERNAL_EVENT_LOG.md), [query broker and decision points (繁中)](design/QUERY_BROKER_AND_DECISIONS.md), [research gaps and seed expansion (繁中)](design/RESEARCH_GAPS.md), [agent input contract](design/AGENT_INPUT_CONTRACT.md), [agent harness evaluation](design/AGENT_HARNESS_EVAL.md) | Read each document's implementation status before treating proposals as behavior |
| External comparisons | [reference repositories](reference-repositories/README.md), [BioMCP analysis](#/biomcp-analysis) | Comparisons and research, not product guarantees |
| Historical phases | [archive](archive/README.md) | Superseded implementation plans; old URLs contain navigation stubs |

## Capability inventory

本表以 v0.27.0 為準（v0.27.0 未增減工具，`get_fulltext` 可讀補充檔案，新增資源 `pubmed://sources`，shell 指令新增 `sources`、`trials --outcomes` 與 `fulltext --supplement`；v0.26.1 只調整相依套件；v0.26.0 未增減工具，`fetch_article_details` 可要求物質清單，shell 指令新增 `trials --adverse` 與 `search --screened`；v0.25.0 未增減工具，`fetch_article_details` 可要求經費、公告標題與 MeSH 副標題，shell 指令新增 `fulltext --skip`；v0.24.0 未增減工具，`fetch_article_details` 可要求 ORCID、所屬單位與收稿日期，shell 指令新增 `--format text` 與 `fulltext --grep` 的 `cites` 欄；v0.23.0 未增減工具，`get_fulltext` 的 `find` 附上表格列的欄名與位置，shell 指令新增 `shared --merge`、`fulltext --images`、`count --since`／`--until` 與 `refers_to`、`epub_date`、`issue_date` 欄位；v0.22.0 未增減工具，`get_fulltext` 新增 `find` 並可接受 10 篇的清單，shell 指令新增 `search --file`、`--grep`、`expand --min-links` 與 `fields`；v0.21.0 未增減工具，縮短開場說明並新增資源 `pubmed://guide`，shell 指令新增 `trials` 與 `mesh`；v0.20.0 未增減工具，stdio 預設改為 14 個核心工具，`evidence_ledger` 新增 `expand`，引用與書目工具改為每筆一行，並新增 shell 指令 `pubmed-search`；v0.19.1 未增減工具，修正各資料來源的解析；v0.19.0 未增減工具，`evidence_ledger` 依優先序篩選時回報停止規則 `stopping`、`record` 新增 `next_limit` 並可接受 PMID 文字，工具說明改以任務開頭；v0.18.0 未增減工具，`build_research_chronicle` 新增 `seed_pmids` 與 `seed_limit`，編年史結構新增研究缺口候選 `gaps`，`check` 新增 `never_cocited` 與 `no_study_before`，`evidence_ledger` 的 gap 格子分開回顧與原始研究；v0.17.0 未增減工具，`evidence_ledger` 依本機決策者排序篩選、編年史加入本機研究設計分類器 `[learned]`，並新增唯讀資源 `pubmed://decisions/policies`；v0.16.0 未增減工具，`unified_search` 新增 `dry_run` 決策表與租戶 `library` 來源，pipeline 搜尋步驟改走同一組來源 runner；v0.15.0 未增減工具，研究編年史的結構新增引用社群支線、`read_research_chronicle` 新增 `check`，chronicle 與 evidence ledger 經租戶事件紀錄交換 integrity 事實；v0.14.0 研究編年史新增 `output="structure"`、`as_of_year` 與 `recorded_on`；v0.13.0 新增 `evidence_check` 與 `evidence_ledger`，另加入共享紀錄快取、本地 MeSH 詞庫、搜尋延遲修正、回應預算與 `options="all"` 完整集合通道）。從 MCP `tools/list` 取得的 46 個名稱與 16 類 registry 完全相符。v0.10.0 的 registry 有 42 項，新增 `research_workspace`，也在既有 `analyze_search_query` 上加入 PubMed 組合預查。v0.11.0 新增 `pipeline_screening`，並讓保存的 pipeline 支援完整取回、PRISMA-S 紀錄與概念區塊分析。v0.12.0 新增 `register_fulltext`，讓 host agent 或使用者以必填出處登錄取得的全文，供 `get_fulltext`、筆記與 Chronicle 重用。逐一查名稱、參數與輸出請用[繁中逐工具稽核](#/tool-quality-audit-zh)、[English tool contracts](#/tool-quality-audit)或[產生的完整索引](#/quick-reference)。

[All-tools acceptance](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_all_tools_mcp_acceptance.py) exercises every tool over stdio and HTTP with controlled provider responses, including an installed wheel. The table identifies further evidence and what still depends on the research topic, access or operating environment.

| Registry family | Tools | Tested behavior | Completeness boundary |
| --- | ---: | --- | --- |
| Search | 1 | Multi-source retrieval, partial failures and durable run output. [Broker tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_unified_broker_correctness.py) | Provider limits and bounded retrieval can omit eligible papers. |
| Query intelligence | 3 | PICO handoff, MeSH suggestions and live-set comparisons. [Comparison tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_query_comparison.py) | One historical PubMed example has live counts. Topic-wide recall still needs independent eligible studies. |
| Discovery | 5 | Article details, related records, references, citing papers and citation metrics. [Article workflow](#/tools-usage-guide) | Missing links and metrics depend on source indexing. |
| Reference verification | 1 | Candidate matches and mismatch evidence. [Verification tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_reference_verification.py) | Bibliographic identity alone cannot establish claim support. |
| Full text | 2 | Section reads, fallback and mined entities. [Full-text tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_fulltext_service.py) | An abstract or resolver URL establishes only that level of access. |
| Figures | 1 | Figure extraction from available structured articles. [Figure tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_figure_tools.py) | Images and captions depend on the available source format. |
| Extended NCBI | 7 | Gene, compound, linked articles and ClinVar lookups. [NCBI tool tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_ncbi_extended_tools.py) | Database coverage and upstream availability apply per request. |
| Citation network | 1 | Bounded citation-tree traversal from seed PMIDs. [Graph tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_citation_tree.py) | Depth and branch limits bound the observed graph. |
| Export | 2 | Bibliography formatting and local wiki-note export. [Export tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_export_tools.py) | Notes retain their verification status and abstract opt-out. |
| Session and workspace | 2 | Inspect and replay run arguments, store and resume decisions. [Workspace tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_research_workspace.py) | Resuming reading and rerunning a strategy are supported. Provider cursor continuation remains open. |
| Institutional access | 5 | Resolver configuration, links, access tests and diagnosis. [Institutional fetch tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_institutional_fetch.py) | Each institution needs its own credential and entitlement check. |
| Vision handoff | 1 | Prepare figure-search input for a host agent. [Vision tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_vision_search.py) | Image interpretation depends on the host's capabilities. |
| ICD | 1 | ICD-to-MeSH lookup, mapping provenance and unsupported inputs. [Mapping tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_icd_conversion.py) | Coverage is limited to the available mappings. |
| Chronicle | 2 | Build and compare revisions, inspect candidate branches, milestones and documents. [Revision tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_chronicle_revision_integrity.py) · [Historical case](reports/chronicle_historical_method_2026-11-20.md) | Importance and disputed forks need independent domain review. |
| Biomedical image search | 1 | Query NLM Open-i with English terms and normalize returned images and source coverage. [Source tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_image_search.py) | A result link establishes neither ongoing availability nor reuse rights. |
| Pipeline | 7 | Save, load, list, delete, inspect history, schedule and unschedule. [Saved reports](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_pipeline_report_save.py) · [Scheduler](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_pipeline_scheduler.py) | Useful for review searches. Screening, risk-of-bias assessment and statistical pooling need other workflows. |

### 這些證據能回答哪些研究問題？

| 使用場景 | 分支上已有的能力 | 還缺哪一份證據 |
| --- | --- | --- |
| 系統性回顧與 EBM | 可保存並重跑搜尋式，以 PICO 組織問題，從個別差集檢查放寬條件後找到的 PMID。 | 先凍結一組獨立認定的合格研究，再跨主題量漏檢率與多出的篩選量。出版類型標記不能代替偏差風險或 GRADE 評讀。[檢索評估基準](#/academic-retrieval-benchmarks) |
| Chronicle 歷史分歧 | 舊文可在新修訂中建立關聯，保留原年份與來源。人工耳蝸三篇案例中，程式交出三份可追查的文獻，自動語意分歧候選為零。 | 請領域讀者獨立標記轉折、支線與相反解釋，分開評估「新發表」和「新辨認」。[案例與原始史料](reports/chronicle_historical_method_2026-11-20.md) |
| 全文與本機館藏 | 可區分摘要、可讀段落與 resolver 線索。宿主可透過獲授權的 Zotero Keeper 交叉比對 PMID 或 DOI。 | 各機構能讀到的全文和館藏不同。應實測從付費文章一路追到已授權段落的成功率。[來源與存取檢討](reports/chronicle_evidence_review_2026-11-20.md) |
| 跨人交接與多人部署 | 工作區可以保存決策、證據定位與下一步，服務能依租戶隔離狀態。 | 以預期的 3–5 個部署、每處 100–300 名註冊使用者設計尖峰同時使用情境。量交接時間、API 限流、跨租戶隔離及備份還原。[部署指南](#/deployment) |

### Product surfaces beyond MCP tools

| Surface | Implemented and checked | Remaining dependency |
| --- | --- | --- |
| Agent plugin and skills | 12 shipped skills, a version-pinned release launcher and a checkout launcher. Only the checkout includes branch features. [Packaging and restart tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_agent_plugin_package.py) | Host installation UI and agent decisions vary. |
| Prompts and resources | Live discovery returned nine prompts and 18 resources covering sessions, filters, ICD mapping, external services and tool reference. [Resources](https://github.com/u9401066/pubmed-search-mcp/blob/master/src/pubmed_search/presentation/mcp_server/resources.py) · [Prompts](https://github.com/u9401066/pubmed-search-mcp/blob/master/src/pubmed_search/presentation/mcp_server/prompts.py) | Hosts decide which resources and prompts to expose. |
| Python, CLI and transport | `pubmed_search.api`, the [`pubmed-search` shell command](design/SHELL_COMMAND.md), stdio and HTTP launchers, optional authorized browser broker, companion HTTP reads and Copilot Studio setup. [Python tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_public_api_facade.py) · [Command tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_shell_command.py) · [Transport and installed-wheel smoke](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_release_transport_smoke.py) | An installed server passing smoke still needs local client or institution configuration. |
| Deployment and access | Local single-user mode, bearer-authenticated principals, tenant-scoped storage and budgets. [Isolation tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_multi_tenant_deployment.py) · [Deployment](#/deployment) | Capacity at 100–300 registered users per site and backup restoration need representative measurements. |
| Local sources and research evaluation | A host with Zotero Keeper access can compare PMID/DOI and record the local item key. [Handoff tests](https://github.com/u9401066/pubmed-search-mcp/blob/master/tests/test_workspace_source_handoffs.py) · [Benchmark scope](#/academic-retrieval-benchmarks) | Zotero authorization and full-text holdings are external. Evidence for retrieval quality is specific to the benchmark and version. |

### Markdown and illustration records

Open the [per-file Markdown catalog](reports/markdown-catalog.csv) to find an edit source, generated copy, historical record or client-specific instruction. Refresh it after adding or moving tracked documents with `uv run python scripts/check_repository_layout.py --document-catalog docs/reports/markdown-catalog.csv`. The catalog records ownership and provenance. Historical measurements keep their original dates. Current guides supersede old instructions where paths overlap.

The catalog includes the 32 website pages generated from canonical documents, plus skill copies, historical plans, GitHub contribution templates and compatibility pointers.

The 23 canonical SVGs in [images](images) include 22 diagrams and one favicon. The research overview, PubMed query comparison and Chronicle figures use the current branch workflow or a dated worked example. The export, institutional access, session and capability diagrams have corrected labels. The remaining specialist figures cover deployment, data sources, DAGs, retrieval and verification. [Workspace overview](images/research-workflow.svg) · [MeSH set differences](images/search-query-workflow.svg) · [Chronicle publication and recognition dates](images/research-chronicle-lineage-flow.svg)

Two pipeline illustrations are also bundled with the skill for offline reading. [Archive index](archive/README.md) · [Current evaluation questions](https://github.com/u9401066/pubmed-search-mcp/blob/master/ROADMAP.md)

## Generated files and local output

- Edit canonical Markdown, then run `uv run python scripts/build_docs_site.py`.
  `site-content/` and `site-content.js` are generated website payloads.
  The same builder updates packaged pipeline tutorials in this repository. Pages and Wiki use `documentation_source_ref` in `repository-layout.json` for source and test links. Set the ref to the publication branch when promoting a preview.
- `images/` holds documentation assets; use existing diagrams when possible.
- Keep measured evidence in `reports/`; keep disposable profiling output,
  inventories and downloads under the ignored `scripts/_tmp/` directory.
- `superpowers/` contains dated planning artifacts. `memory-bank/` at the repo
  root records current maintenance context, rather than another user guide.
- Root discovery files such as README, CONTRIBUTING, CHANGELOG and AGENTS remain
  at their established paths. Existing skill installations remain user-owned;
  document generation does not install or overwrite a user's customized harness.

## Whole-repository ownership

[repository-layout.json](repository-layout.json) classifies every tracked or new
non-ignored file, including source, tests, client assets, deployment files, reports
and generated pages. This is a placement inventory, separate from semantic code
review. Run `uv run python scripts/check_repository_layout.py --output build/repository-layout.json`;
unclassified or ambiguously owned files fail the local full gate.

The 27 root discovery/configuration/launcher files retain their established paths.
`src/`, `tests/`, `data/`, `scripts/`, `nginx/` and `copilot-studio/` already have
runtime consumers; their structure remains explicit in the ownership map.
Client-specific directories retain their installed ownership manifests and
customizations. Scripts keep stable command paths and use [one script map](https://github.com/u9401066/pubmed-search-mcp/blob/master/scripts/README.md).

The [move map](document-migrations.json) records the September 2026 relocation.
Website hash routes and Wiki page names remain stable; raw repository Markdown
paths listed in that map have changed. Update external source-file links using
the map. Only the existing Phase pointers, paper entry and embedded image-API
reference retain old-path stubs; directories contain the canonical full documents.
Keep dated JSON results and release receipts at their existing paths. Preserve
historical publication originals byte-for-byte, with their status documented.
