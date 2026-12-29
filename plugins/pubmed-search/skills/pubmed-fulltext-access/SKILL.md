---
name: pubmed-fulltext-access
description: "Read articles, tables, figures: 全文, PDF, PMC, open access, fulltext, 讀不到全文, 免費下載, register_fulltext."
---

# 全文取得指南

有 shell，而且要讀多篇、特定表格，或在全文中找數字時（已安裝套件時省略 `uvx -q --from pubmed-search-mcp@0.27.0`）：

```bash
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search fulltext PMC9531607 --toc
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search fulltext PMC9531607 --table 1,2 --format tsv
uvx -q --from pubmed-search-mcp@0.27.0 pubmed-search fulltext pmids.txt --grep 'delirium.*%'
```

要多個表格時一次列出或用 `--table all`，不要每個表格呼叫一次，TSV 每行會先列出表格標籤；文章沒有的編號會在 stderr 列出，其他照常輸出。不知道編號時可用圖表標題中的字，例如 `--table baseline`；要全文但不要某些章節時用 `--skip introduction,discussion`，stderr 會列出隨之略去的表格。

多篇時一次列出所有 ID；`-o DIR/` 每篇寫成一個檔案，加 `--images` 一併存下圖檔（例如流程圖）。圖說之下有圖片網址。

`--grep` 的 `columns` 是表格列的欄名。只取結果章節時，stderr 會列出放在其他標題下的表格，照它加 `--table`。補充檔案預設只列出檔名，沒有讀取，所以不要說文章沒有報告那項資料；用 `--supplement 2`、`--supplement all` 或 `--supplement all --grep REGEX` 讀它們（Word、Excel、csv、PDF）。

不截斷；stderr 說某個表格不完整（INCOMPLETE）時，到原文核對該表。讀不到的文章約 15 秒內在 stderr 說明原因（來源標為開放的副本可等到 60 秒）、沒有等到的來源與連結，並印出標為 ABSTRACT ONLY 的摘要（來源有參考文獻時一併印出），結束碼是 3；引用時不要把摘要當全文，需要正文時改用 `get_fulltext`，照它的 `fulltext_plan` 進行。

## 描述
已知文章識別碼時，用 `get_fulltext` 取回可讀正文、來源與連結。伺服器拿不到正文時，回應的 `fulltext_plan` 會列出適用於這篇的下一步，由 host agent 用自己的 WebFetch、使用者的瀏覽器、asset-aware-mcp 或 Zotero Keeper 完成，最後以 `register_fulltext` 登錄，之後的 `get_fulltext`、筆記與 Chronicle 都會重用。若要找出「哪些文章的方法或結果提過某個詞」，先用 Europe PMC 的章節索引找候選，再回到原文核對。

## 觸發條件
- 「我要看全文」
- 「有 PDF 嗎？」
- 「這篇有 open access 嗎？」
- 「幫我抓方法或結果段落」
- 提到 PMC、全文、PDF、開放取用

---

## 核心工具

### 1. `get_fulltext`

```python
get_fulltext(source={"kind":"pmcid","value":"PMC7096777"})
get_fulltext(source={"kind":"pmid","value":"12345678"})
get_fulltext(source={"kind":"doi","value":"10.1038/s41586-021-03819-2"})
get_fulltext(source=[{"kind":"pmcid","value":"PMC7096777"}, {"kind":"pmid","value":"12345678"}], find="mortality|death")
```

### 參數重點

- `source`: 必填的 discriminated object；`kind` 明確指定 `pmid`、`pmcid` 或 `doi`，`value` 放對應識別碼；也可給最多 10 篇的清單，平分一次回應的長度上限，請搭配 `find` 或 `sections`；放不下的部分看各篇的 `read_omitted`
- `find`: 只回傳含這段純文字的句子、表格列與參考文獻，附位置；`|` 分隔不同說法，有大寫字母時區分大小寫；連字號與引號的各種寫法視為相同
- `sections`: 只抓特定段落，例如 `"introduction,methods,results"`；`"supplement 2"`、`"supplement 1, 3"`、`"supplement all"` 或 `"supplement 2, Table S3"` 改讀補充檔案（docx、xlsx、csv、tsv、txt、PDF；只限 PMC 開放取用檔案），可搭配 `find`；指令為 `pubmed-search fulltext PMC... --supplement 2`
- `include_pdf_links`: 是否回傳 PDF 連結
- `include_figures`: 是否一起帶 figure metadata
- `extended_sources`: 是否擴展到更多來源
- `use_registered_fulltext`: 預設 `true`，先用已登錄的 agent／使用者提供全文；`false` 會重新查詢 provider

