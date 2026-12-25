---
name: pubmed-quick-search
description: "Find papers on a topic in PubMed and other sources: 搜尋, 找論文, 文獻搜尋, search papers, find articles."
---

# 快速文獻搜尋

有 shell，而且要存檔、過濾或讀整批結果時，不必自己寫 E-utilities 腳本（已安裝套件時直接用 `pubmed-search`）：

```bash
uvx -q --from pubmed-search-mcp@0.22.0 pubmed-search search 'remimazolam[tiab] AND delirium[tiab]' --all --type rct,meta -o hits.tsv
cut -f1 hits.tsv | uvx -q --from pubmed-search-mcp@0.22.0 pubmed-search fetch - --fields pmid,title,abstract --format jsonl
```

每筆一行，附研究類型、撤稿狀態與引用數，不截斷。`search` 只查 PubMed，照原樣執行查詢，沒有結果時指出是哪個部分；`--file` 一次執行多個查詢，`--grep` 只留文字相符的紀錄。`rct|protocol?` 是 PubMed 標為試驗、內容自述為計畫書的紀錄。`trials` 查 ClinicalTrials.gov，`mesh` 查詞的 MeSH 標題。要跨來源、或只想看前幾篇時，用 `unified_search`。

## 描述
用 unified_search 做第一輪文獻探索。它會自動分析查詢、選擇來源、合併去重，適合快速確認某個主題是否有研究、有哪些代表性文章，以及是否值得進一步做系統性搜尋。

## 觸發條件
- 「幫我找...的論文」
- 「有沒有關於...的文章」
- 「先快速搜尋一下...」
- 「search papers about...」
- 「find articles on...」

---

## 核心工具

```python
unified_search(
    query="remimazolam ICU sedation",
    limit=10,
    ranking="balanced",
    output_format="markdown"
)
```

### 參數重點

- `query`: 自然語言、Boolean 查詢、或包含 ICD 代碼的查詢都可以
- `limit`: 每個來源最多取回幾篇
- `sources`: 可指定 `pubmed,openalex,semantic_scholar,europe_pmc,crossref`
- `ranking`: `balanced`, `impact`, `recency`, `quality`
- `filters`: 以逗號分隔的篩選條件
- `options`: 額外旗標，例如預印本、是否深搜等

> 快速搜尋時，優先使用自然語言 + `filters`。只有在需要精細組裝查詢時，才切到系統性搜尋 skill。

---

## 最常用範例

### 1. 一般主題搜尋

```python
unified_search(query="remimazolam ICU sedation", limit=10)
```

### 2. 最近幾年的臨床研究

```python
unified_search(
    query="diabetes treatment",
    limit=20,
    ranking="quality",
    filters="year:2020-2025,species:humans,clinical_query:therapy"
)
```

### 3. 看最新研究

```python
unified_search(
    query="lung cancer liquid biopsy",
    limit=15,
    ranking="recency"
)
```

### 4. 看高影響力文獻

```python
unified_search(
    query="CAR-T therapy lymphoma",
    limit=15,
    ranking="impact"
)
```

### 5. 限定來源

```python
unified_search(
    query="CRISPR gene therapy",
    sources="pubmed,openalex,europe_pmc",
    limit=20
)
```

### 6. 納入預印本

```python
unified_search(
    query="COVID-19 vaccine efficacy",
    limit=20,
    options="preprints"
)
```

---

## `filters` 速查

```python
filters="year:2020-2025,age_group:aged,sex:female,species:humans,language:english,clinical_query:therapy"
```

### 可用欄位

- `year`: `2020-2025`, `2020-`, `-2025`, `2024`
- `age_group`: `newborn`, `infant`, `preschool`, `child`, `adolescent`, `young_adult`, `adult`, `middle_aged`, `aged`, `aged_80`
- `sex`: `male`, `female`
- `species`: `humans`, `animals`
- `language`: `english`, `chinese` 等
- `clinical_query`: `therapy`, `therapy_narrow`, `diagnosis`, `diagnosis_narrow`, `prognosis`, `etiology` 等

