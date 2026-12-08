# Research Chronicle 的時間與空間：雙時間模型與空間索引的第一性原理

> 狀態：2026-12-04。第 1–3 節與第 5–6 節描述 0.14.0 已實作的行為；第 4 節說明為什麼本版**不**引入空間資料庫，以及什麼條件出現時才該引入。
> 0.15.0 補充：事實的交易時間（撤稿等 integrity 事實何時被本伺服器得知）記在租戶的[內部事件紀錄](INTERNAL_EVENT_LOG.md)，`load` 會標出每個事實是在修訂之前還是之後得知；B 階段支線也已實作，見[第一性原理第 12 節](RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md)。
> 上游設計：[Chronicle 第一性原理](RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md)（A 階段知識流核心與 D 階段時間誠實在本版落地）。現行工具行為以 [Chronicle 規格](RESEARCH_CHRONICLE_REFACTOR_SPEC.md) 與 [工具說明](../guides/TOOLS_USAGE_GUIDE.md) 為準。

## 結論先講

1. **一句研究史主張同時有三個時間，混在一起就會說謊。** 有效時間：論文何時發表，也就是世界上何時成立。交易時間：本伺服器何時記錄。來源斷言時間：iCite 或 PubMed 何時這樣標註。「remimazolam 截到 2019 年的主幹止於程序鎮靜」這句話，有效時間是 2019，交易時間是某次修訂的 `updated_at`，斷言時間是 iCite 該月的版本。
2. **時間要做成兩個可以獨立查詢的軸，而不是一個欄位。** `as_of_year` 切有效時間，切出來的是另一個母體，所以是**另一部編年史**；`recorded_on` 沿交易時間回讀某一刻已記錄的修訂。每份 `structure` 輸出同時帶這兩個座標。
3. **「空間」只有在距離有意義、而且查詢慢到需要索引時才值得一個空間資料庫。** 本領域有意義的空間是知識空間（參考文獻集合的距離）與轉譯三角，不是地理。在 10,000 篇的母體上限下，沒有任何查詢需要空間索引，所以本版不引入；第 4 節列出觸發條件。
4. **時間誠實不只是「切掉後來的論文」。** 截點之前的引用邊是當時就存在的事實；條目上的引用數、PubMed 今天的索引與撤稿標記則是後見之明。本版把每個欄位標上立場（當時、索引時、後見），as-of 條目的取回、截取與挑選也不再用今天的引用數或 landmark 分數。

## 1. 從零開始：一則研究史主張有幾個時間？

一篇論文的參考文獻清單在發表那天就定了，之後不會變；它被引用的次數、被 MeSH 標註的方式、是否被撤稿，則一直在變。所以「誰建立在誰之上」可以重建到任何過去時點，而「誰重要」若用今天的引用數判斷，就把結局帶回了過去（Butterfield 所說的輝格史觀）。

| 時間 | 意義 | 本版的資料來源 | 在輸出中的位置 |
|---|---|---|---|
| 有效時間（valid time） | 論文在世界上何時存在 | iCite `year`（出版年，精度為年） | `time_model.valid_time.cut_year` |
| 交易時間（transaction time） | 本伺服器何時記錄這個結論 | 修訂的 `updated_at`（只增不改） | `time_model.transaction_time.recorded_at` |
| 來源斷言時間 | 第三方何時給出這些資料 | iCite `last_modified` 的最小與最大值 | `time_model.source_assertion_time` |

每個欄位再標上**立場**（`time_model.stance`）：

- **當時（contemporaneous）**：引用邊、主路徑、key-route、根源、前沿歸屬。只要母體切在截點，這些都只用截點前就存在的事實。
- **索引時（indexing-time）**：轉譯三角座標、PubMed 出版類型（原始研究、通知）。它們反映今天的索引，不是當年的。
- **後見（hindsight）**：撤稿標記與撤稿論文的流量占比。截點當時可能還沒撤稿；它們用來警告，不用來重寫歷史。

## 2. 有效時間：`as_of_year`

**為什麼是另一部編年史。** 截在 2019 年的母體，和今天的母體是兩個不同的集合。如果讓同一個 chronicle ID 的修訂鏈一下切 2019、一下不切，修訂比對就會把「有效時間不同」誤讀成「領域改變了」。因此 `as_of_year` 用 `scope_key="as_of:{T}"` 推導出獨立 ID。對既有的 live chronicle 加上 `as_of_year` 會被拒絕；同一個 as-of chronicle 之後續建時，會沿用它記錄的截點。

