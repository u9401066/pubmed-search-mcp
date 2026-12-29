---
name: pubmed-systematic-search
description: "Every matching record with a reproducible MeSH/Boolean strategy: 系統性搜尋, 完整搜尋, 文獻回顧, 同義詞, systematic or comprehensive search."
---

# 系統性回顧種子搜尋

有 shell 時，用指令取得完整集合、比對、存檔，不必自己寫 E-utilities 腳本。與 MCP 工具同一套服務，每筆一行、不截斷；`--all` 也能取回超過 ESearch 9,999 筆上限的集合；結果不完整時結束碼是 3（已安裝套件時省略 `uvx -q --from pubmed-search-mcp@0.27.0`）：

```bash
# 詞的 MeSH 標題、同義詞與上下位標題；只有部分相符時列出候選
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search mesh 'Clostridioides difficile Infections' 'heart attack'
# 每一行：筆數、PubMed 沒有採用的詞、漏掉的已知文獻，以及最少要哪幾行才能全部找到（檔案每行 `名稱: 查詢`，可用 #名稱 引用）；--compare 列出兩行的交集與各自獨有的筆數
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search count --file strategy.txt --seeds known.txt --compare mesh words
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search search "$QUERY" --all -o hits.tsv
# 納入與已讀清單進，查詢式漏掉的候選出
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search expand --included included.tsv --screened hits.tsv -o more.tsv
# 已註冊的試驗與各自的論文：link 是連結來源，role 是論文自述的角色（mentioned 只在利益衝突等處提到，多半是別的研究）；不指定主要結果；背景文獻要加 --background
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search trials --condition depression --intervention psilocybin --allocation randomized --all --papers -o trials.tsv
# 已有註冊號（檔案每行一個）：各自的 PubMed 論文；--outcomes 或 --adverse 改列已公布的結果或不良事件
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search trials nct.txt --papers
```

需要 PRISMA-S 紀錄、篩選紀錄或多人分工時，仍用 pipeline 與 `evidence_ledger`：指令不保存狀態。

## 描述
這個 workflow 用來建立可重現、可稽核的系統性回顧搜尋種子，而不是宣稱已找完所有文獻。核心做法是先用 `generate_search_queries` 取得 MeSH、同義詞與建議查詢，再由 Agent 或使用者組裝 Boolean 查詢。要找出 PubMed 中**所有**符合查詢的紀錄時，用 `retrieval: exhaustive` 的 saved pipeline 取得完整集合（見下節）；`unified_search(options="systematic")` 只對 OpenAlex／Semantic Scholar 做有界檢索，不含 PubMed。

> `systematic` 是 bounded retrieval primitive：公開介面每個來源最多取回 100 筆，適合 review seed 與可重現的 coverage expansion，不代表 exhaustive systematic-review coverage。正式回顧仍需保存完整策略、逐來源檢索日期、後續分頁/補充來源與篩選紀錄。

## 觸發條件
- 「系統性搜尋」
- 「完整搜尋」
- 「文獻回顧」
- 「comprehensive search」
- 「systematic review」
- 提到 MeSH、同義詞擴展、搜尋策略

---

## 正確工作流程

```text
generate_search_queries
→ 整理 MeSH / 同義詞 / suggested_queries
→ 手動或由 Agent 組 Boolean 查詢
→ analyze_search_query
→ PubMed 完整集合：unified_search(..., sources="pubmed", options="all") → 逐頁讀取 → pipeline_screening 篩選
→ 補充來源：unified_search(sources="openalex,semantic_scholar", options="systematic")
→ prepare_export / pipeline_screening
→ 交付前：evidence_check(items=[...], expected_pmids=<納入集合>)
```

## 要找出所有符合條件的研究（PubMed 完整集合）

`unified_search` 每次最多回傳 100 筆，且依相關度排序；PubMed 命中 455 筆時，排在第 100 名之後的納入研究（常見是較舊或非英文的報告）不會出現在回應裡。不要把這 100 筆當成全部。

