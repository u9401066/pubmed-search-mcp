# 效能與 agent harness 第一輪（2026-12-01）

基線為 v0.12.0、commit `5842d22`。本輪依[架構審查與語言路線建議](https://claude.ai/artifact/X3fdPAu7bnTgLBZ4VAA8p1)的第 0、1 階段進行：先把量測工具放進 repo，再拿掉程式自己造成的等待；同時建立 Claude Code harness 的執行器與「工具說明量」消融臂。工具面是否收斂，等消融數據再決定。

## 1. 結論

一次冷啟動的實網 `unified_search` 從 **9.62 秒降到 2.58 秒**；同一行程中、某個來源剛被限流後的搜尋，從 **27.57 秒降到 1.59 秒**。同一 session 第 40 次搜尋的 CPU 從 0.64 秒降到 0.23 秒，與第 1 次相同。

最大的問題不是語言，也不是排程，而是兩個在測試裡看不到的錯誤：PubTator3 實體解析在正式環境從未成功過；某個來源一被限流，之後 30 秒內的每次搜尋都會卡滿 25 秒。兩者都是用真實網路量測才發現的。

## 2. 量測方法

- **離線替身**：[`scripts/perf/unified_search_latency.py`](../../scripts/perf/unified_search_latency.py) 把各來源 adapter 與 httpx transport 換成延遲固定的替身，跑真實的 server、MCP 協定、session 與 enrichment 程式碼，並記錄每個上游請求的時間軸。PubMed 只替換到 provider page，因此**不含** Bio.Entrez 的傳輸行為。
- **實網**：同一查詢（propofol vs dexmedetomidine 鎮靜與譫妄，limit 20）在雲端容器（美國）對真實 NCBI、PubTator3、OpenAlex、Semantic Scholar、Unpaywall 執行；「冷」為清空實體快取的第一次搜尋，「熱」為同一行程緊接的第二次。單次量測，未取中位數，數值會隨上游狀態浮動。台灣到 NCBI 的延遲較高，絕對值會不同。

## 3. 實網結果

| 狀態 | 冷（秒） | 熱（秒） | 這一步改了什麼 |
| --- | ---: | ---: | --- |
| `5842d22`（v0.12.0） | 9.62 | 27.57 | 基線 |
| + PubTator3 解析修正 | 9.53 | 26.61 | 實體開始真的解析出來 |
| + 冷卻期間快速失敗 | 9.58 | 2.46 | 熱搜尋不再等 25 秒 |
| + Semantic Scholar 無 key 只重試一次 | 4.99 | 2.80 | 冷搜尋少等約 5 秒 |
| + exact tier 與 PubTator3 重疊 | 2.98 | 1.93 | PubMed 從 1.53 秒提前到 0.07 秒開始 |
| + Unpaywall 每秒 20 次、5 個並行 | 2.58 | 1.59 | 補資料從約 1 秒降到約 0.5 秒 |

離線替身（上游往返 0.5 秒）：熱搜尋 3.28 → 1.86 秒，冷搜尋 5.14 → 3.23 秒；零延遲時熱搜尋 1.08 → 0.60 秒。[修改前](unified_search_latency_2026-12-01_before.json) · [修改後](unified_search_latency_2026-12-01_after.json)

## 4. 發現與修正

**PubTator3 從未成功解析實體。** 自動完成與 relations 端點回傳的是頂層 JSON 陣列，client 卻要求 `{"results": [...]}`，每次都丟出 `ProviderSchemaError`。語意擴充因此在正式環境解析出 0 個實體，卻仍在每次冷搜尋花約 1.5 秒；失敗的結果不會進快取，所以熱搜尋也照付。relations 路徑另外多了結尾斜線，會 404。單元測試用的是自己編的 `{"results": ...}` fixture，所以一直通過。現在改用 2026-12-01 錄下的真實回應，測試也改在請求邊界替換。另外，`"Multiple matches"` 的模糊結果不再被解析，避免「intensive care」變成 MeSH 概念「postintensive care syndrome」。

**限流冷卻會卡住之後的每一次搜尋。** 429 重試用盡後，來源會有 30 秒的共用冷卻（上游沒給 `Retry-After` 時）。之後的請求會在冷卻裡睡，而 deep search 每個策略的上限是 25 秒，所以 30 秒內的每次搜尋都卡滿 25 秒、這個來源卻什麼也沒拿到。現在剩餘冷卻超過 5 秒時，直接回傳同型的 429 錯誤並附 `retry_after`，不送請求；冷卻本身照舊保護上游。

**Semantic Scholar 無 key 時的重試。** 匿名額度由所有無 key 的呼叫者共用，經常耗盡；實測 4 次 429 嘗試跨 7 秒、一筆也沒拿到，卻擋住整個回應。無 key 時改為只重試一次；有 key 的額度是自己的，維持 3 次。

**PubTator3 擋在搜尋前面。** deep search 的 exact tier 是使用者原查詢在各來源的搜尋，與實體無關。現在先規劃並啟動 exact tier，實體解析在背景進行；broker 只在擴充（broadening）前、排序只在讀取實體前等待它。策略、補足決策與排序結果不變，只是等待重疊。

**Session 持久層。** 每次狀態變化都把整份 session `deepcopy` 一次作為回滾點，再用遞迴的 `asdict` 與純 Python 的縮排 JSON 編碼器寫檔。現在回滾點只複製容器本身與這次會改到的那一筆 run；寫檔改為緊湊 JSON。session 檔小約 30%，但仍隨搜尋次數線性成長（每次約 34 KB）。

**Unpaywall。** 每次搜尋最多查 10 個 DOI。原本每秒 10 次、2 個並行，實網約 1 秒，往返 0.5 秒時約 2.5 秒。Unpaywall 公告的是每日 10 萬次上限，沒有每秒或並行限制，因此改為每秒 20 次、5 個並行。

## 5. Context：`tools/list` 的組成

44 個工具共 237 KB。工具描述只有 7.4 萬字元；**input schema 才是大宗**。把所有描述（含參數描述）都拿掉後仍有 132 KB，其中 106 KB 是 schema：容錯輸入被寫成大小寫不敏感的正規式（例如 `[aA][rR][tT][iI][fF][aA][cC][tT]`）與多個 `anyOf` 分支，模型都要讀，卻用不到。要縮減 context，schema 和描述一樣是候選。哪些容錯規則能從對外 schema 移到伺服器端正規化而不改變驗證語意，需要先查清楚驗證在哪一層發生。

| 說明量 profile | `tools/list` | 描述字元數 |
| --- | ---: | ---: |
| full（現狀） | 236,797 bytes | 74,171 |
| compact（第一個段落標題前，上限 1,200 字元） | 169,302 bytes | 17,163 |
| schema（只留一行標題，移除參數描述） | 132,478 bytes | 2,524 |

## 6. Agent harness

[`scripts/benchmark_claude_code_harness.py`](../../scripts/benchmark_claude_code_harness.py) 以 headless `claude -p` 在乾淨目錄、無使用者設定下執行，答案用 E-utilities 與 iCite 即時、確定性地評分，沒有模型當裁判。消融臂由 [`scripts/benchmark_tool_profile.py`](../../scripts/benchmark_tool_profile.py) 提供，只改 agent 讀到的工具文字。

題目：T2 參考文獻核對（7 筆，2 筆年份或卷號錯、2 筆捏造，金標準取自即時 esummary）；T3 iCite 指標（即時 ±5%）；T5 PubMed 檢索式（可執行、無無效欄位或找不到的引號片語、筆數在 20–20,000、涵蓋兩篇已確認的相關試驗）。原先的 T4 全文題無法在本容器驗證：PMC 對資料中心 IP 回傳 reCAPTCHA，金標準與 agent 都會撞到同一道牆。

**Pilot（Haiku 5.5，每格 1 次，共 15 次，US$0.10）。** 所有臂、所有題目都拿滿分，沒有捏造或不存在的 PMID。天花板效應和 11-25 pilot 相同，因此只能看效率：

| 臂 | 平均工具呼叫 | 平均輸入 tokens | 平均秒數 | 成本 US$ |
| --- | ---: | ---: | ---: | ---: |
| A 原生工具 | 8.3 | 46,077 | 28.2 | 0.0332 |
| B-full | 6.3 | 85,935 | 25.6 | 0.0237 |
| B-compact | 2.7 | 52,949 | 19.1 | 0.0127 |
| B-schema | 2.7 | 53,271 | 16.2 | 0.0126 |
| C0-compact（加 skills） | 2.7 | 55,899 | 15.6 | 0.0132 |

差異幾乎都來自 T2：B-full 那一次改用 `unified_search` 逐筆搜尋（9 次呼叫），其餘臂直接用 `verify_reference_list`（1 次）。

**T2 重複 4 次（Haiku 5.5，3 個 B 臂，共 12 次，US$0.11）。** pilot 那一次的現象沒有重現：

| 臂 | 每次的工具呼叫 | 平均輸入 tokens | 平均分數 |
| --- | --- | ---: | ---: |
| B-full | 4, 4, 4, 4 | 113,368 | 1.0 |
| B-compact | 8, 4, 2, 2 | 96,560 | 1.0 |
| B-schema | 2, 2, 5, 10 | 79,200 | 1.0 |

B-full 四次行為完全一致：先 `verify_reference_list`，再用 `unified_search` 複查 2 筆。說明越少，平均 tokens 略少，但工具選擇的變異越大；B-schema 有一次退回逐筆搜尋（10 次呼叫）。12 次全部滿分，沒有接受捏造的文獻。

**解讀。** 這個題目太容易，分數分不出差別；目前只能說：在 Haiku 上，縮短說明沒有傷到正確率，平均省下 15–30% 的輸入 tokens，但行為較不穩定。說明到底能縮多少，要等題目夠難、每格重複夠多（至少 10 次）、並加入 Sonnet 與 Opus 之後才能回答。pilot 單次觀察到的「full 臂改用逐筆搜尋」是雜訊，這正是需要重複的原因。

## 7. 尚未處理

- **NCBI 傳輸。** 仍走 Bio.Entrez（urllib，每次新 TLS 連線）並由全域鎖串成一條。實測 esearch 0.25–0.36 秒，對照 httpx keep-alive 0.135 秒；從台灣差距會更大。改用 httpx 直接呼叫 E-utilities 需要自成一個變更，並在能連 NCBI 的機器上驗證速率預算。
- **CrossRef。** 本輪的查詢沒有觸發 CrossRef 補資料；其並行與速率維持不變，待查證 Crossref 目前公告的限制後再調整。
- **Session 檔線性成長。** 每次搜尋把 run envelope 與 artifact manifest 寫進 session 檔，與 artifacts 目錄的內容部分重複。CPU 已不再隨之成長，但檔案大小仍會。
- **工具收斂。** 依 2026-12-01 的決定，等消融有足夠題量後再決定。目前的題目太容易，需要以 Cochrane 回顧納入研究為金標準的較難題組。
