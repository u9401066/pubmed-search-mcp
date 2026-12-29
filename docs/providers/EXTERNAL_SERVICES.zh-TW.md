<!-- Generated from src/pubmed_search/infrastructure/sources/service_catalog.py by scripts/build_external_services.py -->

# 外部服務清單

[English](EXTERNAL_SERVICES.md)

PubMed Search 可能連線的所有服務，包括網路上的服務與您自行設定的位址：共 37 項，其中 29 項不需任何設定即可使用。本頁由 `scripts/build_external_services.py` 依程式碼產生，請勿手動修改。`pubmed-search sources` 會列出同一份清單，並說明在您的電腦上哪些已啟用、未啟用或缺少設定。您交給 `prepare_figure_search` 的圖片網址也會被讀取。

## 檢索與資料服務

在您檢索、查詢資料、追蹤引用或需要圖片時使用。設定欄列的是環境變數名稱。

| 服務 | 用途 | 做什麼 | 需要什麼 |
| --- | --- | --- | --- |
| [PubMed (NCBI E-utilities)](https://www.ncbi.nlm.nih.gov/books/NBK25501/) | 文獻檢索、引用關係與指標、醫學詞彙 | 檢索 PubMed、讀取書目、找相似與引用文章、檢查拼字、查 MeSH 詞彙。 | 不需設定；可選：`NCBI_API_KEY`, `NCBI_EMAIL` |
| [NCBI Citation Matcher (ECitMatch)](https://www.ncbi.nlm.nih.gov/books/NBK25499/) | 識別碼與書目資料 | 由期刊、年份、卷、頁碼與第一作者找出參考文獻的 PMID。 | 不需設定；可選：`NCBI_API_KEY`, `NCBI_EMAIL` |
| [NCBI Literature Citation Exporter](https://pmc.ncbi.nlm.nih.gov/api/ctxp/) | 識別碼與書目資料 | 產生 PubMed 文章的官方 RIS、MEDLINE、CSL 書目檔，供匯出使用。 | 不需設定；可選：`NCBI_API_KEY` |
| [NIH iCite](https://icite.od.nih.gov/) | 引用關係與指標 | 提供被引用次數、依領域校正的引用比值，以及引用與被引用清單。 | 不需設定 |
| [Europe PMC](https://europepmc.org/RestfulWebService) | 文獻檢索、全文、識別碼與書目資料 | 檢索生醫文章與預印本，並對照 PMID、PMCID 與 DOI。 | 不需設定 |
| [Europe PMC 文章檔案](https://europepmc.org/RestfulWebService) | 全文、圖片 | 當 NCBI 失敗、太慢或沒有內文時，提供開放取用文章的分節全文。這些檔案 Europe PMC 限每秒 3 次、每分鐘 80 次。 | 不需設定 |
| [Europe PMC Annotations](https://europepmc.org/AnnotationsApi) | 基因、化合物、變異與標註 | 列出文字探勘在文章中找到的基因、疾病、化學物質與物種。 | 不需設定 |
| [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | 全文、圖片、識別碼與書目資料 | 在出版社允許時，提供不在開放檔案中的 PMC 文章全文，並由 PMID 或 DOI 找出 PMCID。 | 不需設定；可選：`NCBI_API_KEY`, `NCBI_EMAIL` |
| [PubMed Central 文章網頁](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | 全文、圖片 | 當全文檔沒有內文時，讀取單篇文章的公開網頁，並從中找圖片位址。每小時頁數有限，批次作業不使用。 | 不需設定；可選：`NCBI_EMAIL` |
| [PMC 開放資料儲存（Amazon S3）](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/) | 全文、圖片 | 存放 PMC 開放取用文章與作者手稿的檔案：分節全文（含表格與參考文獻）、PDF、圖片與補充檔案。 | 不需設定 |
| [PubMed Central 圖片伺服器](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | 圖片 | 提供 PMC 文章的圖片檔。 | 不需設定 |
| [NCBI BioC for PMC](https://www.ncbi.nlm.nih.gov/research/bionlp/APIs/BioC-PMC/) | 圖片 | 當另外兩個全文來源沒有圖說時，提供圖說文字。 | 不需設定 |
| [CORE](https://api.core.ac.uk/docs/v3) | 文獻檢索、全文 | 檢索數千個大學與學科典藏庫的論文，並提供其中的全文。 | 不需設定；可選：`CORE_API_KEY` |
| [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | 識別碼與書目資料、引用關係與指標、全文 | DOI 登錄機構：提供著作的標題、作者、期刊、參考文獻與更正，以及出版社檔案的連結。 | 不需設定；可選：`CROSSREF_EMAIL` 或 `NCBI_EMAIL` |
| [OpenAlex](https://help.openalex.org/) | 文獻檢索、引用關係與指標、全文 | 檢索各領域文章，提供作者、主題、被引用次數與免費版本連結。 | 不需設定；可選：`OPENALEX_API_KEY` |
| [Semantic Scholar](https://api.semanticscholar.org/api-docs/) | 文獻檢索、引用關係與指標、全文 | 檢索各領域文章，提供引用關係與免費 PDF 連結。 | 不需設定；可選：`SEMANTIC_SCHOLAR_API_KEY` |
| [Semantic Scholar Datasets](https://api.semanticscholar.org/api-docs/datasets) | 識別碼與書目資料 | 列出 Semantic Scholar 論文資料集的各版本與檔案。供維運人員使用，沒有工具或指令會呼叫。 | 不需設定；可選：`SEMANTIC_SCHOLAR_API_KEY` |
| [arXiv](https://info.arxiv.org/help/api/index.html) | 文獻檢索、全文 | 檢索物理、資訊、統計與計量生物學預印本，並提供 PDF。 | 不需設定 |
| [NLM Open-i](https://openi.nlm.nih.gov/services) | 圖片 | 檢索生醫圖片：X 光、顯微影像、照片與圖表。 | 不需設定 |
| [ClinicalTrials.gov](https://clinicaltrials.gov/data-api/api) | 臨床試驗登錄 | 提供已登錄試驗的日期、結果指標、結果與不良事件。 | 不需設定 |
| [NCBI Gene、PubChem 與 ClinVar](https://www.ncbi.nlm.nih.gov/books/NBK25501/) | 基因、化合物、變異與標註 | 提供基因、化合物與遺傳變異的資料，並找出相關文章。 | 不需設定；可選：`NCBI_API_KEY`, `NCBI_EMAIL` |
| [PubTator3](https://www.ncbi.nlm.nih.gov/research/pubtator3/api) | 醫學詞彙、基因、化合物、變異與標註 | 辨識檢索詞所指的基因、疾病、化學物質或變異。 | 不需設定 |
| [NLM MeSH 檔案](https://www.nlm.nih.gov/databases/download/mesh.html) | 醫學詞彙 | 供本機使用的 MeSH 詞彙檔。伺服器會定期詢問檔案是否更新，有更新才下載；預設每天一次，可用 PUBMED_MESH_UPDATE_INTERVAL_HOURS 調整。 | 不需設定 |
| [Scopus](https://dev.elsevier.com/) | 文獻檢索 | 以貴機構的 Elsevier 合約檢索 Scopus 索引。 | 合約，以及 `SCOPUS_ENABLED`, `SCOPUS_API_KEY` |
| [Web of Science](https://developer.clarivate.com/apis/wos-starter) | 文獻檢索 | 以貴機構的 Clarivate 合約檢索 Web of Science 索引。 | 合約，以及 `WEB_OF_SCIENCE_ENABLED`, `WEB_OF_SCIENCE_API_KEY` |
| [ClinicalKey AI](https://developer.digital.elsevier.com/documentation/knowledge_clinicalkey-ai-public) | 識別碼與書目資料 | 提供授權臨床答案的引用書目。供以本套件開發的應用程式使用，沒有工具或指令會呼叫。 | 合約，以及 `CLINICALKEY_AI_ENABLED`, `CLINICALKEY_AI_ENTITLEMENT_CONFIRMED`, `CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED`, `CLINICALKEY_AI_CLIENT_ID`, `CLINICALKEY_AI_CLIENT_SECRET` |
| 您自己的決策模型 | 排序輔助 | 為篩選排定紀錄順序。標題與摘要會送到您設定的位址；只允許本機，除非 PUBMED_DECISION_MODEL_ALLOW_REMOTE 設為 true。 | `PUBMED_DECISION_MODEL_URL` |

## 讀取全文：依序詢問哪些服務

`get_fulltext` 與 `pubmed-search fulltext` 依此清單由上而下進行。前一項失敗、沒有全文或太慢時，就開始問下一項，因此後面的服務可能在前面的服務回覆之前就開始。PubMed Central 有章節與表格的版本優先於任何 PDF。您自行登錄的全文會最先使用，不會詢問任何服務。中間三欄表示從該種編號開始時會問誰。此外會另外查詢 PubMed 與 Crossref，確認 DOI 與 PMID 屬於同一篇文章。

| 順序 | 詢問對象 | PMCID | PMID | DOI | 提供什麼 |
| --- | --- | --- | --- | --- | --- |
| 1 | [Europe PMC](https://europepmc.org/RestfulWebService) | - | 是 | 是 | 找出文章的其他編號 |
| 1 | [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | - | 是 | 是 | 找出文章的其他編號 |
| 2 | [PMC 開放資料儲存（Amazon S3）](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/) | 是 | 得知 PMCID 後 | 得知 PMCID 後 | 存放 PMC 開放取用文章與作者手稿的檔案：分節全文（含表格與參考文獻）、PDF、圖片與補充檔案。設定 `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK=false` 會略過這一步。 |
| 3 | [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | 是 | 得知 PMCID 後 | 得知 PMCID 後 | 在出版社允許時，提供不在開放檔案中的 PMC 文章全文，並由 PMID 或 DOI 找出 PMCID。設定 `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK=false` 會略過這一步。 |
| 4 | [Europe PMC 文章檔案](https://europepmc.org/RestfulWebService) | 是 | 得知 PMCID 後 | 得知 PMCID 後 | 當 NCBI 失敗、太慢或沒有內文時，提供開放取用文章的分節全文。這些檔案 Europe PMC 限每秒 3 次、每分鐘 80 次。 |
| 5 | [PubMed Central 文章網頁](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | 是 | 得知 PMCID 後 | 得知 PMCID 後 | 當全文檔沒有內文時，讀取單篇文章的公開網頁，並從中找圖片位址。每小時頁數有限，批次作業不使用。設定 `PUBMED_FULLTEXT_PMC_HTML=false` 會略過這一步。 |
| 6 | [Unpaywall](https://unpaywall.org/products/api) | 得知 DOI 後 | 得知 DOI 後 | 是 | 指出文章的合法免費版本在哪裡。需設定 `UNPAYWALL_EMAIL` 或 `NCBI_EMAIL`。 |
| 7 | [doi.org](https://www.doi.org/the-identifier/resources/factsheets/doi-resolution-documentation) | 得知 DOI 後 | 得知 DOI 後 | 是 | 由 DOI 轉往出版社的文章網頁。設定 `INSTITUTIONAL_DIRECT_FETCH=false` 會略過這一步。 |
| 7 | 出版社與典藏庫網站 | 得知 DOI 後 | 得知 DOI 後 | 是 | 文章連結所指向的網站，讀取其網頁或 PDF。只連公開位址，不連私有位址；在有訂閱的網路上可讀到更多內容。設定 `INSTITUTIONAL_DIRECT_FETCH=false` 會略過這一步。 |
| 7 | [貴館的 EZproxy](https://help.oclc.org/Library_Management/EZproxy) | 得知 DOI 後 | 得知 DOI 後 | 是 | 以您自己的圖書館登入狀態讀取出版社網頁。需設定 `EZPROXY_ENABLED`, `EZPROXY_HOST`, `EZPROXY_COOKIE_FILE` 或 `EZPROXY_COOKIE`。設定 `INSTITUTIONAL_DIRECT_FETCH=false` 會略過這一步。 |
| 8 | [CORE](https://api.core.ac.uk/docs/v3) | 得知 DOI 後 | 得知 DOI 後 | 是 | 檢索數千個大學與學科典藏庫的論文，並提供其中的全文。 |
| 9 | [PubMed LinkOut](https://www.ncbi.nlm.nih.gov/books/NBK25499/) | 得知 PMID 後 | 是 | 得知 PMID 後 | 列出 PubMed 已知的出版社與典藏庫網頁。 |
| 9 | [貴館的連結解析器（OpenURL）](https://www.niso.org/publications/z3988-2004-r2010) | 得知 PMID / DOI 後 | 是 | 是 | 產生進入貴館訂閱資源的連結。平時只產生連結，測試設定時才會連線到解析器。需設定 `OPENURL_RESOLVER` 或 `OPENURL_PRESET`。 |
| 9 | [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | 得知 DOI 後 | 得知 DOI 後 | 是 | DOI 登錄機構：提供著作的標題、作者、期刊、參考文獻與更正，以及出版社檔案的連結。 |
| 9 | [Semantic Scholar](https://api.semanticscholar.org/api-docs/) | 得知 DOI 後 | 得知 DOI 後 | 是 | 檢索各領域文章，提供引用關係與免費 PDF 連結。 |
| 9 | [OpenAlex](https://help.openalex.org/) | 得知 DOI 後 | 得知 DOI 後 | 是 | 檢索各領域文章，提供作者、主題、被引用次數與免費版本連結。 |
| 9 | [DOAJ](https://doaj.org/api/docs) | 得知 DOI 後 | 得知 DOI 後 | 是 | 提供開放取用期刊文章的連結。 |
| 9 | [Zenodo](https://developers.zenodo.org/) | 得知 DOI 後 | 得知 DOI 後 | 是 | 提供作者存放在 Zenodo 典藏庫的檔案。 |
| 9 | [arXiv](https://info.arxiv.org/help/api/index.html) | 得知它自己的 DOI 後 | 得知它自己的 DOI 後 | 僅限它自己的 DOI | 檢索物理、資訊、統計與計量生物學預印本，並提供 PDF。 |
| 9 | [bioRxiv 與 medRxiv](https://www.biorxiv.org/tdm) | 得知它自己的 DOI 後 | 得知它自己的 DOI 後 | 僅限它自己的 DOI | 提供預印本的 PDF。檢索這兩個伺服器是透過 Europe PMC。 |
| 10 | 出版社與典藏庫網站 | 是 | 是 | 是 | 讀取前一步找到的最佳連結 |
| 10 | 您自己的瀏覽器（browser broker） | 是 | 是 | 是 | 直接下載被拒時，在您已登入的瀏覽器開啟文章網址並取回 PDF。文章網址與編號會送到您設定的 broker；只允許本機，除非 BROWSER_FETCH_REQUIRE_LOCAL 設為 false。需設定 `BROWSER_FETCH_ENABLED`, `BROWSER_FETCH_BROKER_URL` 或 `BROWSER_FETCH_CONFIG`, `BROWSER_FETCH_TOKEN` 或 `BROWSER_FETCH_CONFIG`, `BROWSER_FETCH_ALLOWED_HOSTS` 或 `BROWSER_FETCH_CONFIG`。 |

步驟 9 會同時詢問這些服務，並再次詢問 Europe PMC、PubMed Central 文章網頁、PMC 開放資料儲存（Amazon S3）、doi.org、出版社與典藏庫網站、Unpaywall、CORE，以取得文章副本的連結。設定 `extended_sources=true` 時，即使已取得全文，也會執行最後兩步。

## 維護者資訊

請求頻率讀自各 client 自己的常數；採用其他頻率的請求會另外列出。`pubmed`、`ncbi_citation_matcher`、`ncbi_citation_exporter`、`ncbi_pmc` 與 `ncbi_extended` 共用同一額度；其他 client 各自計算，因此同一主機的頻率會累加。每週檢查是 `.github/workflows/provider-contracts.yml` 執行的 live test；沒有檢查的服務需要合約，或位址只有維運者知道；需要聯絡信箱的檢查，在 repository 設定 Actions variable `NCBI_EMAIL` 之前會略過。`PUBMED_SEARCH_DISABLED_SOURCES` 使用檢索鍵：`unified_search` 會略過這些來源，但 shell 指令、全文與其他查詢仍會詢問該服務。

| 鍵 | 主機 | 設定 | 請求頻率 | 檢索鍵 | 每週檢查 | 模組 |
| --- | --- | --- | --- | --- | --- | --- |
| `pubmed` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 每秒 3 次；有金鑰時每秒 10 次 | `pubmed` | `test_search_results_map_to_usable_articles` | `ncbi.base` |
| `ncbi_citation_matcher` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 每秒 3 次；有金鑰時每秒 10 次 | - | `test_ncbi_matches_a_citation_to_its_pmid` | `ncbi.base`, `ncbi.utils` |
| `ncbi_citation_exporter` | `pmc.ncbi.nlm.nih.gov` | `NCBI_API_KEY` | 每秒 3 次；有金鑰時每秒 10 次 | - | `test_ncbi_exports_a_citation` | `ncbi.base`, `ncbi.citation_exporter` |
| `icite` | `icite.od.nih.gov` | - | 無固定間隔 | - | `test_citation_links_and_similarity_scores` | `ncbi.icite` |
| `europe_pmc` | `www.ebi.ac.uk`, `europepmc.org` | - | 每秒 10 次 | `europe_pmc`, `medrxiv`, `biorxiv` | `test_search_results_map_to_usable_articles` | `sources.europe_pmc`, `sources.fulltext_discovery` |
| `europe_pmc_files` | `www.ebi.ac.uk` | - | 每秒 1.2 次 | - | `test_europe_pmc_serves_article_xml` | `sources.europe_pmc_files` |
| `europe_pmc_annotations` | `www.ebi.ac.uk` | - | 每秒 10 次 | - | `test_europe_pmc_annotations_name_concepts` | `sources.europe_pmc` |
| `ncbi_pmc` | `eutils.ncbi.nlm.nih.gov` | `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK`（預設開啟）, `NCBI_API_KEY`, `NCBI_EMAIL` | 每秒 3 次；有金鑰時每秒 10 次 | - | `test_ncbi_pmc_serves_article_xml` | `sources.ncbi_pmc` |
| `pmc_article_page` | `pmc.ncbi.nlm.nih.gov`, `www.ncbi.nlm.nih.gov` | `PUBMED_FULLTEXT_PMC_HTML`（預設開啟）, `NCBI_EMAIL` | 每秒 1 次；圖片：每秒 5 次 | - | `test_pmc_article_page_has_the_body` | `sources.pmc_html`, `sources.figure_client`, `sources.fulltext_discovery`, `ncbi.pdf` |
| `pmc_open_data` | `pmc-oa-opendata.s3.amazonaws.com` | `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK`（預設開啟） | 每秒 10 次；圖片：每秒 5 次；全文連結：無固定間隔；圖片檔：無固定間隔；補充檔案：無固定間隔 | - | `test_pmc_storage_lists_the_files_of_an_article` | `sources.pmc_oa_storage`, `sources.figure_client`, `sources.fulltext_discovery`, `sources.supplement_files` |
| `pmc_images` | `cdn.ncbi.nlm.nih.gov` | - | 無固定間隔 | - | `test_pmc_figures_have_images` | `sources.figure_client` |
| `ncbi_bioc` | `www.ncbi.nlm.nih.gov` | - | 每秒 5 次 | - | `test_bioc_has_figure_captions` | `sources.figure_client` |
| `pubmed_linkout` | `eutils.ncbi.nlm.nih.gov` | - | 無固定間隔 | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `unpaywall` | `api.unpaywall.org` | `UNPAYWALL_EMAIL` 或 `NCBI_EMAIL`（必要） | 每秒 20 次 | `unpaywall` | `test_link_sources_answer_in_the_known_format`（需要 `UNPAYWALL_EMAIL` 或 `NCBI_EMAIL`） | `sources.unpaywall` |
| `core` | `api.core.ac.uk` | `CORE_API_KEY` | 每 6 秒 1 次；有金鑰時每 2.5 秒 1 次 | `core` | `test_search_results_map_to_usable_articles` | `sources.core` |
| `crossref` | `api.crossref.org` | `CROSSREF_EMAIL` 或 `NCBI_EMAIL` | 每秒 8.3 次；檢索：每秒 2.9 次；全文連結：無固定間隔 | `crossref` | `test_crossref_describes_a_registered_work` | `sources.crossref`, `sources.fulltext_discovery` |
| `openalex` | `api.openalex.org` | `OPENALEX_API_KEY` | 每秒 10 次；語意檢索：每秒 1 次 | `openalex` | `test_search_results_map_to_usable_articles` | `sources.openalex` |
| `semantic_scholar` | `api.semanticscholar.org` | `SEMANTIC_SCHOLAR_API_KEY` | 每秒 1 次 | `semantic_scholar` | `test_search_results_map_to_usable_articles` | `sources.semantic_scholar` |
| `semantic_scholar_datasets` | `api.semanticscholar.org` | `SEMANTIC_SCHOLAR_API_KEY` | 每秒 1 次 | - | `test_semantic_scholar_lists_its_dataset_releases` | `sources.semantic_scholar_datasets` |
| `arxiv` | `export.arxiv.org`, `arxiv.org` | - | 每 3 秒 1 次；檔案：每秒 5 次 | `arxiv` | `test_arxiv_finds_preprints` | `sources.preprints`, `sources.fulltext_discovery`, `sources.fulltext_download` |
| `preprint_servers` | `www.biorxiv.org`, `www.medrxiv.org` | - | 每秒 5 次 | - | `test_preprint_servers_serve_a_pdf` | `sources.fulltext_download`, `sources.fulltext_discovery` |
| `doaj` | `doaj.org` | - | 無固定間隔 | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `zenodo` | `zenodo.org` | - | 無固定間隔 | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `doi_resolver` | `doi.org` | `INSTITUTIONAL_DIRECT_FETCH`（預設開啟） | 每秒 5 次；圖書館訂閱：無固定間隔 | - | `test_doi_org_leads_to_the_publisher` | `sources.fulltext_download`, `sources.institutional_fetch` |
| `publisher_sites` | 不固定 | `INSTITUTIONAL_DIRECT_FETCH`（預設開啟） | 每秒 5 次；圖書館訂閱：無固定間隔 | - | - | `sources.fulltext_download`, `sources.institutional_fetch` |
| `openurl` | 不固定 | `OPENURL_ENABLED`（預設開啟）, `OPENURL_RESOLVER` 或 `OPENURL_PRESET`（必要） | 無固定間隔 | `openurl` | - | `sources.openurl` |
| `ezproxy` | 不固定 | `EZPROXY_ENABLED`（預設關閉）, `INSTITUTIONAL_DIRECT_FETCH`（預設開啟）, `EZPROXY_HOST`（必要）, `EZPROXY_COOKIE_FILE` 或 `EZPROXY_COOKIE`（必要） | 無固定間隔 | - | - | `sources.institutional_fetch` |
| `browser_session` | 不固定 | `BROWSER_FETCH_ENABLED`（預設關閉）, `BROWSER_FETCH_BROKER_URL` 或 `BROWSER_FETCH_CONFIG`（必要）, `BROWSER_FETCH_TOKEN` 或 `BROWSER_FETCH_CONFIG`（必要）, `BROWSER_FETCH_ALLOWED_HOSTS` 或 `BROWSER_FETCH_CONFIG`（必要） | 無固定間隔 | - | - | `sources.browser_session` |
| `openi` | `openi.nlm.nih.gov` | - | 每秒 1 次 | `openi` | `test_openi_finds_images` | `sources.openi` |
| `clinical_trials` | `clinicaltrials.gov` | - | 每 1.2 秒 1 次 | `clinical_trials` | `test_trial_registry_describes_a_trial` | `sources.clinical_trials` |
| `ncbi_extended` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 每秒 2.9 次；有金鑰時每秒 10 次 | `ncbi_extended` | `test_ncbi_describes_genes_compounds_and_variants` | `sources.ncbi_extended` |
| `pubtator` | `www.ncbi.nlm.nih.gov` | - | 每秒 3 次 | - | `test_pubtator_recognises_a_concept` | `pubtator.client` |
| `mesh_files` | `nlmpubs.nlm.nih.gov` | `PUBMED_MESH_AUTO_UPDATE`（預設開啟）, `PUBMED_MESH_RESOLVER`（預設開啟） | 無固定間隔 | - | `test_nlm_publishes_the_mesh_files_the_updater_asks_for` | `mesh.updater` |
| `scopus` | `api.elsevier.com` | `SCOPUS_ENABLED`（預設關閉）, `SCOPUS_API_KEY`（必要）, `SCOPUS_INSTTOKEN` | 每秒 5 次 | `scopus` | - | `sources.scopus` |
| `web_of_science` | `api.clarivate.com` | `WEB_OF_SCIENCE_ENABLED`（預設關閉）, `WEB_OF_SCIENCE_API_KEY`（必要） | 每秒 5 次 | `web_of_science` | - | `sources.web_of_science` |
| `clinicalkey_ai` | `access.identity.elsevier.com`, `api-us.digital.elsevier.com` | `CLINICALKEY_AI_ENABLED`（預設關閉）, `CLINICALKEY_AI_ENTITLEMENT_CONFIRMED`（預設關閉）, `CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED`（預設關閉）, `CLINICALKEY_AI_CLIENT_ID`（必要）, `CLINICALKEY_AI_CLIENT_SECRET`（必要） | 無固定間隔 | - | - | `sources.clinicalkey_ai` |
| `decision_model` | 不固定 | `PUBMED_DECISION_MODEL_URL`（必要）, `PUBMED_DECISION_MODEL_API_KEY` | 無固定間隔 | - | - | `decision_model` |

[資料來源契約](../architecture/SOURCE_CONTRACTS.md)說明權利、來源與可以向讀者承諾的內容。新增服務請依[開發者指南](../development/DEVELOPER_GUIDE.zh-TW.md#新增-source-connector)進行。
