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
| 正式版 v0.20.0 | 在 client 設定 stdio 指令 `uvx`、引數 `pubmed-search-mcp@0.20.0`，並用 `NCBI_EMAIL` 設定學術聯絡信箱。stdio 指令預設提供 14 個核心研究工具；設定 `PUBMED_TOOL_PROFILE=full` 可使用全部 **46 個 MCP 工具**，包含持久研究工作區與 `register_fulltext`。第一次啟動會在背景下載 NLM 的 MeSH（約 65 MB），供本地 MeSH 查詢使用。 |
| 開發工作區 | 在 checkout 執行下方指令，以安裝可測試本機變更的 plugin。 |

```sh
uv run --frozen python scripts/build_agent_plugin.py --dev-output build/pubmed-research-plugin
```

在 agent 的 plugin 安裝介面選擇產生的目錄，並保留原始 checkout。這個 launcher 會執行分支程式碼。倉庫內 `plugins/pubmed-search/` 的固定版本 launcher 會執行正式版。[各 client 安裝與設定](#/troubleshooting)

四個回顧主題的盲測記錄了 agent 看過 MeSH 預查後的選擇、找回的已知納入篇目與新增待篩筆數。[方法與逐題結果](#/mesh-preflight)

## v0.20.0 更新

v0.20.0 為「也會自己寫程式」的 agent 而做。八位評測者在不知道工具是誰做的情況下，用本伺服器、原生 PubMed 連接器和自己寫的程式完成真實的文獻任務，指出本伺服器 56 個問題。這一版處理了其中大部分。

用 10 個新題目重測時，10 位評測者全部先選新的 shell 指令，平均 90 分；自己寫程式 63 分，本伺服器的 MCP 工具 75 分，原生連接器 33 分。這量的是偏好，不代表研究成果更好。[報告](reports/tool_preference_2026-12-24.md)

- **新增 shell 指令 `pubmed-search`**：與 MCP 工具同一套服務，每筆一行，附研究類型、撤稿狀態與引用數，不截斷；結果不完整時有獨立的結束碼。見[在 shell 中使用](#在-shell-中使用)。
- **完整集合先講重點**：`options="all"` 開頭就列出各類文獻的篇數、撤稿論文與引用最多的紀錄。
- **整篇全文**：`get_fulltext` 會回傳一般長度文章的摘要、內文與所有表格；放不下的部分列在最前面，並附上取得它的呼叫。
- **引用關係一目了然**：引用、參考文獻與相似文章每篇一行並附總數；`get_article_references` 可列出一整組論文共同引用的文獻。
- **找回搜尋漏掉的研究**：`evidence_ledger` 的 `expand` 從已納入的研究排出候選。在 40 個回顧的重播中優於放寬查詢式，但對有 shell 的 Opus 沒有量到幫助。[報告](reports/recall_completion_2026-12-23.md)
- **不相容變更**：stdio 指令預設提供 14 個核心工具，設定 `PUBMED_TOOL_PROFILE=full` 可使用全部 46 個；部分回應的格式也改變，見 [CHANGELOG](https://github.com/u9401066/pubmed-search-mcp/blob/master/CHANGELOG.md)。

v0.19.1 修正伺服器讀取各資料來源的方式。這次把每個解析程式和來源的即時回應逐一對照，確認 114 個問題，其中許多是來源改了格式，測試卻仍用舊樣本。最可能影響你結果的是：

- **本機 MeSH**：NLM 搬移 2026 年檔案後，新安裝無法下載詞彙；現已恢復。
- **重複文章**：多個來源回傳的同一篇論文會正確合併，書目以 PubMed 的紀錄為準。
- **匯出**：官方 RIS 與 MEDLINE 匯出恢復正常，PubMed 書籍會以書籍類型匯出。
- **全文**：直接放在章節下的表格與清單不再遺漏，合併儲存格會對到正確的欄位標題。
- **ClinVar**：臨床意義、審查狀態與相關疾病不再是空白。
- **預印本**：medRxiv 與 bioRxiv 改用關鍵字檢索，不再只看最近一頁。
- **Unpaywall** 需要真實的聯絡信箱，沒設定時會明確提示。

用舊版匯出或合併過的紀錄，建議重做一次。另有每週執行的 workflow 檢查各來源的即時格式。

v0.19.0 新增篩選停止規則與 R5 量測：

- **知道何時可以停止篩選**：`evidence_ledger` 依優先序給的批次，現在附 `stopping` 區塊，包含篩選文獻中的兩條規則：增益曲線預算法，以及連續排除 100 筆。在 12 個 CLEF TAR 回顧（64–5,220 筆）上重播，在第一條規則成立時停止，平均只篩 38%（1,600 筆以上的主題為 18%），最終納入研究至少保留 98%。停不停仍由審查團隊決定：伺服器不會替你排除紀錄或關閉 ledger，未篩的紀錄會列出來。[報告](reports/beyond_context_r5_2026-12-18.md)
- **每批少一次呼叫**：`record(next_limit=...)` 在同一個回應裡帶回下一批；`seed` 也接受貼上的 PMID 文字。
- **R5：放不進一個 context 的題目**：從 2,074 筆候選中篩出 15 篇最終納入研究。照指引用 ledger 篩選，F2 0.651、召回率 0.91；Opus 單獨作業為 0.536 與 0.82。時間由 14 分鐘降到 5 分鐘，成本是 2.6 倍。停止規則沒有讓任何納入研究漏掉，漏掉的都是 agent 讀過後排除的。沒有提示時，Opus 選擇用 `fetch_article_details` 只看標題篩，沒有用 ledger，這是下一個要修的地方。
- **工具說明以任務開頭**：chronicle 與 ledger 的說明改寫後，沒有提示的研究史題目 5 次都主動建了編年史（之前 0 次），每次 8 次呼叫、60 秒，單獨作業是 21 次、166 秒，分數相同。
- **結構審查的修正**：共用資料目錄的多個行程不再互相覆蓋 session 更新，也不會提早中斷彼此的搜尋；拒絕的理由會原文交給 agent；引用、探索與 pipeline 的回應都控制在預算內；來源無法套用的篩選條件會揭露；舊的 pipeline 搜尋路徑已移除。

v0.18.0 新增種子地圖與研究缺口候選：

- **從你已經知道的論文開始畫研究地圖**：`build_research_chronicle(seed_pmids=[...])` 接受 1–20 篇論文，依共被引、共用參考文獻與直接引用（iCite）加入最相關的論文，再對這個鄰域計算主路徑、研究線與前緣。一篇 remimazolam 試驗在一秒內擴展出 1,814 篇相關論文；兩篇種子的建構花 6.9 秒。[設計](design/RESEARCH_GAPS.md)
- **研究缺口候選，附算出它的計數**：每個編年史結構新增 `gaps` 段落：用詞相同卻很少互相引用的研究線、原始研究降到先前速度四分之一以下卻仍被引用的研究線，以及從近期回顧摘要逐字引用的缺口句子。伺服器提出候選，由 agent 判斷與命名。`check` 新增 `never_cocited` 與 `no_study_before`；`evidence_ledger` 的 gap 格子分開回顧與原始研究，「只有回顧、沒有試驗」的格子一眼可見。
- **先量測、再建議（R4）**：把七個主題重建成 2015 與 2018 年的樣子，追蹤七年。17 對「斷開」的研究線中有 15 對之後被一起引用，多數在一年內；同樣沒有往來、但用詞不相似的線對只有一半。這代表領域即將匯合的地方，不代表沒人填的洞。停滯的研究線在這些成長中的領域都沒有出現，標為未驗證。[報告](reports/research_gaps_r4_2026-12-09.md)
- **修正**：harness 只在執行 S11 時才下載 S11 資料；guided 組必須明確指定，並在任何付費執行前檢查；有設定決策模型時，學習器棄權的篩選改問模型。

v0.17.0 新增本機決策者與 R3 量測：

- **篩選順序從你們自己的判定學來**：`evidence_ledger` 的 `next_batch` 不需要任何外部服務，就會把可能納入的紀錄排在前面：agent 記下第一筆納入與第一筆排除之前，依和 ledger 問題的字詞重疊排序；之後改由用這些判定重新訓練的分類器排序。在七個 CLEF TAR 回顧上重播，找到 95% 納入研究所需的篩選量少了約三分之二（WSS@95 0.647；依加入順序為 −0.002）。不排除任何紀錄；`PUBMED_SCREENING_DECIDERS=off` 可恢復加入順序。[報告](reports/local_deciders_and_r3_2026-12-09.md)
- **編年史補上更多研究設計，標 `[learned]`**：用主題本身已有 PubMed 標引的紀錄訓練分類器，替標引與文字樣式都判斷不了的論文命名設計，而且只在有把握時才命名（隱藏出版類型的已標引論文上 96% 正確）。`pubmed://decisions/policies` 列出每個決策點由哪些決策者、依什麼順序作答。
- **R3：這個伺服器有沒有讓 Opus 更強？** 在研究史與 348 筆篩選兩題上，Opus 單獨作業已達 0.75–0.97，加上伺服器沒有提高正確率。用 chronicle 與 `check` 查核時，研究史裡錯誤的「誰承襲誰」由每次 6.4 條降到 0，時間由 166 秒降到 46 秒；但沒有提示時，Opus 不會自己選用 chronicle 或 ledger。編年史的回應現在放得進 host 的 inline 上限（remimazolam 的結構由 74,977 字元降到 34,513 字元）。

v0.16.0 新增每次搜尋的決策表、一份來源目錄，以及先量測再決定預設的選用決策模型：

- **看得到、也改得動搜尋的每個選擇**：`unified_search(dry_run=true)` 不搜尋，只回傳計畫：來源、策略，以及一張決策表，列出每個選擇（來源、年份、放寬、排序……）、由誰決定、改變它的參數。一般搜尋也會把同一張表存進 journal 與 artifact。[設計](design/QUERY_BROKER_AND_DECISIONS.md)
- **一份來源目錄**：pipeline 的搜尋步驟改呼叫 `unified_search` 的同一組來源 runner；`sources="pubmed,library"` 會在 PubMed 之外一併搜尋你以 `register_fulltext` 登錄的全文，依 PMID／DOI 合併。
- **選用的決策模型，先量測再決定預設**：本機的 laya-serve 可以替 `evidence_ledger` 的篩選工作排序（只排序、不排除）。在七個 CLEF TAR 回顧上，它減少的篩選量（找到 95% 納入研究前）和只用回顧標題做 BM25 相當（WSS@95 0.339 對 0.332；不排序為 −0.002）；從 agent 自己的判定學習可達 0.673。替 PubMed 標引與文字樣式都判斷不了的論文命名研究設計，即使只採用信心 ≥ 0.9 的答案也只有 63% 正確，所以這個決策點需明確啟用。模型預設關閉。[檢測報告](reports/decision_model_difference_2026-12-09.md)

v0.15.0 新增引用社群研究線（`branches`）、歷史主張的 `check`，以及讓編年史與 evidence ledger 交換撤稿事實的租戶事件紀錄。[第一性原理第 12 節](design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md) · [內部事件紀錄](design/INTERNAL_EVENT_LOG.md)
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

## 在 shell 中使用

套件同時安裝 `pubmed-search` 指令，給習慣自己存檔、過濾與合併資料的 agent 與使用者。它呼叫與 MCP 工具相同的服務，每筆一行、不截斷；結果不完整時結束碼為 3。

```bash
uvx --from pubmed-search-mcp pubmed-search search 'remimazolam AND delirium' --all --type rct,meta -o hits.tsv
cut -f1 hits.tsv | uvx --from pubmed-search-mcp pubmed-search fetch - --fields pmid,title,abstract --format jsonl
```

其他指令：`count`、`citing`、`refs`、`similar`、`shared`、`expand`、`fulltext`、`check-refs`、`check-quotes`。[指令說明](#/tools-usage-guide-zh#shell-%E6%8C%87%E4%BB%A4-pubmed-search)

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
