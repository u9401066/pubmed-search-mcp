# 命令列入口：`pubmed-search`

狀態：已實作，隨 v0.20.0 發布。用法見[工具使用指南](../guides/TOOLS_USAGE_GUIDE.zh-TW.md#shell-指令-pubmed-search)。

## 為什麼要做

有 shell 的 agent 處理文獻時，習慣是「抓資料 → 存檔 → 過濾 → 只讀需要的部分」。

- **R6 紀錄：** 沒裝外掛的 Opus，141 次工具呼叫中有 129 次是 Bash。裝了外掛後，Bash 用量沒有下降（141 次）。
- **盲測基準線（2026-12-24，8 題）：** 評測者不知道工具是誰做的。本伺服器平均 65.5 分，原生 PubMed MCP 41.5 分，自己寫程式 85.6 分。8 題中有 6 題第一個選的是自己寫程式。

MCP 工具的回應一定會進入 context，所以有長度上限，也就一定會截斷。檔案沒有這個限制。寫程式的缺點則是每次都要重寫：分批、重試、XML 解析、合併引用來源、檢查撤稿。這些正是本專案已經做好的部分。

## 原則

1. **同一套服務，不寫第二份邏輯。** 指令與 MCP 工具呼叫相同的 application 層；presentation 層只負責參數與輸出格式。
2. **stdout 只有資料。** 預設是 TSV（有標題列、每筆一行、不跳脫、不截斷），`--format jsonl` 給程式使用。
3. **stderr 說明完整性。** 一行寫出實際執行的查詢、總數、取得幾筆、哪個來源失敗。
4. **不默默給部分結果。** 結果不完整時，結束碼不是 0。
5. **可以接起來。** 需要 PMID 的指令都能從 stdin 讀（`-`），也能直接讀別的指令輸出的 TSV。
6. **預設就帶安全資訊。** 每筆都有文獻類型、撤稿狀態與引用數。

## 指令

| 指令 | 用途 | 對應的 MCP 工具 |
| --- | --- | --- |
| `search QUERY` | PubMed 查詢；`--all` 取完整集合 | `unified_search` |
| `count QUERY…` | 每個查詢的筆數、解讀與漏掉的已知文獻；`--file` 讀整份檢索策略 | `analyze_search_query` |
| `fetch ID…` | 指定紀錄，可選欄位與完整摘要 | `fetch_article_details` |
| `citing` / `refs` / `similar PMID…` | 引用、參考文獻、相似文章 | `find_citing_articles` 等 |
| `shared PMID…` | 一組論文共同引用的文獻，以及彼此的引用關係 | `get_article_references` |
| `expand --included F --screened F` | 找出查詢式漏掉的研究 | `evidence_ledger` 的 `expand` |
| `fulltext ID` | 全文；`--toc`、`--section`、`--table`、`--grep` | `get_fulltext` |
| `check-refs FILE` | 書目查核，每筆一行；全部是 `OK` 或 `CORRECTED` 才算通過 | `verify_reference_list` |
| `check-quotes FILE` | 引文逐字比對 PubMed 標題與摘要，每段一行；全部是 `OK` 才算通過 | `evidence_check` |

結束碼：`0` 完成；`1` 查核發現問題；`2` 參數錯誤；`3` 結果不完整或來源失敗。

## 實作時的決定

- **超過 9,999 筆的集合**（ESearch 的上限）依 PMID 範圍分段取回，順序改為新到舊並在 stderr 說明；超過 100,000 筆則拒絕，請先縮小查詢。
- **預設頁是 50 筆**，只用於 `search` 與 `expand`；引用關係的指令預設完整。
- **`shared` 讀不到來源就失敗。** 少了任何一篇的參考文獻，共同引用的次數就是錯的，因此 iCite 或 PubMed 讀不到時不輸出部分結果。參考文獻清單一律取 iCite 與 PubMed 連結的聯集，因為 iCite 對新論文可能沒有清單或清單較短。
- **`fulltext` 同時讀 4 篇，依輸入順序逐篇輸出。** 中斷時已讀完的仍在 stdout；`-o FILE` 則在全部讀完後一次寫入。撤稿狀態查不到時算不完整（結束碼 `3`）。
- **不使用 tenant 狀態。** 指令只讀寫公開紀錄快取，與執行中的伺服器互不影響。

## 不做的

- **不做互動介面，也不做設定檔。** 沿用現有的環境變數。
- **不保存狀態。** 分工、版本與跨 session 的紀錄仍在 `evidence_ledger` 與 chronicle。
- **不取代 MCP。** 沒有 shell 的 host 仍然只有 MCP 可用。

## 怎麼判斷有沒有用

用基準線以外的新題目重做同一種盲測，選項加入這個指令。看三件事：第一選擇的比例、評分，以及抽查的事實錯誤。

**結果：** 10 題都是第一選擇，平均 90.1 分，自己寫程式 63.1 分。這只說明 agent 願意用，沒有說明成果更好；仍缺試驗註冊庫與 MeSH 查詢。詳見[報告](../reports/tool_preference_2026-12-24.md)。