要找出所有符合條件的研究時，一個呼叫就取得 PubMed 的完整集合：

```python
unified_search(query=query, sources="pubmed", filters="year:-2014", options="all")
```

它會以 E-utilities History Server 取回全部 PMID（上限 10,000 筆，超過時拒絕而非截斷：先收窄查詢），存成 pipeline（同一查詢與年份範圍名稱固定，附 PRISMA-S 紀錄），先回傳整個集合的摘要（各文獻類型筆數、已撤稿 PMID、引用最多的紀錄），再列第一頁 100 筆一行紀錄（附文獻類型、完整性、引用數），以及：

- `next_page`：下一頁的 `get_pipeline_history(..., view="records", offset=100)`，重複到 `next_offset` 是 `null`。
- 只要 PMID：`options="pmids"` 一次給完整個集合。
- `screen`：`pipeline_screening` 的待篩佇列（附摘要，每頁 15 筆），用 `action: "record"` 寫回決定；每一筆都有決定，交付的清單才可能完整。

一般排序搜尋若 `limit` ≥ 20 而 PubMed 命中數多於回傳數，JSON 的 `completeness.full_set.calls` 與 Markdown 第一行 **Not the complete set** 都會給出這個呼叫。

## 交付前檢查

交付證據表或納入清單前，呼叫 `evidence_check`：每筆給 `pmid`，有引文時附逐字 `quote`（出自摘要），有人數等數字時附 `number`；把篩選後的納入集合放進 `expected_pmids`。它會指出不存在的 PMID、非逐字引文、不在引文中的數字、已撤稿紀錄、遺漏、集合外與重複的紀錄。修正後再交付；`passed: true` 才代表這些機械檢查都通過，不代表研究支持你的結論。

> 目前沒有公開的獨立合併工具工作流。每一次 `unified_search` 本身就會做多來源整合與去重；如果你跑多輪策略，做法應該是比較各輪結果、調整查詢，或把流程保存成 pipeline，而不是依賴舊版 merge 思路。

---

## Step 1: 取得搜尋素材

同儕要離線審閱時，將同一次預查的 `plan.json` 與 `drop-*.json` 存在同一個目錄。在本技能目錄執行 `python scripts/render_comparison.py path/to/plan.json`。用 `--choice keep` 或指定要移除的 block ID，並以 `--reason` 留下理由，即可輸出含選定搜尋式的 Markdown 表。表中保留缺件、警告和差集樣本 PMID。

把策略的每個概念放進 `analyze_search_query(comparison={"blocks":{"B":"Speech Perception[mh]","C":"Speech Intelligibility[mh]"},"seed_pmids":["…"]})`。每個 block 以 AND 相連；固定條件可另放 `query`。回應列出每個 block 的筆數、累計筆數、移除後增加的筆數與樣本 PMID，以及漏掉哪些已知文獻、是哪個 block 漏掉的。先處理漏掉的已知文獻，再看新增筆數。`status` 為 `partial` 時重送同一個呼叫。完整工具組會附 `read_with`，可用 `read_session` 讀取 `plan.json` 與 `drop-B.json`。將選定的式子保存於 pipeline。若連接舊版 server，先檢查工具 schema 是否提供 `comparison`。

```python
generate_search_queries(
    topic="remimazolam ICU sedation",
    strategy="comprehensive"
)
```

### `strategy` 選項

- `comprehensive`: 預設，適合完整展開查詢素材；不代表結果已窮盡
- `focused`: 收斂到較高證據等級
- `exploratory`: 放寬，找更多變體與同義詞

### 你真正要用的欄位

