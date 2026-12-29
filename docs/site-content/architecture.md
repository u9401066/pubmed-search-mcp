<!-- Generated from ARCHITECTURE.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# PubMed Search MCP - 系統架構文件

> Current architecture reference for the active codebase and deployment surface.

## 系統總覽

PubMed Search MCP 是一個以 Domain-Driven Design 為核心的 MCP 伺服器，提供 46 個 MCP tools、session 快取、pipeline 持久化與排程，以及 stdio 與 HTTP 兩種 transport。

目前的公開入口已收斂為：

- `unified_search`: 唯一的文字文獻搜尋入口
- `get_fulltext`: 唯一的公開全文入口
- `validate_pico_plan`, `generate_search_queries`, `analyze_search_query`: query intelligence; `validate_pico_plan` validates agent-provided P/I/C/O and returns a runnable PICO pipeline.
- `find_related_articles`, `find_citing_articles`, `get_article_references`, `build_citation_tree`: 探索層

## Agent Plugin 與研究工作區

使用者以一個可交接的研究題目為工作單位。Agent Plugin 打包研究 skills 與 MCP 啟動設定。
Agent 決定要追哪條支線、何時回頭與如何解讀證據。MCP 保存資料與執行可重現的讀寫。
相容的 host 可只用標準 stdio 與 skills，Copilot hooks 是選配的客戶端整合。

| 研究活動 | 既有工具如何參與 | 工作區保存的內容 |
| --- | --- | --- |
| Explore 探索 | `unified_search` 或 `read_session` 取得第一批線索 | 問題、搜尋 run 或 artifact、尚待追查的方向 |
| Expand 擴展 | 沿引用、可重用 pipeline 或 Chronicle 的分歧候選繼續找 | 新線索的父記錄、策略或具體編年史版本 |
| Examine 查核 | 閱讀摘要、開放全文或有權存取的館藏 | 實際讀到的層級、出處與段落定位、反證及缺口 |
| Explain 說明 | Agent 整理根據與保留意見，可另外匯出筆記 | 支撐這段解釋的記錄、已處理及仍開放的工作 |

`research_workspace` 對每個租戶保存獨立的 SQLite 工作區。記錄可引用先前記錄並開啟或結束待辦。
相同識別碼與內容可以重試；有衝突的內容會回報給呼叫者。讀取工作區會提供可辨識來源的工具參數。
外部 API 呼叫由接手的 agent 決定。文章、搜尋結果與全文繼續由既有系統管理，工作區只保存引用與研究筆記。

## 產品視角

如果從產品而不是程式碼看，這個系統主要在服務三類任務：

| 使用者 / 情境 | 他想完成什麼 | 典型入口 |
| --- | --- | --- |
| 臨床工作者 | 快速回答臨床問題、比較治療、追研究證據 | Agent P/I/C/O -> `validate_pico_plan` -> `unified_search(template:pico)` |
| 研究者 / 學生 | 找代表性文獻、讀全文、追引用與主題發展脈絡、匯出引用 | `unified_search`, `get_fulltext`, `build_research_chronicle`, `prepare_export` |
| AI agent / workflow builder | 把搜尋、判讀、匯出、排程串成可重跑流程 | `unified_search`, `read_session`, `save_pipeline` |

這個文件後面會談 DDD 與 transport，但產品上真正交付的是一條研究工作流：

1. 定義問題
2. 擴展查詢
3. 搜尋與篩選
4. 深入閱讀與探索
5. 產出可重用結果

## 使用者旅程圖

```mermaid
journey
    title 從研究問題到可重用輸出的使用者旅程
    section 定義問題
      用自然語言描述主題: 5: User
      用 PICO、ICD 或關鍵詞收斂問題: 4: User, Agent
    section 搜尋與擴展
      產生 MeSH、同義詞與查詢策略: 5: Agent, MCP
      執行多來源搜尋並快取結果: 5: MCP
    section 深入判讀
      看相關文章、被引用與參考文獻: 5: User, Agent
      讀全文、圖表、研究編年史與指標: 4: User, Agent
    section 整理與重用
      匯出 RIS 或 BibTeX: 5: User
      保存 pipeline 供後續重跑: 4: User, Team
```

這張圖故意不提模組名稱，因為它要回答的是「使用者一路上感受到什麼能力」，而不是「工程上哪些 package 參與了」。

## 功能地圖

```mermaid
flowchart TB
  subgraph Discover[1. 發現研究]
    D1[Quick search<br/>unified_search]
    D2[Structured query building<br/>agent PICO handoff / generate_search_queries / analyze_search_query]
    D3[ICD to MeSH expansion<br/>convert_icd_mesh / auto-detect in unified_search]
  end

  subgraph Understand[2. 理解證據]
    U1[Article exploration<br/>related / citing / references / citation tree]
    U2[Full text and figures<br/>get_fulltext / get_article_figures / text-mined terms]
    U3[Impact and evolution<br/>citation metrics / versioned research chronicle]
  end

  subgraph Specialize[3. 延伸查詢]
    S1[Gene, compound, variant research]
    S2[Biomedical image search]
    S3[Institutional access fallback]
  end

  subgraph Reuse[4. 重用與協作]
    R1[Session cache and follow-up actions]
    R2[Export citations and datasets]
    R3[Save / load / review pipelines]
  end

  Discover --> Understand
  Understand --> Specialize
  Understand --> Reuse
  Specialize --> Reuse
```