**截點能還原什麼、不能還原什麼。**

| 項目 | 截點能還原？ | 處理 |
|---|---|---|
| 母體與引用邊 | 能：參考文獻清單發表後不變 | ESearch 以 `max_year=T` 取母體，再依 iCite 年份 `≤ T` 截斷 |
| 條目的取回與挑選 | 能，只要不用今天的引用數 | as-of 建置的取回順序、候選上限與輸出上限都只依 PubMed 相關度（`selection_basis="relevance"`）；landmark 分數照樣計算並顯示，但不參與挑選 |
| 條目上的引用數與 RCR | 不能：只有今天的觀測值 | 照樣顯示，但 `metadata.valid_time.observed_now_on_entries` 與摘要明講是建置時的觀測值 |
| PubMed 索引與出版類型 | 不能：只有今天的索引 | 標為索引時立場 |
| 撤稿 | 不能：只知道今天是否已撤稿 | 標為後見立場，只用於稽核警告 |
| 根源的年份 | 能 | 晚於截點的根源剔除並計數（`later_roots_dropped`），多取 `ROOT_LOOKAHEAD` 筆候選補位 |

**截掉的論文要報數。** `undated_dropped` 是沒有年份、無法放到截點前的論文。`later_dropped` 是 PubMed 日期落在截點內、iCite 年份卻在截點後的論文，多半是先上線、後印刷的同一篇。

**量測。** remimazolam 截到 2019 年：全文獻主路徑止於 31503035（門診程序鎮靜），原始研究主路徑止於 29723512（大腸鏡試驗）。截點後的 PMID 不會出現在任何輸出中。實際經由 LiteratureSearcher 建置，as-of 版本約 2.0 秒，完整版本約 3.4 秒。

## 3. 交易時間：`recorded_on`

修訂只增不改，所以 `updated_at` 就是交易時間。`read_research_chronicle(action="load", recorded_on=...)` 回傳該時刻當下最新的修訂：`updated_at ≤ recorded_on` 的最大修訂號。只給日期時，視為該日 UTC 結束。`revision` 與 `recorded_on` 不能同時給；該時刻之前還沒有任何修訂時，回傳錯誤並列出已存修訂。

兩個軸構成一個平面，每個問題對應一種操作：

| 問題 | 移動方向 | 操作 |
|---|---|---|
| 「上次之後主幹怎麼改寫？」 | 沿交易時間，同一有效時間 | `diff`：`structure.all_literature/primary_studies` 的 joined、left、kept |
| 「我們在 6 月時記錄了什麼？」 | 沿交易時間回讀 | `load` 加 `recorded_on` |
| 「2019 年時這個領域的主幹是什麼？」 | 沿有效時間 | `build` 加 `as_of_year` |
| 「領域自 2019 年後如何改寫自己的故事？」 | 跨有效時間 | `compare` live 與 as-of 兩個 ID：`main_paths.shared` 是穩定的脊椎 |

## 4. 空間：先問距離有沒有意義

空間資料庫（R 樹、GEOPOLY、PostGIS）解決的是一個具體問題：在多維空間裡，快速找出落在某個範圍內或距離最近的物件。所以要先回答兩件事：**這裡的距離代表什麼？查詢有沒有慢到需要索引？**

| 候選空間 | 距離的意義 | 在編年史中的用途 | 規模與查詢 | 需要索引？ |
|---|---|---|---|---|
| 知識空間：參考文獻集合的 Jaccard 距離 | 兩篇論文建立在多少共同的基礎上（bibliographic coupling） | 研究前沿歸屬：把最近 `FRONT_YEARS=2` 年的論文接到最相近的主路徑錨點 | 前沿數百篇 × 錨點數十個，暴力比對即可 | 否 |
| 轉譯三角：iCite human、animal、molecular/cellular | 研究在「分子 → 動物 → 人」光譜上的位置 | `translation`：逐年平均座標，看主題往臨床移動還是往機轉回流 | 每年一點的平均 | 否 |
| 雙時間平面：有效時間 × 交易時間 | 結論屬於哪個時點的世界、哪個時點的記錄 | `as_of_year` 與 `recorded_on` | 每部編年史數十個修訂，線性掃描 | 否 |
| 地理：作者機構、試驗地點 | 研究在哪裡做 | 目前沒有編年史問題需要它 | PubMed 機構欄位是自由文字，沒有地理編碼 | 不適用 |

