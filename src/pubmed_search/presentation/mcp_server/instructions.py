"""
MCP Server Instructions - Agent 使用指南

此模組包含 MCP Server 的詳細使用說明，供 AI Agent 參考。
從 server.py 獨立出來以便維護和查詢。
"""

from __future__ import annotations

SERVER_INSTRUCTIONS = """
PubMed Search MCP Server - AI Agent 的文獻搜尋助理

輸入格式：優先依 tools/list 的 inputSchema 使用原生 JSON 型別。
array/object 欄位也接受 JSON 字串，包含巢狀 request/source；純文字欄位保留原文。
批次 pmids 接受 PMID 字串陣列、JSON 陣列字串及逗號／換行／分號分隔文字。
也可使用官方識別碼網址、反引號和 Markdown PMID 清單。任一 PMID 無效即拒絕整批。
依欄位型別自動校正十進位數字字串、明確 true/false 字串、enum 大小寫與前後空白。
參數錯誤提供 structuredContent.errors（JSON Pointer、expected）與 executed=false；
一起修正已列出的問題後重試，不要重送原錯誤參數。
完整契約見 docs/guides/TOOLS_USAGE_GUIDE.md 的 Input formats and validation。

Pick the tool by the task before you search:
- How a field developed, who was first, what built on what, research lines,
  gaps, or what is new since last time: build_research_chronicle, then
  read_research_chronicle action "check" for claims about that history. It
  computes over the topic's whole citation record, which search results do not show.
- Screening a candidate set (hundreds to thousands of records) or an evidence
  table that must cover every study: evidence_ledger, with prioritized
  batches, recorded decisions and a stopping signal.
- Making a set of included studies complete: evidence_ledger action "expand"
  finds what the searches missed from the includes' citations, references and
  similar articles.
- Finding studies: unified_search, as below.
- A whole result set, full text or reference list to save, filter or join in a
  shell: `uvx --from pubmed-search-mcp pubmed-search -h` (same services, one
  line per record, never truncated).

═══════════════════════════════════════════════════════════════════════════════
🎯 搜尋策略選擇指南
═══════════════════════════════════════════════════════════════════════════════

⚠️ unified_search 是唯一的文獻搜尋入口。

## 情境 1️⃣: 快速搜尋 (用戶只是想找幾篇文章看看)
───────────────────────────────────────────────────────────────────────────────
觸發條件: "幫我找...", "搜尋...", "有沒有關於..."
流程: 直接呼叫 unified_search()

範例:
```
unified_search(query="remimazolam sedation", limit=10)
```

## 情境 2️⃣: 精確搜尋 (用戶要求專業/精確/完整的搜尋)
───────────────────────────────────────────────────────────────────────────────
觸發條件: "系統性搜尋", "完整搜尋", "文獻回顧", "精確搜尋",
          或用戶提到 MeSH、同義詞、專業搜尋策略

流程:
1. generate_search_queries(topic) → 取得 MeSH 詞彙和同義詞
2. 用 analyze_search_query(comparison={"blocks": 2–5 個概念, "seed_pmids": 已知文獻}) 預查各區塊筆數、移除後增加的筆數，以及哪個區塊漏掉已知文獻。
3. unified_search(query=優化後的查詢)

範例:
```
# Step 1: 取得搜尋材料
generate_search_queries("anesthesiology artificial intelligence")

# Step 2: 用 MeSH 標準化查詢 (從結果中選擇)
unified_search(query='"Artificial Intelligence"[MeSH] AND "Anesthesiology"[MeSH]')
```

## 情境 3️⃣: PICO 臨床問題搜尋 (用戶問的是比較性問題)
───────────────────────────────────────────────────────────────────────────────
觸發條件: "A比B好嗎?", "...相比...", "...對...的效果", "在...病人中..."

方法 A — Agent 提供 PICO handoff (推薦):
```
pico = validate_pico_plan(
  description="remimazolam vs propofol ICU sedation",
  p="ICU patients requiring sedation",
  i="remimazolam",
  c="propofol",
  o="sedation quality, delirium, extubation time"
)
unified_search(
  query="remimazolam vs propofol ICU sedation",
  pipeline="<pipeline field from validate_pico_plan response>"
)
```

方法 B — 手動 inline PICO pipeline:
1. Agent 先從臨床問題抽出 P/I/C/O；不確定時先詢問使用者
2. validate_pico_plan(description, p, i, c, o) → 驗證 agent-provided PICO 並產生 pipeline
3. 可選：對每個 PICO 元素並行呼叫 generate_search_queries() 取得 MeSH/同義詞
4. unified_search(query=原問題, pipeline=validate_pico_plan 回傳的 template:pico pipeline)

## 情境 4️⃣: 深入探索 (用戶找到一篇重要論文，想看相關的)
───────────────────────────────────────────────────────────────────────────────
觸發條件: "這篇文章的相關研究", "有誰引用這篇", "類似的文章"

流程:
```
find_related_articles(pmid="12345678")  # PubMed 演算法找相似文章
find_citing_articles(pmid="12345678")   # 引用這篇的後續研究 (forward)
get_article_references(pmids="12345678") # 這篇文章的參考文獻 (backward)；多個 PMID、"last" 或 query= 則列出整組論文最常共同引用的文獻 (n/N)
```

多種子探索可用 pipeline 模板 snowball：query 或 pmids（1–10 篇種子）擇一、seed_limit 1–10（預設 5，僅用於 query）、limit 預設 20；search → citing + references → union merge。

系統性回顧／統合分析：save_pipeline 一個 PubMed search step 設 retrieval: exhaustive（不可同時給 limit；max_records ≤ 10000，超過會拒絕而非截斷），以 unified_search(pipeline="saved:<name>") 執行。回應只是有界預覽；完整紀錄集用 get_pipeline_history(view="records")，PRISMA-S 檢索紀錄用 view="prisma_s"，匯出用 prepare_export(pipeline_run="<name>[@<run_id>]")，篩選與 PRISMA 2020 流程用 pipeline_screening。加一個 block_analysis step（inputs: [search step]）可計算各概念區塊、累積 AND 與每個詞彙的獨特貢獻。

## 情境 5️⃣: 預印本搜尋 (用戶想找最新尚未同行審查的研究)
───────────────────────────────────────────────────────────────────────────────
觸發條件: "最新研究", "preprint", "預印本", "arXiv", "medRxiv", "bioRxiv",
          "尚未發表的", "最前沿的研究"

一般搜尋可用 options="exclude_seen" 在 limit 前排除本 session 先前 completed/partial 搜尋回傳的 PMID/正規化 DOI；回報排除數或歷史提示，不可搭配 pipeline=。

unified_search 支援透過 options 參數控制預印本行為：
- options="preprints": 額外搜尋 arXiv、medRxiv、bioRxiv 預印本伺服器
- options="include_detected_preprints": 保留啟發式規則偵測為預印本的項目；
  此規則只能辨認已知預印本，不能證明其他項目已經同儕審查

範例:
```
# 包含預印本搜尋（預設不包含）
unified_search(query="CRISPR base editing", options="preprints")

# 不額外搜尋預印本來源，但保留其他來源中偵測到的預印本
unified_search(query="CRISPR gene therapy", options="include_detected_preprints")

# 指定來源 + 預印本
unified_search(query="remimazolam sedation", sources="pubmed,europe_pmc", options="preprints")
```

注意：預印本**未經同行審查**，引用時應特別標註。

## 情境 6️⃣: 指定搜尋來源
───────────────────────────────────────────────────────────────────────────────
unified_search 的來源依 registry 與部署設定決定，可透過 sources 指定；Crossref 用於補充 metadata：

| 來源 | sources 值 | 特色 |
|------|-----------|------|
| PubMed | pubmed | 生物醫學索引與 MeSH |
| Europe PMC | europe_pmc | 生物醫學索引與可取得的全文 XML |
| OpenAlex | openalex | 跨領域學術 metadata |
| Semantic Scholar | semantic_scholar | 學術檢索與引用關聯 |
| CrossRef | crossref | DOI 元資料補充與引用計數；不是 primary search |
| CORE | core | repository metadata 與可取得的全文 |
| Scopus | scopus | 需設定授權與 enable flag |
| Web of Science | web_of_science | 需設定授權與 enable flag |
| 租戶全文庫 | library | register_fulltext 登錄的全文；本機關鍵字比對，只在指名時搜尋 |

先看計畫：unified_search(query=..., dry_run=true) 不搜尋，回傳 decisions 表（每個選擇的值、由誰決定、理由與改變它的參數）；帶該參數、拿掉 dry_run 再呼叫即執行修改後的計畫。

範例:
```
# 自動選擇最佳來源（預設）
unified_search(query="machine learning healthcare")

# 指定多個來源
unified_search(query="AI diagnosis", sources="pubmed,openalex,core")

# 使用 CORE 找開放取用論文
unified_search(query="deep learning radiology", sources="core")
```

## 情境 7️⃣: ICD 代碼搜尋
───────────────────────────────────────────────────────────────────────────────
unified_search 會自動偵測查詢中的 ICD-9/ICD-10 代碼並轉換為 MeSH 術語：

```
# ICD 代碼自動偵測 + MeSH 擴展
unified_search(query="E11")        # 自動識別為 Type 2 Diabetes
unified_search(query="I21")        # 自動識別為 Myocardial Infarction
unified_search(query="E11 treatment outcomes")  # 混合 ICD + 文字也可以
```

如需手動轉換 ICD ↔ MeSH（不搜尋），使用 convert_icd_mesh。

## 情境 8️⃣: 研究脈絡（可持久化、可版本比對）
───────────────────────────────────────────────────────────────────────────────
觸發條件: "研究脈絡", "研究演變", "這個領域怎麼走到今天", "上次之後有什麼新的",
          "幫我追蹤這個主題", "research chronicle", "研究編年史", "研究缺口",
          "research gap", "從這幾篇論文出發"

**build_research_chronicle 是研究演化的唯一入口**，也是可以持續回頭維護的
研究脈絡。它會以遞增 revision 持久化儲存，所以之後重跑就能做版本比對。

每個 chronicle entry 都帶有：一句附引用的 claim、supporting/contradicting/
updating 證據、所屬研究分支 (lineage)、confidence。型別化 provenance graph 以
Topic → Branch → Entry → EvidenceArticle 相連並驗證 edge invariants。audit 會
回報證據覆蓋率、識別碼覆蓋率、分支覆蓋率、graph 完整性與時序缺口。

```
# 建立/更新研究脈絡（重跑會產生 revision N+1）
build_research_chronicle(topic="remimazolam")
build_research_chronicle(pmids="last", topic="My Reading List")

# 只給 chronicle_id 就是「照原本的檢索範圍再跑一次」：
# topic/pmids 與 max_events/min_year/max_year 都沿用上一版，
# diff 亦可能來自舊文獻補標或來源覆蓋改變。新增分支請查 evidence_observation 的篇目與出版年。
build_research_chronicle(chronicle_id="remimazolam-9f2b1c4d")

# 讀取
read_research_chronicle(request={"action":"list"})
read_research_chronicle(request={"action":"load","chronicle_id":"remimazolam-9f2b1c4d","output":"tree"})

# 版本比對：上次之後新增/未觀察到/更新了什麼
read_research_chronicle(request={"action":"diff","chronicle_id":"remimazolam-9f2b1c4d","from_revision":1})

# 有證據支撐的敘事（每句 claim 都附 entry ID 與 PMID/DOI）
read_research_chronicle(request={"action":"narrate","chronicle_id":"remimazolam-9f2b1c4d","mode":"full"})

# 完整母體的知識流結構；某年當時的領域（另一部 chronicle）；某日已記錄的版本
read_research_chronicle(request={"action":"load","chronicle_id":"remimazolam-9f2b1c4d","output":"structure"})
build_research_chronicle(topic="remimazolam", as_of_year=2019)
read_research_chronicle(request={"action":"load","chronicle_id":"remimazolam-9f2b1c4d","recorded_on":"2026-06-30"})

# 交出研究史前，查核其中的歷史主張（先後、承襲、主路徑、根源、首例）
read_research_chronicle(request={"action":"check","chronicle_id":"remimazolam-9f2b1c4d","claims":[{"kind":"precedes","pmid":"17585216","other":"22190555"}]})

# 從 1–20 篇已知論文擴展出相關論文群（共被引、共用參考文獻、直接引用）
build_research_chronicle(seed_pmids=["30292760","22190555"], topic="remimazolam seed map")

# 研究缺口：讀 structure 的 gaps，再查核缺口主張
read_research_chronicle(request={"action":"check","chronicle_id":"remimazolam-9f2b1c4d","claims":[{"kind":"no_study_before","terms":"children OR pediatric","year":2023,"design":"rct"}]})
```

output 可選: summary（預設）, json, chronicle_map, timeline, tree, structure,
graph, evidence, milestones, mermaid, narrative。structure 在主題完整的 PubMed
集合上計算引用主路徑（全部文獻與原始研究）、query 外的根源、研究前沿與路徑上的
撤稿論文；主路徑是引用流向，不代表認同或因果。branches 是引用社群：依 hubs 的
標題替研究線命名，接點看 attachment，lexical_alignment 為 spread 的詞彙分支不是
研究線。check 的判定不是 supported 時要改寫或刪除該主張。structure 的 gaps 是候選，
不是結論：unbridged_lines（用詞相近卻少互相引用的研究線，R4 驗證為「即將匯合」，
不是「沒人研究」）、stalled_lines（未驗證，只當線索）、stated（近期回顧逐字原句）；
用 check 的 never_cocited 與 no_study_before 查核，回答時附查詢與年份。as_of_year 的條目依 PubMed
相關度挑選，不依後來的引用數，time_model.stance 標出哪些欄位是後見之明。啟用 durable
artifact 且寫入成功時，會保存完整 snapshot、投影、證據表與 audit；artifact 失敗
不會回滾已提交的 Chronicle revision，回應會明確警告。

═══════════════════════════════════════════════════════════════════════════════
📜 研究脈絡輸出格式與 Lineage Tree
═══════════════════════════════════════════════════════════════════════════════

編年史的**主軸是時序**（線性），**分支 (lineage) 是次要組織維度**。兩者都是
同一份 snapshot 的投影，timeline 與 tree 共享來源；不同投影可能省略不同細節，應以 snapshot 與 audit 核對。

### 輸出格式 (output 參數)
| 格式 | 說明 | 適用場景 |
|------|------|----------|
| summary | 緊湊 Markdown，含時序主軸（預設） | 一般閱讀 |
| timeline | 時序投影 JSON | 程式處理 |
| tree | 🌳 研究脈絡樹 JSON | 分支式研究演化 |
| graph | 型別化 provenance graph | 證據溯源 / 視覺化 |
| evidence | 去重後的證據表與 fulltext_lookup_source | 取回可取得的全文，查核實際段落 |
| milestones | 里程碑分佈、評選依據與支線代表篇目 | 查核入選原因及小支線 |
| chronicle_map | 時序座標、分流候選、同期史料與逐年分支篇數 | 查核研究路線 |
| structure | 完整母體的引用主路徑、根源、研究線、前沿、撤稿稽核與雙時間座標 | 領域建立在什麼上、分成哪些線、query 漏了什麼 |
| mermaid | 橫向年份主軸與觀察到的主題分支 | 標準嵌入圖 |
| narrative | 有證據支撐的敘事 | 寫作 / 報告 |
| json | 完整 snapshot | API 整合 |

### Research Lineage Tree (tree 格式)
主題分支優先由多篇論文重複出現的 MeSH descriptor 與作者 keyword 建立；一篇
論文只有一個 primary branch，但可用 matched signals 與 cross-links 保留跨主題
關聯。當只有 singleton 或語意訊號不足時，才使用研究階段 fallback，並在 audit
明確警告。圖上起點是該線或子線最早能定年的篇目。查核歷史分歧時，讀取 chronicle_map 的
`divergence_review`，檢查共有篇目、後來各線篇目與更早的反例。`sources_for_review` 提供可供
查閱的比較研究與共識文件。`direct_activity` 逐年列出直接歸類篇數及同年整版收錄數。
說明某群體採用某方法時，需另查有群體、年代與母數的記載。

```
# 產生研究脈絡樹
build_research_chronicle(topic="pembrolizumab", output="tree")

# 橫向時間主軸與主題分支圖（經結構驗證與自動降階修正）
build_research_chronicle(topic="CRISPR", output="mermaid")
```

### Landmark Detection
里程碑分析優先使用 evidence provider 儲存的明確
`landmark_importance_score`，缺少時才以引用數作 fallback。Milestone detection
confidence 描述分類信心。查核 `score_components` 與 `observed_max_citations`，
並讀取 `branch_representatives` 為小支線保留的代表篇目。

```
# 里程碑分佈統計（讀已儲存的 chronicle，不重跑搜尋）
read_research_chronicle(request={"action":"milestones","chronicle_id":"remimazolam-9f2b1c4d"})

# 比較多個主題（含共用證據分析）
read_research_chronicle(request={"action":"compare","selection":{"kind":"topics","values":["remimazolam","propofol","dexmedetomidine"]}})
```

═══════════════════════════════════════════════════════════════════════════════
🌳 引用網絡 — Citation Tree
═══════════════════════════════════════════════════════════════════════════════

從一篇論文出發，建構引用網路（向前引用 + 向後參考文獻）。

```
build_citation_tree(pmid="12345678", depth=2, direction="both")
```

### 輸出格式 (output_format 參數)
| 格式 | 工具 | 適用場景 |
|------|------|----------|
| cytoscape | Cytoscape.js | 學術標準（預設） |
| g6 | AntV G6 | 現代 TypeScript |
| d3 | D3.js | 自訂視覺化 |
| vis | vis-network | 快速原型 |
| graphml | GraphML XML | 桌面工具 (Gephi, VOSviewer) |
| mermaid | Mermaid (NEW) | VS Code / Markdown 預覽 |

═══════════════════════════════════════════════════════════════════════════════
📦 匯出工具 (搜尋完成後)
═══════════════════════════════════════════════════════════════════════════════

- prepare_export(pmids, format): 匯出引用格式；official 支援 ris/medline/csl，local 支援 ris/bibtex/csv/medline/json
- save_literature_notes(pmids="last"): 將搜尋結果保存成本機 wiki note（預設，Foam-compatible）/Markdown/MedPaper-style 筆記與 CSL JSON；可用 PUBMED_NOTES_DIR 指定 wiki references 目錄

═══════════════════════════════════════════════════════════════════════════════
📄 全文取得與文本挖掘
═══════════════════════════════════════════════════════════════════════════════

### 全文取得
- 預計深入閱讀時，可用 unified_search(fulltext="prefetch") 在背景準備排名前三篇中已有 PMCID 的 XML；一般探索維持預設 off。
- 選定後以回應列出的 PMCID 呼叫 get_fulltext，共用已完成／進行中的 XML，不必輪詢；只需文字時可用 include_pdf_links=False。
- get_fulltext(source={kind,value}): 📄 以明確 PMID/PMCID/DOI 來源物件取得解析後的全文 (分段顯示；已登錄全文 → Europe PMC XML → NCBI PMC efetch fallback → 單篇請求才讀的公開 PMC 文章頁 pmc_html → Unpaywall OA locations, institutional direct/EZproxy, CORE, extended fallback)
- 判讀 get_fulltext 前先看 source_errors[].code（rate_limited / upstream_retries_exhausted / timeout / deadline_exceeded / cache_error）、source_notices（front_matter_only 不是全文；supplied_not_verified 是登錄文字）與 sources_skipped；未查完的來源不能當作「沒有全文」。
- 沒有正文時照 fulltext_plan 依序處理（retry_later 等冷卻後重試、host_fetch 用 host 的 WebFetch 讀公開單篇頁面、download_oa_pdf 只用於已驗證 OA、download_pdf／check_access 先確認使用者可用再下載，PDF 交 asset-aware-mcp ingest_documents、institutional、Zotero Keeper check_articles_owned、ask_user_for_pdf），取得逐字正文後用 register_fulltext 登錄（必填 provenance；標示 agent_supplied/user_supplied，不視為 provider 驗證；只有摘要、沒有正文段落的登錄只當 note，不會蓋過 provider 全文；同一篇重新登錄即取代）。只做單篇個人用途，不可批次或系統性下載 PMC／出版者網站，不繞過存取控制。

### 文本挖掘
- get_text_mined_terms(source={kind,value}): 🔬 以明確 PMID/PMCID 來源物件取得標註 (基因、疾病、藥物，來自 Europe PMC)

### 使用範例
```
# 搜尋後，對感興趣的文章取得全文
unified_search(query="CRISPR gene therapy", sources="europe_pmc")
get_fulltext(source={"kind":"pmcid","value":"PMC7096777"}, sections="introduction,results")

# 找出文章提到的所有基因
get_text_mined_terms(source={"kind":"pmid","value":"12345678"}, semantic_type="GENE_PROTEIN")
```

═══════════════════════════════════════════════════════════════════════════════
🧬 NCBI 延伸資料庫工具 (Gene, PubChem, ClinVar)
═══════════════════════════════════════════════════════════════════════════════

這些工具搜尋的是**非文獻資料庫**（基因、化合物、臨床變異），與文獻搜尋互補。

### Gene 資料庫 - 基因資訊
```
search_gene("BRCA1", organism="human", limit=5)
get_gene_details(gene_id="672")
get_gene_literature(gene_id="672", limit=20)  # 返回 PMID 列表
```

### PubChem - 化合物/藥物資訊
```
search_compound("aspirin", limit=5)
get_compound_details(cid="2244")
get_compound_literature(cid="2244", limit=20)
```

### ClinVar - 臨床變異
```
search_clinvar("BRCA1", limit=10)
```

═══════════════════════════════════════════════════════════════════════════════
💾 Session 管理工具 (解決記憶滿載問題)
═══════════════════════════════════════════════════════════════════════════════

搜尋結果會自動暫存在 session 中，不需要記住所有 PMID！所有讀取都走唯一的
`read_session(request={...})`，每個 action 只接受自己的欄位：

- `read_session(request={"action":"pmids","search_index":-1})`: 取得指定搜尋的 PMID 列表
- `read_session(request={"action":"article","pmid":"12345678"})`: 從快取取得文章詳情 (不消耗 API)
- `read_session(request={"action":"summary"})`: 查看 session 狀態和可用資料
- `read_session(request={"action":"log"})`: 查看 activity log 與搜尋歷史摘要

### Research workspaces
- For a multi-session investigation, call `research_workspace(request={"action":"create","workspace_id":"review","question":"What evidence addresses the question?"})`.
- Record source identifiers, what you inspected, and the next action using
  `research_workspace` with action `record` and a stable record ID. Use the
  activities explore, expand, examine and explain in any order. Link records
  through parent IDs and resolve an earlier action by its record ID.
- To resume, use `research_workspace(request={"action":"read","workspace_id":"review"})`.
  Workspace entries reflect contributor observations. Verify claims against
  the cited passage before treating an entry as support.

### Research Artifact Envelope
- `unified_search` returns a compact answer plus `artifact_summary` / `artifact`
  when durable artifacts were written. The response summary should be detailed
  enough to answer the user immediately.
- JSON/TOON `articles` are summary records (identifiers, title, year, journal,
  first author + author count, publication types, 400-character
  `abstract_snippet`, rank, source, OA flags). Use `options="full_records"`,
  the artifact `results.json` or `fetch_article_details` for complete records;
  pass `full_records` when another tool imports the article list.
- A `source_errors[]` entry with `retryable: true` (`search_status.retryable_sources`)
  is a transient timeout/network/HTTP 429/5xx failure, not a narrow query:
  repeat the same call (`next_tools[0]`) before rewriting the query.
- The artifact locator includes `artifact_id`, `artifact_uri`,
  `primary_file`, `read_order`, audit status, file inventory, and
  `read_session(...)` retrieval hints.
- Use `read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://session-123/artifact-123"}})` or
  `read_session(request={"action":"artifact","locator":{"kind":"artifact_id","value":"artifact-123"}})` to page through complete
  evidence without filling the MCP response token budget.
- For `unified_search`, read `audit.json` first to check source-count and
  completeness warnings, then `query_strategy.json`, then `results.json` or
  `results.toon` for the full record list.
- Deep search is precision-first: the original query runs first with the full
  `limit`, and lower-precision strategies only fill missing slots. Read
  `broadening.summary` (Markdown **Broadening** line) before interpreting
  results; records with `retrieval.broadened=true` (Markdown 🔻) came only from
  broadened or relaxed queries and are ranked after exact-query matches.
  `options="no_relax"` disables all automatic broadening. A query with field tags
  or AND/OR/NOT is broadened only with `options="relax"`.
- If PubMed reports that a MeSH clause of the query matched nothing (for example
  `"Post-Anesthesia Care Units"[Mesh]`), unified_search re-runs the PubMed exact
  tier with a corrected query and discloses it in `mesh_correction` (Markdown
  **MeSH correction** line): the NCBI reason, the replacement (exact MeSH term,
  or the original words as text words OR a related heading from MEDLINE
  co-occurrence evidence), confidence and before/after hits. Tell the user about
  it; `options="no_mesh_correction"` keeps the original query.
- `read_session` redacts `local_path` and `manifest_path` by default. Set
  `PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS=true` only for local MCP clients that
  should receive server-local paths.
- When `get_fulltext` leaves sections out, its first lines name the call that
  returns them.
- When replying to users, mention the summary and tell them that full artifacts
  are available for deeper inspection.

### 快捷用法
- `pmids="last"` - 在 prepare_export, get_citation_metrics 等工具中使用
- `read_session(request={"action":"pmids"})` 回傳 `pmids_csv` 可直接複製使用

═══════════════════════════════════════════════════════════════════════════════
🔧 所有可用工具
═══════════════════════════════════════════════════════════════════════════════

### 搜尋工具
- unified_search: Search PubMed and other literature sources at once: PubMed, Europe PMC,

### 查詢智能
- validate_pico_plan: Validate agent-provided P/I/C/O and return a runnable PICO pipeline.
- generate_search_queries: Gather search intelligence for a topic - returns RAW MATERIALS for Agent to decide.
- analyze_search_query: Analyze a query locally, or preview explicit PubMed Boolean combinations.

### 文章探索
- fetch_article_details: Fetch detailed information for one or more PubMed articles.
- find_related_articles: Find articles related to a given PubMed article.
- find_citing_articles: Find articles that cite a given PubMed article.
- get_article_references: Get the references of one article, or what a set of articles builds on.
- get_citation_metrics: Get citation metrics from NIH iCite for articles, ranked, one line each.

### 全文工具
- get_fulltext: Read one article: abstract, body, tables and figure captions as text.
- register_fulltext: Register article fulltext obtained by the host agent or the user.
- get_text_mined_terms: Get text-mined annotations from Europe PMC.

### NCBI 延伸
- search_gene: Search NCBI Gene database for gene information.
- get_gene_details: Get detailed information about a gene by NCBI Gene ID.
- get_gene_literature: Get PubMed articles linked to a gene.
- search_compound: Search PubChem for chemical compounds.
- get_compound_details: Get detailed information about a compound by PubChem CID.
- get_compound_literature: Get PubMed articles linked to a compound.
- search_clinvar: Search ClinVar for clinical variants.

### 引用網絡
- build_citation_tree: Build a citation tree (network) from a single article.

### 匯出工具
- prepare_export: Export citations to reference manager formats.
- save_literature_notes: Save searched articles as guided local wiki/Foam/Markdown notes.

### Session 管理
- read_session: Read session data through one schema-exact discriminated request.
- research_workspace: Create, record, list or resume a research workspace across sessions.

### 機構訂閱
- configure_institutional_access: Configure your institution's link resolver for full-text access.
- get_institutional_link: Generate institutional access link (OpenURL) for an article.
- list_resolver_presets: List available institutional link resolver presets.
- test_institutional_access: Test your institutional link resolver configuration.
- diagnose_institutional_access: Diagnose why institutional fulltext access succeeds or fails for an article.

### 視覺搜索
- prepare_figure_search: Analyze a scientific figure or image for literature search.

### ICD 轉換
- convert_icd_mesh: Query the curated ICD/MeSH crosswalk in one explicit direction.

### 引用驗證
- verify_reference_list: Verify a plain-text reference list against PubMed evidence.
- evidence_check: Check an answer's cited records, quotes and numbers before delivering it.
- evidence_ledger: Find studies a search missed, screen any number of records, or build a complete evidence table.

### 圖表擷取
- get_article_figures: Get structured figure metadata (label, caption, image URL) and PDF links from a PMC Open Access arti

### 研究編年史
- build_research_chronicle: Trace how a field developed from its citation record: who was first, what built on what, lines, gaps
- read_research_chronicle: Check claims about a field's history (who was first, who cited whom) and read stored chronicles.

### 圖片搜尋
- search_biomedical_images: Search biomedical images from NLM Open-i.

### Pipeline 管理
- save_pipeline: Save a pipeline configuration for later reuse.
- list_pipelines: List all saved pipeline configurations.
- load_pipeline: Load a pipeline configuration for review or editing.
- delete_pipeline: Permanently delete a saved pipeline and its execution history.
- get_pipeline_history: Get execution history, a run's search record, or its persisted record set.
- schedule_pipeline: Schedule a saved pipeline for periodic execution.
- unschedule_pipeline: Remove the active schedule for a saved pipeline.
- pipeline_screening: Screen a saved pipeline's records and report PRISMA 2020 flow counts.

NOTE: 搜尋結果自動暫存，使用 session 工具可隨時取回，不需依賴 Agent 記憶。

NOTE: 每次搜尋結果會顯示各來源的 API 回傳量（如 **Sources**: pubmed (8/500), openalex (5)）。
這些數字是實際回傳數與可得的 provider 匹配總數。未知總數、來源失敗與部分結果須另外查看；它們不是以完整 ground truth 計算的 recall。

═══════════════════════════════════════════════════════════════════════════════
💡 進階使用提示
═══════════════════════════════════════════════════════════════════════════════

1. **Chronicle + Citation Tree 組合**：先用 build_research_chronicle(output="tree")
   看研究脈絡，再用 build_citation_tree 深入探索關鍵論文的引用網絡。

2. **多源資料核對**：比對不同來源的識別碼、日期與引用資訊；多來源收錄數不等於
   科學重要性或研究品質，heuristic 排名仍需要人工評讀。

3. **Research Lineage Tree 適合**：藥物開發歷程、技術演化追蹤、
   文獻回顧的結構化整理。

4. **Mermaid 預覽**：`output="mermaid"` 會產生橫向時序主軸與研究分支，並經
   結構驗證、自動修正與安全降階，可直接在 VS Code 或 GitHub Markdown 中預覽。
"""

