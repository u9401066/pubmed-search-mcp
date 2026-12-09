<!-- Generated from README.zh-TW.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# PubMed Search MCP

[English](#/overview) · [文件網站](https://u9401066.github.io/pubmed-search-mcp/) · [版本紀錄](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md)

供 agent 探索與管理生醫文獻的研究外掛。Agent 決定搜尋範疇、追查引文並解讀證據。MCP server 查詢各資料來源，保存篇目、檢索紀錄和讀過的材料。同事可在相同研究工作區接手尚待查證的問題。

PubMed 搜尋程式可追溯至 2025 年 11 月 25 日的 `med-paper-assistant`。GitHub 記錄本獨立倉庫於 2025 年 12 月 2 日建立，12 月 8 日首次上傳 PyPI。[專案沿革與原始紀錄](#/publication#project-history)

![Agent 如何探索主題、擴展查詢、檢視證據並交接研究](images/research-workflow.svg)

## 快速安裝

| 使用情境 | 安裝方式 |
| --- | --- |
| 正式版 v0.17.0 | 在 client 設定 stdio 指令 `uvx`、引數 `pubmed-search-mcp@0.17.0`，並用 `NCBI_EMAIL` 設定學術聯絡信箱。套件提供 **46 個 MCP 工具**，包含持久研究工作區與 `register_fulltext`。第一次啟動會在背景下載 NLM 的 MeSH（約 65 MB），供本地 MeSH 查詢使用。 |
| 開發工作區 | 在 checkout 執行下方指令，以安裝可測試本機變更的 plugin。 |

```sh
uv run --frozen python scripts/build_agent_plugin.py --dev-output build/pubmed-research-plugin
```

在 agent 的 plugin 安裝介面選擇產生的目錄，並保留原始 checkout。這個 launcher 會執行分支程式碼。倉庫內 `plugins/pubmed-search/` 的固定版本 launcher 會執行正式版。[各 client 安裝與設定](#/troubleshooting)

四個回顧主題的盲測記錄了 agent 看過 MeSH 預查後的選擇、找回的已知納入篇目與新增待篩筆數。[方法與逐題結果](#/mesh-preflight)

## v0.17.0 新功能

- **篩選順序從你們自己的判定學來**：`evidence_ledger` 的 `next_batch` 不需要任何外部服務，就會把可能納入的紀錄排在前面：agent 記下第一筆納入與第一筆排除之前，依和 ledger 問題的字詞重疊排序；之後改由用這些判定重新訓練的分類器排序。在七個 CLEF TAR 回顧上重播，找到 95% 納入研究所需的篩選量少了約三分之二（WSS@95 0.647；依加入順序為 −0.002）。不排除任何紀錄；`PUBMED_SCREENING_DECIDERS=off` 可恢復加入順序。[報告](reports/local_deciders_and_r3_2026-12-09.md)
- **編年史補上更多研究設計，標 `[learned]`**：用主題本身已有 PubMed 標引的紀錄訓練分類器，替標引與文字樣式都判斷不了的論文命名設計，而且只在有把握時才命名（隱藏出版類型的已標引論文上 96% 正確）。`pubmed://decisions/policies` 列出每個決策點由哪些決策者、依什麼順序作答。
- **R3：這個伺服器有沒有讓 Opus 更強？** 在研究史與 348 筆篩選兩題上，Opus 單獨作業已達 0.75–0.97，加上伺服器沒有提高正確率。用 chronicle 與 `check` 查核時，研究史裡錯誤的「誰承襲誰」由每次 6.4 條降到 0，時間由 166 秒降到 46 秒；但沒有提示時，Opus 不會自己選用 chronicle 或 ledger。編年史的回應現在放得進 host 的 inline 上限（remimazolam 的結構由 74,977 字元降到 34,513 字元）。

v0.16.0 新增每次搜尋的決策表、一份來源目錄，以及先量測再決定預設的選用決策模型：

- **看得到、也改得動搜尋的每個選擇**：`unified_search(dry_run=true)` 不搜尋，只回傳計畫：來源、策略，以及一張決策表，列出每個選擇（來源、年份、放寬、排序……）、由誰決定、改變它的參數。一般搜尋也會把同一張表存進 journal 與 artifact。[設計](design/QUERY_BROKER_AND_DECISIONS.md)
- **一份來源目錄**：pipeline 的搜尋步驟改呼叫 `unified_search` 的同一組來源 runner；`sources="pubmed,library"` 會在 PubMed 之外一併搜尋你以 `register_fulltext` 登錄的全文，依 PMID／DOI 合併。
- **選用的決策模型，先量測再決定預設**：本機的 laya-serve 可以替 `evidence_ledger` 的篩選工作排序（只排序、不排除）。在七個 CLEF TAR 回顧上，它減少的篩選量（找到 95% 納入研究前）和只用回顧標題做 BM25 相當（WSS@95 0.339 對 0.332；不排序為 −0.002）；從 agent 自己的判定學習可達 0.673。替 PubMed 標引與文字樣式都判斷不了的論文命名研究設計，即使只採用信心 ≥ 0.9 的答案也只有 63% 正確，所以這個決策點需明確啟用。模型預設關閉。[檢測報告](reports/decision_model_difference_2026-12-09.md)

v0.15.0 新增引用社群研究線、歷史主張查核與租戶事件紀錄：

- **研究線從引用網找出，由 agent 命名**：`output="structure"` 新增 `branches`，列出主題的引用社群，每條附樞紐論文、成員彼此引用高於隨機預期的程度（`cohesion_lift`），以及它承襲的主路徑論文。remimazolam 有引用連結的 1,480 篇分成九條線，從 2007 年起、包含主路徑前七篇的開發線，到過敏性休克線。散在多條線上的詞彙分支標為 `spread`，對照藥不會被誤認為研究線。[第一性原理第 12 節](design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md)
- **歷史主張可以查核**：`read_research_chronicle` 的 `check` 對已存修訂查核最多 25 則主張（誰先發表、誰承襲誰、是否在主路徑上、根源、最早的論文），逐則回傳 `supported`、`contradicted`、`not_supported` 或 `unverifiable` 與依據。
- **context 之間用租戶事件紀錄交換事實，不用 broker**：編年史 build 看到的撤稿會出現在 evidence ledger 的摘要；ledger `check` 看到的撤稿會出現在含有該論文的編年史修訂，並標明是修訂之前或之後得知。新增的架構測試會在模組跨越 DDD 分層、或兩個 context 互相 import 時失敗。[內部事件紀錄](design/INTERNAL_EVENT_LOG.md)

v0.14.0 在主題完整的 PubMed 集合上計算編年史的引用結構（主路徑、query 之外的根源、研究前緣、位在路徑上的撤稿論文），並加入 `as_of_year` 與 `recorded_on` 兩個時間軸。[試驗報告](reports/chronicle_knowledge_flow_spike_2026-12-03.md) · [時間與空間設計](design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md)
v0.13.0 新增本地 MeSH 詞庫（每次查詢約 1 ms）、以詞組為單位的概念對應、約快四倍的搜尋、每筆紀錄的撤稿與勘誤通知、`evidence_check`、`evidence_ledger`，以及選用的 `core` 工具組。[本地 MeSH](#/troubleshooting#local-mesh-vocabulary) · [效能報告](reports/performance_round_2026-12-01.md)
v0.12.0 新增 PMC XML 以外的全文、`fulltext_plan`、`register_fulltext` 與精簡的 JSON 搜尋紀錄（整批匯入 `articles` 時請加 `options="full_records"`）。

詳見 [CHANGELOG](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md)。

## 從研究問題開始

可請 agent「追查早期人工耳蝸的技術分歧，並留下一篇讓同事接手閱讀的文章」。要理解這 46 個工具，可以先選研究任務。

| 研究任務 | 可以取得的結果 |
| --- | --- |
| 定義範疇 | 擴展 MeSH 與同義詞，驗證 agent 提出的 PICO，實測哪個布林條件排除了哪些篇目。[組合預查範例](#/tools-usage-guide-zh#%E6%AF%94%E8%BC%83-pubmed-%E6%A6%82%E5%BF%B5%E7%B5%84%E5%90%88) |
| 搜尋與追索 | 跨來源搜尋，檢查各來源失敗或截斷的情形，再追查相關文獻、參考文獻及後續引用。[使用者指南](#/user-guide-zh) |
| 閱讀與核對 | 檢視摘要、可取得的全文段落、圖表或書目比對。可用 `diagnose_institutional_access` 診斷已設定的機構存取。[工具指南](#/tools-usage-guide-zh) |
| 重用回顧策略 | 保存 PICO 或引文擴展 pipeline，完整取回 PubMed 結果集，匯出 PRISMA-S 紀錄與 RIS/CSV，分析各概念區塊的貢獻，並記錄篩選決定以產生 PRISMA 2020 計數。適格性判斷與統計合併仍由研究團隊負責。[Pipeline 教學](#/pipeline-tutorial-zh) |
| 追溯研究史 | 從 Chronicle 查閱分支、關鍵文章、早期替代解釋與版次差異。[歷史案例與研究交接](#/advanced-workflows-zh) |
| 交付研究 | 匯出引文或筆記、記錄來源與待辦。Host 可另用獲授權的 Zotero 本機書庫比對。[功能與驗證證據](#/documentation-map#capability-inventory) |

[功能盤點](#/documentation-map#capability-inventory)列出 16 個 registry 類別的證據與限制。[逐工具稽核](#/tool-quality-audit-zh)和[工具索引](#/quick-reference)可查各工具契約。

## 搜尋邊界與可回復的 search runs

一般文獻發現對外固定只有一個 MCP tool，入口是 `unified_search`。Deep search 採精準優先：原始查詢先取得每個來源的**完整 limit**，不足時才由較低精準度策略補足剩餘名額，並在 `broadening` 揭露。解讀零筆或少量結果前，先看 `search_status` 和來源紀錄。全文是否可讀取取決於公開識別碼、機構授權與可用的本機文件。

`search-run/v1` 保留檢索紀錄。`replay_search` 只回傳原本、已移除 credential 的參數。重新提交會開始一次有界搜尋，目前沒有對外的 provider cursor 續傳參數。遇到 `history_unavailable` 時，該次搜尋沒有可保證復原的紀錄。[恢復流程與 artifact](#/tools-usage-guide-zh)

## 設定方式

| 部署方式 | 狀態與權限 |
| --- | --- |
| stdio 或本機 HTTP | 可信單使用者使用 durable `default` tenant。本機 HTTP 指令為 `pubmed-search-mcp-http --mode local --host 127.0.0.1`。 |
| 認證多人服務 | `--mode service` 在缺少 bearer principal 時 fail closed。服務呼叫者不能載入 `file:` pipeline 或自訂主機筆記路徑。service Compose 預設停用排程。[部署指南](#/deployment) |
| Copilot Studio | 配置 `PUBMED_AUTH_TOKENS` 與指定的 `NGROK_DOMAIN`，再執行 `scripts/start-copilot-studio.sh --with-ngrok`。[Copilot 整合](https://github.com/u9401066/pubmed-search-mcp/blob/master/copilot-studio/README.md) |

現代 2026-07-28 client 使用 MCP SDK v2 請求。Python 呼叫端可直接使用 `pubmed_search.api`。需要使用已授權瀏覽器 session 時，可另啟動 `pubmed-browser-fetch-broker`。[整合指南](#/troubleshooting) · [Python 介面](#/python-sdk-http-cli-design)

## Skills 與開發

**使用 Skills (13)** 隨正式版 plugin 提供。**開發 Skills (15)** 留在倉庫供貢獻者使用。[Plugin skills](https://github.com/u9401066/pubmed-search-mcp/tree/master/plugins/pubmed-search/skills) · [架構](#/architecture) · [測試政策](#/testing) · [貢獻指南](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md)

## 引用與授權

歡迎貢獻程式、可重跑的檢索案例、附史料的 Chronicle 修正或文件翻譯。回報時請附版本或 commit，寫出下一位讀者能重現的觀察。[協作指南](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md) · [GitHub Issues](https://github.com/u9401066/pubmed-search-mcp/issues)

軟體採 Apache License 2.0。再散布時請附上授權文本，保留適用的聲明，並標示修改過的檔案。透過工具取得的論文、圖片與資料集各自適用來源的授權條款。[授權全文](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)

請引用實際使用的軟體版本。分支實驗加註 commit，研究主張回引原始文獻。方法論文目前為工作稿。[軟體引用](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff) · [研究稿與評估](#/publication) · [Apache License 2.0](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)