功能地圖的重點是把「產品能力區塊」先分清楚：

- `Discover` 負責把模糊問題變成候選文獻
- `Understand` 負責把候選文獻變成可判讀的證據脈絡
- `Specialize` 負責把一般搜尋延伸到特定資料域
- `Reuse` 負責把一次性的研究操作轉成可保存、可分享、可重跑的資產

下面的技術架構圖，則是在回答這些產品能力分別由哪一層系統承接。

## 快速架構圖

![DDD 與 runtime 邊界](images/ddd-runtime-boundaries.svg)

```mermaid
flowchart LR
  Client[Human / AI Client]
  Transport[stdio or canonical HTTP CLI]
  MCP[MCP Server<br/>presentation/mcp_server]
  API[HTTP CLI companion routes<br/>health / cache / exports]
  App[Application Layer<br/>search chronicle timeline pipeline export]
  Broker[Capability-aware Literature Broker<br/>one unified_search facade]
  Domain[Domain Layer<br/>article chronicle timeline pipeline entities]
  Infra[Infrastructure Layer<br/>NCBI / Europe PMC / CORE / OpenAlex / Unpaywall / institutional]
  DataPlane[Operator Data Plane<br/>release manifest / diff / snapshot checkpoint]
  Store[Session + Pipeline + Chronicle + Research Workspace Store]

  Client --> Transport
  Transport --> MCP
  Transport --> API
  MCP --> App
  API --> App
  App --> Broker
  Broker --> Domain
  Broker --> Infra
  DataPlane --> Infra
  App --> Store
```

這張圖的重點不是列出每個模組，而是先讓讀者快速抓到三件事：

- 所有使用者互動都先進入 MCP presentation layer
- 真正的工作流編排在 application layer
- 外部資料源與持久化能力都被隔離在 infrastructure / store 邊界之外
- 通用文獻搜尋只有 `unified_search`；provider relevance/bulk/semantic/cursor
  都是 capability-aware broker 的內部 execution mode
- 大型 dataset/snapshot 是 operator data plane，絕不在 MCP request 中下載

### Pipeline 排程與上游保護

