# 本地 MeSH 詞庫：一致性、ATM 對照與延遲（2026-12-01）

v0.13.0 起，MeSH 查詢預設由本地的 NLM MeSH 2026 副本回答（`PUBMED_MESH_RESOLVER=hybrid`）。本報告用 110 個真實的回顧題目，比較本地詞庫與 NCBI E-utilities 在同一套生產程式碼下的結果。[模式與更新方式](../../guides/INTEGRATIONS.md#local-mesh-vocabulary)

## 結論

修正一個本地誤判後，**110 個題目中 108 個的 MeSH 對應與 NCBI 完全相同**。剩下 2 個題目和另 1 個紀錄層級的差異，都是本地結果比較精確或比較完整，沒有本地出錯的情況。本地查詢中位數 **1.19 ms**，NCBI **635 ms**。本地對應中有 87.4% 與 PubMed 的自動詞彙對應（ATM）選到同一個標目。

## 方法

- **語料**：PubMed 中 2025–2026 年 Cochrane 系統性回顧的前 100 個標題（相關度排序），加上本專案 10 個測試查詢。PMID 與擷取日期存在 [corpus.json](corpus.json)，可重現。
- **本地詞庫**：NLM 2026 年描述詞與補充概念 XML（`desc2026.gz`、`supp2026.gz`，2026-08-12 版），共 355,156 筆紀錄、996,029 個詞。
- **比較**：每個題目先用 domain 的 `parse_topic` 切出詞組，再分別交給 `LocalMeshVocabulary` 與 NCBI 的 `SearchStrategyGenerator.lookup_mesh_records`，最後由同一個 `select_mappings` 決定對應。題目本身的 ESearch 回傳 PubMed ATM 的轉譯，用來對照。
- **重現**：`uv run python scripts/evaluate_mesh_vocabulary.py run --corpus docs/reports/mesh-vocabulary-2026/corpus.json --mesh-dir <安裝目錄> --output out.json`。完整結果見 [evaluation.json](evaluation.json)。

## 結果

| 指標 | 第一輪 | 修正後 |
| --- | ---: | ---: |
| 對應完全一致的題目 | 104 / 110 | **108 / 110** |
| 有紀錄層級差異的題目 | 6 | 3 |
| 本地對應數 | 351 | 350 |
| 與 ATM 同一標目 | 86.6% | 87.4% |
| 本地延遲（中位數 / p95） | 0.79 / 1.41 ms | 1.19 / 2.29 ms |
| NCBI 延遲（中位數 / p95） | 645 / 780 ms | 635 / 965 ms |

## 找到並修正的問題

**本地誤判：比對鍵撞在一起。** 第一輪中「multiple」被對到補充概念 poly(lactic acid-ethylene glycol)。原因是它有一個入口詞 `multi-PLE`，去掉連字號後的比對鍵剛好是「multiple」。NCBI 只會拿查詢詞組自己的字面變形（大小寫、連字號、單複數）去搜，所以不會找到這筆。修正後，本地除了比對鍵相等，還要求紀錄中某個詞的字面形式等於查詢詞組的某個查詢變形，也就是與 NCBI 相同的證據。代價是「low birthweight infants」不再對到「Infant, Low Birth Weight」（原詞是 Low Birth Weight），這與 NCBI 一致。

## 剩下的差異（皆非本地錯誤）

| 題目詞組 | 本地 | NCBI | 原因 |
| --- | --- | --- | --- |
| COVID-19 post-intensive care syndrome | 補充概念 COVID-19 post-intensive care syndrome | 拆成 COVID-19 + postintensive care syndrome | NCBI 只對短詞組搜補充概念名稱，找不到完全同名的長名稱 |
| Methylxanthines | 補充概念 methylxanthine | 無 | NCBI 只用原字（複數）搜補充概念名稱；PubMed ATM 同樣對到 methylxanthine |
| ketamine | Ketamine | Ketamine 與 Esketamine | Esketamine 的入口詞 `(-)-Ketamine` 去掉立體符號後與「ketamine」同鍵；本地的字面規則排除它。對應結果相同 |

## 與 PubMed ATM 不一致的 9 個對應

全部屬於兩類，都不是錯誤：

- **出版類型對上「as topic」標目**（8 個）：例如「systematic review」在本地是出版類型 Systematic Review，ATM 給的是描述詞 Systematic Reviews as Topic。兩者都是精確詞；語意擴充本來就不把出版類型當成實體。
- **「index」**（1 個）：本地是 Index，ATM 是 Abstracting and Indexing。這來自「bispectral index」的拆分，Bispectral index 在 MeSH 沒有同名詞。

另有 35 個本地對應，在 ATM 的轉譯中找不到同一個詞組：ATM 把它切成不同的詞組，或只當自由詞搜尋。最常見的是 Mortality、Morbidity、Tooth（各 3 次），以及 Risk、Blood、Adult（各 2 次），其餘 20 個各出現 1 次。

## 線上持續監測

每次 `unified_search` 都會在 JSON 的 `source_metadata.pubmed.mesh_concept_agreement` 列出：語意擴充對應到的概念、與同一次 ESearch 的 ATM 選到同一標目的數量，以及對到不同標目或 ATM 沒有對應的詞組。這不需要額外請求。`generate_search_queries` 的每個 MeSH 詞另有 `pubmed_atm`（agrees／differs／not_mapped）與 `mesh_ui`，`coverage.mesh_vocabulary` 註明由本地或 NCBI 回答。

## 限制

- 語料偏重 Cochrane 介入性回顧的標題；臨床使用者的口語查詢、縮寫與錯字較多，本評估未涵蓋。
- 只比較 2026 年度；NLM 的描述詞與補充概念以年度發布，補充概念的官方說明為每日更新，但 2026 年 8 月 12 日之後檔案未再變動。
- 一致性以標目名稱比較；新式 9 位數 MeSH UI 無法從 E-utilities UID 換算，因此 NCBI 那邊不比較 UI。