### 來源順序

1. 只有 PMID 或 DOI 時先解析 PMCID：Europe PMC metadata（`europe_pmc_metadata`）優先；失敗、過慢或紀錄沒有 PMCID 時再問 NCBI（`ncbi_metadata`）。`not known whether PMC has it` 表示 NCBI 沒有回答，不是 PMC 沒有這篇，請稍後重試。
0. 這篇若已用 `register_fulltext` 登錄過且有正文，直接回傳該段文字（`registered_fulltext`，`fulltext_provenance: supplied`，標示 `agent_supplied`／`user_supplied` 與 `supplied_not_verified`），不再查 provider。只有摘要、沒有正文的登錄不會擋住 provider：照常查詢，並以 `supplied_no_body` 與 `supplied_fulltext` 註明。
2. 有 PMCID 時取結構化 JATS：先讀 PMC 開放取用檔案的最新版本（`pmc_open_access`）；文章不在其中時改向 NCBI E-utilities `efetch db=pmc`（`ncbi_pmc`）；兩者失敗、沒有正文或約 2 秒內未回應時再問 Europe PMC（`europe_pmc`）。`pmc_open_access` 的 `no_body` 只表示這篇不在開放檔案中。先取得正文者勝出，另一路標為 `superseded`。
3. 有 XML 來源失敗、沒有正文或回報 `front_matter_only` 後，才讀公開的 PMC 文章頁（`pmc_html`）；不會只因 XML 慢而啟動。此時若另一個 XML 來源（例如較慢的 Europe PMC）仍在進行，先取得正文者勝出，另一路標為 `superseded`。只在讀單篇的 `get_fulltext` 進行，清單、搜尋預取與批次流程永遠不會讀；請求以操作者的 `NCBI_EMAIL` 表明身分，未設定時改用本軟體的版本與公開儲存庫網址（絕不送出預設佔位信箱）；每秒 1 次、每程序與每 tenant 每小時有上限（`PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT`、`PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT`），用完回報 `rate_limited`；有快取，可用 `PUBMED_FULLTEXT_PMC_HTML=false` 關閉。回應的 `fulltext_retrieval` 記錄網址、`retrieved_at` 與頁面顯示的授權文字。
4. 之後才是 Unpaywall、institutional、CORE 與 PDF fallback；已取得正文時不再下載 PDF。
5. 沒有來源顯示有全文時，最多約 15 秒就回覆，沒有等到的來源標為 `deadline_exceeded`，不是「沒有全文」；Europe PMC 紀錄標為開放取用的文章、來源標為開放的 PDF 與正在下載的 PDF 可用到總時限（預設 60 秒）。沒有等到的下載主機列在 `unanswered_hosts`。沒有章節結構的文字只在沒有結構化版本仍在讀取時才採用。時限內未開始的來源列在 `sources_skipped`，不是「上游不可用」。

### 判讀來源狀態