- `mesh_terms`: 已確認的 MeSH 對應。只有主題片語（忽略大小寫、連字號間距與簡單複數）等於該紀錄的 preferred term 或 entry term 才會列入；`matched_on`/`matched_term` 是比對證據，`pubmed_atm` 表示 PubMed 自動詞彙對應是否一致
- `coverage.mesh_vocabulary`: 由誰回答 MeSH（`source` 為 `local` 時是本地 NLM MeSH 副本與其 `production_year`，`ncbi` 時是 E-utilities）；每個 `mesh_terms` 另有 `mesh_ui`（例如 `D003693`），跨來源比對請用它而非 `mesh_id`。保存策略時一併記下 MeSH 年度
- `mesh_candidates`: 未確認的連結與 `reason`（`pubmed_atm_only`、`ambiguous_exact_term`、`co_occurrence`）；採用前先人工確認，不要直接當成 `[MeSH Terms]`
- `co_occurrence` 候選：MeSH 沒有任何紀錄以該片語為 preferred/entry term 時（例如 "post-anesthesia care unit"），伺服器會在 title/abstract 使用該片語的 MEDLINE 紀錄樣本中統計 MeSH，排除 check tags（Humans、Male、Adult…）與研究設計標目後提名候選，再以 PubMed 計數精確算出 `recall`（證據紀錄中有該標目的比例）與 `precision`（該標目紀錄中使用該片語的比例），依 F1（`score`）排序。每筆附 `search_clause`、`share`、`background_count`、`joint_count`、`recall`、`precision` 與 `evidence`（查詢式、排序、檢索日期、樣本數）。這些是相關概念而非同義詞：要用時寫成 `(片語[tiab] OR "候選"[MeSH Terms])`，不要只換成候選標目。最多處理 2 個未對應片語，NCBI 請求數見 `coverage.mesh_cooccurrence`
- `unmapped_phrases`: 沒有確認 MeSH 的主題片語，用 `[Title/Abstract]` 自由詞涵蓋
- `all_synonyms`: 已確認對應的同義詞，可直接組 OR 群組
- `suggested_queries`: 當作參考，不是最後答案
- `pubmed_translation`: 檢查 PubMed 實際如何理解查詢

---

## Step 2: 組裝 Boolean 查詢

### 範例：從素材組出跨來源可執行查詢

```python
query = '''
("intensive care" OR ICU OR "critical care")
AND
(remimazolam OR "CNS 7056" OR "ONO 2745")
AND
(sedation OR "procedural sedation")
'''
```

### 兩個原則

1. 主概念之間通常用 `AND`
2. 同義詞與別名通常用 `OR`

PubMed 的 `[Title/Abstract]`、`[MeSH Terms]` 等 field tags 不是 provider-neutral 語法。含這些 tags 的查詢只送 `sources="pubmed"` 並使用預設 keyword mode；跨來源 systematic leg 使用上面的無欄位標籤 Boolean 查詢，讓各 provider adapter 依自身契約編譯。

---

## Step 3: 執行前先分析

```python
analyze_search_query(query=query)
```

這一步用來確認：

- 查詢是否太寬或太窄
- PubMed translation 是否符合預期
- 有沒有拼字或概念錯置

PubMed 無法解析的子句會出現在 `unified_search` 的 `source_metadata.pubmed.warnings`（例如 `PubMed did not find quoted phrase "Post-Anesthesia Care Units"[Mesh]`）。該子句不會比對到任何紀錄，若用 `AND` 連接會讓整個策略變成 0 筆。

`unified_search` 遇到這種 MeSH 子句會自動校正：以校正後查詢重跑 PubMed exact tier，並在 `mesh_correction`（Markdown 的 **MeSH correction** 行）揭露 NCBI 原因、替換內容、tier（`exact` 精確 MeSH 詞／`co_occurrence` 原詞 OR 相關標目／`text_words` 純自由詞）、證據、信心與前後命中數；`broadening.mechanisms` 第一項會是 `mesh_correction`。把這件事告訴使用者，並把 `corrected_query` 而不是原式寫進保存的策略。`co_occurrence` 加入的是相關標目而非同義詞，若不適合，改用 `mesh_terms` 已確認的標目或只保留自由詞。要保留原式請用 `options="no_mesh_correction"`（`no_relax` 只關閉 broadening，不關閉校正）。