`application/pipeline/scheduling.py` 負責依賴就緒排程與子任務取消；
`executor.py` 保留 action、錯誤策略、預算與穩定結果排序。
排程只移除無關分支之間的等待，上游請求仍經共用 transport 的併發與速率限制。
NCBI 共用單一 operation 名額；一般 BaseAPIClient 來源預設共用兩個名額。
429 的完整冷卻時間對同一 event loop 的其他 caller 生效；跨 process 部署須另行協調配額。
詳見 [provider protection](#/source-contracts#scheduling-and-upstream-protection)
與 [前後量測](reports/search_execution_2026-09-18.md)。

### Provider-aware broker 的實際資料流

```mermaid
flowchart LR
  Request[unified_search request] --> Normalize[Strict options / filters validation]
  Normalize --> Journal[Start tenant search-run journal]
  Journal --> Cap[SourceCapabilities validation]
  Cap -->|default| Relevance[Keyword / relevance adapters]
  Cap -->|native_semantic| OASem[OpenAlex search.semantic]
  Cap -->|systematic| Bounded[OpenAlex cursor / S2 bulk]
  Relevance --> Page[SourceSearchPage raw DTO envelope]
  OASem --> Page
  Bounded --> Page
  Page --> Map[Single provider mapper boundary]
  Map --> Merge[Dedup / rank / provenance]
  Merge --> Outcome[search_status + source_metadata]
  Outcome --> Artifact[Optional atomic artifact publish]
  Artifact --> Commit[Terminal search-run commit]
  Outcome -->|persistence disabled| Commit
  Commit --> Result[Articles + recovery handoff]
```

`SourceCapabilities` 目前提供 search modes、pagination、page/mode limits、
batch limit、counts/provenance 與 operator data-plane status；planner 會在 I/O 前
拒絕明確且不相容的 source/mode。Normalization 也會 fail-closed：未知／格式錯誤的
filter 或 option、非 `1..100` 的 limit、反向／越界年份及不支援的 ranking/output
不會被靜默忽略。`SourceSearchPage` 保留 raw provider items、
total、opaque continuation、canonical query、cost、warnings 與 safe metadata，
直到 domain mapper 只做一次轉換。JSON/TOON 和 artifact 的
`source_metadata`／`query_strategy.json` 會保留實際 requested/provider mode、
compiled query、continuation 與 cost/rate diagnostics。

`options="native_semantic"` 與 `options="systematic"` 互斥並關閉多策略 deep
expansion；public per-source `limit` 仍最多 100。因此 systematic 是 bounded
retrieval policy，不代表已下載全 corpus 或保證 systematic-review exhaustiveness。
一般 deep mode 則採精準優先（precision-first）：使用者原始查詢（exact tier）先以
每個來源完整的 `limit` 執行；只有 exact tier 的 eligible unique 結果不足 `limit` 時，
才先在同一查詢往下取，再依精準度遞減逐一執行 semantic／broad 策略，且只補剩餘名額。
是否放寬、原因與每個策略的貢獻都揭露在 `broadening`，放寬取得的紀錄一律排在 exact
紀錄之後；全域／每來源 semaphore、strategy timeout 與 clipping 仍然有效。單一來源失敗只形成 source-scoped error，其他成功來源仍可形成
partial response。

Structured `search_status` 明確回報 `completed`／`empty`／`partial`／`failed`、
`bounded=true`、`exhaustive=false`、source sets 與 continuation/unknown-completeness。
Continuation token/cursor 目前只保留為 provenance；公開 `unified_search` 尚未提供
cursor-resume input。
Semantic Scholar dataset client 本輪只處理 release/dataset/diff metadata；
OpenAlex 只宣告官方 snapshot 路徑可供 operator 規劃，兩者都尚未形成 runtime local
index。ClinicalKey AI 則以獨立 governance policy 保持 default-off、
entitlement/contract gated、metadata-only、zero-persistence，且不註冊為 source/tool。

> **DDD 邊界**：capability planning、normal execution、ranking policy 與 use-case
> orchestration 位於 `application/unified/`；`SourceBrokerPort`、
> `SourceRegistryPort` 與 `EnrichmentPort` 由 `infrastructure/sources/` adapter
> 實作。MCP presentation 只負責 composition、progress、format、session journal
> 與 artifact publishing；Python SDK 直接呼叫 application use case，不會回頭載入
> presentation，也不產生 MCP side effect。

## 全文擷取流程

![全文擷取流程](images/fulltext-retrieval-flow.svg)

`get_fulltext` 不是固定三段式 API 呼叫，而是 identifier-aware 的 retrieval policy：只有 PMID 時先由 Europe PMC metadata 解析 PMCID/DOI，失敗或過慢時改由 NCBI ESummary 解析。有 PMCID 時先讀 NCBI 的 JATS：PMC 開放取用檔案（`pmc_open_access`，取最新版本），不在其中或讀取失敗時改用 E-utilities `efetch db=pmc`（`ncbi_pmc`，用 `ncbi-entrez` 速率預算）；兩者都失敗、沒有正文或在 hedge 延遲內未回應時，再問 Europe PMC XML（全文與圖片共用自己的速率上限）。三者共用同一 JATS parser，先取得正文者勝出。出版者不允許 XML 下載的 PMC 紀錄只回報 `front_matter_only`，前置資料不會當成全文；此時（或 XML 失敗、沒有正文時）明確單篇的 `get_fulltext` 才讀公開的 PMC 文章頁（`pmc_html`，經 fail-closed outbound layer 且只允許 NCBI 主機、以 `NCBI_EMAIL` 表明聯絡身分（未設定時改用軟體版本與公開儲存庫網址，不送 placeholder）、程序層級限速、程序與 tenant 每小時頁數上限與 tenant 快取，遇 429、403 或機器人驗證即退避；HTML parser 有節點、深度與大小上限；`PUBMED_FULLTEXT_PMC_HTML=false` 可關閉），搜尋預取與批次流程永遠不會觸發。有 DOI 時查 Unpaywall OA locations；若仍沒有正文，會依設定嘗試 institutional direct/EZproxy fetch、CORE，以及 extended PDF retrieval fallback。整個請求受 `PUBMED_FULLTEXT_DEADLINE_SECONDS` 約束；每個來源以 `source_errors[].code`（如 `rate_limited`、`upstream_retries_exhausted`、`timeout`、`deadline_exceeded`、`cache_error`）、`source_notices` 與 `sources_skipped` 分開回報，本機快取故障不再被說成上游不可用。Browser-session broker 只在本機 broker 已啟用、token 與 allowed hosts 合格，且該 fallback 被允許時才會參與。沒有可用正文時，application 層的 `plan.py` 依紀錄（OA 狀態、DOI、PMCID、已設定的機構存取）產生有序的 `fulltext_plan`，交給 host agent 用自己的 WebFetch、瀏覽器、asset-aware-mcp 或 Zotero Keeper 執行；取得的文字以 `register_fulltext` 經 `application/fulltext/intake.py` 驗證（必填 provenance、只接受本機磁碟上的允許根目錄且先以字串拒絕 UNC／裝置路徑、大小與解析上限、宣告其他文章的 JATS／PMC 頁面會被拒絕，解析與檔案 I/O 都在 event loop 之外）後存入 tenant 的 supplied-fulltext store（`supplied.py`，同一篇文章跨 PMID／PMCID／DOI 以最新登錄為準，並有數量與位元組配額），之後 `get_fulltext` 只在登錄文字有正文段落時優先以 `agent_supplied`／`user_supplied` 標示回傳（只有摘要的登錄只作為 `supplied_fulltext` note，不會遮蔽 provider 全文），筆記與 Chronicle 證據查詢也會重用，但從不視為 provider 驗證的全文。

## 設計原則

| 原則 | 說明 |
| --- | --- |
| Agent-First | 回傳格式優先支援 AI agent 決策與後續工具編排 |
| Task-Oriented | 工具以研究工作流分組，不直接暴露每個底層 API client |
| Domain-Driven | 查詢、文章、chronicle、timeline、pipeline 等核心概念在 domain/application 中建模 |
| Multi-Source | PubMed 為核心，並整合 Europe PMC、CORE、OpenAlex、Semantic Scholar、CrossRef、first-class preprint sources |
| Capability-Aware | Query intent 先轉成 provider-neutral plan，再依 source 的 mode/filter/page/cost/rights 能力編譯；不支援的條件不會被無聲忽略 |
| Rights-Aware Data Plane | Live API、local snapshot 與 licensed evidence 各自有 retention、provenance、cost 與 operator 邊界 |
| Session-Aware | 搜尋結果會自動快取於 session，支援後續全文、匯出與探索 |

## 目前的 DDD 結構

```text
src/pubmed_search/
├── domain/
│   ├── entities/
│   │   ├── article.py
│   │   ├── chronicle.py
│   │   ├── figure.py
│   │   ├── image.py
│   │   ├── pipeline.py
│   │   ├── research_tree.py
│   │   └── timeline.py
│   ├── services/
│   └── value_objects/
├── application/
│   ├── chronicle/
│   ├── event_log.py   # EventLog port: tenant domain events
│   ├── evidence_ledger/
│   ├── export/
│   ├── image_search/
│   ├── pipeline/
│   ├── search/
│   ├── session/
│   └── timeline/
├── infrastructure/
│   ├── cache/
│   ├── event_log.py   # SQLite events.sqlite adapter
│   ├── http/
│   ├── ncbi/
│   ├── pubtator/
│   └── sources/
├── presentation/
│   ├── browser_fetch_broker.py
│   └── mcp_server/  # stdio + canonical HTTP launcher
└── shared/
```

## 分層關係

```text
Presentation
  ├─ mcp_server/server.py
  ├─ mcp_server/tool_registry.py
  ├─ mcp_server/tools/*.py
  ├─ mcp_server/http_cli.py
  ├─ mcp_server/prompts.py
  └─ mcp_server/resources.py

Application
  ├─ chronicle/   immutable revision 組裝、lineage、projection、audit、diff、narration、Mermaid 修復、母體知識流結構、引用社群支線與歷史主張查核
  ├─ evidence_ledger/ 多 agent 證據帳本：租約、紀錄、衝突、查核與摘要
  ├─ event_log.py 租戶事件紀錄的 port；context 之間只透過它交換事實
  ├─ search/      查詢分析、語意增強、多源整合、重現性/排序
  ├─ timeline/    timeline 建構、policy-driven milestone 分析、landmark scoring、diagnostics 聚合
  ├─ pipeline/    executor、schema、validator、runner、store、report、templates
  ├─ export/      引用輸出工作流
  ├─ session/     session 管理
  └─ image_search 視覺查詢建議

Domain
  ├─ UnifiedArticle / ChronicleSnapshot / ChronicleEntry / ChronicleBranch / ChronicleGraph
  ├─ Figure / Timeline / Pipeline entities
  └─ value objects / domain services

Infrastructure
  ├─ ncbi/        Entrez / iCite / exporter
  ├─ fulltext/    fulltext registry 與 identifier-aware orchestration policy
  ├─ sources/     Europe PMC / CORE / OpenAlex / Semantic Scholar / CrossRef / Unpaywall / Open-i / preprints / institutional direct-EZproxy / browser-session client
  ├─ scheduling/  APScheduler-backed pipeline scheduling
  ├─ event_log.py SQLite 租戶事件紀錄（events.sqlite，WAL，多行程安全追加）
  ├─ pubtator/    semantic enhancement / entity extraction
  └─ http/        shared HTTP client concerns

Shared
  ├─ settings.py  Pydantic Settings runtime configuration
  └─ async / error helpers
```

依賴方向維持由外向內：presentation → application → domain，infrastructure 實作外部整合並由上層組合使用。

這個方向由架構適應度測試（`tests/test_architecture_layers.py`）強制：以 AST 掃描每個模組的
import（含只用於型別註記者），`domain` 不得 import 其他層，`application` 不得 import
`infrastructure` 或 `presentation`，`infrastructure` 不得 import `presentation`，`shared`
不 import 任何層；`application.chronicle` 與 `application.evidence_ledger` 兩個 bounded
context 互不 import。已知例外只有兩個型別註記（`TimelineBuilder` 與 reference verification
以具體 `LiteratureSearcher` 標註），清單只能縮小。

兩個 context 需要的跨界事實（撤稿等 integrity 觀察、chronicle 修訂）寫入租戶目錄的只增
事件紀錄 `events.sqlite`，消費者在服務請求時拉取。本伺服器以多個短命行程執行、沒有常駐
daemon，所以不用行程內 event bus，也不用外部 message broker；取捨見
[內部事件紀錄](design/INTERNAL_EVENT_LOG.md)。

Timeline 子系統目前拆分為：

- `timeline_builder.py`：timeline orchestration、landmark score 掛載、timeline-level diagnostics 聚合
- `milestone_detector.py`：milestone detection orchestration 與 TimelineEvent 建構
- `milestone_policy.py`：regex、publication type、citation threshold policy tables
- `diagnostics.py`：把 event-level detection/landmark 診斷整理成 MCP 可用的穩定 payload
- `landmark_policy.py` / `landmark_scorer.py`：多訊號 landmark scoring policy 與計分實作

Chronicle 子系統在 timeline evidence provider 之上建立不可變 revision，並由同一份
`ChronicleSnapshot` 投影出 timeline、tree、narrative、graph 與 `chronicle_map`。其中
`chronicle_map` 以橫向年份主軸保留論文先後，再依重複出現的 MeSH／關鍵詞訊號切出
主題分支。圖的 `branch_point` 取該線或子線最早能定年的項目。應用層另行投影
`divergence_review`，列出同時涵蓋兩線的篇目、後來各線單獨的篇目及更早的反例，
並保留能幫助審讀的比較研究或共識文件。`direct_activity` 逐年記錄分支直接成員及
同年整版收錄數。里程碑分析提供評分依據與各線代表文獻。這些投影可以直接讀取
既有 revision。跨版本的證據比對在 `differ` 進行，保留舊文獻後來才被辨認的關聯。

知識流結構（`knowledge_flow.py`）不從條目投影，而是在每次 build 時於主題的完整
PubMed 母體上計算：`citation_source.py` 經 ESearch 取全部 PMID 與出版類型，再取
iCite 參考文獻；純函式建立時間有序的引用 DAG，算出 SPC 主路徑、根源、研究前沿與
撤稿流量占比，結果存入 snapshot metadata。`as_of_year` 以有效時間截斷母體並成為
獨立 chronicle，revision 的 `updated_at` 是交易時間；設計見
[時間與空間](design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md)。`flow_branches.py` 在同一張
引用網上以確定性 Louvain 模組度找出研究線（再切成連通分量），附凝聚度 lift、樞紐論文與
接點，命名交給 agent；`claims.py` 依 iCite 紀錄與已存結構查核 agent 寫下的歷史主張
（`read_research_chronicle` 的 `check`）。

Mermaid 輸出會先做 deterministic label／結構正規化，再依 `rich → safe → minimal`
降級；完整座標與省略診斷仍保留在 `chronicle_map.json` 與
`mermaid_validation.json`。Runtime 不依賴 Node.js，而 CI 使用固定 Mermaid 11.16.1
與 jsdom 26.1.0 對文件及 smoke fixtures 執行真實 parse／SVG render，避免只有字串
lint 通過但客戶端仍無法顯示。

```mermaid
flowchart TB
    Presentation[Presentation]
    Application[Application]
    Domain[Domain]
    Infrastructure[Infrastructure]

    Presentation --> Application
    Application --> Domain
    Application --> Infrastructure
    Infrastructure -. implements external integrations .-> Domain
```

## MCP 伺服器組成

`presentation/mcp_server/` 是目前的 MCP 入口，主要模組如下：

```text
presentation/mcp_server/
├── server.py          MCP server 建立、DI container、runtime lifecycle 與 stdio 啟動
├── http_cli.py        canonical Streamable HTTP/SSE launcher 與 tenant-guarded companion routes
├── tool_registry.py   46 tools / 16 categories 的權威 registry
├── tools/             實際 MCP tool 實作
├── session_tools.py   session 相關 tools 與 resources
├── prompts.py         預設 prompt workflow
├── resources.py       guide / filter / category / tool resources
├── instructions.py    連線時送出的短指令（每個 profile 最多 1,900 字元）
├── agent_guide.py     長指南，資源 pubmed://guide
└── http_compat.py     Copilot HTTP compatibility middleware
```

```mermaid
flowchart LR
  Server[server.py]
  Registry[tool_registry.py]
  Tools[tools/*.py]
  Session[session_tools.py]
  Prompts[prompts.py]
  Resources[resources.py]
  Compat[http_compat.py]

  Server --> Registry
  Server --> Tools
  Server --> Session
  Server --> Prompts
  Server --> Resources
  Server --> Compat
  Registry --> Tools
```

這張圖比較接近維護者視角：`server.py` 是裝配中心，`tool_registry.py` 決定唯一公開 surface，`tools/` 與 `session_tools.py` 提供實際能力；Copilot 只在 HTTP transport 套用協定 middleware，不再維護第二份工具實作。

## 工具分類

目前 registry 定義 16 個 category、42 個公開 MCP tools：

| 類別 | 工具數 | 代表工具 |
| --- | --- | --- |
| 搜尋工具 | 1 | `unified_search` |
| 查詢智能 | 3 | `validate_pico_plan`, `generate_search_queries`, `analyze_search_query` |
| 文章探索 | 5 | `fetch_article_details`, `find_related_articles`, `find_citing_articles` |
| 引用驗證 | 1 | `verify_reference_list` |
| 全文工具 | 2 | `get_fulltext`, `get_text_mined_terms` |
| 圖表擷取 | 1 | `get_article_figures` |
| NCBI 延伸 | 7 | `search_gene`, `search_compound`, `search_clinvar` |
| 引用網絡 | 1 | `build_citation_tree` |
| 匯出工具 | 2 | `prepare_export`, `save_literature_notes` |
| Session 管理 | 2 | `read_session`, `research_workspace` |
| 機構訂閱 | 5 | `configure_institutional_access`, `get_institutional_link`, `diagnose_institutional_access` |
| 視覺搜索 | 1 | `prepare_figure_search` |
| ICD 轉換 | 1 | `convert_icd_mesh` |
| 研究編年史 | 2 | `build_research_chronicle`, `read_research_chronicle` |
| 圖片搜尋 | 1 | `search_biomedical_images` |
| Pipeline 管理 | 7 | `save_pipeline`, `list_pipelines`, `load_pipeline`, `delete_pipeline`, `get_pipeline_history`, `schedule_pipeline`, `unschedule_pipeline` |

## Runtime 與多 Agent 服務模型

這個 server 將執行邊界分成三個明確合約，不以單純改 bind address 來互換：

| 合約 | 身分/狀態 | 網路邊界 |
| --- | --- | --- |
| 本機 stdio | 單一本機使用者與 local store | 無 MCP listening port，也不會啟動其他 HTTP API |
| 本機 loopback HTTP | 可信單使用者；跨 request 共用 durable `default` tenant | 僅能 loopback；container bind 必須顯式 opt-in 且 host 只 publish loopback |
| 多使用者 service | bearer token principal 與 principal-scoped store | 遠端 HTTPS；auth、resource URL、Host/Origin allowlist 全部 fail closed |

Protocol baseline 是 MCP SDK v2。現代 2026-07-28 request model 直接送
`tools/list` / `tools/call`，不建立 `initialize` handshake，也不依賴
`Mcp-Session-Id`。Legacy transport compatibility 只是 protocol adapter，不能成為身分、租戶或
durability 邊界。

```mermaid
flowchart LR
  A1[Agent A<br/>Bearer token A]
  A2[Agent B<br/>Bearer token B]
  Stdio[本機 stdio]
  LocalHTTP[本機 loopback HTTP]
  MW[Service tenancy middleware<br/>驗證 bearer principal + 公平配額]
  REG[SessionManagerRegistry]
  SA[(tenant A store)]
  SB[(tenant B store)]
  SD[(durable default tenant)]

  A1 --> MW
  A2 --> MW
  Stdio --> SD
  LocalHTTP --> SD
  MW --> REG
  REG --> SA
  REG --> SB
```

Local stdio 與顯式 `--mode local` 的 loopback HTTP 都是單使用者合約，使用 durable
`default` tenant，因此 `pmids="last"`、session、cache 與 export 可跨 MCP requests
保留。Service mode 只接受已驗證的 bearer principal 作為 tenant 與授權邊界；
匿名 service request 會 fail closed。
MCP transport session identifier 不是身分、不用於租戶授權，也不能賦予持久化權限。

| 關注點 | 模組 |
| --- | --- |
| 租戶身分與 context 綁定 | `shared/tenancy.py` |
| 每租戶 session 池與儲存根目錄 | `application/session/registry.py` |
| Bearer token 驗證 | `infrastructure/auth/static_tokens.py` |
| 每請求綁定 + 公平配額 | `presentation/mcp_server/tenancy.py` |
| 輔助 HTTP API 守門 | `presentation/mcp_server/http_security.py` |

上游速率限制刻意維持全域（NCBI 依 API key 計量），每租戶並行上限則負責公平性。
實際設定與運維細節見 [DEPLOYMENT.md](#/deployment) 的「多 Agent 正式服務」章節。

## Runtime 設定與來源治理
目前 runtime config 已集中到 `shared/settings.py`，由 Pydantic Settings 解析環境變數，避免 presentation / infrastructure 各自直接讀取 `os.environ`。
多來源搜尋也已改為 registry-driven：`infrastructure/sources/registry.py` 統一管理來源 metadata、`auto/all/-source` expression 解析、default-off 商業來源 gating，以及 `PUBMED_SEARCH_DISABLED_SOURCES` 全域停用機制。

全文路徑採單一權威邊界：`application/fulltext/registry.py` 定義 retrieval policy 與 source metadata，`application/fulltext/service.py` 承接 identifier-aware orchestration；舊的 infrastructure re-export paths 已移除。`infrastructure/sources/fulltext_download.py` 只協調明確的 discovery、fetch、extract phases，`get_fulltext` tool 只保留 normalization、progress/log bridge、factory wiring 與 response formatting。

## 搜尋流程

`unified_search` 的高階流程如下：

```text
unified_search(query or pipeline)
  → mode-aware normalization
  → start search-run/v1 journal
  → capability validation / credential-bearing pipeline rejection
  → query: analyze / enhance / dispatch / dedupe / rank
  → pipeline: parse inline or load saved / dry-run or execute / checkpoint steps
  → optional artifact publish + terminal run commit
  → session cache + formatted response
```

```mermaid
sequenceDiagram
  participant U as User / Agent
  participant M as MCP Tool
  participant Q as QueryAnalyzer
  participant S as Source Clients
  participant P as Pipeline Executor
  participant J as SearchRun Journal
  participant A as Artifact / Session Store

  U->>M: unified_search(query or pipeline)
  M->>M: mode-aware normalization
  M->>J: start(run_id, sanitized request)
  M->>M: validate capability / pipeline credentials
  alt Literature broker mode
    M->>Q: analyze / enrich query
    Q-->>M: source plan + rewritten query
    M->>J: persist resolved provider plan
    M->>S: parallel search
    S-->>M: typed pages / source-scoped errors
    M->>J: checkpoint source attempts
    M->>M: dedupe / rank / enrich
    M->>A: atomically publish optional artifact
  else Inline / saved / dry-run pipeline mode
    M->>J: persist safe pipeline plan snapshot
    M->>P: execute or dry-run pipeline
    P-->>M: articles + typed step outcomes
    M->>J: checkpoint pipeline step attempts
  end
  M->>J: terminal commit + result references
  M-->>U: search_status + search_run handoff + results
```

當 session management 啟用時，每次 `unified_search` 都會取得 stable run ID，包括
一般搜尋、validation/planning failure、inline pipeline、`saved:<name>` 與 pipeline
`dry_run=true`。Run 會橫跨 plan、source/pipeline-step attempts、result references 與
適用時的 artifact locator。有效零結果是 journal
`completed`、但 `search_status.state="empty"`；source-scoped failure 可形成
`partial`；planning/execution exception 與 cancellation 也有 terminal record。重啟
時尚未結束的 active run，要等啟動它的 process 的 15 分鐘 lease 過期後，才會轉成一次
`interrupted`；共用資料目錄的 process 會在 per-session lock 下重讀並寫回 session。`read_session` 的
`search_runs`／`search_run`／`replay_search` actions 可檢視及取回已移除 credential
的 exact kwargs；replay 本身不執行搜尋。非 dry-run saved pipeline 仍會額外寫入
PipelineStore report/run history，描述 saved workflow 的長期執行；search-run journal
則描述這一次 facade invocation。

含 key、token、cookie、password 或 secret 的 pipeline config 會在 execution 前被
拒絕並記為 failed run，provider credentials 只能來自 server configuration。若 terminal
commit 無法復原，handoff 會明確標成 `history_unavailable`／
`history_available=false` 並省略 inspect/replay actions；這表示 durable history
無法保證，不代表已回傳的 evidence 自動失效。

Artifact directory 先原子發布、session index 後更新。若兩者之間 crash，reload
會驗證完整 manifest/checksum，重新索引 published orphan，再以 `search_run_id`
連回 journal；舊 artifact 才使用保守的同 query fallback。

支援的主要來源：

- PubMed
- Europe PMC
- CORE
- OpenAlex
- Semantic Scholar
- CrossRef
- Preprint sources: arXiv / medRxiv / bioRxiv can be enabled with `options="preprints"` or explicit source selection; they return main `UnifiedArticle` entries with `article_type=PREPRINT` and are deduplicated/ranked with the rest of the result set.

```mermaid
flowchart TD
  Query[Raw Query]
  Intent[Intent / Complexity Analysis]
  Expand[MeSH / synonym / semantic expansion]
  Select[Source selection]
  Parallel[Parallel source execution]
  Merge[Deduplicate + merge]
  Rank[Ranking + enrichment]
  Cache[Session cache]
  Result[Final MCP response]

  Query --> Intent
  Intent --> Expand
  Expand --> Select
  Select --> Parallel
  Parallel --> Merge
  Merge --> Rank
  Rank --> Cache
  Cache --> Result
```

## Session 與 HTTP API

![Session cache and auxiliary HTTP API workflow](images/session-cache-and-http-api.svg)

```mermaid
flowchart LR
  StdIO[stdio client<br/>VS Code / Claude Desktop]
  HTTP[HTTP client<br/>Copilot Studio / remote MCP]
  CLI[pubmed-search-mcp-http]
  Server[Canonical MCP server]
  Session[Session Cache]
  API[HTTP API endpoints]

  StdIO --> Server
  HTTP --> CLI
  CLI --> Server
  CLI --> API
  Server --> Session
  API --> Session
```

stdio 模式不會開啟背景 HTTP listener。所有 HTTP 整合統一由
`pubmed-search-mcp-http` 建立，並提供：

- MCP endpoint: `/mcp`（streamable-http）或 `/sse` + `/messages`（legacy SSE）
- `/health`
- `/ready`
- `/api/cached_article/{pmid}`
- `/api/cached_articles?pmids=...`
- `/api/session/summary`
- `/download/{export_id}`
- `/exports`
- `/info`

Service mode 中，會讀取 tenant/session 或 export 的 auxiliary routes 必須與
`/mcp` 使用同一 bearer principal；只有 liveness/readiness 可保持未認證。

## Pipeline 架構與狀態

Pipeline 系統已經不是純設計稿，而是可保存、驗證、排程、回看歷史的實作能力：

### 已實作

- `save_pipeline`
- `list_pipelines`
- `load_pipeline`
- `delete_pipeline`
- `get_pipeline_history`
- `schedule_pipeline`
- `unschedule_pipeline`
- 本機 workspace/global 雙層儲存；authenticated service 只使用 tenant-global root
- Pydantic strict schema parsing + fail-closed semantic validation
- APScheduler-backed persisted scheduling（local opt-in；service Compose 預設停用）
- `StoredPipelineRunner` 執行已保存 pipeline 並寫回 run/report artifacts
- built-in templates: `pico`, `comprehensive`, `exploration`, `gene_drug`

### 尚待下一波重構

- fulltext downloader 內部的 discovery / fetch / extract phase 還可再進一步拆清楚

### 儲存模型

```text
Local workspace scope:
  {workspace}/.pubmed-search/pipelines/{name}.yaml
  {workspace}/.pubmed-search/pipeline_runs/{name}/*.json

Local global scope:
  ~/.pubmed-search-mcp/pipelines/{name}.yaml
  ~/.pubmed-search-mcp/pipeline_runs/{name}/*.json
  ~/.pubmed-search-mcp/schedules.json

Authenticated service tenant scope:
  {PUBMED_DATA_DIR}/tenants/{principal}/pipelines/{name}.yaml
  {PUBMED_DATA_DIR}/tenants/{principal}/pipeline_runs/{name}/*.json
  # no inherited process-wide workspace and no caller-supplied file: reads
```

`unified_search` 仍是唯一的搜尋執行入口；pipeline 管理工具負責保存、載入、回看歷史與 APScheduler-backed 排程介面。Authenticated service
的 derived store 刻意不繼承 process-wide workspace，`file:` source 也會被拒絕。
Service Compose 不啟動 scheduler；未來若啟用，必須有單一 leader 或 distributed lease。

```mermaid
flowchart LR
  Draft[Pipeline config]
  Validate[Strict validation]
  Save[save_pipeline]
  List[list_pipelines]
  Load[load_pipeline]
  Execute[Use loaded plan to call tools]
  History[get_pipeline_history]
  Schedule[schedule_pipeline<br/>APScheduler-backed]
  Unschedule[unschedule_pipeline]

  Draft --> Validate --> Save
  Save --> List
  List --> Load
  Load --> Execute
  Execute --> History
  Load --> Schedule
  Schedule --> Unschedule
```

## Copilot Studio 相容層

目前有兩條 HTTP 路線：

| 路線 | 說明 | 適用情境 |
| --- | --- | --- |
| `pubmed-search-mcp-http --mode service --transport streamable-http --copilot-compatible` | 以 bearer principal 保護完整 46-tool canonical surface，開啟 Copilot HTTP compatibility | 唯一可公開的 Copilot service 路線 |
| `run_copilot.py` | 以相同 46-tool strict registry 啟動 loopback-only 本機 smoke | 本機檢查 transport 相容性；禁止接公網 tunnel |

`http_compat.py` 會把部分 HTTP 202 responses 正規化為 Copilot 可接受的 200 JSON responses。

```mermaid
flowchart TD
  Publish{要建立 public endpoint?}
  Full[pubmed-search-mcp-http\n--mode service\n--copilot-compatible]
  Simplified[run_copilot.py\nloopback smoke only]
  Studio[Copilot Studio]

  Publish -->|是| Full
  Publish -->|否，只檢查 schema| Simplified
  Simplified -->|確認後回到 authenticated service| Full
  Full --> Studio
```

`run_copilot.py` 沒有 multi-user service identity/storage contract；即使 tunnel
只轉發到 loopback，也不得將它公開。Ngrok helper 會要求
`PUBMED_AUTH_TOKENS` 與已指派的 `NGROK_DOMAIN`，確認 backend port 未被占用，
並在 `--mode service` 通過 readiness 與匿名拒絕檢查後才建立 tunnel。

## HTTPS 部署拓撲

推薦的遠端部署架構：

```text
MCP Client / Copilot Studio
  → HTTPS reverse proxy (Nginx / cloud LB)
  → PubMed Search MCP HTTP server
  → /mcp
```

```mermaid
flowchart LR
    Client[MCP Client / Copilot Studio]
    Proxy[HTTPS Reverse Proxy<br/>Nginx / Cloud LB]
    MCPHTTP[pubmed-search-mcp-http<br/>streamable-http]
    Endpoint["/mcp"]
    Utility["/health · /ready · /info · /exports"]

    Client --> Proxy
    Proxy --> Endpoint
    Proxy --> Utility
    Endpoint --> MCPHTTP
    Utility --> MCPHTTP
```

目前推薦 transport 是 `streamable-http`。SSE 僅保留相容用途，不再是預設部署路線。

## 相關文件

- [DEPLOYMENT.md](#/deployment): 實際部署與啟動方式
- [docs/guides/INTEGRATIONS.md](#/troubleshooting): 各 MCP client 設定
- [docs/development/REPO_SEPARATION_PRINCIPLES.md](development/REPO_SEPARATION_PRINCIPLES.md): structural / semantic、policy / runtime、tool / service 的 repo 級分離原則
- [docs/archive/design/PIPELINE_PERSISTENCE_DESIGN.md](archive/design/PIPELINE_PERSISTENCE_DESIGN.md): pipeline 詳細設計與未完成部分
- [src/pubmed_search/presentation/mcp_server/TOOLS_INDEX.md](#/quick-reference): 工具索引