| 欄位／代碼 | 意義 | 下一步 |
| --- | --- | --- |
| `source_errors[].code = rate_limited` | 上游限流，`retry_after_seconds` 為已套用的冷卻秒數 | 冷卻後只重讀這篇 |
| `upstream_retries_exhausted` / `upstream_connection_error` / `timeout` | 上游重試後仍失敗、連線中斷或逾時 | 稍後重讀；其他來源的正文仍可用 |
| `deadline_exceeded` 或 `sources_skipped` | 等待時間（約 15 秒，或總時限）到了，該來源沒查完或沒開始 | 不可據此判定沒有全文 |
| `configuration_required` | Unpaywall 沒查：伺服器沒有設定真實的聯絡信箱 | 不可判定沒有開放全文；請操作者設定 `NCBI_EMAIL` 或 `UNPAYWALL_EMAIL` |
| `cache_error` | 本機全文快取故障，上游狀態未知 | 重讀一次；持續發生再回報 |
| `source_notices[].code = front_matter_only` | PMC 有這篇，但出版者不允許 XML 下載，只回傳前置資料 | 不當成全文；伺服器會在單篇請求改讀 PMC 文章頁，仍失敗時照 `fulltext_plan` 的 `host_fetch` 進行 |
| `source_notices[].code = not_open_access` | Europe PMC 紀錄沒有標為開放取用，所以不提供文字下載；其網站仍可能看得到 | 看其他來源結果與連結 |
| `source_notices[].code = no_body` | 該來源完成但沒有正文 | 看其他來源結果 |
| `source_notices[].code = supplied_not_verified` | 回傳的是 `register_fulltext` 登錄的文字，伺服器沒有比對 provider 版本 | 引用時註明來源與取得方式；要重查 provider 用 `use_registered_fulltext=false` |
| `source_errors[]` 的 `pmc_html` = `browser_check` 或 `rate_limited` | PMC 要求真人驗證（請用瀏覽器開啟），或網站限速、每小時頁面額度用完，伺服器已退避 | 不要重試迴圈；照 plan 用 host 端讀單篇頁面 |
| `source_notices[].code = supplied_no_body` | 有登錄但沒有正文（例如只有摘要），所以照常查了 provider | 看 `supplied_fulltext` 的來源；需要時補登逐字正文 |
| `source_notices[].code = pdf_only` | 這個來源只有 PDF 或頁面影像、沒有正文（例如掃描檔） | 照 plan 的 `download_pdf` 取 PDF，再交 asset-aware-mcp |
| `source_notices[].code = abstract_page_only` | 出版社頁面只有摘要或預覽，不是全文 | 看 PDF 與其他來源；引用前要有正文 |
| `source_notices[].code = publisher_page_undecided` | 出版社頁面有文字，但無法判斷是不是整篇（例如沒有參考文獻的短信） | 打開連結確認；完整時用 `register_fulltext` 登錄 |
| `source_notices[].code = no_pdf_reader` | 找到 PDF，但這個系統沒有 pypdfium2 可用（少見） | 照 plan 下載 PDF 交 asset-aware-mcp |
| `source_notices[].code = pdf_without_text` | PDF 沒有文字（例如掃描檔） | 交 asset-aware-mcp，或請使用者提供文字 |
| `source_notices[].code = pdf_preview` | PDF 只有文章的前幾頁 | 不要當作全文；看其他來源 |
| `source_notices[].code = conference_abstract` | PMC 的這筆紀錄是會議摘要，摘要就是全部內容 | 以摘要引用，不要再找章節 |
| `source_notices[].code = texts_left_out` | 紀錄另附譯文、同儕審查、回覆或病例解答，沒有放進正文 | 需要那些內容時開 PMC 頁面；不要說全文裡沒有 |
| `source_notices[].code = publication_status` | PubMed 連到撤稿、疑慮或更正公告，附公告的說明或查閱位置 | 引用數字前先看更正內容 |
| `source_notices[].code = supplements_not_read` | 有補充檔案沒有讀，或只讀到一部分 | 不要說全文沒有報告；用 `sections="supplement all"` 加 `find` 查，讀不到的照訊息中的網址開啟 |
| `source_notices[].code = image_addresses_missing` | 有圖列出時沒有圖檔網址，附原因與文章頁 | 照訊息過幾分鐘再試，或開文章頁；不要自己拼網址 |
| `source_notices[].code = tables_elsewhere` | 要求的結果章節引用了放在其他標題下的表格 | 照訊息把表格加進 `sections` |
| `source_notices[].code = text_from_pdf` | 文字抽取自 PDF，同一頁可能有其他文章的內容 | 引用前確認該段屬於這篇；乾淨的摘要在 `abstract` 章節 |
| `source_notices[].code = other_version` | 取得的文字不是 PubMed 紀錄描述的版本（例如 preliminary report） | 數字可能與最終版不同；引用最終版的數字前先核對 |

---

## 拿不到正文時：`fulltext_plan` 決策流程

`get_fulltext` 沒有可用正文時，文字回應只有幾行：主要原因、沒有回答的來源、文章自己的頁面、其他來源的連結（可能是其他版本）、下一步的名稱，以及標為「Abstract only」的摘要。細節在 `output_format="json"` 的 `fulltext_plan`（只有無結構的 PDF 抽取文字時也有，文字回應則列在「🧭 Fulltext plan」）。每一步都附 `why`、`legal`，只列出適用於這篇的步驟，依 `order` 執行，取得文字就停：