**結論：本版不引入空間資料庫。** 本環境的 SQLite 3.53.1 已內建 RTREE 與 GEOPOLY，技術上隨時可用；但目前沒有任何答案會因為索引而改變，只會多一個儲存依賴，而且 SQLite 的這兩個模組是否編進去，要看各平台的建置。編年史儲存仍是只增不改的 JSON 修訂檔。

**觸發條件。** 出現以下任一情況，再引入索引，且優先在既有儲存旁加一個 SQLite RTREE 虛擬表，不另起服務：

1. 跨編年史查詢成為工具功能，例如「哪些編年史涵蓋 2015–2019 的有效時間、且在某段期間有記錄」，而修訂總數超過約 10⁴：以（有效時間區間，交易時間區間）建立二維 RTREE。
2. 知識空間要在母體之外做最近鄰查詢，例如十萬篇以上的嵌入或耦合向量：改用向量索引，而不是 R 樹，因為 R 樹在高維度會退化。
3. 有了經過地理編碼的試驗地點或機構資料，而且編年史要回答「研究重心如何在地理上移動」：才使用 GEOPOLY 或 R 樹。

## 5. 本版實作對照

| 設計 | 程式 | 驗收（確定性，於凍結 fixture） |
|---|---|---|
| 母體級引用 DAG：刪除逆時邊、依 (年份, PMID) 斷環 | `knowledge_flow.build_citation_graph` | 同年互引依 PubMed 紀錄順序斷環，並回報被刪的邊 |
| 精確整數 SPC 主路徑與 key-route | `search_path_counts`、`global_main_path`、`key_route_paths` | remimazolam 主幹含 Phase I、IIb 與標題為 Phase III 的試驗 |
| 原始研究主路徑依 PubMed 出版類型 | `citation_source.publication_flags` → `PublicationFlags` | 原始研究路徑上沒有任何 PubMed 次級文獻 |
| 根源與「早於母體」旗標 | `rank_roots` 加上根源明細 | ketamine 前兩名根源是 Zarate 2006 與 Berman 2000 |
| 研究前沿歸屬（知識空間） | `attach_front` | 只顯示前 8 個錨點，其餘彙總為 `other_anchors` |
| 撤稿稽核與流量占比 | `node_flow_shares`、`integrity`、稽核 `knowledge_flow` | ketamine 21557878 在兩條主路徑上，流量占比 0.27 |
| 有效時間截點 | `cut_population`、`as_of_year` | 截點後的 PMID 不出現 |
| 交易時間回讀 | `ChronicleService.load_recorded_on`、`recorded_on` | 依 `updated_at` 選出當時的修訂 |
| 跨時間比對 | `diff` 的 `structure`、`compare` 的 `main_paths` | live 與 as-of 的共同脊椎 |
| 輸出 | `output="structure"`、`knowledge_flow.json` 工件 | 同一輸入的輸出逐位元組相同；約 16–21 KB |

## 6. 自我檢討後的修正

第一版實作完成後逐項回到第一性原理檢查，發現以下不足，並在本版修正：

1. **「原始研究」不能信 iCite 的研究旗標。** 在試驗資料中，PubMed 標為回顧、信件或社論的 223 篇裡，iCite 有 205 篇標為研究論文；已撤稿的 RCT 反而被標為否。改用 PubMed 出版類型（三次 ESearch `[pt]` 過濾）決定次級文獻；只有查詢失敗時才退回 iCite 旗標，並在 `primary_basis` 與 `limits` 中寫明。
2. **勘誤與撤稿聲明不是知識。** `published erratum`、`retraction notice` 與 `expression of concern` 會引用原文，卻不承載知識流。現在先從圖中排除，再報告排除數（`notices_excluded`）。
3. **用後代數衡量撤稿影響會嚴重高估。** 早期論文的後代幾乎就是整個後期文獻。改用流量占比：通過該節點的來源到匯點路徑數，除以總路徑數。ketamine 的 21557878 是 0.27，也就是約四分之一的知識流經過它。
4. **主路徑尾端不是定論。** 主路徑必定結束在匯點，所以最新的幾篇在尾端，部分原因只是還沒有人來得及引用它們。第一版把暫定尾端定義為「沒有人引用的尾端論文」，但路徑上每一篇都被下一篇引用，結果永遠只剩最後一篇，這個定義等於沒有資訊。改為：落在引用窗口內（最後 `FRONT_YEARS` 年）的尾端論文，兩條主路徑各自標出（`provisional_tail`）。
5. **雙時間只做了一半。** 有有效時間截點，卻不能讀「某日當時記錄了什麼」。`load` 加上 `recorded_on`。
6. **as-of 條目用今天的引用數排序，把後見之明帶回了過去。** 現在改用 PubMed 相關度排序，並在 `metadata.valid_time` 與摘要中說明，哪些值仍是今天的觀測。
7. **結構和條目是兩張皮。** `structure` 的 `papers` 現在帶有對應條目的 `entry_id`；`entry_coverage` 也報告每條主路徑有多少論文已是編年史條目。
8. **live 與 as-of 無法並排。** `compare` 新增 `main_paths`，同時列出兩個時點的主路徑，以及它們共同的脊椎。
9. **as-of 的根源可能晚於截點。** 根源只在母體外，年份要另查；晚於截點者剔除並計數，並多取候選補位。