---

## Step 4: 執行搜尋

```python
unified_search(
    query=query,
    sources="openalex,semantic_scholar",
    options="systematic",
    limit=100,
    ranking="quality",
    filters="year:2020-2025",
    output_format="json"
)
```

`options="systematic"` 會關閉 deep expansion 與自動放寬，並在 I/O 前拒絕不支援此模式的 explicit source。現在的 bounded systematic sources 只有 OpenAlex 與 Semantic Scholar；PubMed 的完整集合請用上節的 `options="all"`（對 PubMed 下 `options="systematic"` 的錯誤訊息也會附上這個呼叫）。Europe PMC、CORE、Scopus、Web of Science 與 preprint adapters 目前是 keyword-only，若要納入需另跑並標記為 supplemental search。

### 常用調整方式

- 想補最新未同行評審研究：另跑 `options="preprints"` 的 keyword search，並標成補充來源
- 想做快速探索：另跑 `options="shallow"`，不要把它標成 systematic run
- systematic mode 已停用自動放寬；不要用放寬後的結果冒充原始策略命中
- 重視新近性：`ranking="recency"`
- 重視證據品質：`ranking="quality"`

---

## 端到端範例

### 情境：建立 remimazolam ICU sedation 的 bounded review seed

```python
# Step 1: 取得 MeSH 與同義詞素材
materials = generate_search_queries(
    topic="remimazolam ICU sedation",
    strategy="comprehensive"
)

# Step 2: 組裝查詢
query = '''
("intensive care" OR ICU OR "critical care")
AND
(remimazolam OR "CNS 7056" OR "ONO 2745")
AND
(sedation OR "procedural sedation")
'''

# Step 3: 先分析
analyze_search_query(query=query)

# Step 4: 再執行
unified_search(
    query=query,
    sources="openalex,semantic_scholar",
    options="systematic",
    limit=100,
    ranking="quality",
    filters="year:2020-2025",
    output_format="json"
)
```

### PubMed-only fielded leg

如果 protocol 需要 PubMed 欄位限定，另建一個只送 PubMed 的 leg，不要把同一字串傳給其他 provider：

```python
pubmed_fielded_query = '''
("intensive care"[Title/Abstract] OR ICU[Title/Abstract])
AND
(remimazolam[Title/Abstract] OR "CNS 7056"[Title/Abstract])
AND
(sedation[Title/Abstract] OR "procedural sedation"[Title/Abstract])
'''

unified_search(
    query=pubmed_fielded_query,
    sources="pubmed",
    limit=100,
    filters="year:2020-2025",
    output_format="json"
)
```

---

## 如果結果太少或太多

### 結果太少

- 把 `strategy` 改成 `exploratory`
- 移除部分限制條件
- 減少 `AND`、增加同義詞 `OR`
- 移除 `clinical_query` 或過窄的年齡/性別限制

### 結果太多

- 把 `strategy` 改成 `focused`
- 增加主題限定詞
- 加上 `filters="year:...,clinical_query:..."`
- systematic leg 只用 OpenAlex / Semantic Scholar；若使用 PubMed field tags，則另跑 `sources="pubmed"` 的 keyword leg

---

## 篩選完之後：找回查詢式漏掉的研究

納入的研究會指向漏掉的研究。把納入清單匯入 `evidence_ledger`，再用 `expand` 沿引用與相似文章找候選；步驟見 `pubmed-evidence-ledger` 技能。以這種方式找到的研究，在 PRISMA 流程圖中列為「其他方法」。

---

## 可重複使用時

當搜尋策略已經穩定，不要每次重組：

```python
save_pipeline(name="icu_sedation_review", config="...")
```

之後可以：

```python
unified_search(pipeline="saved:icu_sedation_review")
```