| `step` | 何時出現 | Agent 用什麼做 |
| --- | --- | --- |
| `retry_later` | 有來源逾時、限流或被總時限略過 | 等 `retry_after_seconds` 後只重讀這一篇；不要迴圈或批次重試 |
| `host_fetch` | 有 PMCID 而伺服器沒讀到 PMC 頁面，或找到公開 OA landing page | host 的 WebFetch 讀該網址，要求**逐字**正文而非摘要；接著 `register_fulltext(..., provenance={"retrieval_method": "host_fetch", ...})` |
| `download_oa_pdf` | 找到經確認為開放取用的 PDF | 用 host 下載工具存到允許的資料夾；有 asset-aware-mcp 時 `ingest_documents` 取得 citation-ready spans；再 `register_fulltext(file_path=...)` |
| `download_pdf` | 可免費閱讀（free to read，不一定是開放授權）或屬機構授權的 PDF | 同上，但只限使用者自己的研究，不再散布 |
| `check_access` | 存取權不明的 PDF 連結（例如 CrossRef 的出版社連結） | 先確認使用者有權使用，再決定是否下載 |
| `expand_discovery` | 尚未跑擴展來源 | `get_fulltext(..., extended_sources=true)` |
| `institutional` | 伺服器已設定 OpenURL、EZproxy 或 browser broker | `get_institutional_link` 或 `allow_browser_session=true`；只在使用者自己的登入工作階段 |
| `zotero_attachment` | 有 DOI 或 PMID 可比對 | Zotero Keeper `check_articles_owned`；有附件就 `register_fulltext(file_path=附件, supplied_by="user", provenance={"retrieval_method": "zotero_attachment", ...})` |
| `ask_user_for_pdf` | 永遠最後一步 | 請使用者提供他有權使用的 PDF |

每個建議登錄的步驟都附 `register_with`（已填好 `source` 與 `provenance` 的引數骨架）。

```python
# 1. 伺服器端讀不到（例如出版者禁止 XML、PMC 頁面出現驗證）
plan = get_fulltext(source={"kind":"pmid","value":"30721296"}, output_format="json")["fulltext_plan"]
# 2. host_fetch：用 host 的 WebFetch 讀公開 PMC 頁面（逐字正文）
# 3. 登錄，之後 get_fulltext／筆記／Chronicle 都會重用
register_fulltext(
    source={"kind":"pmcid","value":"PMC6439616"},
    content="## Results\n...逐字正文...",
    content_format="markdown",
    provenance={
        "retrieval_method": "host_fetch",
        "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC6439616/",
        "retrieved_at": "2026-11-25T08:00:00Z",
        "license": "頁面顯示的授權或著作權聲明（照抄）"
    }
)
```

### `register_fulltext` 規則

- 必填 provenance：`retrieval_method`、`retrieved_at`，以及 `source_url` 或檔案。授權照抄頁面所示，不要推測。
- `content` 與 `file_path` 二選一。`file_path` 只能是本機磁碟上工作區（`PUBMED_WORKSPACE_DIR`）、筆記資料夾、tenant 的全文登錄資料夾（`<data>/fulltext/intake`）或 `PUBMED_FULLTEXT_INTAKE_ROOTS` 內的 `.pdf`／`.txt`／`.md`／`.html`／`.xml`；網路分享（`\\host\share`、`//host/share`）、裝置路徑與 `..` 一律拒絕；遠端服務呼叫者只能送 `content`。
- 登錄的文字一律標示 `agent_supplied`（agent 取得）或 `user_supplied`（使用者提供），`fulltext_provenance: supplied`、`provider_verified=false`；不會被當成 provider 全文。供應者看到的授權只放在 `fulltext_retrieval.license`，不當成文章授權。
- 同一篇文章以任一識別碼（PMID、PMCID、DOI）重新登錄，會取代所有已知識別碼下的文字；要更正就重新登錄。內容若宣告的是另一篇文章（PMC 頁面 canonical／citation id、JATS `<article-id>`），會以 `invalid_input` 拒絕。
- 內容有大小、標題數與 HTML 巢狀深度上限，超過回報 `invalid_input`；來源網址中的帳密與簽章參數會被移除。
- PDF 會抽取純文字但沒有頁碼或行號。需要逐句引用時，同一份 PDF 交給 asset-aware-mcp（`ingest_documents`／`parse_pdf_structure`）取得 citation-ready spans。
- 只登錄逐字正文；WebFetch 若回傳的是摘要，就不要登錄。

### 授權與同意