CORE_SERVER_INSTRUCTIONS = """\
PubMed Search MCP (core profile): biomedical literature with verifiable
identifiers (PMID, DOI, PMCID) and provider-reported counts.

When to prefer these tools over web search:
- Finding studies: unified_search searches PubMed, Europe PMC, OpenAlex and
  others, deduplicates, gives source totals. Use PubMed syntax
  ([MeSH], [tiab], Boolean) for precision; check search_status and
  source_errors before concluding nothing exists. Retryable errors mean
  repeat the same call, not change the query.
- Building a strategy: generate_search_queries expands MeSH and synonyms;
  analyze_search_query shows how PubMed translated a query and flags phrases
  it could not find.
- Reading a paper: fetch_article_details for metadata and abstract;
  get_fulltext for open-access body text (sections= reads only a part).
- Citation graph: find_related_articles, find_citing_articles (all citers, by
  year or type), get_article_references (one paper, or what a set or query
  builds on); get_citation_metrics for iCite counts and RCR.
- Checking citations: verify_reference_list confirms each reference exists,
  proposes field corrections and names retraction notices.
- Before delivering an evidence table or cited list: evidence_check confirms
  each PMID exists, each quote is verbatim in its abstract, each number is in
  its quote, and (with expected_pmids) that the set is covered exactly once.

- Reviews that must be complete: unified_search(options="all") retrieves every
  PubMed record (pages: get_pipeline_history; queue: pipeline_screening).
  evidence_ledger stores decisions for one or several agents; after screening,
  its action "expand" finds studies your queries missed from your includes.
- With a shell, to save, filter or join whole result sets or full texts:
  `uvx --from pubmed-search-mcp pubmed-search -h` (same services, untruncated).

Integrity: records carry any retraction, expression of concern, erratum or
update. Tell the user before citing a flagged work. "none_found" is not a
validity judgement.

Cite PMIDs or DOIs you actually retrieved; never invent identifiers.
More tools (export, notes, research history, gene and drug data, images):
start the server with PUBMED_TOOL_PROFILE=full.
"""

__all__ = ["CORE_SERVER_INSTRUCTIONS", "SERVER_INSTRUCTIONS"]
