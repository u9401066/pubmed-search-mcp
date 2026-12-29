<!-- Generated from docs/guides/TOOLS_USAGE_GUIDE.zh-TW.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# PubMed Search MCP 工具使用指南

這是一份能力導向指南，目標是讓 agent 和使用者不用死背 46 個 MCP tool，也能穩定選到正確流程。

**語言**: [English](#/tools-usage-guide) | **繁體中文**

## 閱讀順序

1. 先用使用者意圖對應能力族。
2. 用 session tools 取回上一輪結果，不要要求模型記住所有 PMID。
3. 先確認 evidence set，再匯出引用或本機筆記。
4. 需要查精確工具名時，再看[完整工具索引](#/quick-reference)。

## 輸入格式與防呆

全部 46 個工具共用輸入契約（metadata `contractVersion: 4`）。系統會先自動校正
可確定原意的格式，再完整驗證參數，通過後才執行工具。建議優先傳原生 JSON；
`tools/list.inputSchema` 也會列出容器、數字與布林值的文字表示法；選項只列出標準值，
大小寫與空白不同的寫法仍會接受。

| 宣告的欄位 | 自動校正 |
| --- | --- |
| Object / array | 每個容器欄位可各包一層 JSON 字串，也接受 JSON 程式碼區塊 |
| 整數 | ASCII 十進位字串轉整數，可含前後 ASCII 空白 |
| 數字 | 有限十進位字串轉數字，仍檢查原本上下限 |
| 布林值 | `"true"` / `"false"`，忽略 ASCII 大小寫與前後空白；`"false"` 正確轉成 **false** |
| Enum / discriminator | 大小寫與前後空白校正後，必須唯一對應合法選項，包含 `kind`、`action` |
| PMID / PMCID / DOI | 各工具的單筆參數、`source.value`、session 欄位與批次使用共用規則，接受前綴、官方文章網址、前後空白與反引號 |
| PMID 清單 | 原生字串陣列、JSON 陣列字串、分隔文字、每行一筆的 Markdown 項目或編號清單 |

原本的 `fetch_article_details(pmids='["33053718", "36170657"]', output_format="markdown")`
可直接成功。`read_session(request='{"action":" SUMMARY ","include_history":"false",
"history_limit":" 10 "}')` 也只需一次呼叫。PMID 分隔文字支援逗號、空白／換行、
分號、直線及 `，`、`；`、`、`。Markdown 每行可用 `- 33053718` 或 `1. PMID:36170657`；
陣列與 Markdown 的每個元素只能是一筆識別碼。

PMID 網址限 `pubmed.ncbi.nlm.nih.gov/<PMID>/`；PMCID 網址限
`pmc.ncbi.nlm.nih.gov/articles/PMC<ID>/` 或舊式
`www.ncbi.nlm.nih.gov/pmc/articles/PMC<ID>/`；DOI 網址限 `doi.org`、`dx.doi.org`。
僅解析 HTTP(S) 官方文章網址，不允許帳密、明確 port、query、fragment 或其他主機；
解析不會連線抓取網址。Gene ID 與 compound CID 維持正整數 ASCII 字串。

五個批次工具（`fetch_article_details`、`get_citation_metrics`、`prepare_export`、
`save_literature_notes`、`build_research_chronicle`）會先驗證**全部**元素，才依首次
出現順序去重。空值、null、數字、布林值、巢狀或無效的陣列元素會拒絕整批。
原本支援 `last` 的工具仍可單獨使用；`fetch_article_details` 必須提供明確 PMID。
原始批次上限為 1,000 筆／100,000 文字字元；Chronicle 的證據集合另限 500 筆不同 PMID。

不猜欄位名稱、enum 同義詞、yes/no 或 1/0 布林值、科學記號、Unicode 數字、前導零
識別碼、檔名或不透明 ID。超出數字範圍會拒絕，不會截到上限。`query`、`pipeline`、
`config`、`unified_search.sources` 等純文字欄位保留各自語法，共用入口不重寫內容。
意義不明確的 string/container union 也保留字串分支。未知欄位、重複 JSON key、
NaN/Infinity、Python list 表示法仍會拒絕。容器字串上限為 1,000,000 字元，
schema 遞迴深度上限為 32。

Schema 宣告傳輸格式；可接受 JSON 文字的欄位會有一個字串分支說明，解析後的結構看原生分支。識別碼 format 和數字分支的 bounds 說明
解析後的驗證規則。一般 JSON Schema client 不一定執行這些語意檢查，server 會執行。
自動校正記錄在回應 `_meta.pubmed-search.normalizations`，只含欄位路徑與規則名稱
（最多 20 筆不同記錄），成功回應原有的 Markdown／JSON／TOON 內容保持相容。

參數錯誤會回傳 `isError: true`，並在 `structuredContent` 與文字回應提供相同資訊：

```json
{
  "status": "invalid_input",
  "executed": false,
  "errors": [{
    "code": "out_of_range",
    "path": "/request/history_limit",
    "message": "Use a value within the published bounds.",
    "expected": {"type": "integer", "minimum": 1, "maximum": 100}
  }],
  "error_count": 1,
  "truncated": false,
  "recovery": {
    "action": "correct_arguments",
    "retry_unchanged": false,
    "instruction": "Correct the reported fields using expected constraints, then call the same tool."
  }
}
```

路徑是**解碼後**參數的 JSON Pointer，例如 `/pmids/1` 代表第二筆。未知 key 不回顯，
改回傳所在物件與 `allowed_fields`；缺少或錯誤 discriminator 會指出 `kind`／`action`
及合法選項。最多列出 20 個不同問題，並附總數。PMID 批次的 JSON 語法、重複 key
及大小錯誤保留 `invalid_json`、`duplicate_key`、`input_too_large` 分類；整數／數字
union 接受十進位字串，含自由文字分支的 union 則保留字串原文。
Agent 應一起修正已列出的欄位，
保留其餘內容後重試一次，不要重送原錯誤參數，也不要只因工具失敗就重跑寫入操作。
只有參數驗證可宣告 `executed: false`；業務規則或 provider 錯誤沿用原本回應契約，
並不保證所有外部服務或業務錯誤都能靠一次參數修正解決。

分階段實作與驗證記錄見[Agent 輸入契約](design/AGENT_INPUT_CONTRACT.md)。

## 8 個能力族

![PubMed Search MCP 能力族地圖](images/tool-capability-map.svg)

| 能力 | 主要工具 | 何時使用 |
| --- | --- | --- |
| 搜尋入口 | `unified_search` | 使用者要找論文、文章、或先對主題做第一輪搜尋。 |
| 查詢智能 | `analyze_search_query`, `validate_pico_plan`, `generate_search_queries` | 需要 MeSH、agent-provided PICO handoff、同義詞擴展、或搜尋策略。 |
| 論文探索 | `fetch_article_details`, `find_related_articles`, `find_citing_articles`, `get_article_references`, `build_citation_tree` | 已有 seed PMID，要查脈絡、相關研究、引用網路。 |
| 全文與圖表 | `get_fulltext`, `register_fulltext`, `get_text_mined_terms`, `get_article_figures` | 需要文章段落、證據區段、實體標註、caption 或 image URL。 |
| 外部生醫資料 | `search_gene`, `get_gene_details`, `search_compound`, `get_compound_details`, `search_clinvar` | 問題從文獻延伸到 NCBI gene、compound、clinical variant。 |
| 評估與研究演化 | `get_citation_metrics`, `build_research_chronicle`, `read_research_chronicle` | 使用者問哪些重要、領域如何演進、或多主題比較。 |
| 持久化與 session | `research_workspace`、`read_session` 與八個 pipeline tools | 使用者要恢復、重跑、審計、排程、保存搜尋流程。 |
| 匯出與本機筆記 | `prepare_export`, `save_literature_notes` | 使用者要 Zotero/EndNote/BibTeX，或本機 Markdown/wiki 筆記。 |

## 意圖路由

| 使用者意圖 | 建議流程 |
| --- | --- |
| 快速搜尋文獻 | `unified_search(query=..., limit=...)` |
| 臨床 A vs B 比較 | Agent P/I/C/O -> `validate_pico_plan` -> `unified_search(pipeline="template: pico...")` |
| 系統性回顧起手式 | `analyze_search_query` -> `generate_search_queries` -> PubMed 完整集合：`unified_search(sources="pubmed", options="all")` -> 逐頁讀取 -> `pipeline_screening`；其他來源：`unified_search(options="systematic")` |
| Provider-native 語意檢索 | `unified_search(sources="openalex", options="native_semantic")` |
| 深挖重要論文 | `fetch_article_details` -> `find_related_articles` / `find_citing_articles` / `get_article_references` |
| 全文 synthesis | `get_fulltext` -> `get_text_mined_terms` -> 結構化摘要 |
| Zotero handoff | `prepare_export(pmids="last", format="ris")` 或 Zotero Keeper import tools |
| 本機知識庫筆記 | `save_literature_notes(pmids="last")` |
| 接續一項文獻調查 | 用 `research_workspace` 的 `read` 讀回決策、可用的來源查詢與待辦。[接手案例](#/advanced-workflows-zh#%E6%8E%A5%E7%BA%8C%E7%A0%94%E7%A9%B6%E5%B7%A5%E4%BD%9C%E5%8D%80) |
| 可重複搜尋流程 | `save_pipeline` -> `unified_search(pipeline="saved:<name>")` |
| 多個 agent 分工篩選或擷取；找反證、衝突、共識或證據缺口 | `evidence_ledger`：`create` -> `seed`（PMID、已存 pipeline 或目的搜尋）-> 每個 agent 反覆 `next_batch` / `record` -> `summary` -> `check` -> `close` |
| 交付證據表或附引用的答案 | `evidence_check(items=[{pmid, quote, number}], expected_pmids=[...])`，修正回報的問題後再交付 |

Zotero Keeper 應維持在外部整合邊界。PubMed Search MCP 負責產生 official RIS/MEDLINE/CSL JSON、local RIS/BibTeX/CSV/MEDLINE/JSON 匯出與本機 wiki notes；Zotero 匯入、duplicate 處理、library-specific policy 交給 Zotero Keeper 或其他 client。

## Shell 指令 `pubmed-search`

有 shell 的 agent 可以把整批結果存成檔案，不必逐頁讀回應。`pubmed-search` 呼叫與上述工具相同的服務，用 `uvx -q --from pubmed-search-mcp pubmed-search ...` 執行；已安裝套件時直接用 `pubmed-search`。伺服器連線時送出的指令會寫明執行中的版本（`pubmed-search-mcp@<版本>`），讓 uvx 重用伺服器的環境。從原始碼目錄、本機檔案或 git 安裝的 stdio 伺服器，改為寫明自己的 `pubmed-search` 路徑，因為已發布的版本可能沒有這些改動。HTTP 伺服器一律寫已發布的版本，因為用戶端可能在另一台機器。

要存檔、過濾、計數或合併大量紀錄，只讀全文的某些部分，或在腳本中查核參考文獻時，用指令。只想先看幾篇、需要 PubMed 以外的文獻來源，或需要留下紀錄時（pipeline、PRISMA-S、證據帳本、編年史），用 MCP 工具：指令不保存研究狀態。

| 指令 | 輸出 |
| --- | --- |
| `search QUERY` | 照原樣執行 PubMed 查詢；PubMed 解讀不同之處寫在 stderr。只有一種情形會改寫：PubMed 不認得作者的姓、只搜尋了名字縮寫時，把姓名加上引號（見 `ran:`）。不認得的姓後面若是完整的名字加縮寫（`Katzenbacher Ulrich M[au]`），也可能是另一個詞加上人名 `Ulrich M`，因此查詢不改，警告會說明 PubMed 略去了這個姓氏，並寫出該用的形式：`"Katzenbacher Ulrich M"[au]`。預設 50 筆，可用 `-n N` 或 `--all`（上限 100,000 筆）。`--type rct,meta`、`--since`、`--until`、`--sort relevance\|date\|citations`（引用數排序涵蓋整個集合；若 `-n` 切在引用數相同的紀錄之間，stderr 會說明）。`--file` 每行執行一個查詢，合成一張表，附加 `query` 與 `hits` 欄位；沒有結果、或結果都被篩掉的行也保留一列，`pmid` 留空；無法使用的行不會中斷其他行（結束碼 3）。各行的讀法與 `count` 相同：開頭一個詞加冒號就是該行的名稱，論文標題也一樣（要搜尋整個標題，請在前面加上行號：`3: 標題`，`query` 欄就是 `3`；沒有名稱或編號的行，該欄是查詢文字），可能原本是查詢字詞的名稱（在標題或一般文字之前，且沒有其他行引用的詞）會列在 stderr；好幾行共有的問題只說一次。同名的行列為 `名稱 (line 1)`、`名稱 (line 2)`，此時 `#名稱` 不指任何一行。`--grep REGEX` 只保留相符的紀錄：在標題、摘要的一個段落（摘要沒有分段時為全文）、一個 MeSH 標題（`--fields` 寫明 `mesh_full` 時含副標題）、一個文獻類型或一個關鍵詞之內比對；`match` 欄列出相符處的文字，並說明排除了幾筆，`--file` 也一樣；`12579` 也會找到 12,579、12 579 與 12·579，`0.65` 也會找到 0·65。給多個 `--grep` 時，每個樣式都要在同一筆紀錄中相符，但不必在同一處。`--screened IDS/FILE` 在套用筆數上限之前排除已讀的紀錄，stderr 會說明排除了幾筆；使用 `-n` 時只在前 9,999 筆結果中比對。已知的引用或標題請用 `check-refs` |
| `count QUERY...` | 每個查詢一行：筆數、PubMed 的解讀、沒找到的詞；MeSH 標題不存在時，stderr 會寫出正確的標題；PubMed 沒有採用某個欄位標籤、距離（如 `[tiab:~3]`）或萬用字元時也會寫出：PubMed 沒有 `?`、`#`、`$`，`*` 之前不到 4 個字元（含空格）時也會忽略它（`fat*` 只找 fat，`"in vi*"` 有效）。PubMed 會忽略放在括號後的標籤 `(a OR b)[tiab]`；若是它沒有的標籤，如 `(a OR b)[abstract]`，則當成以 AND 連接的詞來搜尋。每個詞都要各自加標籤。`--file` 讀取 `名稱: 查詢` 的檔案，可用 `#名稱` 引用；`--seeds IDS`（檔案或 `a,b,c`）列出每行漏掉哪些已知文獻，合起來能找到全部的最少行數，以及只用 `AND` 與 `NOT` 組合其他行的那一行，是因哪幾行而漏掉各篇文獻。`--since` 與 `--until` 限制每一行的年份，與 `search` 相同；不在這些年份內的已知文獻會另外列出。`--compare A B` 另外計算 `A AND B`、`A NOT B`、`B NOT A`；要比較另一對就再給一次。QUERY 若正好是 `--file` 中某一行的名稱，會被拒絕。`--fields line,count` 不印查詢與解讀 |
| `fetch ID...` | 依 PMID、PMCID 或 DOI 取得紀錄；`--grep` 與 `search` 相同。`--format text` 印成方便閱讀的文字，見下方。欄位有 `abstract` 時，stderr 列出 PubMed 沒有文字、PMC 有收錄的更正或撤稿公告；請用 `fulltext` 一次讀一篇，因為 PMC 網頁只在要求單篇時讀取。PubMed 沒有紀錄的 DOI，stderr 會附上 Crossref 的網址，那裡可能有 |
| `fields` | 每個欄位的意思 |
| `sources` | 本軟體可能連線的所有外部服務、用途，以及在這台電腦上是啟用、未啟用或缺少設定（只列變數名稱，不顯示內容）。`--role fulltext` 依詢問順序列出全文服務。不發出任何請求。資源 `pubmed://sources` 內容相同，說明見[外部服務清單](#/external-services-zh) |
| `citing`、`refs`、`similar ID...` | 所有相連的紀錄，附加欄位標明屬於哪一篇輸入文獻。`--match QUERY` 只保留同時符合該 PubMed 查詢的紀錄：`'1[uid] OR 2[uid]'` 可查許多論文中哪些引用了這幾篇，`'all[sb] NOT review[pt]'` 可排除某一類型，`'"2015/03/02"[crdt] : "3000"[crdt]'` 只留某日起進入 PubMed 的紀錄（`--since` 與 `--until` 只接受年份），`'review[ptyp:noexp]'` 只留該類型本身，不含其下的類型。`--fields +listed_by` 標明引用由誰列出：`pubmed`、`icite` 或 `elink`：只有 NCBI 的 ELink 列出，在引用論文的 PubMed 紀錄裡依 PMID 或 DOI 都找不到。這種引用常是錯誤配對，有時是被引用的書或某篇回顧的另一個版本，寫出的列中有這種引用時，stderr 會逐筆列出。依兩筆 PubMed 紀錄的日期，被引用的論文比引用它的論文新一年以上時，stderr 也會列出：引用的是較早或未發表的版本，或配對有誤；兩者都留在清單中。清單不需讀取紀錄時（`--fields pmid`、`shared --edges`），只比較 PMID 較大的被引用論文，因此不含 PubMed 晚了多年才收錄的引用論文。使用 `refs` 與 `shared` 時，若某筆參考文獻的 DOI 在 PubMed 有紀錄，但依 PubMed 所寫的第一作者或標題都無法與引用文字對上，stderr 會列出這些紀錄：它們不計入，因為這種 DOI 常是錯的，但有些確實是被引用的論文，只是作者姓名寫法不同、標題被截短或翻譯，或標題不到三個詞而未比對。`expand` 會略過這類紀錄，不另外列出。引用某篇論文的書籍與章節不會列出；書籍與章節被誰引用只有部分記載`--screened IDS/FILE` 在套用筆數上限之前排除已讀的紀錄。NIH iCite 列為引用自己的論文不列入清單，但會在 stderr 指出，因為 iCite 的引用數包含它。NCBI 的 ELink 沒有回應時，仍會寫出 PubMed 紀錄與 iCite 的連結，stderr 說明缺少只有 ELink 才有的連結，結束碼為 3。相連的 PMID 沒有 PubMed 紀錄時只在 stderr 指出，不算失敗。`refs` 依 PubMed 的順序列出參考文獻，之後是只有 iCite 列出的；列號不是參考文獻編號，編號請看 `fulltext ID --section references`。 |
| `shared ID...` | 多篇論文共同引用的文獻（`--min`）及彼此的引用關係；`--edges` 列出引用配對，欄位為 `citing`、`cited` 與 `listed_by`，也可用於兩個檔案之間（`shared reviews.tsv trials.tsv --edges`），不接受 `--fields`、`--min` 與 `-n`。同一著作刊登於多個期刊時只算一次，見下方；`--by-pmid` 則每個 PMID 各自計算 |
| `expand --included ID...` | 這些論文引用的、引用它們的，以及相似的文獻，合成一份排名：與 `evidence_ledger` 的 `expand` 相同的候選，不需要帳本。`--screened F` 排除已讀的紀錄。`--type`、`--untagged` 與 `--match QUERY` 的用法與 `citing` 相同，在套用筆數上限之前篩選；要依標題與摘要的文字篩選：`expand --included seeds.txt --all --fields pmid -o e.tsv; fetch e.tsv --grep REGEX`。`--min-links 2` 只留下與其中兩篇以上有引用關係的紀錄，不分方向，每篇只算一次；`--no-similar` 不列 PubMed 相似文章。`links` 是有引用關係的篇數，`linked_to` 列出是哪幾篇與方向（`cites:PMID`、`cited_by:PMID`、`similar_to:PMID`），`--fields +listed_by` 列出引用的來源。輸入的論文本身不列出，它們彼此的引用數寫在 stderr。預設 50 筆，可用 `-n N` 或 `--all`；使用 `--min-links` 時列出全部。總數是套用 `--since`/`--until`、`--type` 與 `--match` 之後的數字，並說明各排除了幾筆 |
| `fulltext ID...` | Markdown 全文，含補充資料的圖表說明與參考文獻；`--toc`（章節、長度與圖表標題；加上 `--section NAME` 時只列該章節的各部分）、`--section NAME`（只給 `--section abstract` 時從 PubMed 讀摘要，不等全文）、`--skip NAME`（略去某章節，可重複）、`--table 1,3`（編號或標籤，或 `all`，或表格所在的章節標題，否則是表格標題或章節標題中的字，例如 `baseline`，stderr 會說明選了哪些表格；搭配 `--format tsv` 時，要求多個表格或這些字選到多個表格，每行會先列出表格標籤，只有一個表格時則只有儲存格）、`--grep REGEX`（符合的句子，包括表格註解中的句子，以及表格列，附位置；`columns` 是該列的欄名；來源沒有標出標題列，或欄名與儲存格數目不同時，改為說明這一點（`5 headings for 4 cells: not aligned in the source`，用 `--table` 可看兩者）；`where` 寫出來源看得出的上方一列：該列縮排在哪一列之下（`indented under`），或上方最近一個有標籤、有空格而本列有值的列，多半是它的變項，有時是前面的參考組；樣式含大寫字母時區分大小寫；給多個 `--grep` 時，符合任何一個的段落都會印出（紀錄則是每個都要相符），stderr 寫出各有幾處；參考文獻中的符合處只在 stderr 列出數量，加上 `--section references` 才會印出；`--fields +cites` 另外列出該句、該列或該圖說引用的參考文獻，寫成 `12:PMID`、`12 (doi ...)` 或 `12 (no PMID)`，前面是參考文獻清單的編號或名稱，沒有時是在清單中的順序；Cochrane 回顧的連結指向研究名稱，該研究的每篇報告都列在這個名稱之下（`ANISA 2016:PMID`；`Lee 2019 (no PMID, 2 entries)` 表示有兩篇沒有 PMID）；只採用文章 XML 裡的連結，以及 `3-5` 這類範圍中兩端連結之間的編號，來源無法確定這些編號時，會在已連結的文獻旁註明 `1-4 (only the linked ones listed)`；讀不到引用的文章會在 stderr 列出並說明原因：沒有讀到全文、全文來自網頁或 PDF、沒有連結指向參考文獻清單的條目，或來源沒有連結）。表格的每一列寫成 `\| 儲存格 \| 儲存格 \|`（儲存格中的直線寫成 `\\|`），來源在表格開頭標出的標題列之下有一行 `\|---\|---\|`，因此存檔後每一列表格都以直線開頭；標題列中的 `←` 表示該欄屬於左邊的標題。取得的全文若是 PubMed 紀錄的較早版本（例如 preliminary report），stderr 會說明。圖說之下印出圖片網址；找不到、查詢沒有完成，或 PMC 要求瀏覽器驗證時會說明，最後一種也寫在 stderr，請過幾分鐘再試。不截斷；所有 ID 一次給完，不要每篇執行一次（`fulltext ID ID ID -o texts/ --images`），讀完一篇就輸出一篇；`-o DIR/` 每篇寫成一個檔案，資料夾不存在時會建立；多篇文字輸出到沒有副檔名的新名稱時也一樣（`-o all.md` 仍是一個檔案），摘要中每個檔案一行，寫出大小、存下的圖片數與文字來源；stderr 用一行指出適用於這些文字的選項，加上 `-q` 時不印。`--images` 另把圖檔存進該資料夾，只從 PMC Open Access 檔案與 PMC 圖片伺服器下載，每張最多 20 MB、每篇最多 60 MB。文章有更正或撤稿時，會附上公告的說明，讀不到時指出去哪裡看；說明被截短，或提到表格或圖時，會接著寫出完整公告在哪裡。文章標題之下會列出補充檔案，附上它們在 PMC Open Access 檔案中的網址，沒有時附文章頁面（用 `--supplement` [讀取](#補充檔案)）；來源沒有圖時也會說明（正文中沒有圖號與圖說的圖片列為 `Image 檔名`）；多篇搭配 `--grep` 或 `--toc` 時，stderr 用一行列出哪些文章有這類檔案。`--skip introduction --skip discussion --skip 'back matter' --skip references` 會印出其餘全部內容。`--skip` 接受與 `--section` 相同的名稱，多個可用逗號分隔；文章沒有該章節不算錯誤，在所有文章中都沒有略去任何內容的名稱會列在 stderr。來源放在被略去章節下的表格會一併略去，stderr 會列出這些表格與讀取它們的指令。「Results and discussion」這類兩部分合一的章節要兩個名稱都給才會略去，只是含有該字的標題（例如 Discussion topics）會保留。搭配 `--table` 時，會從所選的表格中去掉，並在 stderr 列出。改用 `--section` 挑選時，這些名稱都不涵蓋的標題也會缺少。`--section results` 會指出正文連結到、但來源放在其他標題下的表格。來源表格有列沒有出現在文字中時，stderr 會指出哪個表格不完整，結束碼為 3。沒有來源提供全文時，約 15 秒內回覆該文章自己的頁面、原因、沒有等到的來源，以及其他來源提供的連結（未經查核，可能是其他版本），並印出標為 ABSTRACT ONLY 的摘要，來源有參考文獻時一併印出（結束碼 3）；只有來源標為開放的副本或正在下載的檔案會等更久，最多 60 秒。一次讀多篇時，沒有全文的每篇只有一行：主要原因，以及其他來源列出的免費副本（未經查核），沒有時則是要打開的頁面；多篇共同的事在最後只說一次，例如哪些要單獨執行，因為 PMC 的文章頁面只在讀單篇時讀取；存下的摘要，標題也會這樣寫。PMC 限制流量或沒有及時回答時，該篇會再問一次；仍然失敗就列在最前面，標明是暫時失敗，請重新執行。單篇的 PMC 頁面要求瀏覽器驗證時也是暫時失敗，請過幾分鐘再執行。使用 `--images` 時，圖片網址只在 PMC 頁面上的文章會列出，並附上其中一篇的指令 |
| `trials` | ClinicalTrials.gov 的註冊紀錄。用 `--condition`、`--intervention`、`--term`、`--sponsor`、`--status`、`--allocation`、`--phase`、`--results yes\|no`、`--since`/`--until` 搜尋（年份依 `--date`：預設 `start`，另有 `primary-completion`、`completion`、`registered`、`results`），預設 50 筆，可用 `-n N` 或 `--all`，並列出註冊庫的總數；或用 `trials NCT...` 讀取指定編號（參數、檔案或 `-`，也能讀文獻的 `registry` 欄位；其他註冊庫的編號見下方）。`--papers` 每個試驗與論文的配對一行，見下方；`--outcomes` 與 `--adverse` 列出指定編號已公布的結果與不良事件，見下方 |
| `mesh TERM...` | 每個詞的 MeSH 標題（沒有則為 `none`）；該詞是標題（`heading`）、同義詞（`entry_term`），或只有部分相符（`partial`）並列出候選；可直接用的查詢子句、編號、樹狀碼、上下位標題與同義詞。先比對輸入的原拼法，再比對 PubMed 的讀法（`TNF-α` 讀作 `TNF-alpha`，並去除變音符號），最後才比對單複數與連字號的變化；`matched_term` 列出實際相符的拼法。`--file` 每行一個詞。`year_introduced` 是 NLM 歷史註記開頭的年份：`2017(1991)` 表示 2017 年的標題，1991 年已有較早的形式；`2004, 1963-1993` 表示 1963 至 1993 年也曾是標題；註記開頭沒有年份時留空，1960 年代的標題大多如此。`--fields +previous_indexing,all_narrower` 另外列出 NLM 先前用來標引此概念的標題與年份，以及其下所有層級的標題（`[Mesh]` 也會一併搜尋）。`mapped_to` 是增補概念（supplementary concept）的紀錄實際標引的標題（stderr 也會寫出），`pharmacological_actions` 是物質藥理作用的標題。`entry_terms` 略去只是把另一個詞調換語序的同義詞（`Neoplasm, Malignant`）；`--fields entry_terms` 列出全部。優先使用已安裝的詞彙庫；未安裝時改用 NCBI 的 MeSH 資料庫，它不提供 `all_narrower`。stderr 會說明來源與缺少的項目：由 0.25 或更早版本安裝的詞彙庫沒有 `mapped_to` 與 `pharmacological_actions`，由 0.23 或更早版本安裝的也沒有年份與先前標引，執行 `pubmed-search-mcp-mesh update` 或等下一次自動檢查重建後才有 |
| `check-refs FILE` | 參考文獻可以每行一筆、編號（`1.`、`1)`、`(1)` 或 `[1]`），或以空行分隔並把續行縮排；可讀 Vancouver、AMA、APA、Harvard、MLA、Chicago、Nature 與 Elsevier 格式；每筆一個判定：`OK`、`FIX`、`RETRACTED`、`CONCERN`、`CORRECTED`、`NOT_FOUND`、`UNSURE`、`NOT_CHECKED`。`wrong_fields` 列出需要更正的欄位；已撤稿或有更正的論文，判定會是該通知，欄位錯誤仍列在這裡。`--format jsonl` 另有 `corrections`、`notices` 與比對到的 `record`（含 DOI）；`UNSURE` 時該紀錄可能是另一篇，`wrong_fields` 留空，差異列在 `differences`，`corrections` 為空。沒有紀錄的 `UNSURE` 表示讀不出標題、期刊或年份，查無結果不足以判斷。一筆裡看似有兩篇參考文獻時也是 `UNSURE`，請把每篇各放一行。表格只顯示每筆參考文獻的開頭；`--fields +reference` 會列出全文。`n` 是順序，`number` 是清單自己的編號，編號有缺號時兩者不同。對應到同一筆紀錄的各筆會在 stderr 列出 |
| `check-quotes FILE` | 每行一段引文（PMID、tab、引文；只寫引文則尋找出處，見下方），與 `evidence_check` 相同，逐字比對 PubMed 的標題與摘要：`OK`、`FAIL`、`NOT_FOUND`、`RETRACTED` 等；屬於紀錄本身的判定，`detail` 仍會說明引文是否逐字相符。上下標的各種寫法都算相符；少了上標而使數字改變（`10^5` 寫成 `105`）則為 `FAIL`，並寫明原因；引文從一個詞或數字的中間開始或結束（從 `nonsignificant` 截出 `significant`、從 `900 000` 截出 `900`）也是 `FAIL`，並列出完整的詞。`FAIL` 會列出紀錄中最接近的一段，或列出引文中有哪一部分、缺哪一部分，或說明沒有相近的內容。省略號前後的部分會分別判定 |

- **輸入：** 識別碼可以是參數、檔案，或 `-`（stdin）。含 `pmid` 欄位（沒有時用 `pmcid` 或 `doi`）的 TSV、CSV、JSONL 可直接使用，因此凡是印出 `pmid` 欄位的指令，輸出都能接到下一個指令；`count`、`fulltext`、`shared --edges` 沒有這一欄。
- **輸出：** TSV，前幾欄固定為 `pmid year journal type integrity citations title`。`--fields abstract,doi` 選欄位，`--fields +doi` 增加欄位；每個欄位的意思用 `pubmed-search fields` 查，只查一欄用 `pubmed-search fields NAME`；說明紀錄與輸入文獻關係的欄位一定保留。`registry` 是 PubMed 記載的試驗註冊號與資料庫編號；加上 `?` 的是只出現在標題或摘要的試驗編號（`ISRCTN17896007?`），可能屬於另一個試驗。PubMed 只列出數字的編號，前面會寫出資料庫名稱（`ChiCTR 1800016396`）。`refers_to` 是評論、勘誤或撤稿聲明所針對的文章（`comment_on:21807543`）。`journal` 對書中章節（GeneReviews、StatPearls）寫成 `book: 書名`，整本書寫成 `book`，依期刊統計時不會把書當成期刊；`type` 仍是研究設計。值中的 tab 與換行變成一個空格；未知的值留空，不會猜測。標題中的特殊空格照 PubMed 原樣保留。一格有多個值時以 `|` 分隔。`--format jsonl` 保留換行，未知為 `null`。`--format text`（`search`、`fetch`、`citing`、`refs`、`similar`、`shared`、`expand`）供閱讀：第一行是 PMID、年份、期刊、類型、第一作者與 integrity，接著是標題與完整摘要（每個有標籤的段落一行；PubMed 只有 `OtherAbstract` 時，例如 PIP 寫的或其他語言的摘要，改印其類型與語言，不印內文），最後以 `名稱: 值` 列出 `--fields` 中其他有值的欄位，以及紀錄與輸入文獻的關係；`search --file` 中沒有紀錄的一行寫 `no record`，沒有執行的寫 `not run`；這種輸出不能接到下一個指令。摘要很多時會很長，請用 `-o abstracts.txt` 存檔再分段讀。`first_author` 與 `last_author` 也是欄位，`--fields all` 時排在較早的欄位之後；最後作者可能是團體，PubMed 只保留部分作者、或可能只保留部分時留空（1984 到 1995 年的 10 位、1996 到 1999 年的 25 位）。`--fields` 中不認得的名稱會被拒絕，並列出最接近的欄位。`-o FILE` 寫入檔案，並印出一行各類型筆數、一行 PubMed `[pt]` 在這批紀錄中的筆數（隨機試驗、系統性回顧、統合分析、回顧、病例報告），以及已撤稿或有疑慮的文章與其通知（超過五篇而檔案有 `integrity` 欄時只寫筆數）。兩行筆數不同，因為 `type` 把每筆歸入一類，而一筆紀錄可以有好幾個標記。`-q` 不印欄位名稱、摘要與結尾行，但問題，以及「找到的比寫出的多」，一定會說明。
- **執行較久時：** 超過 15 秒後，stderr 會說明讀到哪裡。時間限制（`timeout 100 pubmed-search ...`，即 SIGTERM）只會停止讀取紀錄，所有列仍會寫出：還沒讀到的只有 PMID 與所屬的輸入論文，stderr 寫明筆數，結束碼為 3（`timeout` 本身回傳 124）。數千列需要多幾秒寫完，期間再收到信號也不會中斷，只有在終端機按 Ctrl-C，或讀取端 5 秒沒有取走任何資料才會。這時請用 `-o FILE`，因為時間限制也可能一併結束管線後面的程式。還不知道相連的 PMID 之前中斷，則不寫任何資料。
- **計算關聯數：** 最後一欄（`--fields all` 時為 `first_author` 的前一欄）列出該筆所屬的輸入論文，以 `|` 分隔。兩組論文各引用至少兩篇：
  `for g in a b; do pubmed-search citing $g.txt --fields pmid | awk -F'\t' 'split($NF, tied, "|") > 1 {print $1}' | sort > $g.two; done; comm -12 a.two b.two`
- **`year`：** 期刊當期的年份，照 PubMed 所印。跨兩年的一期取第一年；沒有當期資訊的文章取電子版年份；書中章節有自己的年份時用它。`--since` 與 `--until` 比對 PubMed 的出版日期（紙本或電子版），因此可能出現 `year` 差一年的紀錄；`--date issue` 只保留 `year` 在範圍內的紀錄。`epub_date` 是電子版出版日，`issue_date` 是當期日期，精確程度照 PubMed 所有。`crdt`（PubMed 歷程中的 entrez）是紀錄進入 PubMed 的日期，在那之前的檢索不可能找到它；但書籍與章節的這個日期是最近一次修訂（StatPearls、GeneReviews）或出版的日期，看不出 PubMed 何時開始收錄；較晚補收的舊文章，`edat` 可能是出版日期。`notice_dates` 是每則相連通知的 `crdt`，`notice_titles` 是其標題。`received` 與 `accepted` 是期刊收到與接受稿件的日期，出版社沒有提供給 PubMed 時為空。
- **作者：** `authors` 是姓與完整名字，團體作者也在其中。`author_details` 依序列出每位作者的 `name`、`group`（團體作者為 true）、`orcid` 與 `affiliations`；在 jsonl 是清單，在 TSV 儲存格中是同樣內容的 JSON。`orcids` 只列出有 ORCID iD 的作者，格式為 `姓名:ID`。2013 年以前的文章，PubMed 多半只有第一作者的單位，更早的常常完全沒有；PubMed 沒有某位作者的 ORCID iD，不代表他沒有。
- **`grants`：** PubMed 列出的每項補助，含 `id`、`acronym`、`agency` 與 `country`，照原樣；在 jsonl 是清單，在 TSV 儲存格中是同樣內容的 JSON。同一計畫可能有幾種寫法（`U01 CA084294`、`CA084294`）；空白不代表研究沒有經費補助。
- **`mesh_full`：** MeSH 標題連同副標題，主要主題前有 `*`：`Midwifery/economics/*methods`；`mesh` 只有標題本身。`--fields` 寫明這一欄時（`all` 不算），`--grep` 改讀它而不讀 `mesh`：`--grep 'midwifery.*methods'`。
- **`substances`：** 紀錄中的物質，附登記號與 MeSH 編號：`Oxaliplatin [04ZR38536J; D000077150]`；沒有登記號時只有 MeSH 編號。其後是其他增補概念（治療方案、罕見疾病、生物、族群）。名稱可能是化學名或舊名，所以請用 `mesh` 給的編號來找。PubMed 尚未標引的紀錄留空。
- **`integrity`：** 只有一個詞，取最嚴重的一項，順序為：`retracted`；`partially_retracted`；`expression_of_concern`；`corrected`（有勘誤，或 PubMed 當成勘誤收錄的編輯註記，只有 `notice_titles` 分得出來）；`updated`（沒有通知，但 PubMed 連到另一個版本：較新的版本，或文章曾重新刊登，包括 PubMed 同時標為勘誤的「更正後重新刊登」文章）；其餘為 `notice_record`（紀錄本身就是撤稿聲明、勘誤或關切聲明，不是研究）或 `none_found`。`none_found` 表示紀錄沒有連到任何通知。少數勘誤只用出處或 DOI 指出原文，PubMed 因此兩邊都沒有連結：`check-refs` 與 `verify_reference_list` 會依期刊與標題字詞尋找，每 50 筆參考文獻檢索一次，只有勘誤指明的正是這篇論文、且不符合其他論文時才回報。出處只有起訖頁碼，或只有期刊、卷、期時，勘誤標題還須包含論文的完整標題才算。標題沒有重複原文標題的勘誤找不到。`fetch` 與 `check-quotes` 不會尋找這類勘誤。有更正的論文仍是有效證據，因此請排除 `retracted` 與 `notice_record`，不要只留 `none_found`。有些在正式刊登前撤下的文章，PubMed 只標「Retraction Notice」，因此也是 `notice_record`。
- **`marks` 與 `notice_pmid`**（用 `--fields +marks,notice_pmid`）：`marks` 列出全部標記，PubMed 有通知的 PMID 時一併附上，例如 `retracted:38552648|replaced_by:38548406` 或 `expression_of_concern:N|corrected:N`。連到另一個版本的 PMID 不是通知，因此用不同的詞：`replaced_by`、`newer_version`、`republished_in`、`republished_from`（PubMed 也用這種連結指向通知）與 `retracted_and_republished_in`（紀錄沒有撤稿連結時，PubMed 沒有說明它是通知還是取代的文章；沒有 PMID 時，連結指向紀錄自己的 DOI）。PubMed 只有引用文字而沒有 PMID 的通知，會附上該引用：`corrected (no PMID: Lancet. 2011 Jan 29;377(9763):382)`；`(PubMed names no notice)` 表示 PubMed 只標了類型，沒有指出通知。預印本沒有 `newer_version`，不表示沒有正式發表，因為 PubMed 並非每篇都有連結；顯示 `integrity` 或 `marks` 時，stderr 會寫出這種預印本有幾篇，用 `similar PMID` 或搜尋標題可能找得到正式論文。通知的 `republished_article` 是它所通知的那篇文章的新版本。`notice_pmid` 只列出 `integrity` 那個詞所依據的通知。`notices` 列出每則通知的期刊、日期與 PMID；PubMed 沒有提供時寫 `no PMID`。
- **`type`：** `rct`、`clinical_trial`、`non_randomized_trial`、`meta_analysis`、`systematic_review`、`systematic_review_meta_analysis`、`review`、`guideline`、`observational`、`trial_protocol`、`review_protocol`、`case_report`、`editorial`、`comment` 等；看不出設計時留空（JSONL 為 `null`）。結尾的 `?` 表示 PubMed 尚未標記，設計是從標題或摘要讀出的；重複試驗標題的評論或回覆為 `comment?`，標題或摘要只預告研究者為計畫書（protocol）。PubMed 也把計畫書與試驗的後續分析標為試驗：`rct|protocol?` 與 `rct|secondary_analysis?` 保留原標記，並列出標題或摘要自述的角色，用 `$4 == "rct"` 即可排除。單獨的 `secondary_analysis?` 是 PubMed 尚未標記的試驗次級、事後、次群組或合併分析。只標出論文自述的角色，因此沒有標示不代表它是主要報告。`--type` 依 PubMed 的標記，並包含 PubMed 歸在其下的較窄類型（`meta` 也找到 Network Meta-Analysis），新紀錄常還沒有，有些則只有別的標記（例如統合分析只標為 Systematic Review）；stderr 會說明同一查詢與年份中有幾筆在標題或摘要自述為該類型卻沒有該標記，`--untagged` 可一併列出，並以加 `?` 的自述類型顯示（適用 `rct`、`trial`、`meta`、`systematic review`）。要涵蓋多種寫法請用樣式比對：`awk -F'\t' '$4 ~ /meta_analysis/'`。
- **合併的版本（`shared`）：** 標題相同（不計拼法與標點）、同年、期刊不同，而且前幾位作者有共同者時，算同一著作。詞的分寫不影響（`health care`、`healthcare`）。`pmid` 是輸入論文中最多篇引用的版本，相同時取最小的 PMID；`co_published` 列出其他版本，`versions` 列出每個版本的期刊與引用它的論文，`merged_on` 列出年份與共同作者。`near_identical` 列出標題幾乎相同但分開計算的文獻與原因（年份不同、同一期刊、作者不同，或標題有差異），也列出前幾位作者相同、同時刊登在兩份期刊，而且一個標題大致包含另一個的文獻；標題只差在數字的是不同的部分或版次，不列出。同一篇 Cochrane 回顧的各個版本（DOI 中的 CD 編號相同）不論標題與年份都會列出，要用 `--merge` 才會只算一次。原因以 `same leading authors` 結尾的配對，常是同一文件用了兩個標題或年份。stderr 會列出這些配對；讀過後，確定是同一著作的可用 `--merge "18948368,18963350 26464394,26477702"` 只算一次，各自已合併的版本也一併算入。兩者合計才達到 `--min` 的配對寫在 stderr。
- **試驗：** `--fields` 涵蓋註冊資料擷取需要的所有欄位，`--fields all` 全部印出：`arms`（類型、名稱、介入）與 `arm_descriptions`、`intervention_descriptions`，`masking`（含誰被遮蔽），`primary_outcomes` 與 `secondary_outcomes`（含時間點），`primary_outcome_descriptions` 與 `secondary_outcome_descriptions`（註冊庫對各結果的說明文字），開始、主要完成與完成日期（各有 `_type`），`submitted_date`（首次送交註冊庫），`registered_date` 與 `results_date`（首次公開的日期），`sponsor`、`countries`、`keywords`、`secondary_ids`、`org_study_id`（委託者自己的研究編號）、`acronym`；完整清單見 `trials -h`。值是註冊庫自己的代碼（`NA` 是它的「不適用」），`enrollment_type` 標明人數是實際（`ACTUAL`）或預估（`ESTIMATED`）。`result_pmids` 包含試驗委託者登記為結果、而且引用的年月不早於試驗開始的文獻，以及 PubMed 中在資料庫編號欄、標題或摘要寫有該編號、標記為試驗，而且標題與摘要沒有說明是計畫書或試驗設計論文、次要分析或回顧的論文；沒有自己說明的次要分析也會在內。`result_sources` 逐筆標明 `registry`、`pubmed` 或兩者，PubMed 沒有完整回應時為 `pubmed incomplete`；其後是不利於把該論文當作結果報告的理由：`25058217:pubmed:before_completion` 早於主要完成日期，最多是期中或基線報告；`3_trials` 表示論文寫有這麼多個註冊號，可能是合併分析，或談的是另一個試驗；`another_trial` 表示委託者登記的論文寫有別的註冊號，卻沒有這一個；`protocol`、`review`、`comment` 等是委託者登記的論文對自己的說明；`not_in_pubmed` 表示 PubMed 沒有這個 PMID 的紀錄。沒有標記只表示沒有發現上述情形，不表示該論文報告了試驗結果。只有這類論文的試驗，stderr 會列出。這兩個欄位要為每個試驗查 PubMed；大量資料若要快速列出，請用 `--fields` 選擇其他欄位。留空表示沒有論文與該註冊連結，不表示沒有發表。較早的，或日期不足以判斷的（例如只有年份，且與試驗開始同年），放在 `doubtful_pmids`。註冊庫由機器連結的文獻可能談的是別的事，放在 `derived_pmids`（`--fields +derived_pmids`）。ClinicalTrials.gov 對同一位址每分鐘約接受 50 次請求，大量資料會依這個速度讀取，每次 1,000 筆。
- **其他註冊庫的編號：** 可辨認 jRCT、UMIN、JapicCTI、ISRCTN、荷蘭註冊庫（NTR、NL、NL-OMON）、ACTRN、ChiCTR、CTRI、EudraCT、CTIS、DRKS、IRCT、PACTR、TCTR、KCT、SLCTR 與 RBR。辨認試驗的是數字，數字屬於它前面最近的註冊庫名稱（縮寫、全名或網址，相隔 60 個字元以內，中間沒有其他數字）：「ISRCTN, number 01027104」、「www.umin.ac.jp/ctr/. Unique identifier: C000000137」與 `CTRI-2021-07-035182` 都找得到，帶有 `JPRN-`、`EUCTR` 字首或 WHO 加上的國家代碼也可以。ANZCTR、CTRI、伊朗、歐盟與舊式 UMIN（`C000000137`）的編號形式獨特，不需要名稱；舊寫法 `ACTRN012606000274572` 與 `ACTRN12606000274572` 是同一個試驗。PubMed 資料庫編號欄的編號連同資料庫名稱一起讀，只有數字也可以。其他編號若只有數字而附近沒有註冊庫名稱，論文不計入，stderr 會列出。縮寫拼錯又與數字相連的（`ACTRB126...`）找不到。以 NL 開頭，或 NTR 後三位數以下的荷蘭編號，也可能是郵遞區號、冠狀病毒（NL63）或計步器（NL-1000），只有在 PubMed 把它列為註冊號，或標題、摘要表明它是註冊號（例如附近有 register）時才算。論文常只寫荷蘭編號的數字：較新網站的網址代表 NL（`trialregister.nl/trial/6570`）或 NL-OMON；`TC 1563`、`?TC=2018` 與註冊庫名稱後三、四位數的數字（「Dutch Trial Register number: 5589」）在 7600 以下讀作 NTR。更大的數字兩者都有可能，論文不計入，stderr 會列出。可能是年份的數字，只有前面有 number 之類的字時才讀作編號，否則視為日期。在文獻的 `registry` 欄位中，ClinicalTrials.gov 紀錄列為自己的其他編號算作同一個試驗，與 NCT 編號並列的其餘編號則略過，兩者都寫在 stderr。指令不讀取它們的紀錄：`url` 是該紀錄在註冊庫的網址，無法由編號組成網址時改用 WHO ICTRP；`--papers` 列出 PubMed 中寫有該編號的論文。沒有紀錄就不知道試驗何時開始，因此不會標示 `before_start`。
- **試驗的論文（`--papers`）：** `nct pmid link role registrations primary_completion` 一定在最前面，不論 `--fields` 有沒有列出。`link` 說明連結的來源：`registry:RESULT` 與 `registry:BACKGROUND` 由委託者登記（背景文獻可能是別的研究，也可能是該試驗自己的報告）；`registry:DERIVED` 由機器依 PubMed 的資料庫編號欄產生，因此與 `pubmed:databank` 合起來只算一個來源；`pubmed:abstract` 表示標題或摘要有註冊號；`pubmed:other` 表示註冊號在 PubMed 紀錄的其他位置，例如作者的利益衝突聲明或第二份摘要。只有 `registry:BACKGROUND` 的文獻預設不列，stderr 會寫出筆數；`--background` 可列出。沒有論文的試驗標為 `none_found`；只有這類背景文獻而未列出時標為 `background_only`；PubMed 搜尋失敗時標為 `not_searched`。`role` 是論文對自己的說明，不代表它報告的是哪個試驗：`protocol`（含試驗設計論文）、`secondary_analysis`（含基線資料的分析）、`review`、`comment`、`notice`；`trial_report` 是標記為試驗、但沒有說明是上述任何一種的論文；`?` 表示由標題或摘要判讀，留空表示沒有說明。摘要若寫出受試者的結果，就不會因為談到設計或計畫的字句而標為 protocol。另有兩種角色說明的是連結：`before_start` 早於試驗，不可能是它的報告；`mentioned` 只有 `pubmed:other` 這個連結，通常是別的研究。日期不足以判斷先後的論文，stderr 會列出。指令不會指定哪一篇是主要結果，請比對 `registrations`（多個註冊號時，論文可能只是提到該試驗）、`year` 與 `primary_completion`。只在全文中寫出註冊號的論文找不到；Europe PMC 也搜尋全文：`https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&query=NCT02637648`，找到的論文可能只是提到該試驗。
- **已公布的不良事件（`--adverse`、`--event REGEX`）：** 只接受註冊號，而且只有要求時才讀取。`--adverse` 每個試驗與組別一行：`nct group group_title group_description`，接著 `serious_`、`other_`、`deaths_` 各有 `affected` 與 `at_risk`（人數），以及 `time_frame`。`--event 'renal|kidney'` 每個相符的事件名稱與組別一行：`nct group group_title kind organ_system term affected at_risk events notes`，`kind` 為 `serious` 或 `other`；不分大小寫，`.` 列出全部。只比對事件名稱；若只有試驗委託者的 `notes` 提到，stderr 會指出該名稱。同名的兩行可用 `notes` 分辨。`--fields` 可加上 `other_threshold`（其他事件只列出高於此百分比者）與 `reporting_description`（評估對象與方式），`--event` 另有 `vocabulary`、`assessment`、`group_description`、`time_frame`。空白表示註冊庫沒有寫，不是 0；`at_risk` 為 0 表示沒有評估任何人。同一位受試者可能有多種事件，因此不能把各事件人數相加。沒有公布結果、沒有不良事件或沒有相符名稱的試驗不列出，由 stderr 指名，結束代碼仍為 0。
- **已公布的結果（`--outcomes`、`--outcome REGEX`）：** 只接受註冊號。每個結果指標、細項（class）、類別（category）與組別一行，每個統計分析也一行，照試驗委託者公布的內容列出；不做任何計算，也不換算百分比。`outcome` 是該指標在註冊庫頁面上的編號。`kind` 說明這一行是什麼：`result`（一個組別的 `value`，附 `unit`、`statistic` 與納入分析的人數 `participants`）、`analysis`（列出的組別之間的分析，可能是一組、兩組或更多，附 `value`、`p_value`、`method` 與 `test`，例如 `NON_INFERIORITY`）、`no_data`（該組沒有數值）、`not_posted`（委託者尚未公布這個指標）或 `left_out`。細項有自己的人數時，`participants` 用細項的；另外以眼、病灶或檢體分析時才有 `units_analyzed`。`value` 是計數時，由 `unit` 判斷數的是哪一種；是測量值（例如以 mm 為單位的平均）時，請看標題與 `denominator_unit`（註冊庫選用的分母單位）。`dispersion` 說明 `spread`、`lower`、`upper` 是什麼；單側區間只有一個界限；`NA` 是委託者填的「無法取得」，原因在 `notes`。分析的 `notes` 會寫明比較的內容與非劣性界值（如有提供）。螢幕上的表格若超過 60 行，只列放得下的主要指標，其餘各佔一行（`left_out`），試驗很多時則每個試驗合為一行；`--outcome 2,5` 或 `--outcome 'death|stroke'`（比對指標、細項與類別的名稱）完整列出指定的指標，`--outcome .`、`-o FILE` 與 `--format jsonl` 則列出全部。沒有使用 `--outcome`、`-o` 或 `--fields` 時，表格中的時間範圍與 `notes` 只顯示前 150 個字元，stderr 會說明；jsonl 包含所有欄位，例如 `description`、`population`、`ci_percent`。沒有公布結果或指標，或沒有所指定編號的試驗，由 stderr 指名。
- **尋找引文出處（`check-quotes` 不寫 PMID）：** 沒有 tab 或 tab 前空白的一行，會先以其中的詞在 Europe PMC 的標題與摘要中尋找，再與 PubMed 逐字比對。`FOUND`：`pmid` 有一字不差的原文。`SEVERAL`：列出的每筆都有。`CLOSE`：比對過的紀錄沒有一筆完全相符，`pmid` 是文字最相近的一筆，可能是另一項研究，`detail` 列出該段文字。`LEAD`：在標題與摘要中沒有找到；`detail` 指出一篇文章，並說明其全文一字不差、只有相近的文字、只有其中的詞，或無法讀取。含有引文用詞的紀錄多於比對的筆數（25 筆）時，`detail` 會寫明兩個數字。`NO_SOURCE`：沒有找到，但不表示引文是捏造的，可能經過改寫，或出自未開放的全文。`NOT_CHECKED`：Europe PMC 失敗（結束代碼 3）。`TOO_SHORT`：可搜尋的詞少於四個。每段引文約需 1 到 4 秒，結果在最後一次列出，清單很長時請分批。只有 `OK` 與 `FOUND` 的結束代碼為 0。
- **stderr：** 一行寫出筆數；實際執行的查詢與輸入不同時一併寫出；每個問題另外一行。詞與 PMID 的清單完整列出，沒有列完時會說明其餘在哪裡。欄位標記若只套用到前面最後幾個詞，會指出來；PubMed 讀不懂的 MeSH 子句也會指出（副標題中的 `&` 必須寫成 `and`，或一個標題接了兩個副標題）。查詢沒有結果時會拆開說明：每個部分各有幾筆，以及哪個部分與其他部分沒有共同的紀錄；以 OR 連接時說明前四個選項；鄰近檢索（`"a b"[tiab:~3]`）則說明這些詞是否曾一起出現。`count` 印出 PubMed 的完整解讀。
- **重複給同一個選項：** `--type`、`--status`、`--allocation`、`--phase`、`--section`、`--skip`、`--table`、`--seeds`、`--merge`、`--included`、`--screened` 與 `--compare` 會合併，`--grep` 如上所述。`--file`、`--match`、`--condition`、`--intervention`、`--term`、`--sponsor` 與 `--event` 只接受一個值，給第二個會被拒絕。其他選項以最後一個為準。
- **結束碼：** `0` 完整；`1` 查核發現問題；`2` 參數錯誤；`3` 結果不完整或來源失敗。

```bash
pubmed-search count --file strategy.txt --seeds known.txt
pubmed-search search "$QUERY" --all --type rct -o trials.tsv
awk -F'\t' 'NR==1 || $5!="retracted"' trials.tsv | pubmed-search shared - --min 5
pubmed-search search --file topics.txt -n 5 --fields pmid,year,title
pubmed-search fetch 35353960 34981068 --format text
pubmed-search fulltext PMC9531607 --grep 'delirium.*%'
pubmed-search mesh 'Clostridioides difficile Infections'      # Clostridium Infections
pubmed-search expand --included 37490086 26981934 22475493 --min-links 2 --no-similar   # 與兩篇以上有引用關係，不分方向
pubmed-search trials --condition depression --intervention psilocybin --allocation randomized --all --papers -o papers.tsv
pubmed-search trials NCT03036124 NCT01035255 --event 'hypotension|renal' -o events.tsv   # 各組已公布的不良事件
pubmed-search trials NCT03036124 --outcomes   # 各組已公布的結果，附分母與統計分析
```

`integrity` 是 PubMed 的紀錄；`none_found` 不代表研究有效。設計見[命令列入口](design/SHELL_COMMAND.md)。

## 能力工作流程圖

每個功能族都補上 workflow 圖，讓使用者與開發者能看出工具在完整研究流程中的位置。

### 搜尋入口與查詢智能

![人工耳蝸 PubMed 案例：逐一放寬 MeSH 條件後新增的篇數](images/search-query-workflow.svg)

這條路徑涵蓋 `unified_search`、`validate_pico_plan`、`generate_search_queries`、`analyze_search_query` 與 ICD-aware search preparation。重點邊界是：agent 負責語意上的 PICO 抽取，`validate_pico_plan` 驗證結構化 handoff 並回傳後端 `template: pico` pipeline。

#### MeSH 答案從哪裡來

MeSH 對應只在片語等於某筆紀錄的 preferred term 或 entry term 時才成立。自 v0.13.0 起，伺服器預設
（`PUBMED_MESH_RESOLVER=hybrid`）用本地的 NLM MeSH 副本回答這些查詢，約 1 ms，主題文字不會送出；本地副本
缺少或過期時改用 NCBI E-utilities。`generate_search_queries` 在 `coverage.mesh_vocabulary`（`mode`、`source`、
`production_year`）註明由誰回答，並為每個詞加上 MeSH 唯一碼 `mesh_ui`（例如 `D003693`；`mesh_id` 保留回答來源
的識別碼）。`unified_search` 的 JSON 另有 `source_metadata.pubmed.mesh_concept_agreement`：語意擴充對應到的概念，
其中有幾個與 PubMed 自己的自動詞彙對應（ATM）對到同一個標目，以及對到不同標目或沒有對應的項目。ATM 比精確
比對寬，差異代表值得檢查，不代表錯誤。[模式與更新](#/troubleshooting#local-mesh-vocabulary)

#### PubMed 無法解析的 MeSH 標目

PubMed 會在 ESearch 的 WarningList 與 ErrorList 回報無法解析的子句，例如
`"Post-Anesthesia Care Units"[Mesh]` 會列為 `QuotedPhraseNotFound`。這種子句不會比對到任何紀錄，
所以 `"Post-Anesthesia Care Units"[Mesh] AND delirium[tiab]` 得到 0 筆。PubMed 搜尋結果會在
`query_diagnostics` 保留 PubMed 的轉譯與這兩份清單，`unified_search` 也會把每個問題列在
`source_metadata.pubmed.warnings`。

若沒有任何 MeSH 紀錄以主題片語為 preferred 或 entry term，`generate_search_queries` 會替最多兩個
`unmapped_phrases`（多字片語優先）加上 `reason: "co_occurrence"` 的 `mesh_candidates`。做法是在
MEDLINE 已索引紀錄中以 `[tiab]` 搜尋該片語，統計 150 筆樣本的 MeSH 標目並排除 check tags
（Humans、Male、Adult…）與研究設計標目。樣本只用來提名出現最多的六個標目，再以兩次 PubMed 計數精確評分：
`recall = joint_count / evidence_total`、`precision = joint_count / background_count`，其中 `joint_count`
是同時被該標目索引的證據紀錄數，候選依 F1（`score`）排序。每個片語需一次搜尋、一次 MEDLINE 擷取與最多
十二次計數，每次呼叫最多 20 個請求；實際執行內容見 `coverage.mesh_cooccurrence`。

2026-11-25 實測 "Post-Anesthesia Care Units" 各變體共命中 3,717 筆 MEDLINE 紀錄。Anesthesia Recovery Period
得分 0.137（其 6,140 筆紀錄中 673 筆使用該片語：recall 0.181、precision 0.110），Recovery Room 0.110
（1,394 筆中 282 筆：recall 0.076、precision 0.202）。Postoperative Pain 共現次數相近，但有 57,605 筆紀錄
使用該標目，precision 不可能超過 3,717 / 57,605 = 0.065。必須用精確計數：若用樣本推估 precision，
一個近年才新增、只有 531 筆紀錄的標目會被排到第一。
候選標目是相關概念而非同義詞，不會進入 `mesh_terms` 或 `suggested_queries`。採用時保留原詞：
`("post-anesthesia care unit"[tiab] OR "Anesthesia Recovery Period"[MeSH Terms])`。
以片語各拼寫變體的 `[tiab]` 自由詞 OR 該標目，再 `AND delirium[tiab]`，得到 518 筆；原查詢為 0 筆。

`unified_search` 會自動套用。PubMed exact tier 的搜尋若回報某 MeSH 子句找不到，會以校正後查詢重跑 exact tier，
之後的 deepening、broadening 與 relaxation 都依校正後結果判斷。依序嘗試三個 tier：`exact`（忽略大小寫、連字號間距與
複數後等於 preferred 或 entry term；`"Emergence Deliriums"[Mesh]` → `"Emergence Delirium"[Mesh]`）、`co_occurrence`
（原詞的 `[tiab]` 自由詞 OR 最佳相關標目，絕不只換成標目）與 `text_words`。回應的 `mesh_correction`（Markdown
**MeSH correction** 行）列出 NCBI 原因、替換內容、tier、證據、信心與 PubMed 前後總數，`broadening.mechanisms`
以 `mesh_correction` 開頭。被取代的原查詢仍保留在 `broadening.attempts`，校正後的紀錄其 retrieval strategy 為
`original:mesh_corrected`。可用 `options="no_mesh_correction"` 關閉；`no_relax` 只關閉 broadening。PubMed 能解析
其 MeSH 子句的查詢不會多花任何請求。在 NOT 運算元內，只有保留所有限制（qualifier、`[Majr]`、`:noexp`）的
精確更正會在各 tier 套用；其餘列在 `mesh_correction.suggestions`，原子句保持不變。`/qualifier` 只在確實是
MeSH subheading 時才被辨識，並會核對該 heading 允許的 qualifier。運算子依 PubMed 規則：小寫 `or`、`not`
有效，但小寫 `and` 是停用詞（放在標記片語前會變成片語的一部分），請寫 `AND`。

保存的 pipeline 不會被改寫。pipeline 的 PubMed 步驟（bounded、exhaustive 或 `block_analysis`）只記錄
`applied: false` 的 `mesh_correction` 建議，顯示在 run 的 `warnings`、Markdown 報告與
`get_pipeline_history(view="prisma_s")`。要採用請保存成新的 pipeline 版本。`block_analysis` 會標示 PubMed 找不到的詞
（`pubmed_not_found`、`contribution_meaningful: false`），不再當成零獨特貢獻的詞。

#### 比較 PubMed 概念組合

在 `comparison.blocks` 命名 2–5 個 PubMed 條件（每個最多 4,000 字元），依給定順序全部以 AND 相連。此時 `query` 可省略；有給時是套用到每個筆數的固定範疇。同一概念的同義詞放在同一個 OR 區塊內。範疇或條件可以用 NOT 開頭；PubMed 忽略運算子的比較會被拒絕，不會給出筆數。

```python
analyze_search_query(comparison={
    "blocks": {"drug": 'esketamine[tiab] OR ketamine[tiab]',
               "population": 'treatment-resistant[tiab] AND depress*[tiab]',
               "trial": 'randomized controlled trial[pt]'},
    "seed_pmids": ["31109201", "10686270"]})
```

回應是一張小表：`total` 是整個式子的筆數；每個區塊有 `count`（單獨命中，含範疇）、`cumulative`（累計到此區塊）、`added_if_dropped`（移除此區塊會多出幾筆）與最多三篇 `sample_added`。`seed_pmids`（最多 100 篇式子必須找到的文獻）回報 `found`／`of`，並為每篇漏掉的文獻列出標題與沒有命中它的所有區塊（`lost_by`）。`warnings` 依區塊列出 PubMed 找不到的詞。筆數反映查詢當時的索引狀態，研究適格性仍需判讀。

每個筆數失敗時會在同一次呼叫內重試。仍有缺漏時 `status` 為 `partial`，`not_counted` 與 `reason` 說明缺了什麼、為什麼，未知值是 `null`（不是零），重送同一個呼叫即可。

完整工具組會另存證據：`read_with` 給出讀取 `plan.json` 的 `read_session` 呼叫，`drop-<區塊>.json` 保存放寬後的檢索式、差集檢索式、查詢時間與 PubMed 轉譯。artifact URI 可記入 `research_workspace` 保留決定理由，也可用系統性搜尋 skill 的離線腳本列表（[四題盲測與用法](#/mesh-preflight)）。核心工具組或沒有持久儲存時不保存，也不會提到 artifact。單獨傳入 `query` 仍執行本機分析：列出預設 `unified_search(query=...)` 會執行的來源、排序與規劃決策（含可改變各決策的參數），不會實際搜尋。`unified_search` JSON 的 `analysis` 區塊不再附上分析器自己的 `recommended_sources`／`recommended_strategies`；實際執行的內容以 `source_counts` 與規劃決策為準。

通用文獻搜尋只有一個 tool。使用 `options` 選 retrieval policy，不要尋找
provider-specific search tool：

| Policy | 範例 | 合約 |
| --- | --- | --- |
| 預設 | `unified_search(query="sepsis biomarkers")` | 在一般有能力的 source plan 中做 relevance/keyword 路由。 |
| Native semantic | `unified_search(query="mechanisms of resistance", sources="openalex", options="native_semantic")` | OpenAlex title/abstract 語意檢索；provider 最多 50 筆。 |
| Systematic | `unified_search(query="melanoma AND immunotherapy", sources="openalex,semantic_scholar", options="systematic")` | 可稽核的有界 provider execution：OpenAlex cursor 與 Semantic Scholar bulk。PubMed 是 keyword-only，此 mode 會拒絕它，錯誤訊息會附上同一查詢的 `options="all"` 呼叫。 |
| Hybrid（實驗性） | `unified_search(query='"Delirium"[Mesh] AND dexmedetomidine', options="hybrid")` | 原查詢照原樣在 PubMed 執行（預設的精準優先分層）；去掉欄位標籤的翻譯版同時查 Europe PMC 全文與 OpenAlex（語意檢索，失敗時改用關鍵字）。結果以 reciprocal-rank fusion 排序並列出 `found_by`；`hybrid` 區塊揭露各通道的查詢與失敗。`breadth_quota` 為 PubMed 沒找到的紀錄保留名額。六個主題的實網試驗中，它沒有比預設搜尋找回更多研究，quota 反而降低召回（[試驗報告](reports/hybrid_search_pilot_2026-11-26.md)）；適合探索，不宜當預設。 |

**搜尋前先看計畫。** `unified_search(query=..., dry_run=true)` 只回傳計畫，不搜尋任何來源：包含來源、策略與一張 `decisions` 表。每一列是一個選擇（`sources`、`year_range`、`semantic_enhancement`、`deep_search`、`broadening`、`mesh_correction`、`ranking`、`channel_weights`），列出它的值、由誰決定（`default` 或 `agent`）、理由，以及改變它的參數，例如 `options="no_relax"` 或 `sources="auto,-semantic_scholar"`。帶上該參數、拿掉 `dry_run` 再呼叫一次，就會執行修改後的計畫。一般搜尋也會把同一張表存進 search-run journal 與 research artifact，讓讀者看得到哪些選擇是伺服器做的。驗證、配額、授權與識別碼合併規則不是決策，不能用這種方式改變。

**搜尋自己登錄的全文。** `sources="pubmed,library"`（或 `"auto,library"`）會一併搜尋本租戶以 `register_fulltext` 登錄的文字。它在本機執行、只做關鍵字比對：每個查詢詞都必須出現在標題、摘要或內文中；布林運算子與欄位標籤會被忽略；年份篩選無法套用（登錄的紀錄沒有出版年，回應會說明）。PubMed 也找到的已登錄論文會依 PMID／DOI 合併，並在來源中列出 `library`，表示你已經有它的全文。這類結果都帶 `registered_fulltext`（`record_id`、`origin`、`has_body`）：沒有 PMID 或 DOI 的登錄全文只能靠 `record_id` 找回；`origin` 表示文字由使用者或 agent 提供，未經資料來源驗證。沒有指名時不會搜尋 `library`，儲存的 pipeline 也不接受它。

反覆搜尋時可用 `unified_search(query="sepsis biomarkers", options="exclude_seen")`，
在 `limit` 截斷前排除本 session 先前 completed／partial 搜尋已回傳的 PMID 或
正規化 DOI。回報排除數量、無歷史或歷史不可用狀態；歷史不可用時不排除任何文章。
不可搭配 `pipeline=`。

`native_semantic` 與 `systematic` 互斥。兩者都會關閉多策略 deep-search
expansion，保留可稽核的 provider-native plan。明確 source/mode 不相容時，系統在
network call 前拒絕；自動路由則只保留有能力的 source。Public `limit` 每 source
仍最多 100，所以 `systematic` 是可重現的 retrieval primitive，不是已窮盡所有
systematic-review evidence 的證明。

Input validation 會在 provider I/O 前嚴格執行。`limit` 必須是 `1..100` 的整數；
filter token 必須使用支援的 `key:value`；year bounds 必須在 1000–2100 內且順序
正確；未知 option、ranking mode 或 output format 會直接被拒絕，不會無聲忽略。
Source identifier 必須是 `semantic_scholar`、`europe_pmc`、`web_of_science` 等完全相等的 canonical key；alias、大小寫變體、token 前後空白、空 token 與重複 token 均會被拒絕。Canonical filter keys 是 `year`、`age_group`、`sex`、`species`、`language` 與 `clinical_query`。
一般 deep mode 採**精準優先（precision-first）**。使用者的查詢（`exact` tier）
在每個規劃的 source 上使用該 source 完整的 `limit`；含 PubMed 欄位標籤或 AND/OR/NOT 的查詢
照原文執行，只有加上 `options="relax"` 才會放寬。其他查詢只有在 exact tier 的 eligible unique 筆數（去重並套用
`exclude_seen`／detected-preprint 過濾後）少於 `limit` 時，broker 才會先在同一個
exact query 往下取，再依精準度遞減逐一執行 `wording`、`semantic` 策略，且每個
策略只補剩餘名額。對白話問句，`wording` 只拿掉問句用語（versus、adults、effect of），
保留所有主題字，並先找 randomized trial；只有句中仍有 surgery 時才拿掉 postoperative。問句本身
提到試驗（placebo、sham、randomized）時，另外在 PubMed 的 randomized trial 中與原查詢並列執行，
但 `no_relax` 或 `ranking="impact"` 時不會。任何步驟都不會把查詢縮成單一概念，也不會改用 OR 連接。問句符合的紀錄少於 100 筆時，
**Few matches** 行（JSON/TOON 的 `narrow_query`）會列出較短的主題查詢與它的 PubMed 筆數。除非查詢要找 protocol，研究計畫書一律排在已完成的研究之後。exact query 失敗的 source 不會被放寬；`options="no_relax"` 會同時關閉這個
補足與零結果 auto-relaxation。有界的全域／每來源 concurrency、adapter clipping 與
strategy deadline 仍然有效。

解讀 deep 或 relaxed 結果前，先讀 `broadening` 物件（JSON/TOON、artifact
`query_strategy.json` 與 Markdown 的 **Broadening** 行）：

| 欄位 | 意義 |
| --- | --- |
| `needed` / `applied` | exact tier 是否不足 `limit`，以及自動查詢變更（MeSH 更正、deepen、broaden 或 relax）是否執行且得到 provider 回應 |
| `failed_attempts` | 失敗或逾時的放寬／relax 請求；一律回報為失敗，不會當成空結果 |
| `summary` | 一行原因，例如 `original returned 6 of requested 15 (PubMed total 6) → broadened with question_topic, adding 9 lower-precision record(s)` 或 `no broadening needed (original total 45 ≥ limit 15)` |
| `attempts[]` | 每個策略的 `tier`、`phase`、實際查詢、`total_available`、`returned`、去重後 `contributed` 與 `skip_reason` |
| `articles[].retrieval` | 紀錄層級 provenance；`broadened=true`（Markdown 🔻）代表只有較低精準度查詢找到該筆 |

放寬取得的紀錄一律排在符合原始查詢的紀錄之後。零結果 auto-relaxation 也使用同一個
物件，並標示 `mechanisms=["auto_relax"]` 與 `tier="relaxed"`。

**PubMed query** 行（JSON/TOON 的 `pubmed_query`）在 PubMed 實際執行的查詢與輸入不同時顯示。
**PubMed note** 行（`pubmed_reading`）指出 PubMed 忽略的欄位標籤、標籤只套用到部分詞的情形，以及沒有採用的距離或萬用字元（`fat*`：`*` 之前需要 4 個字元）；零命中時
另附 PubMed 的查詢轉譯，**Why nothing matched** 行（`no_hits`）列出每個部分的筆數，並指出是哪個部分讓結果
變成 0。語法錯誤的查詢會附原因直接拒絕。

`ranking="impact"` 依引用數排序。PubMed 會比較最相關 5,000 筆命中（不足則為全部）的 iCite
引用數，**Ranking** 行（`ranking`）寫明比較範圍，例如 `among 291 of 291 PubMed matches`。其他
來源只排序回傳的那一頁，使用自己的引用數並標示來源。所有排序方式都會顯示已知的引用數；未知
就標示未知並排在最後，不當成零。

JSON/TOON 與 persistent artifact 會保存 `retrieval_mode` 及每來源
`source_metadata`，包括 requested/provider mode、canonical 或 compiled query、
provider 回傳的 opaque continuation token/cursor、cost/rate metadata 與 warnings。
Continuation data 目前只作為 provenance；公開 facade 尚無 cursor-resume argument。
解讀 provider total 或繼續擷取前，請先看
[Source Contracts](#/source-contracts)、[Semantic Scholar](#/semantic-scholar-api) 與
[OpenAlex](#/openalex-api)。

回應大小控制在宿主能直接顯示的範圍內（`PUBMED_RESPONSE_BUDGET_CHARS`，預設 45,000 字元；
Claude Code 會把更大的結果存成檔案，agent 只能再用 grep 讀）。超過時 `unified_search` 依序：
拿掉 JSON 縮排、精簡 artifact 已保存的段落（artifact 摘要、section provenance、完整 source
metadata）、降低紀錄詳細度（summary → compact → 一行的 `list`：排名、PMID、年份、標題、
第一作者、期刊），最後才省略排名最後的紀錄。JSON 在 `response_budget`（`detail`、`shown`、
`omitted`、`trimmed`）逐步揭露；Markdown 在 **Response budget** 說明下每筆一行列出。明確指定
`options="full_records"` 時保留完整紀錄、改為省略尾端。`fetch_article_details` 的 `fields` 另有 `crdt`（紀錄進入 PubMed 的日期；書籍與章節為最近一次修訂或出版的日期）、`edat`、`notice_dates`、`epub_date`、`issue_date`、`received`、`accepted`、`author_details`、`orcids`、`refers_to`、`grants`、`notice_titles`、`mesh_full` 與 `substances`；它保持紀錄與摘要完整，放不下時建議較短的 `fields`；
放不下時，第一行就說明顯示幾筆，並給出取得其餘紀錄的呼叫。

要求超過 20 筆紀錄視為瀏覽：每筆一行（PMID、年份、標題、期刊、類型、完整性），結構化回應省略搜尋 artifact 已保存的段落（來源中繼資料、來源說明、工具描述、放寬細節）與 JSON 縮排。任何筆數都要摘要片段請用 `options="summary"`；少於 20 筆也要一行一筆請用 `options="list"`。要閱讀選中的紀錄，請只向 `fetch_article_details` 要需要的欄位：`fetch_article_details(pmids="...", fields="abstract")`；要分類數百筆紀錄則用 `fields="publication_types,integrity"`（每筆一小列，PubMed 沒有回傳的紀錄列在 `missing_pmids`）。

`unified_search(query=..., sources="pubmed", options="all")` 回傳查詢的每一筆 PubMed
紀錄，而不是排序樣本：以 E-utilities History Server 取回完整 PMID 集合（上限 10,000 筆，
超過時拒絕而非截斷），以查詢與年份範圍命名存成 exhaustive pipeline（含 PRISMA-S 紀錄），
回傳整個集合的 `summary`（依 PubMed `[pt]` 計法的各文獻類型筆數、已撤稿 PMID、引用最多的紀錄）、第一頁 100 筆
一行紀錄（150 筆以內一次給完），每筆附文獻類型、完整性狀態與 iCite 引用數、`next_page`
（接續的 `get_pipeline_history(view="records")` 呼叫）與 `screen`（附摘要的
`pipeline_screening` 佇列）；沒有來源回報的欄位不會出現。`options="pmids"` 以同一份摘要加上
全部 PMID 取代逐筆紀錄，已存的 run 用 `get_pipeline_history(view="pmids")`。之後的
`pmids="last"` 指整個集合；超過 1,000 筆時工具會明說，不會只取一部分。取回失敗時，錯誤訊息
會指出失敗的步驟並列出已取得的 PMID。要摘要與完整欄位，把 PMID 交給 `fetch_article_details`，
或用 `prepare_export(pipeline_run="<name>@<run_id>")` 匯出。排序搜尋的 `limit` 至少 20、且 PubMed 命中數多於回傳數時，回應會先給這個呼叫：
JSON/TOON 緊接在 `tool` 之後的 `completeness.full_set.calls`，Markdown 第一行的
**Not the complete set**。排序過的樣本不是全集：被要求找出所有符合條件研究的 agent，
應逐頁篩選，而不是只看樣本。

Agent 對一般 result envelope 做決策時，應以 structured `search_status` 為準，不要用
rendered text 長度判斷。它會明確標示 bounded、non-exhaustive，區分
`completed`、合法的 `empty`、
`partial` 與所有來源皆失敗的 `failed`，並列出 returned count、
attempted/successful/failed/retryable sources、有 continuation 的 sources 與完整度未知
的 sources。

ClinicalTrials.gov 是明確選擇的 adjunct，不是另一個 literature-search leg。
只有需要相關 registry records 時才使用 `options="clinical_trials"`。預設不會
發出請求，也不影響 article ranking 或 literature-source counts。預設列出三筆；
`limit` 大於 10 時最多列出 `limit` 筆（上限 50）。順序採用 registry 自己的 relevance 排序，並標示
registry 總數（"3 of 205 matches shown"）與實際送出的 registry query：registry 要求每個字都符合，
所以一般問句只送出前五個主題字。Registry 有提供時，每列會顯示 allocation、是否已公布結果，
以及該試驗本身發表論文的 PMID。Response 與 artifact 都會帶同一份版本化
`clinical-trials-adjunct/v1` retrieval/format coverage 與 sanitized failure。

#### 撤稿、關切聲明與勘誤

每篇文章都有 `integrity` 區塊，不需額外請求，來源是 PubMed 的 `CommentsCorrections` 連結與出版類型、OpenAlex 的
`is_retracted` 與 Crossref 的 `updated-by` 通知：`status` 為 `retracted`、`partially_retracted`、
`expression_of_concern`、`corrected`、`updated` 或 `none_found`，並附 `caution` 說明、通知的 PMID 或 DOI 與檢查過的來源。
Markdown 只對有通知的紀錄顯示 **Integrity** 行；摘要與精簡 JSON 只在有通知時才帶 `integrity`，通知本身（勘誤、撤稿聲明、關切聲明）標為 `notice_record`，不會因為宣布撤稿就被稱為已撤稿；取代自身預印本的文章是一般紀錄。`status` 是最嚴重的一項；`marks` 與 **Integrity** 行列出全部標記，取代的文章或其他版本會照實標明，不當成通知；各詞說明見上方 `pubmed-search` 一節。`none_found` 代表沒有任何
來源記錄通知，不代表該研究成立。只用出處指出原文的勘誤在 PubMed 沒有連結，`verify_reference_list` 會另外尋找。

### 論文探索與引用脈絡

![論文探索與引用流程](images/discovery-citation-workflow.svg)

已有 seed PMID 後使用這條路徑。它涵蓋 `fetch_article_details`、`find_related_articles`、`find_citing_articles`、`get_article_references`、`build_citation_tree` 與 `get_citation_metrics`。

`fetch_article_details` 支援 Markdown、JSON、TOON。摘要是純文字並保留段落標籤（`RESULTS: ...`），公式寫成一行（`1/2`、`x^2`）。標題與摘要的上下標照 PubMed 網頁的樣子（`CD8+`、`A2-2`、`kg-1`），只有兩個數字會連在一起時例外：`10^6`、`10^-3`、`IL-12_70`、`log10 2.5`。書中章節的期刊欄寫成 `book: 書名`；
沒有摘要的紀錄在 Markdown 寫「no abstract in PubMed」，在 JSON 與 TOON 的 `abstract` 為空字串；PubMed 只有 `OtherAbstract`（例如 PIP 寫的或其他語言的摘要）時，兩者都寫出其類型與語言（JSON 與 TOON 在 `other_abstracts`），不附內文。`design` 欄位是研究設計類別：以 PubMed 標引為準，除非標題或摘要說明該研究自行隨機分派受試者（PubMed 標引為病例報告、回溯性、病例對照或橫斷面研究時只採信標題）。引用指標描述影響力；
論文類型與期刊引用均值不能直接當成證據品質。明確設定零門檻時，缺少該指標的文章不會被當成零值通過。

`find_citing_articles`、`get_article_references`、`find_related_articles` 每筆紀錄一行
（PMID、年份、期刊、類型、被引次數、撤稿或更正標記、標題）。第一行寫明總數；只要有紀錄未列出
（包括受 `PUBMED_RESPONSE_BUDGET_CHARS` 限制時），最後一行就是下一頁的呼叫。
`output_format` 可用 `abstracts`、`pmids`（只有識別碼）或 `json`。

引用與參考文獻取 PubMed（只有出版社提供的參考文獻）與 NIH iCite 的聯集，回覆會列出
各來源筆數，iCite 無法讀取時也會說明。`find_citing_articles` 的 `min_year`、`max_year`、
`publication_type`（`rct`、`meta` 或任何 PubMed 文獻類型，多個用逗號分隔）套用在全部引用文章上，並可依
`newest`（PMID 由大到小）或 `most_cited` 排序。年份依 PubMed 的紙本或電子出版日期，列出的年份可能差一年。PubMed 只標記已編目的紀錄，因此標題或摘要寫明設計但沒有標記的文章會另外列出。

給多個 PMID、`pmids="last"` 或 PubMed `query` 時，`get_article_references` 回答「這組論文建立在什麼
之上」：組內最常被引用的參考文獻（`n/N`）、總被引次數，以及前 25 篇之間誰引用誰。同一篇論文刊登於
多本期刊的版本（標題正規化後相同、同年、期刊不同且有共同的前幾位作者）合併計算，顯示組內最多篇引用的版本
（相同時取最小的 PMID），並列出其他 PMID；JSON 另有哪些論文引用哪個版本，以及標題幾乎相同但沒有合併的
文獻與原因；
其他作者的同名綜論、讀者來函與作者回覆分開計算。`"last"` 只涵蓋該次搜尋回傳的 PMID，回覆會寫明
該搜尋共符合幾筆。參考文獻清單是 NIH iCite
與 PubMed 紀錄中參考文獻的聯集，大多數書籍與章節只有後者才有；兩個來源都沒有清單的論文數會寫在回覆中。超過 500 篇時，只對 iCite 沒有清單的論文讀取 PubMed 紀錄，回覆會註明。PubMed 只給 DOI 的參考文獻，引用文字也要有該 DOI 論文的第一作者或標題才計入；只查一篇論文時，回覆會列出因此沒有計入的紀錄。只有 NCBI 的 ELink 列出的參考文獻會計入，出現在該頁時逐筆列出，因為常是錯誤配對。被引用的論文比引用它的論文新一年以上時也會列出：引用的是較早的版本，或配對有誤（JSON 為 `cited_is_newer`）。

`get_citation_metrics` 依一項 iCite 指標排序；`top=10` 只取前 10 名，沒有 iCite 資料的 PMID 會列出。

### 引用驗證

![引用驗證流程](images/reference-verification-workflow.svg)

當 manuscript、bibliography 或 agent 產生的回答需要 PubMed-backed citation checking 時，使用 `verify_reference_list`。match / mismatch 應視為 audit trail，而不是只看生成摘要。

預設回覆每筆引用一行：狀態、PMID、每個錯誤欄位（引用值 -> PubMed 值），以及每則撤稿或勘誤公告的標題、年份與進入 PubMed 的日期，
因此部分撤稿與全文撤稿看得出差別。`output_format="json"` 回傳完整報告，含解析欄位、對應紀錄與逐欄證據。

`verified` 代表引用寫出的每個欄位都與 PubMed 紀錄一致，包含期號與末頁（`1368-77` 等同 `1368-1377`）。
PubMed 沒有值、或引用文字中找不到的欄位會列為 not checked；前者不會判為 `verified`，但標題、期刊、年份與起始頁都相符時，PubMed 沒有的 DOI 例外。即使 DOI 或 PMID 相符，
也不會蓋過衝突或無法確認的其他欄位。引用的 PMID／DOI 與其他欄位不一致，或指向標題、第一作者與起始頁都不同的文獻時，會繼續以 ECitMatch
與不限年份的搜尋解析；`identifier_assessment` 會標示 `probably_wrong`（找不到引用的文獻時該列為 `unresolved`）或
`weakly_corroborated`（`partial_match` 但不提供更正）。
DOI 解析須精確比對正規化 DOI；PMID 查詢也會核對回傳紀錄的識別碼。
單篇查詢失敗會保留其他結果並回報 `source_unavailable`，不當成文獻不存在。
這項驗證沒有判定文獻是否支持某個論述，需要讀取相關原文段落後才能判斷引用語境。

第一作者之後的作者也會比對。引用的姓名若不在紀錄的作者之中，就是 `authors` 欄位錯誤，因此 "et al." 之前捏造的共同作者也找得到。
不同拼法、複姓的其中一部分與研究團體名稱都會接受。引用省略的作者不算錯；真實作者的順序不同只會提及（`author_order_differs`）。
PubMed 的作者名單被截短、只有團體名稱，或無法分辨是人名還是團體時，該列會把 other authors 列為 not checked。

這項判定只看姓氏。共同作者的名字縮寫若與同姓的作者都不符，該列會提及（`initials differ: Chen QK (PubMed Chen L)`，JSON 為
`author_initials_differ`），但仍可能是 `verified`。請留意這項提示：作者多為常見姓氏時，它可能是捏造共同作者的唯一跡象。

編號清單中漏了編號的參考文獻仍各成一列，沒有卷期與頁碼的報告、網頁或論文也一樣。看似含有兩篇參考文獻的一筆不會是 `verified`；
該列會說明，並帶有 `holds_several_references`。標題本身引用另一篇論文的期刊、年份與頁碼時（例如勘誤），單一參考文獻也可能出現這個結果。

多筆參考文獻對應到同一筆紀錄時，報告會列出它們的位置。清單編號有缺號時，每列先寫清單的編號，再寫位置（`38 (entry 35).`；JSON 為 `number` 與 `index`）。

頁碼之後的文字不列入比對，例如 "Accessed March 3, 2023"、"[Google Scholar]"、"Epub ..."、"Review." 或 "Erratum in: ..."。
其他文字會照錄並註明沒有讀取（JSON 為 `text_not_read`）；五個英文單字以上可能是另一篇論文的標題，該筆就視為看似含有兩篇參考文獻。

非英文論文可以用英文標題、原文標題或兩者並列（`Apport de ... [Value of ...]`）引用。許多這類論文在 PubMed 也有原文標題，兩者之一相符即可；
只有方括號裡的英文標題時，該列會把 original title 列為 not checked。

引用標題省略副標題不算錯，該列會照錄省略的文字（`subtitle_not_cited`）；標題在一段中間截斷則是錯誤。
像 `Acute pancreatitis` 這麼短的標題是許多論文的開頭，只有作者、卷與起始頁，或識別碼也相符時，才視為省略副標題。

系列文章的各篇主標題相同，每年刊登的論文每期標題也相同，指引則可能同時刊登在幾種期刊。DOI、PMID，或卷號加起始頁，能確定引用的是哪一筆，因此每年刊登的論文年份寫錯時只更正年份，即使另一期正好是該年份。若還有其他欄位不同，或另一個同樣相符的版本在 PubMed 沒有卷號，卷號加起始頁就不作準：Cochrane 回顧的各版本起始頁都相同。
其他情況下，只靠這樣的標題或線上年份相符，或紀錄的作者、期刊、年份或卷號與引用不同時，會在引用的期刊與該紀錄的期刊再搜尋其他紀錄，回報最相符的一筆；標題完全相同但年份不同的論文只列出，不影響判定。
有幾筆同樣相符，或搜尋失敗時，該列為 `partial_match`，並以 `same_title_records` 列出全部紀錄與各標題不同之處。與原論文標題相同的勘誤不算另一筆。
除非起始頁或識別碼相符，否則紀錄在另一種期刊而引用的標題只是其開頭且不超過四個詞，或標題、年份與卷號都不同時（例如 PubMed 沒有所引的那一年，只有同一系列其他年份的論文），不提供更正。

只有一邊的標題以研究團體名稱結尾時不算差異，該列會提及（`title_group`）。兩邊的團體名稱不同則是標題錯誤。

出版年份取自引用定位段（`Journal. 2019;321(5):473`），標題內的年份（如 `...surgery-2018.`）不會打亂解析。
ECitMatch 找不到時，會以**不限定引用年份**的標題字詞搜尋，以及第一作者＋期刊＋卷／起始頁搜尋補查，
因為年份錯誤是最常見的引用錯誤；也會以標題字詞在引用的期刊與年份中搜尋。標點無法確定標題在哪裡結束，因此接著還有五種不依賴這項判斷的搜尋：
以引用中最長的幾個子句作標題字詞，或以第一作者，各加上年份／卷／起始頁任兩項；期刊寫錯時只用年份、卷與起始頁；子句加上第一作者；以及不加欄位標籤的整筆文字。
引用位置或識別碼的紀錄標題不同時，會再搜尋引用的標題：同一研究的論文常前後相鄰，標題完全相同且作者、期刊與年份沒有衝突的紀錄才是引用的那一篇，
該列會更正頁碼，並列出引用位置上的論文（`at_cited_place`）。標題完全相同的紀錄若作者、期刊或年份不同，就無法確定引用的是哪一篇：該列不提供更正，並列出兩者。與紀錄比對時，以紀錄本身的標題、作者、期刊與數字切分引用文字，
因此格式與各部分之間的標點不影響結果。每個姓名與數字只算一次，卷、期、頁的順序必須正確。位在某欄位位置而內容不同的文字才算錯誤；
無法歸入任何欄位的文字會照錄並註明沒有讀取，除非位在頁碼之後，否則該列不會是 `verified`。標題與期刊之間的文字算作標題的一部分，語言註記、`[Internet]`、`[cited 2020 Jan 1]`、GB/T 7714 的 `[J]`、單獨一句 "Review."，以及 Cochrane 回顧封面印在標題後面的 "(Review)" 例外；
卷號後面的數字除非標明為期號，否則視為頁碼。括號中的數字視為期號，但若是該紀錄的起始頁或文章編號（`2015;350(g7594)`），仍視為頁碼。
期刊可用縮寫、全名、去掉副標題／學會／國名／地名的全名、並列刊名、字首縮寫，或依序縮寫同樣字詞的其他寫法。若只有各字的開頭相符，會向 PubMed 查證引用的名稱是不是另一種期刊（整份清單只檢索一次）：論文在 `Pharmacol Res` 而寫成 `Pharm Res` 時列為更正，並附 `cited_is`；PubMed 不認得的簡寫（如 `Hum Genom`）仍算正確。這類候選必須標題相符，且第一作者與期刊不能同時衝突才會採用
（引用沒有標題時，作者、期刊、卷與起始頁須全部相符）；
同一著作的多個版本依最接近的年份、作者順序與卷頁一致度排序。該列回報 `partial_match`，
並附 `corrections`，例如 `{"field": "year", "cited": "2018", "pubmed": "2019"}`。
只有在找到該紀錄的標題、定位資訊或識別碼之外，還有至少兩個獨立的引用欄位相符時才提供更正；否則以
`corrections_withheld_reason` 交由人工複核。若引用標題與紀錄衝突，或多個版本同樣吻合，也不提供更正。套用前請先確認 `matched_article` 是要引用的文獻。

引用的卷號與起始頁若是該紀錄所連結的勘誤或其他通知的出處，該列會說明：`first page 1266 -> 1079 (the cited place is that of its correction, PMID 37061268)`，JSON 為 `place_of_notice`；PubMed 只以引文列出該通知時不附 PMID。第一作者是研究團隊時，可以用縮寫引用：`Action to Control Cardiovascular Risk in Diabetes Study Group` 寫成 `ACCORD Study Group`；編號也必須寫出：`CAST` 不是 `Cardiac Arrhythmia Suppression Trial II`。

引用年份與期別年份相符即為正確；線上期刊的文章若編入年度合輯，也接受實際出版年份，PubMed 自己的引用格式就是用後者。早於期別年份的線上發表年份也算正確，因為 Crossref 與書目管理軟體常給這個年份；該列會寫出期別年份（`cites_online_year`），供要求期別年份的期刊更正。有些論文在 PubMed 沒有線上發表日期；若年份是唯一錯誤的欄位，會以該紀錄的 DOI 查詢 Crossref，採用其年份時會註明來源（`2009 is the year of the online publication (Crossref), the issue is of 2010`）。Crossref 沒有回應時，年份仍列為錯誤欄位，並說明線上年份未查證。以 ahead of print 引用的論文，該列會列出 PubMed 現有的卷期與頁碼。
持續修訂的書籍章節，PubMed 只有最後一次修訂的年份，因此引用較早的年份會列為 not checked。
寫明預印本伺服器的條目，或 DOI 在 Crossref 登記為預印本的條目，引用的就是預印本，即使 PubMed 只有期刊論文。這時與 Crossref 上的預印本紀錄（標題、作者、伺服器、年份）比對，期刊論文的欄位不會算成錯誤。`matched_article` 是期刊論文，`preprint` 則有預印本的 DOI、伺服器與年份：`cites the preprint, bioRxiv 2018 (Crossref), published as PMID 30395178, Bioinformatics 2019`。Crossref 沒有把兩者連結時，會註明期刊論文的標題與引用的相同或只是相近。`integrity` 包含兩者的通知：Crossref 標示為已撤回的預印本判為 `RETRACTED`，不論期刊論文的狀態。關於期刊論文的通知會指明是哪一篇（`its journal article PMID 32461654 is corrected: ...`）。若 Crossref 連到的正式發表論文不是 PubMed 找到的這一篇，這篇的通知只作為附註（JSON 為 `preprint.article_integrity`），不影響判定。連到的 DOI 若是這篇論文的某一版，如 eLife 的 `10.7554/elife.92136.4`，就是這篇論文。PubMed 紀錄沒有 DOI，或兩個 DOI 只有最後的數字不同時，無法確定：不列出 `match_is_its_article`，通知仍決定判定。Crossref 的年份是第一版的年份，因此引用較晚的年份列為 not checked；Crossref 沒有寫明的伺服器也一樣。條目沒有 DOI 時，只查 Crossref 為該期刊論文列出的預印本。Crossref 沒有列出、沒有引用的 DOI 或沒有回應時，判為 `UNSURE` 並說明是哪一種。
有些期刊按年編期，PubMed 以年份作為卷號：`2013;2013(3)`。這時把期號寫成卷號（`2013;3`）不算欄位錯誤，該列會寫出 PubMed 的記載（`volume 3 is the issue: PubMed has 2013;2013(3):CD004807`，JSON 為 `volume_cited_as`）。Cochrane Database 在 PubMed 常以期號作為卷號（`2017;6(6)` 或 `2015;8`），因此也接受以年份為卷號（`2017;2017`）。其他數字仍是錯誤的卷號。PubMed 沒有卷號時，年份後面唯一的數字讀作期號：`2010;4.` 即 `2010;(4):MR000013`；以年份或其他數字為卷號（`vol. 2007, no. 2`）則列為 not checked。同一年的各版本標題與頁碼相同，只有期號能區分；同一年有幾個版本，而引用以年份為卷號又沒有寫期號，或沒有一版符合引用的期號時，不判定是哪一版，並列出各版本。
多數書籍章節在 PubMed 只有叢書名（如 `Adv Exp Med Biol`），沒有書名；這時以該紀錄的 DOI 向 Crossref 查證書名。書名錯誤時，更正值取自 Crossref（`{"field": "book", "cited": ..., "crossref": ...}`）；把期刊論文引用為書籍章節時，錯誤的欄位是 `journal`。沒有來源能確認書名時，book 會列為 not checked，只有引用文字寫出 PubMed 記載的叢書名時才會判為 `verified`。Crossref 沒有回應時，該列會說明，而且不會是 `verified`，請再查一次那一筆。Crossref 的書名與引用的書名大部分字詞相同，或引用的是它的縮寫（`ICCV`、`Proc. IEEE Int. Conf. ...`）時（研討會常有多種寫法），不算正確也不算錯誤：book 為 not checked。
引用文字中的編者（`(Eds.)`、`書名, edited by`、`書名, eds A. Name`）、版次，或名稱前的 `In` 加上頁碼，都像是在引用書，但沒有一項能確定：德文格式把 `In:` 放在期刊前面（`In: Pain 159 (2018), Nr. 11, S. 2414-2416`），有些期刊名稱本身就有 `ed.`，論文標題也會有 in 這個字（`Work during COVID-19, in Italy`）。因此這些標記只影響對引用名稱的判斷：PubMed 紀錄的期刊名稱相符時就算確認；年份、卷、期、頁碼照一般論文比對；標題、第一作者與年份都相符的紀錄一定會列出，只有名稱無法確認時為 `UNSURE`。`In` 後面沒有編者也沒有版次，而且沒有來源能確認該名稱屬於這筆紀錄時，會再向 PubMed 查這個名稱：PubMed 認得的其他期刊是錯誤的 `journal`，PubMed 把簡稱讀成該紀錄期刊的（`CVPR`、`MICCAI`）則是正確。什麼都查不到時，`possible_book` 列出文字可能指的書。

`unresolved` 代表 PubMed 沒有可接受的紀錄，不等於該文獻是捏造的。引用文字讀不出標題、期刊或年份時，
`parsed_reference.unread_fields` 會列出這些欄位，該列也會說明，`check-refs` 則回報 `UNSURE` 而不是 `NOT_FOUND`。這類列另附三項查詢：`cited_place`
（引用卷次中起始於、包含、緊鄰該頁的 PubMed 文獻；PubMed 沒有 `E1010` 這類文章編號時，也查 `1010`，列在 `without_letter`）、`crossref`（以標題與作者查詢 PubMed 未收錄的文獻，並列出不同的欄位）
與 `closest_records`（各次搜尋中最接近的紀錄，最多三筆，沒有一筆確認為引用的文獻，但其中可能就有它，例如標題譯法不同，請比對作者、期刊與年份；另以主要標題字詞或第一作者作較寬的搜尋，筆數在 `retry_queries`）。Crossref 有該文獻時，也會用它的 DOI 查 PubMed，標題常見的紀錄因此仍找得到。
Crossref 上標題相同但第一作者、起始頁、年份或書名不同的文獻是 `similar`，不是 `found`。預印本的 `published_as` 是 Crossref 連到的期刊論文，標題可能不同。含有臨床試驗註冊號碼的條目不是論文，該列會寫出查詢註冊資料的指令（`trial_registrations`）。書籍章節（`In: Editor (ed.) Book`）以章名加書名查詢 Crossref。這些查詢合計限時 15 秒。查詢失敗、被限流或時間用盡，以及 PubMed 沒有引用的期刊名稱或卷次時，
都會明確說明，不會看起來像查無資料。PubMed 有該卷、但沒有引用的文章編號時，這就是結果：`PubMed has BMJ 372, but no article with the number e099777`。

Cochrane 系統性回顧的各版本編號相同，而 PubMed 不一定把每一版連到下一版，有時還連到另一篇回顧。因此 `verify_reference_list`、`check-refs`、`evidence_check` 與 `check-quotes` 會以編號檢索（每 50 篇回顧一次），列出最高的版本，紀錄沒有連結時也一樣。`fetch` 與 `search` 只顯示 PubMed 本身的連結。檢索失敗時寫成 `latest linked version ... (there may be a later one)`（JSON 為 `by_links`），並列出失敗的來源；引文的紀錄若沒有連結，`detail` 會寫 `not checked for a newer version`。

紀錄連到下一版，不一定是最後一版。`newer_version` 會一路追到最後一版，最多十步：`updated: latest version 29388197 2018 "..."`；JSON 的 `latest_version` 是最後一版，`pmid` 仍是下一版。一筆紀錄列出多個新版時，每一個都會追，以年份最晚的為最後一版；年份相同時只列出下一版（`newer version`）。途中有紀錄（包括下一版本身）讀不到時，會列出該版並註明 `not looked up: there may be a later one`。

期刊名稱與 Cochrane 版本的檢索限時 5 秒（shell 指令為 15 秒），判定不會為此等得更久。讀取通知標題之後，才尋找 PubMed 未連結的勘誤，時限相同；已有新版的文獻也會尋找。Markdown 回覆會列出每個失敗的來源（`INCOMPLETE, not every source answered: PubMed erratum search`），JSON 則列在 `degraded_sources`。

每列都有 `integrity`；沒有對應紀錄時為 `not_checked`，不會是 `none_found`。狀態為 `not_checked` 的列沒有比對過：時間用盡，或程式處理該筆時出錯，
此時備註會說明，不會說成是資料來源失敗。若引用的研究已撤稿、更正或有關切聲明，
JSON 報告會列出 `integrity_alerts`，請優先告知使用者。

#### 交付前檢查答案

`evidence_check` 套用 Claude Code harness 評分 agent 時使用的同一套確定性規則，讓答案在讀者看到之前先經過檢查。每個 item 是一筆引用的 `pmid`，可附逐字 `quote` 與該引文必須包含的整數 `number`。回覆每筆一行（通過的也列出），包含引文與數字的判定及各公告標題；更正只顯示，不算未通過。PubMed 未連結的勘誤只有 `verify_reference_list` 會尋找。檢查會回報 PubMed 不認得的 PMID、不是逐字出自該紀錄標題或摘要的引文（比對前會統一大小寫、空白、破折號與引號；`...` 依序分隔片段；上下標可用任何寫法，如 `CD8+`、`CD8(+)`、`CD8^+` 或 Unicode，但改變的數字不算相符，`10^5` 寫成 `105` 會指出原因，引文也不能把數字或詞截短，例如從 `nonsignificant` 或 `non-significant` 截出 `significant`，或從 `900 000`、`75,0`、`(MD) -2.3`、`MD = - 2.3` 截出 `900`、`75`、`2.3`，回覆會列出完整的詞或數字；數字前的破折號除非位於兩個數字之間，否則視為負號，引文須一併抄錄；數字中的 `·` 等同小數點，緊貼下一個詞的段落標籤如 `BackgroundThe`、`METHODSCT scans` 不算該詞的一部分；引文開頭的段落標籤如 `RESULTS:` 會忽略，冒號前的其他文字則會比對）、不在引文中的數字、已撤稿或有 expression of concern 的引用紀錄，以及被當成研究引用的撤稿或勘誤公告。提供 `expected_pmids`（例如篩選後的納入集合）時，還會列出答案遺漏的預期紀錄、集合外的紀錄與重複引用。只有什麼都沒回報時 `passed` 才為 true。

```text
evidence_check(
  items=[{"pmid": "32417976", "quote": "A total of 1,204 patients were randomised", "number": 1204, "label": "row 1"}],
  expected_pmids=["32417976", "34999964"],
)
```

全文引文不在檢查範圍內：請引用摘要，或註明數值來自全文。PubMed 查詢失敗會以可重試的錯誤回傳，不會當成檢查結論。它和 `verify_reference_list` 不同：輸入是 agent 已有的識別碼，檢查的是答案對它們的陳述，而不是自由文字引用能否對應到紀錄。

#### 一個研究問題的共享證據帳本

`evidence_ledger` 把一個問題的證據保存在伺服器上，讓多個 agent（或同一個 agent 跨 session）分工處理而不重複、不遺失。帳本包含主張、候選紀錄、納入/排除決定、發現（每篇研究對每個主張的方向與逐字引文），以及每一次加入紀錄的搜尋。

- **加入紀錄**：來自 PMID、已存 pipeline（`unified_search(options="all")` 存下的 PubMed 完整集合），或一個目的：`counter`（否定結果用語、評論與讀者來信、撤稿與勘誤公告、提前終止的試驗）、`conflict`（原始研究）、`consensus`（系統性回顧、統合分析、指引、試驗）、`evolution`、`related`（種子 PMID 的相似、被引與引用紀錄）或 `gap`（只計數的格狀搜尋）。每次搜尋都記錄筆數，「搜過、沒有找到」也是結果。
- **分工**：用 `next_batch` 與 `record`。批次會以呼叫的 `agent` 為名租出，租期內其他 agent 不會拿到同一筆；租約到期的項目回到佇列，重複呼叫會先拿回自己持有的項目。`reviews_per_record: 2` 代表每筆需要兩個獨立 agent。附 `submission_id` 的提交重送時只會重放，不會重複計數。`record` 帶 `next_limit`（1–200）時，若沒有判定被拒，同一個回應會帶回該 agent 的下一批。`seed` 的 PMID 可給清單，也可給以逗號、分號或空白分隔的文字。
- **先看標題**：`next_batch` 加 `titles_only`（`limit` 最多 200），每筆一行 `pmid | year | title`。先記錄明顯排除的，再不加 `titles_only` 呼叫 `next_batch`，取得仍持有紀錄的摘要。帳本只給過該 agent 標題時所做的判定會如實標記，並計入 `progress.decided_on_title_only`；報告時請寫成標題篩選，不是讀過摘要。PubMed 沒有摘要的紀錄同樣計入；帳本從未顯示過的紀錄，其判定不會標記。
- **順序**：篩選批次會把可能納入的紀錄排在前面（`priority_rank`、`prioritized_by`）。帳本還沒有一筆納入和一筆排除時，依紀錄和帳本問題的字詞重疊（BM25）排序，有選用決策模型時與模型分數融合；之後改由依已記錄判定重新訓練的分類器單獨排序。在七個 CLEF TAR 回顧上重播，篩完前 10% 時找到 59% 的納入研究，依加入順序只有 9%。只改順序，不排除任何紀錄。`PUBMED_SCREENING_DECIDERS=off` 恢復加入順序；`pubmed://decisions/policies` 列出目前啟用的決策者。
- **停止**：依優先序給的批次，以及其後的最後一批，附 `stopping`（規則版本 `screening-stop/1`）：`budget`（篩過 75%，或增益曲線膝點的斜率比達 6，且篩過的筆數 ≥ 10 × 候選數 ÷ 已找到的納入數）與 `consecutive_excludes`（出現納入後，最近 100 筆判定都是排除），並列出已篩與未篩的筆數。在 12 個 CLEF TAR 回顧（64–5,220 筆）上重播，在第一條規則成立時停止，平均篩 38%（1,600 筆以上為 18%），最終納入研究至少保留 98%（[R5 報告](reports/beyond_context_r5_2026-12-18.md)）。停不停由審查團隊決定：伺服器不排除也不結案。要停時，用 `force` 執行 `close`，附註寫明依據的規則與未篩的紀錄，並向使用者報告。
- **匯入**在別處完成的篩選：`seed` 加上 `decision`（`include` 或 `exclude`），把 PMID 或 pipeline 記為已篩。先匯入納入的，再把整批搜尋以 `exclude` 匯入；帳本已有的判定不會被覆蓋。匯入的判定會用來訓練排序，但不計入停止規則。
- **補漏**用 `expand` 找回查詢式漏掉的研究。種子是帳本裡已納入的論文；伺服器收集它們的參考文獻、引用它們的論文（iCite 與 PubMed 的聯集）與 PubMed 相似文章，依和納入論文的關聯強度排序，把帳本沒有的前 50 筆（`limit`，最多 200）加入。回應由強到弱逐行列出：PMID、年份、分數、關聯（`cites 2, similar to 1` 計的是你的納入論文數）與標題。篩完這一輪再呼叫一次，新納入的論文會成為種子。連續兩輪篩完都沒有納入時，`recall.finished` 為 true。`min_year` 與 `max_year` 限定出版年份（以 PubMed 所載為準）。以 40 篇已發表回顧重播，平均召回率由 0.90 升到 0.97（25 篇診斷回顧）、由 0.68 升到 0.84（另外 15 篇）；讀同樣筆數的放寬查詢式是 0.92 與 0.70。重播採用回顧作者自己的判定；在 6 篇回顧的實測中，能寫程式的 agent 不用本伺服器也找回一樣多，而且比較便宜（[報告](reports/recall_completion_2026-12-23.md)）。
- **寫入時檢查**：發現的引文必須逐字出自該紀錄的標題或摘要；宣告為 `full_text` 的引文會保留但標示未驗證。決定或方向不一致會成為衝突，用 `adjudicate` 裁決；`link` 把同一試驗的多篇報告合併為一個研究。
- **完成**：`summary` 依主張與研究設計列出方向、引文、衝突與搜尋紀錄；`check` 以最新的 PubMed 紀錄重新比對每段引文並讀取撤稿狀態；仍有紀錄、發現或衝突未完成時 `close` 會拒絕，強制結案需附說明並標示為不完整。
  `summary` 另列 `integrity_events`：租戶事件紀錄（來自 chronicle build 或 ledger `check`）中，關於納入報告的撤稿或關切聲明，而 ledger 已存的中繼資料沒有顯示者。

伺服器不判斷證據的意義：方向是 agent 的判斷，找到紀錄的搜尋分支只是線索。

與 `options="all"` 相同，目的搜尋只套用年份篩選；物種、語言、年齡等限制請寫進查詢式，例如 `humans[mh]`。

`unified_search(query, options="purpose:counter")`（也可用 `conflict`、`consensus`、`evolution`）在一次呼叫中把同樣的目的搜尋放進帳本 `purpose-<name>-<hash>`，回傳每次搜尋的筆數，以及加入主張、篩選與摘要的呼叫。

### 全文、圖表與圖片證據

![全文、圖表與生醫圖片流程](images/visual-evidence-workflow.svg)

這條路徑涵蓋 `get_fulltext`、`get_text_mined_terms`、`get_article_figures`、`prepare_figure_search` 與 `search_biomedical_images`。全文、figure metadata、image search 是不同證據通道，各自有不同可得性限制。

若預計深入閱讀搜尋結果，可使用 `unified_search(query="...", fulltext="prefetch")`。
搜尋不等待全文，伺服器會在背景準備排名前三篇中符合條件的開放取用 XML。
預設 `fulltext="off"`，一般探索不增加預取請求。

選定文章後正常呼叫 `get_fulltext`，優先使用
`enrichment.fulltext_prefetch.articles` 列出的 PMCID source，直接共用已完成或進行中的
XML，省去再次解析 PMID 的請求。這是排程當下的快照，**不必輪詢**。
每列也提供 `read_request`（`tool` 與原生 `arguments`），可直接取得 JSON 文字全文，
有需要再加 `sections`。尚未開始的預取會改為前景讀取；已開始的下載繼續共用，仍遵守來源配額。
快取保存 15 分鐘，依穩定租戶與伺服器隔離，重啟後消失；不同章節讀取共用完整 XML。

背景一次只取一篇、含排隊最多 15 秒、不重試，也不預先抓 PDF、圖表或使用機構／瀏覽器登入。
缺少 PMCID、明確標記非開放取用的結果會跳過；pipeline 呼叫須使用 `fulltext="off"`。
管理者可設定 `PUBMED_FULLTEXT_PREFETCH_LIMIT=0` 關閉，或用 1–3 縮小候選範圍。
匿名服務請求不保留跨請求的背景工作與快取。

未閱讀的文章仍可能浪費請求，因此廣泛篩選時應維持關閉；即使不預取，一般全文讀取也會共用
XML 快取。只需要文字時可設定 `include_pdf_links=False`，XML 成功後便省去額外 OA 連結查詢。
詳見[完整評估與成本比較](design/FULLTEXT_PREFETCH.md)。

一般長度的文章會完整回傳：摘要、正文（標題顯示階層，例如 `## Results > Efficacy`）、
列在引用章節之下的表格（`### Results > Efficacy > Table 3`）、圖說，以及經費來源等附屬資訊。
超過 `PUBMED_RESPONSE_BUDGET_CHARS` 時只省略整個章節：摘要一定保留，表格最多用一半空間，
其餘依結果優先、前言與附屬資訊最後的順序填入正文；開頭幾行會列出可取回其餘內容的
`get_fulltext(sections=...)` 呼叫。JSON 以 `status: partial`、`content_truncated`、
`omitted_sections` 與 `read_omitted` 標示。單一章節超過一次回應時，會拆成
`Title (part 1/3)` 逐段讀取，表格的每一段都重複表格標題與欄名列。`Results (own text)`
是直接寫在標題下的文字，不含子章節與表格。JSON 的正文只在 `content_sections` 出現一次。
後續呼叫會讀取同一份快取全文。

上標字母只有在來源有連結，或同一個表格有該字母的註解時，才放在方括號內（`ALT (IU/L)[b]`）；上標數字寫在 `^`
之後（`10^9`）；連到參考文獻的編號照來源的寫法放在方括號內（`in IBD.[15 17 19]`）；其他上標照一般打字的寫法（`BRAFV600E`、`H-2Kb`）。來源只提供圖片的符號寫成 `[image 檔名]`。
更正公告可能把同一個表格或圖印兩次：兩個都會編號，並附上公告在它上方說明是哪個版本的字句（如果有），
例如 `Table 1 (after "instead of:") (part 2/2)`。正文中沒有圖號與圖說的圖片（更正後的圖常是如此）
列在 `Figures` 之下，標為 `Image 檔名`。
開頭幾行另外說明：

- PubMed 連到這篇的撤稿、疑慮或更正；公告的摘要或 PMC 全文讀得到時附上原句，否則指出去哪裡看；原句被截短，或提到表格或圖時，接著寫出完整公告在哪裡；最多讀兩份公告，撤稿優先，其餘列為未讀
- 有哪些補充檔案（預設不讀，用下文的 `--supplement` 讀取）與它們的位置：文章頁面；要求整篇或圖時，PMC Open Access 檔案中有的則附該處網址
- 來源沒有圖時會說明
- 要求結果章節時，哪些相關表格放在其他標題下

只想查某件事時，用 `find="mortality|death"`，不必讀完整篇：回應只有含這段文字的句子、表格列與
參考文獻，附位置與總數。這是純文字，不是樣式；`|` 分隔不同說法，有大寫字母時區分大小寫。
文章裡的不斷行連字號、破折號、彎引號或連字，視同鍵盤打出的字元，反過來也一樣，指令的 `--grep`
也相同，並且找得到以任何方式分隔千位的數字。沒有標題結構的文字（例如 PDF 抽取）若重印了摘要的句子，該句只列一次。
表格列會附上欄名（來源沒有標出標題列時除外）與它所屬的上層列。沒有全文時，請開 `Page of the article` 的網址；
其他來源提供的連結可能是其他版本（`link_versions`）或其他文章。
`sections` 可縮小尋找範圍。`source` 也接受最多 10 篇的清單，平分一次回應的長度上限，因此清單
請搭配 `find` 或 `sections`；讀清單時不會讀 PMC 文章頁。JSON 清單中每篇只有精簡欄位（`warnings`、`not_in_text`、
`why_no_text`、`sections_not_found`、`links`），沒有下一步計畫與建議工具；放不下的部分由
`read_omitted` 列出讀取的呼叫。要求的章節很長時，開頭會列出各部分的長度。清單加上
`include_figures` 時，圖說太長的文章仍列出各圖的標籤與圖片網址，並以 `figure_captions` 說明；
清單中的文章共用一次請求的時間。每則圖說之下有圖片網址，找不到或查詢沒有完成時會說明；沒有圖說的圖也會列出，標為 `[no caption]`。期刊以一組圖片刊出的圖算一張，附上每個圖片網址；各圖片自有圖說時，整組的圖說列在前面。讀單篇時，PMC Open Access 檔案沒有的
圖片會再到 PMC 文章頁尋找。

`sections` 以逗號分隔，可用 `abstract`、`introduction`、`methods`、`results`、`discussion`、
`conclusion`（含其子章節）、`tables`、`Table 3`、`figures`、`Figure 2`，或任何標題與階層路徑。
`methods`、`results` 依 JATS 章節類型、標題與編號對應；期刊都沒有標示時，只依已辨識標題之間的
順序推定，否則回報找不到。

指定結構化章節時，`section_selection` 提供要求、可用與未找到的標題。
缺少章節不會以摘要冒充，也不會因此再次抓取 PDF；改用回應列出的標題或省略 `sections`，
一次修正便可共用原 XML。空白篩選項目會忽略、沒有文字的章節會排除，無標題正文以 `Body` 列出。
沒有標題結構的文字（PDF 抽取、CORE）會完整回傳並註明；紀錄有摘要時，摘要另列為一個章節。
只有摘要的 XML 不算全文成功，仍保留正常備援取得流程。例外是 PMC 本身標為會議摘要的紀錄：摘要就是
全部內容，以 `Abstract > Methods` 等章節連同圖回傳並附通知 `conference_abstract`，不再讀 PDF。
這種紀錄或其他本身沒有正文的紀錄，若由多篇文章組成（會議的各篇摘要、往來的讀者來函、報告的各章），
每篇都列在自己的標題之下，先列作者與機構：`sections="methods"` 會回傳每篇摘要的方法，上百篇時用 `find` 最快。
文章旁附的譯文、同儕審查與回覆不算它的正文，通知 `texts_left_out` 會列出。
來源標明正文只有 PDF 或頁面影像時，該紀錄不算正文：附通知 `pdf_only`，繼續嘗試其他來源與 PDF，
都沒有時只回傳摘要與參考文獻的數量，`find` 也會搜尋參考文獻。
延伸來源的初始化或關閉失敗，會保留先前已成功取得的全文。

許多較早的文章在 PubMed 沒有 DOI，而 Europe PMC 補上的可能屬於另一篇。Europe PMC 提供、而 PubMed 自己的紀錄沒有的 DOI，
須由文章在 PMC 的紀錄自己列出，或與 Crossref 登記的標題、卷號與年份相符，才會使用、顯示與追查。期刊常把多封讀者來函刊在同一標題之下，
因此標題不完全相同，或 PubMed 的標題是翻譯而 Crossref 沒有頁碼時，還須有一位共同作者。NCBI 與 Crossref 都無法確認時，回覆會寫明這個 DOI 未經查證與誰沒有回應，
且不查以 DOI 為準的來源。已讀到全文時，最多為此等 2 秒，逾時則不附 DOI。

#### 伺服器讀不到正文時：`fulltext_plan` 與 `register_fulltext`

`get_fulltext` 依序提供：這篇已登錄的文字、PMC 開放取用檔案的 JATS（`pmc_open_access`，取文章的最新版本）、
不在其中的文章改取 NCBI PMC JATS（`ncbi_pmc`）、NCBI 失敗、沒有正文或過慢時改取 Europe PMC JATS、
公開的 PMC 文章頁（`pmc_html`），再到 OA 與機構路徑。PMC 文章頁只在讀單篇的
`get_fulltext` 讀取，而且只在有 XML 來源失敗、沒有正文或回報 `front_matter_only`
之後（不會只因 XML 慢而啟動）；此時若另一個 XML 來源仍在進行，先取得正文者勝出，
另一路標為 `superseded`。搜尋預取與批次流程永遠不會讀。請求以操作者的 `NCBI_EMAIL`
表明身分，未設定時改用本軟體的版本與公開儲存庫網址（絕不送出佔位信箱），每秒 1 次，另有每程序與
每 tenant 的每小時頁面上限（`PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT` 預設 60、
`PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT` 預設 20），依 tenant 快取，回應的
`fulltext_retrieval` 記錄網址、`retrieved_at` 與頁面顯示的授權文字，可用
`PUBMED_FULLTEXT_PMC_HTML=false` 關閉。CAPTCHA 驗證頁回報 `browser_check`（請用瀏覽器
開啟該頁），額度用完或冷卻中回報 `rate_limited`；兩者都會退避，不會重試。此時計畫會把文章頁（`host_fetch`）排在 `retry_later` 之前。

##### 補充檔案

`--supplement` 放在文章編號之後，列出補充檔案與編號；`--supplement 2`、`2,4`、`2-4`、`mmc1.docx`、檔名的一部分或 `all`
改讀這些檔案，不讀文章本身。檔案的章節、表格與工作表用法與文章相同，可搭配 `--toc`、`--table S3`、`--section`、
`--grep`、`--format jsonl` 與 `-o`。使用 `get_fulltext` 時，在 `sections` 指名檔案：`sections="supplement 2"`、
`"supplement 1, 3"`、`"supplement all"` 加上 `find="..."`，或 `"supplement 2, Table S3"`。

```bash
pubmed-search fulltext PMC8860036 --supplement                     # 有哪些檔案
pubmed-search fulltext PMC8860036 --supplement all --grep sepsis   # 其中符合的句子與表格列
```

- **能讀的檔案：** PMC 開放取用檔案中文章的 Word（`docx`）、Excel（`xlsx`）、`csv`、`tsv`、`txt` 與 PDF，每個最多
  40 MB。其他類型、太大的檔案、不在開放取用檔案中的文章，以及沒有取得的清單或檔案，都會列出原因與網址，結束碼為 3。
- **Word：** 採用接受所有追蹤修訂後的文字；註腳在 `Notes`，頁首與頁尾在最後。圖片、圖表與 SmartArt 只計數、不讀取。
  Word 自動編上的標題與清單編號不在文字中。公式寫成一行：`4π(D/2)^2`、`√(x)`、`x̂` 或 `hat(xy)`、`∑_(i=1)^n x_i`、
  `[a, b; c, d]`，並在需要處加上括號。
- **Excel 與 csv：** 每個工作表是一個表格，隱藏的工作表也讀並標明；隱藏的列與欄也在文字中並列出，文字方塊接在工作表之後。儲存格是檔案中儲存的值，不是畫面上四捨五入的值；
  日期與百分比照原樣寫出；沒有存下結果的公式會計數說明。合併儲存格的文字在每一列重複，其他欄以 `←` 標示。
  每列末端的空白格省略，請從左數儲存格；搜尋結果則會補上。
  工作表很少標出標題列，這時符合的列會附上第一列，但第一列也可能只是標題。

##### 出版社頁面與 PDF

`get_fulltext` 與 `pubmed-search fulltext` 只在出版社頁面真的有正文時才算讀到文章：摘要以外要有
足夠的內文，並且有參考文獻或常見的章節標題，或者像社論一樣根本沒有摘要。有標題、數段內文與參考文獻
而沒有摘要的來信，即使很短也算文章；以「To the Editor」等稱呼開頭並有參考文獻的來信，1,000 字起就算。只有摘要或預覽的頁面，以及文字很少又販售文章的頁面，回報
`abstract_page_only`；有一些文字但無法判斷是不是整篇的頁面（例如沒有參考文獻的短信）回報
`publisher_page_undecided`，請打開頁面確認。兩種情況都保留連結並繼續嘗試 PDF；最後沒有文字時，指令的
結束碼是 3。

PDF 也會讀取，不必另外安裝。只有 pypdfium2 沒有對應版本的系統不能讀，這時回報 `no_pdf_reader`；
`pdf_without_text` 表示 PDF 本身沒有文字（例如掃描檔）。PDF 的文字會標示為擷取所得
（`fulltext_provenance: derived`，stderr 為「text extracted from the PDF」），沒有章節與表格，請用 `--grep`。
每行是一個段落或一列表格；列中的 ` | ` 表示頁面上有寬的間隔，空白格不會留下痕跡，所以說明數值屬於哪一欄之前
請先數清楚。上標數字前有 `^`（`10^6`，或 `mice.^12` 的引用編號），U+FFFD 代表 PDF 沒有說明的字元。通知 `text_from_pdf` 提醒同一頁可能有其他文章的內容。頁面上只是連結到的 PDF，要有這篇文章的 DOI 或標題才採用，因為頁面也會連到補充資料、報告
與投稿須知。在頁面上找到的 PDF，頁數比文章在期刊中的頁數少時回報 `pdf_preview`，不採用。網址含
「preview」不能證明什麼，因為檔名常是文章標題；這種檔案會照樣讀取，頁數比文章少才拒絕。

沒有可用正文時，文字回應只有幾行：主要原因、沒有回答的來源、兩個最合適的連結、下一步的名稱，以及
標為「Abstract only」的摘要。`output_format="json"` 有每個來源的回答，以及 `fulltext_plan`：依序列出
適用於這篇的下一步，附 `why` 與 `legal`：

| `step` | 何時出現 | Agent 動作 |
| --- | --- | --- |
| `retry_later` | 有來源逾時、限流或被總時限略過 | `retry_after_seconds` 後只重讀這一篇 |
| `host_fetch` | 已知 PMCID，或找到公開 landing page | host WebFetch 讀該網址（逐字正文，不是摘要），再 `register_fulltext` |
| `download_oa_pdf` | 找到經確認為開放取用的 PDF | 下載到允許的資料夾；asset-aware-mcp `ingest_documents` 取得 citation-ready spans；`register_fulltext(file_path=...)` |
| `download_pdf` | 可免費閱讀（不一定是開放授權）或屬機構授權的 PDF | 同上，只限使用者自己的研究 |
| `check_access` | 存取權不明的 PDF（例如 CrossRef 的出版社連結） | 先確認使用者有權使用再下載 |
| `expand_discovery` | 有擴展來源尚未查詢 | `get_fulltext(..., extended_sources=true)` |
| `institutional` | 已設定 OpenURL、EZproxy 或 browser broker | `get_institutional_link` 或 broker；只在使用者自己的工作階段 |
| `zotero_attachment` | 有 DOI 或 PMID 可比對 | Zotero Keeper `check_articles_owned`，再登錄附件 |
| `ask_user_for_pdf` | 永遠最後一步 | 請使用者提供有權使用的副本 |

`register_fulltext` 將 host 或使用者提供的文字存入 tenant 全文儲存區。必填
provenance（`retrieval_method`、`retrieved_at`，以及 `source_url` 或檔案），宣告的
授權照原文保存在 `fulltext_retrieval.license`（不當成文章授權），網址中的帳密與
簽章參數會被移除。可送 `content`（Markdown、純文字、JATS 或 HTML，最多 1,000,000
字元）或 `file_path`（`.pdf`、`.txt`、`.md`、`.html`、`.xml`），檔案須在本機磁碟的
工作區、筆記資料夾、tenant 全文登錄資料夾（`<data>/fulltext/intake`）或
`PUBMED_FULLTEXT_INTAKE_ROOTS`；網路分享、裝置路徑、含 `..` 或經 symlink 離開這些
根目錄的路徑會被拒絕，遠端服務呼叫者只能送 content。超過大小、標題數或 HTML 巢狀
上限，或 JATS／PMC 頁面宣告的是另一篇文章，回報 `invalid_input`。重新登錄會取代該文
所有已知識別碼下的文字。之後的 `get_fulltext` 會優先回傳有正文的登錄，標示
`fulltext_origin: agent_supplied|user_supplied`、`fulltext_provenance: supplied`、
`provider_verified: false` 與 `supplied_not_verified`（`use_registered_fulltext=false`
可重查 provider）；沒有正文的登錄只會註明（`supplied_no_body`、`supplied_fulltext`），
provider 照常查詢。文獻筆記會記錄 `fulltext_state`，Chronicle 證據列透過
`fulltext_lookup_source` 取得同一份文字。PDF 只抽取純文字、沒有頁碼定位；需要
citation-ready spans 時，請把同一份 PDF 交給 asset-aware-mcp。

這些路徑只用於使用者自己研究的單篇閱讀。NCBI 允許個別閱讀 PMC 文章，但禁止從
PMC 網站系統性或大量下載；大量再利用請改用 PMC Open Access subset 服務。不要對
搜尋結果迴圈抓取、不要繞過存取控制或 CAPTCHA，也不要使用未授權副本。

當使用者提供 image URL 或上傳圖片 payload，且需要 agent 從視覺內容推論搜尋詞時，使用 `prepare_figure_search`。這個 tool 會回傳 MCP `ImageContent`；實際圖片語意解讀由 LLM agent 完成，agent 應接續呼叫 `search_biomedical_images` 或 `unified_search`。

當視覺問題已經文字化時，直接用 `search_biomedical_images`。目前主要來源是 Open-i，支援 `image_type`、`collection`、`article_type`、`specialty`、`license_type`、`search_fields` 等 filter，且需要英文醫學術語。

解讀空畫面前要先看 typed source coverage。只有合法的 Open-i page 同時是
`total=0` 且沒有 row 才是 empty；outage 或 malformed page 是 failed，有效/無效 row
混合則是 partial。Markdown 會保留這個差別與 unknown total。

### 外部生醫資料

![NCBI 延伸生醫資料流程](images/ncbi-extended-workflow.svg)

當問題從文獻延伸到 NCBI biomedical records 時，使用 `search_gene`、`get_gene_details`、`get_gene_literature`、`search_compound`、`get_compound_details`、`get_compound_literature` 與 `search_clinvar`。ClinVar 紀錄附有 dbSNP 編號（`rsid`）與 `cdna_change`。只用一個 rs 編號檢索時，ClinVar 也會傳回其他變異：dbSNP 編號不同的紀錄會排除，`left_out` 列出其筆數與編號。別名中有該編號的紀錄會保留，並列於 `alias_rsid`：dbSNP 可能已將它併入 `rsid`。單倍型各組成在 `rsid` 與 `cdna_change` 中順序相同，沒有值者為 `-`。

### 評估、時間軸與比較

![人工耳蝸史料的出版年與後來辨認出關聯的修訂時間](images/research-chronicle-lineage-flow.svg)
![評估與時間軸流程](images/timeline-evaluation-workflow.svg)

使用者問「哪些重要」、「領域何時改變」、「不同主題如何分歧」時，使用 `get_citation_metrics`、`build_research_chronicle` 與 `read_research_chronicle`。

`build_research_chronicle` 是唯一的研究演化 builder。它接受 `topic=...`、明確的 comma-separated `pmids=...` 或既有的 `chronicle_id=...`，會偵測 milestone-like papers，並可回傳 `summary`、`chronicle_map`、`timeline`、`tree`、`structure`、`graph`、`evidence`、`milestones`、`mermaid`、`narrative` 或 `json`。`mermaid` 是標準、經 audit 的圖：橫向年份主軸加 lineage 分支；`chronicle_map` 是同一座標契約的 JSON。已保存資料的 diagnostics 與比較一律使用 typed `read_research_chronicle(request={...})` actions。

用詞請保持精準：

- **Timeline**：按時間排序的 milestone projection。
- **Lineage tree**：由 timeline events 產生、受檢索範圍限制的分支投影，不是因果祖譜。
- **Chronicle map**：單一橫向時間主軸，各觀察研究線錨定在本次檢索範圍內最早的有日期論文；語意分支必須有多篇論文共同支持的訊號，只有 singleton 或 MeSH/keyword 訊號不足時會產生 audit warning 並退回研究階段分類。同年排列在日期 precision 不足時不代表先後。
- **研究 lineage**：使用 `build_research_chronicle`；它是唯一持久化時序與分支脈絡能力。
- **Citation tree**：`build_citation_tree`，從單一 seed PMID 建立 forward/backward citation network。
- **Research Chronicle**：`build_research_chronicle` / `read_research_chronicle`，持久化、版本化、有證據支撐的研究紀錄；詳見 [進階研究工作流](#/advanced-workflows-zh) 與 [Research Chronicle Rebuild Spec](#/research-chronicle-rebuild-spec)。

### 研究編年史 (Research Chronicle)

當使用者要的不是一次性快照，而是一份可以持續回頭維護的研究脈絡時，使用 `build_research_chronicle`。它取代了舊的一次性 timeline 工具：每個不可變 revision 都以原子操作和遞增編號追加，之後重跑就能做版本比對，回答「上次之後改變了什麼」。主軸是時序，分支是同一組 stored entries 的次要投影。

重建後的預設摘要比較前一版，最多顯示五個新增標題。若讀不到前一版，摘要會標示 `Change summary unavailable`。要逐一查核新辨認的分支，讀取 `action="diff"` 的 `branches.added_details[].evidence_observation`。兩個清單分別列出前版已見、本次才觀察到的文獻 ID 與出版年。混合或資料不足時，`basis` 會標為 `mixed` 或 `undetermined`。

| 想查什麼 | 如何讀取已保存的 revision |
| --- | --- |
| 當時有分歧嗎？ | `chronicle_map` 的圖上起點來自本線或子線最早有日期的篇目。`divergence_review.candidates` 提供同時涉及兩線的一篇、後來各線一篇，以及兩線可能早已存在的反例。`sources_for_review` 列出可查證當時論點的比較研究與共識文件。 |
| 哪條支線較活躍？ | `direct_activity` 逐年列出直接歸入該線與整版當年的篇數。若要說明特定群體如何採用某做法，需另查當時的紀錄。 |
| 這個領域建立在什麼上？ | 讀取 `output="structure"`。`main_path.all_literature` 與 `main_path.primary_studies` 是完整母體的引用主路徑；`roots` 是母體大量引用、卻不在 query 內的文獻；`integrity.retracted` 列出位於路徑上的撤稿論文及其 `flow_share`。 |
| 這個領域有哪些研究線？ | 在 `output="structure"` 中，`branches.items` 是引用社群，附 `hubs`（依其標題替研究線命名）、`cohesion_lift`、所接的主路徑論文與 `main_path_thread`；`branches.lexical_alignment` 把詞彙分支標為 `aligned` 或 `spread`。 |
| 我寫的研究史對嗎？ | `read_research_chronicle(request={"action":"check",...})` 對已存修訂查核最多 25 則主張（`precedes`、`builds_on`、`on_main_path`、`root`、`published_by`、`earliest_in_population`，以及缺口主張 `never_cocited` 與 `no_study_before`）。不是 `supported` 的主張要改寫或刪除。 |
| 缺口在哪裡？ | 在 `output="structure"` 中，`gaps` 列出附計數的候選：`unbridged_lines`（標題用詞相近卻少互相引用的研究線；R4 發現多數幾年內就被一起引用，所以當作匯合訊號，而不是沒人研究）、`stalled_lines`（原始研究降到先前速度的四分之一以下但仍被引用；未驗證）、`stated`（近期回顧逐字寫出的缺口句子）。說出缺口主張前，先用 `never_cocited` 或 `no_study_before` 查核。 |
| 能查證內文嗎？ | 讀取 `output="evidence"`，將有值的 `fulltext_lookup_source` 交給 `get_fulltext`。`fulltext_coverage` 統計已存的全文連結。取得失敗時，可記錄存取缺口，或用 PMID／DOI 比對有權使用的本機文庫。 |

分支描述選定 query / PMID / source / year 範圍裡觀察到的模式，不是因果演化。`earliest_observed_in_scope` 只標示 retrieved candidates 中最早的有日期文章，不證明它是整個領域的 first report。只有在日期 precision 所代表的區間互不重疊時，graph 才會宣稱 `precedes` 或 `supersedes`。

每個 chronicle entry 都帶有研究設計標籤、一行附引用的 claim、supporting / contradicting / updating 證據、所屬研究分支 (lineage)，以及 confidence。標籤優先來自 PubMed PublicationType，其次是 MeSH 研究設計 descriptor；只有 PubMed 尚未標引設計，或論文自述隨機分派受試者而標引與此矛盾時，才以標題或摘要文字推斷，並標示 `[heuristic]`。文字樣式也判斷不了時，由同一母體已標引論文訓練的本機分類器在最高類別領先次一類別達 0.3 時命名，標示 `[learned]`（修訂的 `design_classifier` 摘要列出訓練筆數；`PUBMED_DESIGN_CLASSIFIER=false` 可關閉）；選用的決策模型啟用 `study_design` 時，只處理仍無法分類的論文，並標示 `[model]`。已標引的研究設計優先於文字樣式 milestone，因此摘要提到 adverse events 的 RCT 不會被標成 safety alert。有摘要時，claim 會逐字引用該論文的結論句，並附章節與指向保存摘要的字元位置（`provenance.extractive_highlight`）；這是摘錄，不是詮釋。PMID 模式也會套用經驗證的 iCite metrics 計算 landmark score，但不重新排序指定集合；只是重述主題的 descriptor 不會形成分支（見 `lineage_diagnostics.excluded_topic_signals`）。型別化 provenance graph 以 Topic → Branch → Entry → EvidenceArticle 相連，並依 edge invariants 驗證。audit 會回報證據覆蓋率、識別碼覆蓋率、分支覆蓋率、語意 lineage 的依據與覆蓋率、heuristic 研究設計標籤、引文完整性、引用指標覆蓋率、graph 完整性、時序缺口與各來源回傳量。

Topic mode 會在 relevance-capped fetch 前，先把 `min_year`／`max_year` 套用到 PubMed request。最後的 event selection 固定保留觀察到的首篇與末篇，優先選明確的 landmark importance／citation，再用最大的時間缺口補足容量。source coverage audit 會區分 PubMed `returned` 與 `available`，並針對 capped sample、後續選取或未知總量提出警告。上游失敗或零篇回傳時會回報錯誤。PubMed 無法存取期間，可讀取既有 revision 繼續查證，並記下採用的版次。

PMID input 只接受 ASCII digits、可選的 `PMID:` prefix 與明確分隔符；DOI 或任意混合 identifier text 會被拒絕。entry ID 先依 PMID、再依 DOI 作為穩定 evidence identity，因此日期與 milestone 分類修正會成為 update，而不是假的 remove/add churn。Chronicle ID derivation、topic lookup、compare 與 continuity 共用 Unicode normalization、case-folding、空白折疊後的 topic key，但保留已儲存的顯示名稱。

同時符合多個 semantic signals 的論文會有一個 primary branch，並在 lineage diagnostics 保留 explicit secondary cross-links。若全部 entries 或已分派 entries 的重疊比例至少 20%，audit 會警告 branches 並非清楚分離。`confidence` 只代表 milestone detection confidence；可從 `landmark_entries[].score_components` 與 `observed_max_citations` 查核關鍵文章的評選依據。`branch_representatives` 也涵蓋未進入全域清單的支線。

- `build_research_chronicle(topic=...)` 或 `build_research_chronicle(pmids="last")`：以原子操作建立 revision N+1。啟用 session artifact persistence 時也會寫入 `research-chronicle-artifact/v1` bundle；若寫入失敗，Markdown 或 structured output 的 `artifact.status="failed"` 會明確揭露，而 revision 仍已保存。
- `build_research_chronicle(chronicle_id=...)`：只傳 `chronicle_id` 即可自動沿用前一版的 topic/PMID 與檢索條件再跑一次，建立 Revision N+1。解讀差異時要比對來源涵蓋、出版日期與分類變更。
- `read_research_chronicle(request={"action":"list"})`：列出已儲存的 chronicles。
- `read_research_chronicle(request={"action":"load","chronicle_id":"...","output":"mermaid"})`：讀取單一 revision 或合併圖。
- `read_research_chronicle(request={"action":"diff","chronicle_id":"...","from_revision":1})`：回報新增、更新與本次未觀察到的 entries，以及證據／分支變化；缺席絕不等於已證實退場。
- `read_research_chronicle(request={"action":"narrate","chronicle_id":"...","mode":"full"})`：產出每句 claim 都附 entry ID 與文獻識別碼的敘述。
- `read_research_chronicle(request={"action":"compare","selection":{"kind":"topics","values":["a","b"]}})`：使用正規化後的完整 stored-topic 名稱。同名對應多個 Chronicle 時會回報 ambiguity，應改選不同 Chronicle IDs；重複目標無效。
- `read_research_chronicle(request={"action":"check","chronicle_id":"...","claims":[{"kind":"precedes","earlier":"17585216","later":"22190555"},{"kind":"on_main_path","pmid":"30292760","path":"primary_studies"}]})`：逐則回傳判定（`supported`、`contradicted`、`not_supported`、`unverifiable`）與依據。參考文獻清單與前 N 名根源並不完整，所以沒找到引用是 `not_supported`，不是 `contradicted`；同年的先後是 `unverifiable`。`as_of_year` 修訂中，提到截點之後才發表之論文的主張會標 `after_cut`。

Public schema 與 runtime validation 都限制 Chronicle request：`max_events` 1–200、明確 set 最多 500 個 unique PMIDs、topic 最多 500 字元、list limit 1–100、compare 需 2–5 個不同 Chronicles。JSON projections 與 structured read actions 的 validation / not-found 錯誤也維持結構化。

#### 知識流結構與時間

每次 build 也會在**完整母體**上計算知識流結構，而不是只看排序後的候選：topic 模式以 ESearch 讀取該主題全部 PMID（上限 10,000），PMID 模式使用指定集合，再用 iCite 參考文獻建立時間有序的引用圖（被引 → 引用；逆時邊刪除，同年互引依 PubMed 紀錄順序斷環）。以 `output="structure"` 讀取；artifact bundle 中為 `knowledge_flow.json`。

- `main_path.all_literature` 是 SPC 主路徑。`main_path.primary_studies` 排除 PubMed 次級文獻（回顧、統合分析、信件、評論、社論、指引、protocol）後重算；`primary_basis` 標明依據，PubMed 出版類型讀不到時退回 iCite 研究旗標並寫入 `limits`。勘誤、撤稿聲明與 expression of concern 不進圖，數量見 `population.notices_excluded`。
- `main_path.provisional_tail` 是落在引用窗口（最近兩年）內的尾端論文：代表目前流向，不是定論。
- `roots` 是母體外的參考文獻，依「有參考資料的論文中引用它的比例」排序；`front` 依共同參考文獻把近期論文歸到路徑錨點；`translation` 是 iCite 生醫三角的逐年座標。
- `integrity.retracted` 逐篇列出撤稿論文是否在任一路徑上，以及 `flow_share`（經過它的來源到匯點路徑占比）。撤稿論文在路徑上，或出版類型讀不到（`integrity.checked=false`）時，audit 的 `knowledge_flow` 會警告。query 自己取回的論文不會被列為根源。
- `papers[pmid].entry_id` 把路徑上的論文連回 chronicle entry，`entry_coverage` 統計路徑上有多少論文已是 entry。
- `branches` 是引用社群（確定性 Louvain 模組度，再切成連通分量；至少占有引用連結論文的 `max(5 篇, 1%)`，最多 12 條）。每條附 `cohesion_lift`（線內引用數除以隨機圖的預期值）、兩篇 `hubs`、接到成員最常引用之主路徑論文的 `attachment`，以及 `main_path_papers`；`main_path_thread` 顯示每條主路徑依序經過哪些支線，`entry_papers` 顯示條目落在哪裡。伺服器不替支線命名。`diff` 會列出新出現、消失與成長的支線。
- `integrity_learned_elsewhere`（structure）與摘要中的「Integrity learned outside this revision」列出租戶事件紀錄中，關於本修訂論文、但修訂本身沒有顯示的 integrity 事實，並標明是修訂之前（`before`）或之後（`after`）得知。修訂從不改寫。見[內部事件紀錄](design/INTERNAL_EVENT_LOG.md)。
- 引用邊只表示一篇建立在另一篇之上，不代表認同或因果。

`gaps`（schema `research-gaps/v1`）列出研究缺口候選，每則附算出它的計數，段落另有 `thresholds`、`limits`，以及標明各種候選 R4 結果的 `evaluation`（[設計](design/RESEARCH_GAPS.md)、[R4 報告](reports/research_gaps_r4_2026-12-09.md)）：

- `unbridged_lines`：標題用詞相近（TF-IDF 餘弦 ≥ 0.2，去除重述主題與研究形式的詞）、互相引用卻不到隨機預期四分之一（`cross_lift` ≤ 0.25）的研究線對，附共用詞與兩條線的樞紐論文。已驗證為「即將匯合」的訊號：17 對中 15 對在 7 年內被一起引用，比較組為一半。
- `stalled_lines`：近 3 年原始研究降到先前 6 年速度的 25% 以下（推算至少 3 篇），但窗內仍有至少 3 篇論文引用的研究線。未驗證，只當線索。
- `stated`：最近 3 年最多 20 篇次級文獻摘要中寫出缺口的句子，逐字附字元位置與命中用語。不評分。

`check` 新增兩種缺口主張：`{"kind":"never_cocited","pmid":"...","other":"...","year":2020}`（兩篇的 iCite 被引清單在該年或修訂截點前沒有交集；相反時列出最早的共同引用論文；沒有年份時任何共同引用者都推翻主張，年份沒讀到的共同引用者使判定為 `not_supported`），以及 `{"kind":"no_study_before","terms":"children OR pediatric","year":2023,"design":"rct"}`（PubMed 計數：編年史主題 AND terms，出版年 ≤ year；`design` 為 `any`、`rct`、`primary` 或 `secondary`；只適用於主題型編年史；回傳實際查詢，PubMed 未照原樣執行時為 `unverifiable`）。`supported` 的意思是「紀錄中找不到」，不是「不存在」。

`build_research_chronicle(seed_pmids=[...], seed_limit=300)` 從 1–20 篇已知論文出發：母體是種子加上相關論文（與種子每共被引一次、每共用一篇參考文獻、每次直接引用各 1 分，至少 2 分，取前 `seed_limit` 篇，最多 500）。條目是種子與分數最高的論文；結構用整個鄰域計算，`metadata.seed_expansion` 記錄讀了什麼。種子模式不能和 `pmids` 或 `as_of_year` 同用。

`as_of_year=T` 建立歷史重建：母體與 entries 截在 T 年，entries 依 PubMed 相關度取回與挑選，不依 landmark 分數或後來的引用數，結果是另一部有獨立 ID 的 chronicle（`as_of_year` 不能接續 live chronicle，也不能截斷明確 PMID 集合）。`time_model` 帶有有效時間截點、來源斷言時間（iCite `last_modified`）、revision 的交易時間，以及每個欄位的 `stance`：引用邊與路徑是當時的事實，出版類型與轉譯座標反映今天的索引，撤稿是後見之明。entries 上的引用數仍是建置時的觀測值。

`read_research_chronicle(request={"action":"load",...,"recorded_on":"2026-06-30"})` 讀取該時刻當下的 revision（只給日期表示該日 UTC 結束；不能與 `revision` 同時使用）。`diff` 新增 `structure` 區段，列出各主路徑加入與離開的論文；至少兩部 chronicle 有結構時，`compare` 會帶 `main_paths`：用 Chronicle ID 比較 live 與其 `as_of_year` 版本，`shared` 是穩定的脊椎，其餘是截點後才變重要的論文。設計與時間模型見 [Chronicle 的時間與空間](design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md)。

Artifact preflight 會檢查實際 artifact payload builder 產出的檔名（再加上 store 產生的 manifest），而不是信任另一份平行常數清單。這只驗證 payload preparation；是否真的持久化成功，仍由 artifact locator／status 另外回報。

### Session、Pipeline 與排程重用

![Session 與 Pipeline 流程](images/session-pipeline-workflow.svg)

這條路徑涵蓋 `read_session`、`save_pipeline`、`list_pipelines`、`load_pipeline`、`delete_pipeline`、`get_pipeline_history`、`schedule_pipeline`、`unschedule_pipeline` 與 `pipeline_screening`。

系統性回顧時，PubMed search step 設 `retrieval: exhaustive` 會透過 E-utilities History Server 取得完整 PMID 集合（上限 `max_records` ≤ 10000；超過直接拒絕、不截斷），saved run 會連同 PRISMA-S 來源資訊一併保存：資料庫／平台、保存與實際查詢、PubMed query translation、總數／取回數、篩選條件、UTC 時間、server 版本與不可變 config snapshot。`unified_search` 只回傳有界預覽；`get_pipeline_history` 提供 `view="run"`、`view="prisma_s"`（Markdown + CSV）與 `view="records"`（完整集合分頁）；`prepare_export(pipeline_run=...)` 以 RIS/CSV/CSL-JSON 匯出完整集合；`block_analysis` step 以有界的僅計數查詢稽核 MeSH 區塊與詞彙貢獻；`pipeline_screening` 記錄逐篇篩選決策並產出 PRISMA 2020 流程數字。更新檢索第一次出現的文獻會自動進入待篩佇列。

本機與 service 能力刻意不同。可信任的本機 caller 可使用 workspace scope、`file:`
pipeline source 與 in-process scheduler。認證 service caller 只能讀取 tenant-derived store 中
已保存的 pipeline；process-wide workspace/file reads 會被阻擋，service Compose 也停用
scheduler，除非維運者另外提供單一 external leader/lease。

History read 採 fail-closed。持久化 run record 只要有一筆無法解析，就回報
sanitized error，不會跳過後產生誤導的部分清單或空歷史。

`snowball` 模板給 `query`（可選 `seed_limit`，1–10，預設 5）或 `pmids`（1–10 篇種子論文），`limit` 預設 20：
search → citing + references → union merge，保留原始搜尋結果。自訂 DAG 的
`related`／`citing`／`references` 可用 `inputs` + `seed_limit`，與 `pmid` 互斥；
依輸入順序取前幾個不重複 PMID，每個 seed 消耗一次外部呼叫預算，合併去重、
排除 seeds 後以 `limit` 截斷該 action 的結果。

排程 `diff_mode=True` 比較前次成功執行，報告新增文章與移除 PMID 各最多 20 筆，
首次標示 baseline；partial/error 不據以推論移除。`notify=True` 保存最後 run ID
與新增／移除數量，`list_pipelines` 顯示新增篇數並引導至 `get_pipeline_history`。
這是本機摘要而非外部推播，停用通知會清除舊摘要。詳見 [pipeline 教學](#/pipeline-tutorial-zh)。

### 機構存取

![機構存取流程](images/institutional-access-workflow.svg)

這條路徑涵蓋 `configure_institutional_access`、`get_institutional_link`、`list_resolver_presets`、`test_institutional_access` 與 `diagnose_institutional_access`。OpenURL 是 browser handoff；direct DOI 與 EZproxy 只有在環境已設定、且使用者有權存取時才是 agent-fetchable。

Resolver base 不得含 query parameter 或 embedded credential。PMID 診斷會獨立
揭露 DOI-resolution state，保留「確定沒有 DOI」與「PubMed 呼叫失敗」的差別。

### 匯出與本機筆記

![匯出與本機筆記流程](images/export-notes-workflow.svg)

這條路徑涵蓋 `prepare_export` 與 `save_literature_notes`。Citation exports 供 reference manager 使用；local notes 則是帶有 machine-readable metadata、可被人與 agent 後續編輯的 literature-review artifacts。
認證 service 回應會把所有 host path 改為 tenant-relative logical locator。

`pmids="last"` 使用完整的已儲存 PMID 選集，仍受 1,000 筆批次上限約束，
不再靜默只取前 100 篇。要排除引用匯出的摘要，請選本機格式並使用
`prepare_export(..., source="local", include_abstract=False)`。
官方 payload 保持原樣，因此 `source="official"` 搭配關閉摘要會在取得匯出內容前明確拒絕。

## 大型輸出的持久化 Query Memory

當 session persistence 已設定時，`unified_search` 與 `get_fulltext` 會把完整可重用輸出保存為 artifact，tool response 只回傳精簡 locator。請把 tool response 視為索引卡：它會有足夠的 counts、warnings 與 artifact hints 讓 agent 先回覆使用者；完整 evidence payload 則留在可重複讀取的 artifact files。Remote client 請透過 `read_session` facade 讀取；只有本機 MCP client 真的需要 server path 時，才設定 `PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS=true`：

```python
read_session(request={"action":"list_artifacts"})
read_session(request={"action":"artifact","locator":{"kind":"artifact_id","value":"..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."},"artifact_file":"audit.json"})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."},"artifact_file":"results.json","offset":0,"max_chars":200000})
```

Session management 啟用時，每一次 `unified_search` invocation 都會帶有穩定的
`search_run.run_id`：一般搜尋、validation/planning failure、inline pipeline、
`saved:<name>` 與 pipeline `dry_run=true`。Tenant-scoped `search-run/v1` journal 會在
provider I/O 或 terminal validation response 前寫入，保存已移除 credentials 的
replay request、normalized plan、每來源或每 pipeline step attempts、安全化 failure
details、精簡 result references、warnings，以及適用時的 artifact locator。
Structured response 會附 handoff，Markdown 則加入精簡 run note。

因此成功、零結果、partial、planning/execution failure 與 cancelled invocation 都能
被檢查。合法零結果的 journal status 是 `completed`，同時
`search_status.state` 是 `empty`；未完成的 active run 在啟動它的 process 超過 15
分鐘（lease）未更新後，才會被轉成 `interrupted` 一次，因此共用同一資料目錄的多個
process 不會中斷彼此仍在進行的搜尋。非 dry-run saved pipeline 還會另外保存 PipelineStore report/run
history；PipelineStore history 與 invocation journal 是互補關係。

```python
read_session(request={"action":"search_runs"})
read_session(request={"action":"search_runs","status":"partial","limit":20})
read_session(request={"action":"search_run","run_id":"..."})
read_session(request={"action":"replay_search","run_id":"..."})
```

`replay_search` 刻意保持 read-only。它回傳精確且不含 credential 的
`unified_search` kwargs 與 `automatic_execution=false`；agent 必須先檢查，再明確
呼叫 `unified_search`。Pipeline replay 會包含 inline 或 `saved:<name>` argument，
以及 `dry_run` / `stop_at`。包含 credentials 的 pipeline text 會被拒絕並記成 failed
run；provider key、token、cookie 與 secret 應放在 server environment
configuration。因為目前沒有公開 cursor-resume input，opaque cursor/token
provenance 無法就地續頁，replay 會開始新的 bounded request。

如果 terminal history commit 無法復原，bounded handoff 會變成
`status="history_unavailable"`，並帶有 `history_available=false`、預期 status 與
warning。Degraded state 會省略 inspect/replay actions，因為 durable recovery
無法保證。

`unified_search` artifacts 會使用 research envelope。建議先讀 `audit.json` 確認完整性警告，再讀 `query_strategy.json` 檢查實際搜尋策略，最後用 `results.json` / `results.toon` 取回完整結果清單。這樣不需要把長篇 article list 塞進 MCP response token，也保留可審計、可重現的搜尋紀錄。

Artifact publication 與 session indexing 是兩個獨立的 atomic boundaries。Session
reload 時，store 只會發現 session index 缺少、但結構完整且 checksum 已索引的
manifests，再透過 `search_run_id` 把 recovered search artifact 連回 run；只有早於該
metadata 的舊 artifacts 才使用保守的同 query fallback。

`local_path` 與 `manifest_path` 是 MCP server host 上的路徑，預設會被遮蔽。`get_fulltext` 的 artifact 一律保存完整文章。這就是持久化 query memory：agent 可以用 artifact ID 重新打開同一份已保存的 search/fulltext output，不必重跑外部來源呼叫。全文 artifact 可能包含文章正文，保存與分享時請遵守 publisher license 與機構授權條款。

## 本機 Wiki Note 匯出

![匯出與本機筆記流程](images/export-notes-workflow.svg)

搜尋完成後，如果使用者要留下受指引、半格式化、可被 agent 繼續編輯的檔案，使用 `save_literature_notes`。這比讓 agent 用一般 write file 自己拼 Markdown 穩定。

預設呼叫：

```python
save_literature_notes(pmids="last")
```

預設 `note_format` 是 `wiki`，每篇文章會輸出一個 `.md`，包含：

- YAML frontmatter：title、PMID、DOI、PMCID、journal、year、citation key、aliases、tags
- 產生 index note 時使用 Foam-compatible wikilinks
- wiki/Foam link target 使用 PMID、DOI、PMCID 或 fallback identifier；title 只作為 link label 與 alias
- 回應會包含 `wiki_validation`，列出產生的 wikilinks 與 unresolved targets
- triage 欄位：status、relevance、decision
- summary、key findings、methods/population、limitations、follow-up questions
- PubMed、DOI、PMC source links
- 預設會在 notes 或 index artifacts 建立時寫出 collection-level `references.csl.json` sidecar，方便接引用管理器

當 `unified_search` 回傳 PMID-backed results 時，next-tool suggestions 會主動包含：

```python
save_literature_notes(pmids="last", note_format="wiki")
```

這讓 agent 能直接交接到本機 LLM wiki，不需要自己從搜尋結果發明檔名或 wikilink。

支援格式：

| Format | 連結樣式 | 排版 | 適合情境 |
| --- | --- | --- | --- |
| `wiki` | `[[stable-id|title]]` | 預設 guided literature note | Foam、Obsidian-style、一般 wiki workflow |
| `foam` | `[[stable-id|title]]` | 與 `wiki` 相容 | 既有 Foam 使用者 |
| `markdown` | `` `[title](note.md)` `` | 同樣 guided sections | 純 Markdown repo |
| `medpaper` | `[[citation_key|title]]` | per-reference directory，內含 `<citation_key>.md` 與 `metadata.json` | MedPaper-style 或 Zotero Keeper-compatible reference library |

本機模式的目錄解析順序：

1. `output_dir`
2. `PUBMED_NOTES_DIR`
3. `PUBMED_WORKSPACE_DIR/references`（未設定時，若由 Claude Code 啟動則改用 `CLAUDE_PROJECT_DIR/references`）
4. `PUBMED_DATA_DIR/references`
5. `~/.pubmed-search-mcp/references`

認證 service caller 不會進入這套 host-path resolution。它們不能傳入 `output_dir` 或
`template_file`；筆記必須使用內建 format，並保存在當前 principal 隔離的
`references/` 目錄下。

## 好的 Markdown 文獻筆記排版

好的文獻筆記要把「可驗證書目資料」和「人/agent 的判讀」分開：

```markdown
---
title: "Article title"
pmid: "12345678"
doi: "10.xxxx/example"
citation_key: "smith2024_12345678"
source: "PubMed"
note_format: "wiki"
tags: ["literature", "pubmed"]
aliases: ["smith2024_12345678", "Article title", "12345678", "Smith 2024"]
---

# Article title

## Metadata
- PMID: [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)
- DOI: [10.xxxx/example](https://doi.org/10.xxxx/example)
- Journal: Journal name
- Year: 2024
- Authors: Smith J; Doe J

## Triage
- Status:
- Relevance:
- Decision:

## Summary
-

## Key Findings
-

## Methods And Population
-

## Limitations
-

## Follow Up Questions
-

## Citation
- Smith J; Doe J. Article title. Journal name. 2024. doi:10.xxxx/example
```

frontmatter 和 sidecar 放 retrieved metadata；正文區塊留給摘要、判讀、限制、後續問題。

匯出不代表已完成書目或論述支持度驗證。MedPaper 筆記使用 `verified: false`、
`trust_state: "unverified"`，摘要節錄標為 Abstract Excerpt。
`include_abstract=False` 會從新寫入的筆記、模板、sidecar 與 CSL JSON 排除摘要；
既有檔案只有在 `overwrite=True` 才會更新。每個檔案原子發布，但整批失敗時可能保留已完成檔案。


## 自訂 Template

在可信任的本機模式中，使用者有自己的排版時，用 `template_file`：

```python
save_literature_notes(
    pmids="last",
    output_dir="./references",
    template_file="./reference-template.md"
)
```

可用 placeholder 包含 `{title}`, `{pmid}`, `{doi}`, `{pmc_id}`, `{journal}`, `{journal_abbrev}`, `{year}`, `{volume}`, `{issue}`, `{pages}`, `{authors}`, `{abstract}`, `{citation_key}`, `{reference_id}`, `{note_format}`, `{created}`, `{pubmed_url}`, `{doi_url}`, `{citation}`, `{keywords}`, `{mesh_terms}`, `{csl_json}`。

認證 service 請改用內建 note format；server 會拒絕從 host filesystem 讀取任意 template，
並把 response 中所有 host path 改為 tenant-relative logical locator。

## Pipeline 與 Agent Bundle 參考文件

Pipeline tutorial 的正式來源是：

- `docs/guides/PIPELINE_MODE_TUTORIAL.en.md`
- `docs/guides/PIPELINE_MODE_TUTORIAL.md`

`scripts/build_docs_site.py` 會另外同步到 `.claude/skills/pipeline-persistence/references/`，讓不會打包 `docs/site-content/` 的外部 agent bundle 或 VSIX 也能讀到。
