---
name: pubmed-mcp-tools-reference
description: "All 46 tools and the shell command: 工具列表, 有哪些工具, 完整功能, tool reference."
---

# PubMed Search MCP 工具完整參考

有 shell，而且要存檔、過濾或串接整批結果時，用指令，不必自己寫 E-utilities 或 iCite 腳本（已安裝則直接用 `pubmed-search`）：

```bash
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search search 'remimazolam[tiab] AND delirium[tiab]' --all -o hits.tsv
```

其他子指令：`count`、`fetch`、`citing`、`refs`、`similar`、`shared`、`expand`、`fulltext`、`trials`、`mesh`、`check-refs`、`check-quotes`、`fields`、`sources`（各有 `-h`）。`trials NCT...` 加 `--outcomes` 或 `--adverse` 列出已公布的結果或不良事件；`check-quotes` 也能找出引文的出處。與工具同一套服務，每筆一行、不截斷。

## 描述
所有 46 個 MCP 工具的完整參考，包含參數說明和使用範例。

能力導向使用請先看 `docs/guides/TOOLS_USAGE_GUIDE.zh-TW.md`。
PMID 格式、JSON 容器字串與整批驗證，依該指南的「輸入格式與防呆」共用契約。

> **⚠️ 注意**：此文件由 `scripts/count_mcp_tools.py --update-docs` 自動生成。
> 手動修改會在下次執行時被覆蓋。

---

## 濃縮理解模型

目前對外是 46 個工具，但建議先用 8 個能力族來理解。

- 理論最小下限：6 個 multiplexed meta-tools
- 實務可理解下限：8 個能力族
- 建議：先學能力族，再查完整工具表

能力族如下：搜尋、查詢規劃、論文探索、全文與取得、視覺與脈絡、實體與術語、結果與記憶、自動化與保存。

---

## 工具分類總覽

| 類別 | 工具數 | 主要用途 |
|------|--------|----------|
| 搜尋工具 | 1 | Unified multi-source literature search gateway |
| 查詢智能 | 3 | MeSH expansion, agent-provided PICO handoff, and query analysis |
| 文章探索 | 5 | 相關文章、引用網路 |
| 全文工具 | 3 | 全文取得、代理/使用者提供全文登錄與文本挖掘 |
| NCBI 延伸 | 7 | Gene, PubChem, ClinVar |
| 引用網絡 | 1 | 引用樹建構與探索 |
| 匯出工具 | 2 | 引用格式匯出與本機文獻筆記保存 |
| Session 管理 | 2 | PMID 暫存、搜尋歷史與可接手的研究工作區 |
| 機構訂閱 | 5 | OpenURL Link Resolver |
| 視覺搜索 | 1 | 圖片分析與搜索 (實驗性) |
| ICD 轉換 | 1 | ICD-10 與 MeSH 轉換 |
| 引用驗證 | 3 | Reference verification, pre-delivery evidence checks and the shared evidence ledger |
| 圖表擷取 | 1 | 文章圖表與視覺資料擷取 |
| 研究編年史 | 2 | 研究演化脈絡：持久化、可版本比對、證據支撐的時序主軸與分支投影 |
| 圖片搜尋 | 1 | 生物醫學圖片搜尋 |
| Pipeline 管理 | 8 | Pipeline 持久化、載入、排程、PRISMA 篩選紀錄 |

---

## 搜尋工具
*Unified multi-source literature search gateway*

| 工具 | 說明 |
|------|------|
| `unified_search` | Search PubMed and other literature sources at once: PubMed, Europe PMC, |

## 查詢智能
*MeSH expansion, agent-provided PICO handoff, and query analysis*

| 工具 | 說明 |
|------|------|
| `validate_pico_plan` | Validate agent-provided P/I/C/O and return a runnable PICO pipeline. |
| `generate_search_queries` | Gather search intelligence for a topic - returns RAW MATERIALS for Agent to decide. |
| `analyze_search_query` | Analyze a query locally, or preview explicit PubMed Boolean combinations. |

## 文章探索
*相關文章、引用網路*

| 工具 | 說明 |
|------|------|
| `fetch_article_details` | Fetch detailed information for one or more PubMed articles. |
| `find_related_articles` | Find articles related to a given PubMed article. |
| `find_citing_articles` | Find articles that cite a given PubMed article. |
| `get_article_references` | Get the references of one article, or what a set of articles builds on. |
| `get_citation_metrics` | Get citation metrics from NIH iCite for articles, ranked, one line each. |

## 全文工具
*全文取得、代理/使用者提供全文登錄與文本挖掘*

| 工具 | 說明 |
|------|------|
| `get_fulltext` | Read one article: abstract, body, tables and figure captions as text. |
| `register_fulltext` | Register article fulltext obtained by the host agent or the user. |
| `get_text_mined_terms` | Get text-mined annotations from Europe PMC. |

## NCBI 延伸
*Gene, PubChem, ClinVar*