PR 審查又找出四個問題，同樣修正：

10. **只關掉引用排序不夠。** `sort_by_citations=False` 只改變取回順序；候選上限仍依 landmark 分數（含 RCR、百分位與引用速度），輸出上限也以分數與引用數排序。今天的引用仍會決定歷史重建留下哪些條目。改為 `selection_basis="relevance"`：兩個上限都只依 PubMed 相關度。迴歸測試確認，改變今天的引用指標不會改變 as-of 的挑選結果。
11. **類型查詢可能沒有照寫的執行。** ESearch 把無法辨識的詞當成資料回報，而不是錯誤。實測發現 `"retraction of publication"[pt]` 已不是 PubMed 的出版類型（NLM 改稱 Retraction Notice），被靜默丟棄。若整組條件被丟棄，`(主題) AND (類型)` 會退化成整個主題，把所有論文都標成撤稿或次級文獻。現在只要診斷訊息點名我們的類型詞或 `pt` 欄位，就視為查詢失敗，改走既有的退回路徑。主題本身的詞造成的診斷不在此列，因為母體查詢帶著同樣的診斷。同一次實測也發現，明確 PMID 模式的 `[uid]` 會被本 repo 的查詢驗證器拒絕，每次都靜默退回；已改用 `[pmid]`，450 篇的實測結果與 fixture 完全一致。
12. **「無法查核」不能只寫在 `limits`。** 出版類型讀不到時，稽核現在會警告，預設摘要就看得到撤稿未查核。
13. **「query 之外」要對照完整母體。** 根源原本只排除有 iCite 資料的論文，因此 query 取回、但 iCite 沒有資料的論文，以及母體內的勘誤，都可能被誤列為「query 漏掉的根源」。現在以 ESearch 取回的完整 PMID 集合（含截點外與通知）判斷。

## 7. 延後的事

| 項目 | 為什麼延後 | 重新考慮的條件 |
|---|---|---|
| B 階段支線（Leiden 社群，以 MeSH 命名） | 0.15.0 已實作：確定性 Louvain 加連通分量切分，附凝聚度 lift 與接點；命名交給 agent | — |
| 原始引用圖工件 | 目前輸出只保留主路徑周圍的論文，以維持精簡 | agent 需要自行重算，或要外部視覺化 |
| 日精度有效時間 | iCite 只有年份；PubMed 的 EDAT 與 PDAT 要另外抓 | 同年內的先後成為問題的核心，例如誰先發表 |
| CD 指數（突破性） | 需要被引端的二階鄰居，請求量會倍增 | 公共紀錄快取能存下 `cited_by` |
| 空間索引 | 見第 4 節 | 見第 4 節的觸發條件 |

## 參考文獻

- Snodgrass RT. *Developing Time-Oriented Database Applications in SQL*. Morgan Kaufmann; 1999.（有效時間與交易時間）
- Jensen CS, Dyreson CE, et al. The consensus glossary of temporal database concepts. In: *Temporal Databases: Research and Practice*. Springer LNCS 1399; 1998.
- Guttman A. R-trees: a dynamic index structure for spatial searching. *Proceedings of ACM SIGMOD* 1984:47–57.
- Beckmann N, Kriegel HP, Schneider R, Seeger B. The R*-tree: an efficient and robust access method for points and rectangles. *Proceedings of ACM SIGMOD* 1990:322–331.
- Batagelj V. Efficient algorithms for citation network analysis. arXiv:cs/0309023, 2003.
- Kessler MM. Bibliographic coupling between scientific papers. *American Documentation* 1963;14:10–25.
- Weber GM. Identifying translational science within the triangle of biomedicine. *Journal of Translational Medicine* 2013;11:126.
- Butterfield H. *The Whig Interpretation of History*. 1931.