---

## `options` 速查

```python
options="preprints,shallow"
```

### 常用旗標

- `preprints`: 納入 arXiv、medRxiv、bioRxiv
- `include_detected_preprints`: 保留 heuristic 偵測到的 preprints；檢測結果不能證明 peer-review 狀態
- `no_oa`: 不做 OA 連結補強
- `no_analysis`: 不顯示查詢分析
- `no_scores`: 不顯示分數
- `no_relax`: 關閉所有自動放寬（deep 補足與零結果放寬）；含欄位標籤或 AND/OR/NOT 的查詢本來就照原文執行，要放寬才加 `relax`
- `shallow`: 關閉深搜，速度較快
- `exclude_seen`: 排除本 session 先前 completed／partial 搜尋已回傳的 PMID 或正規化 DOI；在 `limit` 截斷前過濾，回報排除數量或無歷史／歷史不可用提示。不可搭配 `pipeline=`。

```python
unified_search(query="remimazolam ICU sedation", options="exclude_seen", limit=10)
```

### 解讀自動放寬

Deep search 採精準優先：原始查詢先以完整 `limit` 執行，只有不足時才用較低精準度策略補足剩餘名額。
回報前先看 `broadening.summary`（Markdown 的 **Broadening** 行）：例如
`no broadening needed (original total 45 ≥ limit 15)`，或
`original returned 6 of requested 15 (PubMed total 6) → broadened with question_topic, adding 9 lower-precision record(s)`。
`retrieval.broadened=true`（Markdown 🔻）的紀錄只由放寬查詢找到，排在原始查詢結果之後，需另行確認相關性。

---

## 查詢不確定時

先分析，不要直接盲搜：

```python
analyze_search_query(query="remimazolam vs propofol for ICU sedation")
```

如果需要 MeSH、同義詞、建議查詢，再用：

```python
generate_search_queries(topic="remimazolam ICU sedation")
```

---

## 搜尋後常見下一步

1. 讀細節：`fetch_article_details(pmids="12345678")`
2. 找相似研究：`find_related_articles(pmid="12345678")`
3. 看誰引用它：`find_citing_articles(pmid="12345678")`
4. 抓全文：`get_fulltext(source={"kind":"pmid","value":"12345678"})`
5. 匯出引用：`prepare_export(pmids="last", format="ris")`

若 structured output 同時有文章與 `source_errors`，這是 partial success，不是整次失敗：

1. 先保留已回傳的文章。
2. 用 `artifact_summary.artifact_uri` 讀取 `audit.json` 與 `query_strategy.json`。
3. 只有在 coverage 仍不足時，才針對 failed/retryable sources 補查。
4. 需要重現或中斷續接時，透過 `read_session(request={"action":"search_runs"})` 找 run，再用 `read_session(request={"action":"replay_search","run_id":"..."})` 讀取 arguments；不要從 agent hook state 重建原始 query。

`source_errors[]` 的 `retryable: true`（也列在 `search_status.retryable_sources`）代表暫時性的逾時、網路或 HTTP 429/5xx 失敗，不代表查詢太窄。結果不足時先照 `next_tools[0]` 以完全相同的參數重跑同一個 `unified_search`，再考慮改寫查詢；`kind: "unexpected"` 才是非暫時性失敗。

JSON/TOON 的 `articles` 預設是摘要紀錄（`first_author`、`author_count`、400 字 `abstract_snippet` 等）。需要完整作者、摘要或 MeSH 時加 `options="full_records"`，或讀 artifact `results.json`。

---

## 什麼時候不要停在這個 skill

- 需要 MeSH 與同義詞完整展開：改用 `pubmed-systematic-search`
- 是臨床比較問題：改用 `pubmed-pico-search`
- 需要全文、圖表、PDF：改用 `pubmed-fulltext-access`
