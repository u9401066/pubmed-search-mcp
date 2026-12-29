<!-- Generated from docs/development/DEVELOPER_GUIDE.zh-TW.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# PubMed Search MCP 開發者指南

這份指南給 maintainer 與 contributor。它說明 codebase 組織、行為應放在哪一層、文件如何生成，以及哪些驗證命令保護整合面。

請搭配 [架構文件](#/architecture)、[AGENTS.md](https://github.com/u9401066/pubmed-search-mcp/blob/master/AGENTS.md) 與 [工具使用指南](#/tools-usage-guide-zh) 閱讀。

## Repository 契約

PubMed Search MCP 是 Python MCP server，架構遵守 Domain-Driven Design 邊界：

![DDD 與 runtime 邊界](images/ddd-runtime-boundaries.svg)

```text
presentation -> application -> domain
                  application -> infrastructure
```

Presentation layer 負責 MCP tools、prompts、resources 與 HTTP compatibility behavior。這層應保持 thin wrapper。Workflow orchestration 放在 `src/pubmed_search/application/`。Domain concepts 放在 `src/pubmed_search/domain/`。外部 API、storage adapters、cache implementations 與 provider-specific clients 放在 `src/pubmed_search/infrastructure/`。

共享規則：

- 使用 `uv` 與 `uv run`
- 修 root cause，不疊臨時 wrapper patch
- MCP tool functions 只做 application services 的 adapter
- 行為改變時同步更新 docs、generated tool indexes 與 site payloads
- 不要在 `.github/`、`.clinerules/` 與 `AGENTS.md` 重複 agent 規則

## Runtime Surfaces

| Surface | Entry | 用途 |
| --- | --- | --- |
| Local MCP stdio | `uvx pubmed-search-mcp` 或 `uv run python -m pubmed_search.presentation.mcp_server` | 預設本機 client 模式 |
| Local Streamable HTTP | `pubmed-search-mcp-http --mode local --host 127.0.0.1` | 可信任的單使用者 loopback 整合 |
| Authenticated service | `pubmed-search-mcp-http --mode service` | Fail-closed 多使用者 HTTP 與 principal-scoped state |
| Full Copilot-compatible HTTP | `pubmed-search-mcp-http --mode service --transport streamable-http --copilot-compatible` | 經認證的遠端 primary MCP surface，並加上 Copilot-compatible HTTP semantics |
| Python SDK facade | `from pubmed_search.api import PubMedSearchClient` | Python package、notebook、app 的 in-process integration |
| Canonical Copilot smoke | `uv run python run_copilot.py` | 僅 loopback 驗證同一套 strict registry；禁止接公網 tunnel |
| Browser fetch broker | `uv run pubmed-browser-fetch-broker --token ...` | 可選的本機 Playwright broker，用於 authenticated PDF download capture |
| Static docs site | `docs/index.html` 加 generated payload | GitHub Pages 文件網站 |


MCP tools、Python SDK facade、HTTP CLI 是同一組核心能力上的三個獨立 contract，不是三個彼此分裂的產品。`run_server.py` 只保留為 source-tree development wrapper；installed package 與遠端部署應使用 `pubmed-search-mcp-http`。`run_copilot.py` 透過 loopback-only Copilot HTTP semantics 暴露同一套 canonical registry，禁止放在公網 tunnel 後；遠端 Copilot 一律使用 authenticated `--mode service`。

MCP contract 使用 SDK v2。當前 client 會不透過 `initialize` 或 `Mcp-Session-Id`，直接呼叫
`tools/list` 與 `tools/call`；legacy compatibility 絕不能用來識別身分或選擇 tenant。
Service 每個 request 都必須以 bearer principal 授權。

## Code Map

```text
src/pubmed_search/
├── domain/          # entities, value objects, domain services
├── application/     # search, export, timeline, pipeline, session orchestration
├── infrastructure/  # NCBI, Europe PMC, CORE, OpenAlex, CrossRef, cache, HTTP, sources
├── presentation/    # MCP server, canonical HTTP CLI, browser broker entry point
└── shared/          # settings, async helpers, errors
```

重要 presentation 檔案：

- `presentation/mcp_server/server.py`：server creation、DI container 與 stdio startup
- `presentation/mcp_server/tool_registry.py`：primary tool registry 的權威來源
- `presentation/mcp_server/tools/*.py`：MCP adapters
- `presentation/mcp_server/http_compat.py`：Copilot HTTP compatibility middleware
- `presentation/browser_fetch_broker.py`：local browser broker CLI

重要文件檔案：

- `scripts/count_mcp_tools.py`：從 registry 重新生成 tool index
- `scripts/build_docs_site.py`：生成 `docs/site-content/*.md` 與 `docs/site-content.js`
- `docs/site.js`：client-side docs router 與 language switch
- `tests/test_docs_site_sync.py`：確認 generated docs payloads 與 canonical Markdown 一致

## 新增或修改 MCP Tools

Primary MCP tools 建議流程：

1. 把 business logic 放在 domain/application/infrastructure，不放在 tool wrapper。
2. 在 `src/pubmed_search/presentation/mcp_server/tools/` 新增或更新 MCP adapter。
3. 在 `tool_registry.py` 登錄 tool，選對 category 與 description。
4. 增加或更新 service behavior 與 presentation adapter 的 tests。
5. 重新生成 tool index：

   ```bash
   uv run python scripts/count_mcp_tools.py --update-docs
   ```

6. 如果 user-facing behavior 改變，同步更新 capability docs。
7. 重建 docs site：

   ```bash
   uv run python scripts/build_docs_site.py
   ```

8. 先跑最小相關測試；如果 registry、docs、transport 或 generated artifacts 改變，再跑更廣的驗證。

`TOOLS_INDEX.md` 是 registry 的生成結果，不應手動維護。

目前 tool count 與 category count 的 source of truth 是 `uv run python scripts/count_mcp_tools.py --json`。不要在 docs 或 comments 手數工具。

## 新增 Source Connector

軟體會連線的每一項服務，在 `src/pubmed_search/infrastructure/sources/service_catalog.py` 都有一筆資料。
[外部服務清單](#/external-services-zh)、`pubmed-search sources` 與資源 `pubmed://sources`
都由它產生。從這裡開始，並用一個測試檢查還缺什麼：

```bash
uv run pytest -q tests/test_service_catalog.py
```

1. **Client：** 在 `infrastructure/sources/` 以 `BaseAPIClient` 撰寫。請求間隔寫在模組最上方的
   `SECONDS_BETWEEN_REQUESTS`；有金鑰可以更快時，再加 `SECONDS_BETWEEN_REQUESTS_WITH_KEY`。
   此時測試會列出清單還不認識的主機，以及會送出請求的模組。
2. **清單資料：** 新增一筆 `ExternalService`：用途、中英文說明、主機、模組、官方文件、憑證，並在 `other_paces` 列出不依模組間隔的請求。
   新的環境變數要先在 `shared/settings.py` 加欄位。此時測試會列出還不一致的項目：設定、registry、文件連結、每週檢查。
3. **使用它的地方**（一項或多項）：
   - *檢索：* 在 `infrastructure/sources/registry.py` 加 `SourceDefinition`，並在 `unified_broker.py` 的
     `_DEFAULT_SEARCH_ADAPTER_NAMES` 加 adapter；清單以 `search_keys` 對應。兩者一致之前，
     `tests/test_source_registry.py` 與 `tests/test_unified_broker_correctness.py` 會失敗。
     前者列出 `all` 會詢問的來源，請確認後再修改那份名單。
   - *全文連結：* 在 `fulltext_discovery.py` 加方法，並在 `FulltextDownloader._build_link_source_calls`
     加一行；清單以 `link_keys` 對應。
   - *`get_fulltext` 的一個步驟：* 修改 `application/fulltext/registry.py` 與 `service.py`；清單以
     `fulltext_keys` 對應。產生的頁面會依 registry 的順序排列。
4. **測試：** 以 mock 測試 client：有結果、沒有結果、逾時、429、格式改變。不需合約的服務，另外在
   `tests/test_provider_contracts_live.py` 加一個連線到真實服務的小測試（服務中斷則略過，格式改變則失敗），
   把名稱寫在 `live_check`，並以 `PUBMED_RUN_LIVE_TESTS=1` 與 `-m integration` 執行一次。
5. **頁面：** commit hook `external-services-sync` 檢查第一項，`tests/test_docs_site_sync.py` 檢查兩項。

   ```bash
   uv run python scripts/build_external_services.py
   uv run python scripts/build_docs_site.py
   ```

6. **權利：** 在[資料來源契約](#/source-contracts)寫明權利、來源，以及 agent 可以承諾的內容。
   其餘資料都在產生的頁面。

需要授權的來源，在設定開啟之前一律關閉。沒有憑證就會失敗的 provider，不要加進 `source="all"`。
多個來源共用的概念，先在 domain 或 application 建模，再進 presentation；provider 的細節不要寫進 MCP tool files。

## Search 與 Session 行為

`unified_search` 是公開文字文獻搜尋入口。`validate_pico_plan`、`generate_search_queries` 與 `analyze_search_query` 等 query intelligence tools 協助 agent 在執行搜尋前規劃。`validate_pico_plan` 是 agent-provided schema handoff：agent 抽出 P/I/C/O，server 驗證該結構並回傳可執行的 PICO pipeline。

Session tools 的存在，是讓 follow-up actions 重用最新 result set。User docs 應鼓勵使用 `pmids="last"` 與 session reads，而不是讓模型靠對話記憶 PMID。任何影響 session IDs、cached article shape 或 follow-up semantics 的變更，都應包含多步驟 workflow tests。

## Export 與本機 Notes

Export layer 屬於 `application/export/`。Presentation tools 不應手動組 RIS、BibTeX、CSL JSON 或 Markdown note layouts。

邊界規則：

- `prepare_export` 負責 citation 與 dataset exports。
- `save_literature_notes` 負責 local note workflows。
- Local note defaults 使用 wiki-note semantics。
- Foam-compatible wikilinks、MedPaper-style layouts、CSL JSON 與 user templates 是 export profiles，不是 presentation-only behavior。
- 輸出目錄解析順序必須保持文件化：`output_dir`、`PUBMED_NOTES_DIR`、`PUBMED_WORKSPACE_DIR/references`（未設定時為 `CLAUDE_PROJECT_DIR/references`）、`PUBMED_DATA_DIR/references`、`~/.pubmed-search-mcp/references`。
- 這套 directory/template resolution 只屬於本機模式。Authenticated service tools 必須拒絕
  caller-selected `output_dir` 與 `template_file`，並將內建 format 寫到 installed tenant
  session root 之下。

Note export 行為改變時，要同步更新 user docs、generated docs、描述同一行為的 skills 或 packaged references，以及 tests。

## Pipeline Workflows

Pipeline behavior 是 application capability，不是 shell script feature。Canonical tutorials 位於：

- `docs/guides/PIPELINE_MODE_TUTORIAL.en.md`
- `docs/guides/PIPELINE_MODE_TUTORIAL.md`

`scripts/build_docs_site.py` 會另外同步到 `.claude/skills/pipeline-persistence/references/`，讓不讀 `docs/site-content/` 的 agent bundles 與 VSIX integrations 仍能取得教學。

Pipeline 變更需要同時考慮：

- schema compatibility
- validation errors
- execution history
- scheduling behavior
- local 與 authenticated-service storage：tenant-derived store 不能繼承 process-wide
  workspace，service caller 不能載入 `file:`
- scheduler ownership：在具備單一 leader/lease 前，service Compose profile 必須停用，不能
  每個 worker 各自執行 scheduler
- docs site routing
- packaged tutorial copies

## Documentation System

![文件發布流程](images/docs-publishing-flow.svg)

Canonical Markdown sources 仍在 repo 裡。Static site 會 embed generated copies，讓 GitHub Pages 不需要 backend 也能服務文件。

生成流程：

```bash
uv run python scripts/count_mcp_tools.py --update-docs
uv run python scripts/build_docs_site.py
uv run python scripts/build_github_wiki.py --output build/github-wiki
```

Generated outputs：

- `src/pubmed_search/presentation/mcp_server/TOOLS_INDEX.md`
- `docs/site-content/*.md`
- `docs/site-content.js`
- 選定的 `.claude/skills/.../references/*.md` pipeline tutorial copies
- `build/github-wiki/*.md`，供 GitHub Wiki sync workflow 使用

新增 docs page 時：

1. 新增 canonical Markdown file。
2. 加到 `scripts/build_docs_site.py` 的 `PAGES`。
3. 在 `docs/site.js` 加對應 metadata。
4. 重建 site payload。
5. 執行 `uv run pytest tests/test_docs_site_sync.py -q`。

Docs site 的 language switch 是 client-side state。英文與繁中頁應在 `docs/site.js` 共用同一個 `group`，這樣切換語言時才能映射到對應翻譯。

GitHub Wiki 也由同一批 canonical docs 生成：`scripts/build_github_wiki.py` 會輸出 wiki-friendly Markdown，`.github/workflows/wiki.yml` 再推到獨立的 wiki repository。若新頁面也要出現在 Wiki，除了 docs site 的 `PAGES` 與 `docs/site.js` metadata，需要同步加入 wiki builder 的 `PAGES`。

## Validation

窄變更先跑最小有效檢查。整合面變更使用 repo baseline：

```bash
uv run pytest -q
uv run mypy src/ tests/
uv run python scripts/check_async_tests.py
```

### 完整 MCP protocol acceptance

全工具 acceptance suite 會啟動真正的 server，並用官方 MCP client 執行
`tools/list` 與 `tools/call`。它會核對精確的 46-tool registry，逐一呼叫每個
公開 tool，也會實際走過 session、Chronicle、artifact、note export、pipeline
與 scheduler 的有狀態流程。

```mermaid
flowchart LR
    C["官方 MCP client"] --> T{"真實 transport"}
    T --> S["Source-tree stdio 子行程"]
    T --> H["Streamable HTTP /mcp"]
    T --> W["全新安裝 wheel 的 stdio"]
    S --> R["Canonical 46-tool registry"]
    H --> R
    W --> R
    R --> A["真實 application services 與 durable stores"]
    A --> I["Injected provider ports 與 outbound I/O boundary"]
    P["Deterministic 外部 provider seam"] --> I
```

一次執行三條 transport/package 路徑：

```bash
uv run pytest -q tests/test_all_tools_mcp_acceptance.py
```

只跑較快的 source-tree 路徑：

```bash
uv run pytest -q tests/test_all_tools_mcp_acceptance.py -m "not slow"
```

Child server 只替換 external-provider boundaries；MCP registration 與 schema
validation、tool adapters、application services、session/artifact/Chronicle/
pipeline persistence、note files 與 scheduling 都使用真實實作。每一種
transport 都會執行 71 次成功且具語意斷言的 `tools/call`，加上 46 次執行前
拒絕，驗證每個工具都能修正一次後成功。所有可接受參數也會驗證符合公開的
JSON Schema。經 MCP 回傳的 Chronicle
與 citation Mermaid 會核對 hash/size，CI 還會把這兩份實際 source 交給固定版
Mermaid 11.16.1 render。Socket/DNS guard 會阻擋外連並留下 sentinel；即使
application boundary 捕捉 provider error，測試仍會失敗。CI 明確以 source
stdio、Streamable HTTP 與 fresh-wheel stdio acceptance 作為 PR CI 與 release
gates；cross-platform matrix 也會執行 non-slow 路徑。

Source-stdio 另有 rejection pass，會傳入 retired tool names、legacy flat action
bags、錯誤 scalar types 與 malformed containers。另一輪 all-tool stdio pass
會驗證 JSON array/object 字串、巢狀 request、數字字串與明確布林文字，詳見
[輸入格式契約](#/tools-usage-guide-zh#%E8%BC%B8%E5%85%A5%E6%A0%BC%E5%BC%8F%E8%88%87%E9%98%B2%E5%91%86)。Wheel 路徑使用外部
deterministic bootstrap，但會明確斷言所有匯入的 server code 都來自空白 wheel
environment，而非 source tree。

這套 deterministic suite 驗證 MCP 與 package integration contract，不代表
第三方 provider 當下可用或憑證有效；外部服務仍由明確 opt-in 的
`PUBMED_RUN_LIVE_TESTS=1 uv run pytest -m integration` gate 負責。

常見 focused checks：

```bash
uv run python scripts/count_mcp_tools.py --json
uv run ruff check src/ tests/ scripts/ run_server.py run_copilot.py
uv run pytest tests/test_docs_site_sync.py -q
uv run python scripts/count_mcp_tools.py --update-docs
uv run python scripts/build_docs_site.py
uv run pubmed-search-mcp --help
uv run pubmed-browser-fetch-broker --help
```

當你改到 registry behavior、generated docs、public tool schemas、transport behavior、export behavior、session shape 或 shared infrastructure，就要跑完整 baseline。

`tests/test_docs_site_sync.py` 只能證明 generated site payloads 和 canonical Markdown sources 一致；它不證明 Markdown 裡的事實和 runtime behavior 一致。因此 registry 與 tool-surface 變更仍要跑 count script 與 focused behavior tests。

## GitHub Pages 部署

`Deploy Docs Site` workflow 會在 `main` 或 `master` 上，針對 docs、scripts、README、deployment docs、architecture docs 或 MCP server presentation files 變更時，重建 tool index 與 docs payload。

Live site 由 GitHub Pages 發布 `docs/` artifact。如果 deployed site 看起來過期：

1. 確認本機 generation 是乾淨的。
2. 確認變更的 source path 有包含在 `.github/workflows/pages.yml`。
3. 檢查最新 Pages workflow run。
4. 確認 `docs/site-content.js` 包含預期 slug。

## 常見錯誤

| 錯誤 | 更好的做法 |
| --- | --- |
| 把 workflow logic 寫進 MCP tool function | 新增 application service，讓 tool 保持 thin |
| 手動改 `TOOLS_INDEX.md` | 改 `tool_registry.py` 後重新生成 |
| 新增 docs source 但忘了 `PAGES` 或 `docs/site.js` | 同步加入兩個 metadata 位置，並跑 docs sync tests |
| 把 source 描述成永遠可用 | 說明 keys、rate limits、rights 與 default-off behavior |
| 加 browser fallback 但沒限制 host | 要求 token 與 `allowed_hosts` |
| 改 note output shape 卻不改 docs | 更新 user docs、generated docs、templates 與 tests |
| 新增 Copilot-only tool facade | 直接修正並驗證 canonical primary tool registry |

## Release Hygiene

發佈或推送 integration-heavy changes 前：

1. 重新生成 tool 與 docs payloads。
2. 執行 focused tests 與 repo validation baseline。
3. 檢查 `git status --short`，只 stage intentional files。
4. 確認需要 generation 的 source changes 有對應 generated files。
5. Push 後檢查 GitHub Actions，docs changed 時尤其要看 Pages workflow。
6. 發版就是合併一個升版的 PR（pyproject、`__version__`、CHANGELOG）。
   合併後 `release-tag.yml` 會替那個 commit 建立 tag，並在 tag 上啟動
   `publish.yml`。仍可手動推送 tag，workflow 會跳過已有 tag 的版本。