| 工具 | 說明 |
|------|------|
| `search_gene` | Search NCBI Gene database for gene information. |
| `get_gene_details` | Get detailed information about a gene by NCBI Gene ID. |
| `get_gene_literature` | Get PubMed articles linked to a gene. |
| `search_compound` | Search PubChem for chemical compounds. |
| `get_compound_details` | Get detailed information about a compound by PubChem CID. |
| `get_compound_literature` | Get PubMed articles linked to a compound. |
| `search_clinvar` | Search ClinVar for clinical variants. |

## 引用網絡
*引用樹建構與探索*

| 工具 | 說明 |
|------|------|
| `build_citation_tree` | Build a citation tree (network) from a single article. |

## 匯出工具
*引用格式匯出與本機文獻筆記保存*

| 工具 | 說明 |
|------|------|
| `prepare_export` | Export citations to reference manager formats. |
| `save_literature_notes` | Save searched articles as guided local wiki/Foam/Markdown notes. |

## Session 管理
*PMID 暫存、搜尋歷史與可接手的研究工作區*

| 工具 | 說明 |
|------|------|
| `read_session` | Read session data through one schema-exact discriminated request. |
| `research_workspace` | Create, record, list or resume a research workspace across sessions. |

## 機構訂閱
*OpenURL Link Resolver*

| 工具 | 說明 |
|------|------|
| `configure_institutional_access` | Configure your institution's link resolver for full-text access. |
| `get_institutional_link` | Generate institutional access link (OpenURL) for an article. |
| `list_resolver_presets` | List available institutional link resolver presets. |
| `test_institutional_access` | Test your institutional link resolver configuration. |
| `diagnose_institutional_access` | Diagnose why institutional fulltext access succeeds or fails for an article. |

## 視覺搜索
*圖片分析與搜索 (實驗性)*

| 工具 | 說明 |
|------|------|
| `prepare_figure_search` | Analyze a scientific figure or image for literature search. |

## ICD 轉換
*ICD-10 與 MeSH 轉換*

| 工具 | 說明 |
|------|------|
| `convert_icd_mesh` | Query the curated ICD/MeSH crosswalk in one explicit direction. |

## 引用驗證
*Reference verification, pre-delivery evidence checks and the shared evidence ledger*

| 工具 | 說明 |
|------|------|
| `verify_reference_list` | Verify a plain-text reference list against PubMed evidence. |
| `evidence_check` | Check an answer's cited records, quotes and numbers before delivering it. |
| `evidence_ledger` | Find studies a search missed, screen any number of records, or build a complete evidence table. |

## 圖表擷取
*文章圖表與視覺資料擷取*

| 工具 | 說明 |
|------|------|
| `get_article_figures` | Get structured figure metadata (label, caption, image URL) and PDF links from a PMC Open Access arti |

## 研究編年史
*研究演化脈絡：持久化、可版本比對、證據支撐的時序主軸與分支投影*

| 工具 | 說明 |
|------|------|
| `build_research_chronicle` | Trace how a field developed from its citation record: who was first, what built on what, lines, gaps |
| `read_research_chronicle` | Check claims about a field's history (who was first, who cited whom) and read stored chronicles. |

## 圖片搜尋
*生物醫學圖片搜尋*

| 工具 | 說明 |
|------|------|
| `search_biomedical_images` | Search biomedical images from NLM Open-i: X-ray, CT, microscopy, clinical photographs. |

## Pipeline 管理
*Pipeline 持久化、載入、排程、PRISMA 篩選紀錄*

| 工具 | 說明 |
|------|------|
| `save_pipeline` | Save a pipeline configuration for later reuse. |
| `list_pipelines` | List all saved pipeline configurations. |
| `load_pipeline` | Load a pipeline configuration for review or editing. |
| `delete_pipeline` | Permanently delete a saved pipeline and its execution history. |
| `get_pipeline_history` | Get execution history, a run's search record, or its persisted record set. |
| `schedule_pipeline` | Schedule a saved pipeline for periodic execution. |
| `unschedule_pipeline` | Remove the active schedule for a saved pipeline. |
| `pipeline_screening` | Screen a saved pipeline's records and report PRISMA 2020 flow counts. |

---

## 常用工作流程

### 快速搜尋
```
unified_search → fetch_article_details → prepare_export
```

### 系統性搜尋
```
generate_search_queries → Boolean query → analyze_search_query → unified_search
```

### PICO 搜尋
```
Agent P/I/C/O -> validate_pico_plan handoff -> unified_search(template:pico) / expanded Boolean
```

### 論文探索
```
fetch_article_details → find_related_articles + find_citing_articles + build_citation_tree
```

### 全文取得
```
get_fulltext → get_article_figures / get_text_mined_terms / get_institutional_link
```

---

*Total: 46 tools in 16 categories*
*Auto-generated by `scripts/count_mcp_tools.py --update-docs`*
