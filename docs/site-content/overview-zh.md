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
| 正式版 v0.13.0 | 在 client 設定 stdio 指令 `uvx`、引數 `pubmed-search-mcp@0.13.0`，並用 `NCBI_EMAIL` 設定學術聯絡信箱。套件提供 **44 個 MCP 工具**，包含持久研究工作區與 `register_fulltext`。第一次啟動會在背景下載 NLM 的 MeSH（約 65 MB），供本地 MeSH 查詢使用。 |
| 開發工作區 | 在 checkout 執行下方指令，以安裝可測試本機變更的 plugin。 |

```sh
uv run --frozen python scripts/build_agent_plugin.py --dev-output build/pubmed-research-plugin
```

在 agent 的 plugin 安裝介面選擇產生的目錄，並保留原始 checkout。這個 launcher 會執行分支程式碼。倉庫內 `plugins/pubmed-search/` 的固定版本 launcher 會執行正式版。[各 client 安裝與設定](#/troubleshooting)

四個回顧主題的盲測記錄了 agent 看過 MeSH 預查後的選擇、找回的已知納入篇目與新增待篩筆數。[方法與逐題結果](#/mesh-preflight)

## v0.13.0 新功能

- **本地 MeSH 詞庫**：MeSH 查詢、MeSH 更正與查詢概念對應預設使用本地的 NLM MeSH 副本，每次約 1 ms（原本經 NCBI 約 650 ms），主題文字不會送出。詞庫會在背景以條件式請求自動安裝與更新；`PUBMED_MESH_RESOLVER` 可切換 `hybrid`（預設）、`local`、`network`。在 110 個回顧題目中，108 個的 MeSH 對應與 NCBI 完全相同，每個差異都在[評估報告](reports/mesh-vocabulary-2026/README.md)中說明。[模式、更新與 `pubmed-search-mcp-mesh` 指令](#/troubleshooting#local-mesh-vocabulary)
- **以詞組為單位的概念**：`unified_search` 會把「postoperative delirium」整體對到 Emergence Delirium、「EEG」對到 Electroencephalography；「ICU」、「ED」這類縮寫不再被對到無關的基因或化學物。每次搜尋都會比較這些概念與 PubMed 自己的詞彙對應（`mesh_concept_agreement`）。
- **更快的搜尋**：冷啟動的實網搜尋從 9.6 秒降到 2.6 秒，來源限流冷卻期間的搜尋從 27.6 秒降到 1.6 秒。原查詢不再等待實體解析，PubTator3 解析恢復正常，冷卻中的來源直接回報 `retry_after`。[量測報告](reports/performance_round_2026-12-01.md)
- **Session 成本不再隨歷史成長**：同一 session 第 40 次搜尋的 CPU 與第 1 次相同。
- **撤稿與勘誤通知**：每筆紀錄都帶 PubMed、OpenAlex 與 Crossref 的撤稿、關切聲明與勘誤資訊，不需額外請求；`verify_reference_list` 會把已撤稿或有關切聲明的引用列在最前面。[說明](#/tools-usage-guide-zh#%E6%92%A4%E7%A8%BF%E9%97%9C%E5%88%87%E8%81%B2%E6%98%8E%E8%88%87%E5%8B%98%E8%AA%A4)
- **供評估使用**：選用的 `core` 工具組（`PUBMED_TOOL_PROFILE=core`，10 個工具，工具定義 63 KB，原本 238 KB），以及實驗性的 `options="hybrid"`，把 PubMed 與 Europe PMC 全文、OpenAlex 融合排序。Hybrid 在[試驗](reports/hybrid_search_pilot_2026-11-26.md)中沒有勝過預設搜尋，因此兩者預設都關閉。

v0.12.0 新增 PMC XML 以外的全文、`fulltext_plan`、`register_fulltext` 與精簡的 JSON 搜尋紀錄（整批匯入 `articles` 時請加 `options="full_records"`）。

詳見 [CHANGELOG](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md)。

## 從研究問題開始

可請 agent「追查早期人工耳蝸的技術分歧，並留下一篇讓同事接手閱讀的文章」。要理解這 44 個工具，可以先選研究任務。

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

**使用 Skills (12)** 隨正式版 plugin 提供。**開發 Skills (15)** 留在倉庫供貢獻者使用。[Plugin skills](https://github.com/u9401066/pubmed-search-mcp/tree/master/plugins/pubmed-search/skills) · [架構](#/architecture) · [測試政策](#/testing) · [貢獻指南](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md)

## 引用與授權

歡迎貢獻程式、可重跑的檢索案例、附史料的 Chronicle 修正或文件翻譯。回報時請附版本或 commit，寫出下一位讀者能重現的觀察。[協作指南](https://github.com/u9401066/pubmed-search-mcp/blob/master/CONTRIBUTING.md) · [GitHub Issues](https://github.com/u9401066/pubmed-search-mcp/issues)

軟體採 Apache License 2.0。再散布時請附上授權文本，保留適用的聲明，並標示修改過的檔案。透過工具取得的論文、圖片與資料集各自適用來源的授權條款。[授權全文](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)

請引用實際使用的軟體版本。分支實驗加註 commit，研究主張回引原始文獻。方法論文目前為工作稿。[軟體引用](https://github.com/u9401066/pubmed-search-mcp/blob/master/CITATION.cff) · [研究稿與評估](#/publication) · [Apache License 2.0](https://github.com/u9401066/pubmed-search-mcp/blob/master/LICENSE)