- **單篇、個人研究用途**：只讀這次問題需要的那一篇。不要對搜尋結果逐篇迴圈 WebFetch 或開瀏覽器，不要鏡像或批次下載。NCBI 允許個別閱讀 PMC 文章，但禁止從 PMC 網站系統性或大量下載；大量使用請改用 PMC Open Access subset／OA Web Service 等授權管道。
- **瀏覽器只用使用者自己的工作階段**，且需使用者同意；不得繞過付費牆、CAPTCHA 或存取控制，也不得使用影子圖書館或未授權副本。
- 保留宣告的授權與出處；機構全文與使用者 PDF 的分享範圍依其授權，不要再散布。

---

## 最常用範例

### 以方法段落找候選文獻

例如研究者想知道哪些復健研究在方法中提到步速，可透過既有入口執行這次補搜。Europe PMC 只對已收錄且可辨認章節的全文提供章節檢索。保留原有的標題／摘要檢索及其中尚無正文的候選，以免排除無法取得全文的早期研究。[Europe PMC 檢索範圍](https://blog.europepmc.org/2025/05/making-sense-of-europe-pmc-answers-to-your-biggest-faqs.html) · [章節欄位](https://dev.europepmc.org/doc/EBI_Europe_PMC_Web_Service_Reference.pdf)

```python
unified_search(
    query='rehabilitation AND METHODS:"gait speed"',
    sources="europe_pmc",
    options="shallow",
    limit=20,
    output_format="json"
)
```

Europe PMC 的 `METHODS:`、`RESULTS:` 語法只用於該來源。記錄執行日期、實際查詢、筆數上限、來源回報的總數或未知狀態與來源錯誤。命中時先標為「章節索引命中」。要主張研究確實量測步速，下一步必須取得該篇的定義、量測方式及段落位置。零筆命中也要保留這次搜尋的範圍。

例如這個查詢曾找回一篇回顧，Methods 裡的 `gait speed` 是書目檢索詞。引用這段可說明作者如何搜尋文獻；若要擷取參與者的步速，仍需追到實際執行量測的原始研究。[原文 Methods](https://pmc.ncbi.nlm.nih.gov/articles/PMC13748176/#Sec2)

### 1. 直接抓 PMC 全文

```python
get_fulltext(source={"kind":"pmcid","value":"PMC7096777"})
```

### 2. 只看方法與結果

```python
get_fulltext(
    source={"kind":"pmid","value":"12345678"},
    sections="methods,results"
)
```

`sections` 也接受 `abstract`、`tables`、`Table 3`、`figures`、標題或階層路徑（`Results > Efficacy`）。

### 3. 用 DOI 找 OA 版本

```python
get_fulltext(
    source={"kind":"doi","value":"10.1038/s41586-021-03819-2"},
    extended_sources=True
)
```

### 4. 全文連同 figures

```python
get_fulltext(
    source={"kind":"pmcid","value":"PMC7096777"},
    include_figures=True
)
```

---

## 圖表與視覺資料

### 取得文章圖表

```python
get_article_figures(source={"kind":"pmcid","value":"PMC12086443"})
get_article_figures(source={"kind":"pmid","value":"40384072"})
```

適合用在：

- 要單獨抽 figure caption 與 image URL
- 想快速找到流程圖、結果圖、顯微圖
- 需要比全文更結構化的圖像資料

沒有 `image_url` 的圖表示沒有來源給出網址；`graphic_href` 是檔名，`notes` 說明原因並附文章頁。

全文表格的合併儲存格會展開到它涵蓋的每一欄與列；無法展開的表格會附說明，不要自行推測對應的欄。

---

## 文字探勘

### 取得 text-mined terms

```python
get_text_mined_terms(source={"kind":"pmcid","value":"PMC7096777"})
get_text_mined_terms(source={"kind":"pmid","value":"12345678"}, semantic_type="CHEMICAL")
```

常用 `semantic_type`:

- `GENE_PROTEIN`
- `DISEASE`
- `CHEMICAL`
- `ORGANISM`
- `GO_TERM`

---

## 沒有 open access 時

### 使用已配置的機構連結

```python
get_institutional_link(source={"kind":"pmid","value":"12345678"})
```

連結供研究者透過自己的圖書館權限開啟。只有操作者需要設定 resolver 時，才用 `list_resolver_presets()` 查可用預設，或以 `configure_institutional_access(resolver_url=...)` 設定機構提供的網址。已授權的本地 Zotero 附件也可供核讀：Zotero Keeper `check_articles_owned` 找到附件後，以 `register_fulltext(file_path=..., supplied_by="user", provenance={"retrieval_method":"zotero_attachment", ...})` 登錄（Zotero storage 需列在 `PUBMED_FULLTEXT_INTAKE_ROOTS`）。先核對文章與版本，再保存頁碼或小節。機構全文或個人 PDF 的分享範圍依該份授權決定。

### 如何交代實際讀到的證據

| 這次取得的資料 | Agent 可交給下一步的紀錄 |
| --- | --- |
| `get_fulltext` 的 JSON 回應含正文 | 核對 `content_sections` 的實際文字，保存 PMID／DOI、來源（`section_provenance`）、可辨認的文章版本及段落／表格位置。`content_truncated` 為 true 時，`omitted_sections` 列出沒有回傳的章節，照 `read_omitted` 的呼叫取回。 |
| 已取得 XML，但指定章節缺失 | 依 `section_selection.available` 修正一次章節名稱，或省略 `sections`；仍缺少時標明哪個章節尚待核對。 |
| 僅有摘要、索引命中或連結 | 逐篇標明實際可讀範圍；照 `fulltext_plan` 補取單篇並 `register_fulltext`；保留文章在 Chronicle／篩選清單，將需要方法或結果佐證的陳述標為待核讀。 |
| `fulltext_origin` 為 `agent_supplied`／`user_supplied` | 註明取得方式（`fulltext_retrieval.retrieval_method`、`source_url`、`retrieved_at`）與未經 provider 驗證；PDF 需要逐句引用時改用 asset-aware-mcp 的 spans。 |
| 來源逾時、限流或被總時限略過 | 保留已取得的其他證據及 `coverage_status`、`source_errors[].code`、`sources_skipped`，將受影響的文章列為待補；依 `retry_after_seconds` 等候後，僅重讀所需的文章。 |

---

## 建議工作流程

### 情境 1：從文章直接拿全文

```python
fetch_article_details(pmids="12345678")
get_fulltext(source={"kind":"pmid","value":"12345678"}, sections="methods,results")
```

### 情境 2：搜尋後挑代表性文章讀全文

搜尋回應每列的 `read_request` 可直接呼叫文字全文；有需要才補 `sections`。
若 `section_selection` 列出未找到的章節，依 `available` 改名或省略篩選後讀取；
不要將摘要當成缺失正文，也不用輪詢背景狀態或重跑搜尋。

若預計深入閱讀，可在 `unified_search` 加上 `fulltext="prefetch"`；只對排名前三篇中已有
PMCID 的候選背景預取 XML。選定後用回應列出的 PMCID 呼叫 `get_fulltext`，會共用快取與
進行中的請求，不必輪詢。只讀文字可加 `include_pdf_links=False`。一般探索保持預設關閉，
避免下載未讀文章；完整限制見 `docs/guides/TOOLS_USAGE_GUIDE.md`。

```python
unified_search(
    query="remimazolam ICU sedation",
    limit=10,
    ranking="quality",
    fulltext="prefetch",
    output_format="json"
)

# 使用所選文章的 read_request.arguments；此 PMCID 僅為格式示例。
get_fulltext(
    source={"kind":"pmcid","value":"PMC7096777"},
    sections="methods,results",
    include_pdf_links=False,
    output_format="json"
)
```

### 情境 3：先抓全文，再抽圖表與實體

```python
get_fulltext(source={"kind":"pmcid","value":"PMC7096777"}, include_figures=True)
get_article_figures(source={"kind":"pmcid","value":"PMC7096777"})
get_text_mined_terms(source={"kind":"pmcid","value":"PMC7096777"}, semantic_type="CHEMICAL")
```

---

## 工具選擇規則

### 只想拿全文或 PDF

先用 `get_fulltext`

### 想抓圖表

用 `get_article_figures`

### 想抽 gene / disease / chemical

用 `get_text_mined_terms`

### 文章不是 OA，但你有圖書館帳號

用 `get_institutional_link` 取得已配置的圖書館入口；在使用者自己的瀏覽器工作階段讀到所需段落後，以 `register_fulltext(..., provenance={"retrieval_method": "host_browser", ...})` 登錄並更新核讀紀錄。

### `get_fulltext` 沒有正文

照回應的 `fulltext_plan` 依序執行，取得逐字正文後用 `register_fulltext` 登錄；PDF 另交 asset-aware-mcp 取得 citation-ready spans。

---

## 最後原則

全文工作流已經收斂成單一公開入口：先用 `get_fulltext`；拿不到時照 `fulltext_plan` 用 host 工具補取單篇，再以 `register_fulltext` 登錄供後續重用。需要圖表或 text mining 時再補用專用工具。
