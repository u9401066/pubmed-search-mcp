"""Every external service this software can contact, in one list.

Two registries decide things and keep doing so: ``registry.py`` which sources a
search asks, and ``application/fulltext/registry.py`` in which order full text
is looked for. This catalog decides nothing. It says what stands behind their
keys: hosts, credentials, documentation, and the module that sends the requests.

Not repeated here, because the code already says it:

* the pace, from ``SECONDS_BETWEEN_REQUESTS`` (and ``..._WITH_KEY``) of the
  first module of an entry, and the constants that ``other_paces`` names;
* whether a switch is on by default, from the settings;
* the order for full text, from the policy registry and the link discovery.

``service_status.py`` reads those. ``tests/test_service_catalog.py`` fails when a
host in the source has no entry here, or an entry has no host in the source.
``docs/providers/EXTERNAL_SERVICES.md``, ``pubmed-search sources`` and the
resource ``pubmed://sources`` are made from this list.

To add a source, start here: see "Adding A Source Connector" in
``docs/development/DEVELOPER_GUIDE.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Role = Literal[
    "search",
    "fulltext",
    "figures",
    "identifiers",
    "citations",
    "trials",
    "structured_data",
    "vocabulary",
    "institutional",
    "ranking",
]
CredentialKind = Literal["key", "contact", "address", "login"]

#: What each role means to a reader: English, Traditional Chinese.
ROLES: dict[Role, tuple[str, str]] = {
    "search": ("literature search", "文獻檢索"),
    "fulltext": ("full text", "全文"),
    "figures": ("figures and images", "圖片"),
    "identifiers": ("identifiers and metadata", "識別碼與書目資料"),
    "citations": ("citation links and metrics", "引用關係與指標"),
    "trials": ("trial registry", "臨床試驗登錄"),
    "structured_data": ("genes, compounds, variants, annotations", "基因、化合物、變異與標註"),
    "vocabulary": ("medical vocabulary", "醫學詞彙"),
    "institutional": ("library access", "圖書館訂閱"),
    "ranking": ("ranking help", "排序輔助"),
}


@dataclass(frozen=True, slots=True)
class Credential:
    """Environment variables of which one is enough; the names, never a value."""

    names: tuple[str, ...]
    kind: CredentialKind
    required: bool = False


@dataclass(frozen=True, slots=True)
class OtherPace:
    """Requests of one kind that do not keep the pace of the entry's first module.

    Attributes:
        constant: ``module:NAME`` below ``pubmed_search.infrastructure``; empty when nothing spaces them.
        covers: Which requests.
        covers_zh: The same in Traditional Chinese.
    """

    constant: str
    covers: str
    covers_zh: str


@dataclass(frozen=True, slots=True)
class ExternalService:
    """One service with its own API, terms or purpose.

    Attributes:
        key: Name used in the command, the resource and tests.
        does: What it is asked for, for a reader who does not program.
        does_zh: The same in Traditional Chinese.
        hosts: Exact host names. Empty when the address comes from an article or from the operator.
        modules: Below ``pubmed_search.infrastructure``; the first one sets the pace.
        api_docs: The provider's own documentation.
        licensed: Needs a contract or subscription.
        credentials: Which settings it takes.
        switches: Settings that must all be on. Those that stop only one step of a full text are in ``STEP_SWITCHES``.
        paced: False when the pace of the first module is not kept for this service.
        other_paces: Its requests that keep another pace.
        search_keys: Its keys in the search registry.
        fulltext_keys: The steps of ``get_fulltext`` that ask it, as the policy registry names them.
        link_keys: The link sources of the download step that ask it.
        live_check: The weekly test that asks the real service.
        label_zh: The label in Traditional Chinese, where the label is not a proper name.
    """

    key: str
    label: str
    roles: tuple[Role, ...]
    does: str
    does_zh: str
    hosts: tuple[str, ...]
    modules: tuple[str, ...]
    api_docs: str = ""
    licensed: bool = False
    credentials: tuple[Credential, ...] = ()
    switches: tuple[str, ...] = ()
    paced: bool = True
    other_paces: tuple[OtherPace, ...] = ()
    search_keys: tuple[str, ...] = ()
    fulltext_keys: tuple[str, ...] = ()
    link_keys: tuple[str, ...] = ()
    live_check: str = ""
    label_zh: str = ""


_NCBI = (Credential(("NCBI_API_KEY",), "key"), Credential(("NCBI_EMAIL",), "contact"))
_FIGURES = OtherPace("sources.figure_client:SECONDS_BETWEEN_REQUESTS", "figures", "圖片")
_FILES = OtherPace("sources.fulltext_download:SECONDS_BETWEEN_REQUESTS", "files", "檔案")
_LINKS = OtherPace("", "links to a full text", "全文連結")
_IMAGES = OtherPace("", "image files", "圖片檔")
_SUPPLEMENTS = OtherPace("", "supplementary files", "補充檔案")
_LIBRARY = OtherPace("", "library access", "圖書館訂閱")
_LIVE = "tests/test_provider_contracts_live.py::"

EXTERNAL_SERVICES: tuple[ExternalService, ...] = (
    ExternalService(
        key="pubmed",
        label="PubMed (NCBI E-utilities)",
        roles=("search", "citations", "vocabulary"),
        does="Searches PubMed, reads its records, finds similar, citing and cited articles, checks spelling "
        "and looks up MeSH terms.",
        does_zh="檢索 PubMed、讀取書目、找相似與引用文章、檢查拼字、查 MeSH 詞彙。",
        hosts=("eutils.ncbi.nlm.nih.gov",),
        modules=("ncbi.base",),
        api_docs="https://www.ncbi.nlm.nih.gov/books/NBK25501/",
        credentials=_NCBI,
        search_keys=("pubmed",),
        live_check=_LIVE + "test_search_results_map_to_usable_articles",
    ),
    ExternalService(
        key="ncbi_citation_matcher",
        label="NCBI Citation Matcher (ECitMatch)",
        roles=("identifiers",),
        does="Finds the PMID of a reference from its journal, year, volume, page and first author.",
        does_zh="由期刊、年份、卷、頁碼與第一作者找出參考文獻的 PMID。",
        hosts=("eutils.ncbi.nlm.nih.gov",),
        modules=("ncbi.base", "ncbi.utils"),
        api_docs="https://www.ncbi.nlm.nih.gov/books/NBK25499/",
        credentials=_NCBI,
        live_check=_LIVE + "test_ncbi_matches_a_citation_to_its_pmid",
    ),
    ExternalService(
        key="ncbi_citation_exporter",
        label="NCBI Literature Citation Exporter",
        roles=("identifiers",),
        does="Writes the official RIS, MEDLINE and CSL records of PubMed articles for export.",
        does_zh="產生 PubMed 文章的官方 RIS、MEDLINE、CSL 書目檔，供匯出使用。",
        hosts=("pmc.ncbi.nlm.nih.gov",),
        modules=("ncbi.base", "ncbi.citation_exporter"),
        api_docs="https://pmc.ncbi.nlm.nih.gov/api/ctxp/",
        credentials=(_NCBI[0],),
        live_check=_LIVE + "test_ncbi_exports_a_citation",
    ),
    ExternalService(
        key="icite",
        label="NIH iCite",
        roles=("citations",),
        does="Gives citation counts, the field-adjusted citation ratio, and who cites whom.",
        does_zh="提供被引用次數、依領域校正的引用比值，以及引用與被引用清單。",
        hosts=("icite.od.nih.gov",),
        modules=("ncbi.icite",),
        api_docs="https://icite.od.nih.gov/",
        live_check=_LIVE + "test_citation_links_and_similarity_scores",
    ),
    ExternalService(
        key="europe_pmc",
        label="Europe PMC",
        roles=("search", "fulltext", "identifiers"),
        does="Searches biomedical articles and preprints, and says which PMID, PMCID and DOI belong together.",
        does_zh="檢索生醫文章與預印本，並對照 PMID、PMCID 與 DOI。",
        hosts=("www.ebi.ac.uk", "europepmc.org"),
        modules=("sources.europe_pmc", "sources.fulltext_discovery"),
        api_docs="https://europepmc.org/RestfulWebService",
        search_keys=("europe_pmc", "medrxiv", "biorxiv"),
        fulltext_keys=("europe_pmc_metadata",),
        link_keys=("pmc",),
        live_check=_LIVE + "test_search_results_map_to_usable_articles",
    ),
    ExternalService(
        key="europe_pmc_files",
        label="Europe PMC article files",
        label_zh="Europe PMC 文章檔案",
        roles=("fulltext", "figures"),
        does="Gives the full text of open-access articles with its sections, when NCBI fails, is slow or has none. "
        "Europe PMC allows 3 requests a second and 80 a minute for these files.",
        does_zh="當 NCBI 失敗、太慢或沒有內文時，提供開放取用文章的分節全文。這些檔案 Europe PMC 限每秒 3 次、每分鐘 80 次。",
        hosts=("www.ebi.ac.uk",),
        modules=("sources.europe_pmc_files",),
        api_docs="https://europepmc.org/RestfulWebService",
        fulltext_keys=("europe_pmc",),
        live_check=_LIVE + "test_europe_pmc_serves_article_xml",
    ),
    ExternalService(
        key="europe_pmc_annotations",
        label="Europe PMC Annotations",
        roles=("structured_data",),
        does="Lists the genes, diseases, chemicals and organisms that text mining found in an article.",
        does_zh="列出文字探勘在文章中找到的基因、疾病、化學物質與物種。",
        hosts=("www.ebi.ac.uk",),
        modules=("sources.europe_pmc",),
        api_docs="https://europepmc.org/AnnotationsApi",
        live_check=_LIVE + "test_europe_pmc_annotations_name_concepts",
    ),
    ExternalService(
        key="ncbi_pmc",
        label="PubMed Central (E-utilities)",
        roles=("fulltext", "figures", "identifiers"),
        does="Gives the full text of PMC articles that are not among the open files, where the publisher allows it, "
        "and the PMCID of a PMID or DOI.",
        does_zh="在出版社允許時，提供不在開放檔案中的 PMC 文章全文，並由 PMID 或 DOI 找出 PMCID。",
        hosts=("eutils.ncbi.nlm.nih.gov",),
        modules=("sources.ncbi_pmc",),
        api_docs="https://pmc.ncbi.nlm.nih.gov/tools/developers/",
        credentials=_NCBI,
        fulltext_keys=("ncbi_pmc", "ncbi_metadata"),
        live_check=_LIVE + "test_ncbi_pmc_serves_article_xml",
    ),
    ExternalService(
        key="pmc_article_page",
        label="PubMed Central article page",
        label_zh="PubMed Central 文章網頁",
        roles=("fulltext", "figures"),
        does="Reads the public page of one article when no full-text file has its body, and finds image addresses there. "
        "Only some pages an hour, and never for a batch.",
        does_zh="當全文檔沒有內文時，讀取單篇文章的公開網頁，並從中找圖片位址。每小時頁數有限，批次作業不使用。",
        hosts=("pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"),
        modules=("sources.pmc_html", "sources.figure_client", "sources.fulltext_discovery", "ncbi.pdf"),
        other_paces=(_FIGURES,),
        api_docs="https://pmc.ncbi.nlm.nih.gov/about/copyright/",
        credentials=(_NCBI[1],),
        fulltext_keys=("pmc_html",),
        link_keys=("pmc",),
        live_check=_LIVE + "test_pmc_article_page_has_the_body",
    ),
    ExternalService(
        key="pmc_open_data",
        label="PMC open-data storage (Amazon S3)",
        label_zh="PMC 開放資料儲存（Amazon S3）",
        roles=("fulltext", "figures"),
        does="Holds open-access PMC articles and author manuscripts as files: the full text with its sections, tables "
        "and references, the PDF, images and supplements.",
        does_zh="存放 PMC 開放取用文章與作者手稿的檔案：分節全文（含表格與參考文獻）、PDF、圖片與補充檔案。",
        hosts=("pmc-oa-opendata.s3.amazonaws.com",),
        modules=(
            "sources.pmc_oa_storage",
            "sources.figure_client",
            "sources.fulltext_discovery",
            "sources.supplement_files",
        ),
        other_paces=(_FIGURES, _LINKS, _IMAGES, _SUPPLEMENTS),
        api_docs="https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/",
        fulltext_keys=("pmc_open_access",),
        link_keys=("pmc_open_access",),
        live_check=_LIVE + "test_pmc_storage_lists_the_files_of_an_article",
    ),
    ExternalService(
        key="pmc_images",
        label="PubMed Central image server",
        label_zh="PubMed Central 圖片伺服器",
        roles=("figures",),
        does="Serves the figure images of PMC articles.",
        does_zh="提供 PMC 文章的圖片檔。",
        hosts=("cdn.ncbi.nlm.nih.gov",),
        modules=("sources.figure_client",),
        paced=False,
        api_docs="https://pmc.ncbi.nlm.nih.gov/about/copyright/",
        live_check=_LIVE + "test_pmc_figures_have_images",
    ),
    ExternalService(
        key="ncbi_bioc",
        label="NCBI BioC for PMC",
        roles=("figures",),
        does="Gives figure captions when the two other full-text sources have none.",
        does_zh="當另外兩個全文來源沒有圖說時，提供圖說文字。",
        hosts=("www.ncbi.nlm.nih.gov",),
        modules=("sources.figure_client",),
        api_docs="https://www.ncbi.nlm.nih.gov/research/bionlp/APIs/BioC-PMC/",
        live_check=_LIVE + "test_bioc_has_figure_captions",
    ),
    ExternalService(
        key="pubmed_linkout",
        label="PubMed LinkOut",
        roles=("fulltext",),
        does="Lists the publisher and repository pages that PubMed knows for an article.",
        does_zh="列出 PubMed 已知的出版社與典藏庫網頁。",
        hosts=("eutils.ncbi.nlm.nih.gov",),
        modules=("sources.fulltext_discovery",),
        api_docs="https://www.ncbi.nlm.nih.gov/books/NBK25499/",
        link_keys=("pubmed_linkout",),
        live_check=_LIVE + "test_link_sources_answer_in_the_known_format",
    ),
    ExternalService(
        key="unpaywall",
        label="Unpaywall",
        roles=("fulltext",),
        does="Says where a legal free copy of an article is.",
        does_zh="指出文章的合法免費版本在哪裡。",
        hosts=("api.unpaywall.org",),
        modules=("sources.unpaywall",),
        api_docs="https://unpaywall.org/products/api",
        credentials=(Credential(("UNPAYWALL_EMAIL", "NCBI_EMAIL"), "contact", required=True),),
        search_keys=("unpaywall",),
        fulltext_keys=("unpaywall",),
        link_keys=("unpaywall",),
        live_check=_LIVE + "test_link_sources_answer_in_the_known_format",
    ),
    ExternalService(
        key="core",
        label="CORE",
        roles=("search", "fulltext"),
        does="Searches papers in thousands of university and subject repositories, and gives the text they hold.",
        does_zh="檢索數千個大學與學科典藏庫的論文，並提供其中的全文。",
        hosts=("api.core.ac.uk",),
        modules=("sources.core",),
        api_docs="https://api.core.ac.uk/docs/v3",
        credentials=(Credential(("CORE_API_KEY",), "key"),),
        search_keys=("core",),
        fulltext_keys=("core",),
        link_keys=("core",),
        live_check=_LIVE + "test_search_results_map_to_usable_articles",
    ),
    ExternalService(
        key="crossref",
        label="Crossref",
        roles=("identifiers", "citations", "fulltext"),
        does="Is the register of DOIs: title, authors, journal, references and corrections of a work, "
        "and links to the publisher's files.",
        does_zh="DOI 登錄機構：提供著作的標題、作者、期刊、參考文獻與更正，以及出版社檔案的連結。",
        hosts=("api.crossref.org",),
        modules=("sources.crossref", "sources.fulltext_discovery"),
        other_paces=(OtherPace("sources.crossref:SECONDS_BETWEEN_SEARCHES", "searches", "檢索"), _LINKS),
        api_docs="https://www.crossref.org/documentation/retrieve-metadata/rest-api/",
        credentials=(Credential(("CROSSREF_EMAIL", "NCBI_EMAIL"), "contact"),),
        search_keys=("crossref",),
        link_keys=("crossref",),
        live_check=_LIVE + "test_crossref_describes_a_registered_work",
    ),
    ExternalService(
        key="openalex",
        label="OpenAlex",
        roles=("search", "citations", "fulltext"),
        does="Searches articles of all fields, with authors, topics, citation counts and links to free copies.",
        does_zh="檢索各領域文章，提供作者、主題、被引用次數與免費版本連結。",
        hosts=("api.openalex.org",),
        modules=("sources.openalex",),
        other_paces=(
            OtherPace("sources.openalex:SECONDS_BETWEEN_SEMANTIC_SEARCHES", "searches by meaning", "語意檢索"),
        ),
        api_docs="https://help.openalex.org/",
        credentials=(Credential(("OPENALEX_API_KEY",), "key"),),
        search_keys=("openalex",),
        link_keys=("openalex",),
        live_check=_LIVE + "test_search_results_map_to_usable_articles",
    ),
    ExternalService(
        key="semantic_scholar",
        label="Semantic Scholar",
        roles=("search", "citations", "fulltext"),
        does="Searches articles of all fields, with citation links and links to free PDFs.",
        does_zh="檢索各領域文章，提供引用關係與免費 PDF 連結。",
        hosts=("api.semanticscholar.org",),
        modules=("sources.semantic_scholar",),
        api_docs="https://api.semanticscholar.org/api-docs/",
        credentials=(Credential(("SEMANTIC_SCHOLAR_API_KEY",), "key"),),
        search_keys=("semantic_scholar",),
        link_keys=("semantic_scholar",),
        live_check=_LIVE + "test_search_results_map_to_usable_articles",
    ),
    ExternalService(
        key="semantic_scholar_datasets",
        label="Semantic Scholar Datasets",
        roles=("identifiers",),
        does="Lists the releases of the Semantic Scholar paper corpus and their files. For operators; no tool or command asks it.",
        does_zh="列出 Semantic Scholar 論文資料集的各版本與檔案。供維運人員使用，沒有工具或指令會呼叫。",
        hosts=("api.semanticscholar.org",),
        modules=("sources.semantic_scholar_datasets",),
        api_docs="https://api.semanticscholar.org/api-docs/datasets",
        credentials=(Credential(("SEMANTIC_SCHOLAR_API_KEY",), "key"),),
        live_check=_LIVE + "test_semantic_scholar_lists_its_dataset_releases",
    ),
    ExternalService(
        key="arxiv",
        label="arXiv",
        roles=("search", "fulltext"),
        does="Searches preprints in physics, computing, statistics and quantitative biology, and serves their PDFs.",
        does_zh="檢索物理、資訊、統計與計量生物學預印本，並提供 PDF。",
        hosts=("export.arxiv.org", "arxiv.org"),
        modules=("sources.preprints", "sources.fulltext_discovery", "sources.fulltext_download"),
        other_paces=(_FILES,),
        api_docs="https://info.arxiv.org/help/api/index.html",
        search_keys=("arxiv",),
        link_keys=("arxiv",),
        live_check=_LIVE + "test_arxiv_finds_preprints",
    ),
    ExternalService(
        key="preprint_servers",
        label="bioRxiv and medRxiv",
        label_zh="bioRxiv 與 medRxiv",
        roles=("fulltext",),
        does="Serve the PDF of a preprint. Searching them goes through Europe PMC.",
        does_zh="提供預印本的 PDF。檢索這兩個伺服器是透過 Europe PMC。",
        hosts=("www.biorxiv.org", "www.medrxiv.org"),
        modules=("sources.fulltext_download", "sources.fulltext_discovery"),
        api_docs="https://www.biorxiv.org/tdm",
        link_keys=("preprints",),
        live_check=_LIVE + "test_preprint_servers_serve_a_pdf",
    ),
    ExternalService(
        key="doaj",
        label="DOAJ",
        roles=("fulltext",),
        does="Gives links to articles in open-access journals.",
        does_zh="提供開放取用期刊文章的連結。",
        hosts=("doaj.org",),
        modules=("sources.fulltext_discovery",),
        api_docs="https://doaj.org/api/docs",
        link_keys=("doaj",),
        live_check=_LIVE + "test_link_sources_answer_in_the_known_format",
    ),
    ExternalService(
        key="zenodo",
        label="Zenodo",
        roles=("fulltext",),
        does="Gives files that authors deposited in the Zenodo repository.",
        does_zh="提供作者存放在 Zenodo 典藏庫的檔案。",
        hosts=("zenodo.org",),
        modules=("sources.fulltext_discovery",),
        api_docs="https://developers.zenodo.org/",
        link_keys=("zenodo",),
        live_check=_LIVE + "test_link_sources_answer_in_the_known_format",
    ),
    ExternalService(
        key="doi_resolver",
        label="doi.org",
        roles=("fulltext", "institutional"),
        does="Leads from a DOI to the page of the publisher.",
        does_zh="由 DOI 轉往出版社的文章網頁。",
        hosts=("doi.org",),
        modules=("sources.fulltext_download", "sources.institutional_fetch"),
        other_paces=(_LIBRARY,),
        api_docs="https://www.doi.org/the-identifier/resources/factsheets/doi-resolution-documentation",
        fulltext_keys=("institutional",),
        link_keys=("doi_landing_page",),
        live_check=_LIVE + "test_doi_org_leads_to_the_publisher",
    ),
    ExternalService(
        key="publisher_sites",
        label="Publisher and repository sites",
        label_zh="出版社與典藏庫網站",
        roles=("fulltext", "institutional"),
        does="The site that a link of an article leads to; its page or PDF is read. Any public address, never a private "
        "one. It shows more on a network with a subscription.",
        does_zh="文章連結所指向的網站，讀取其網頁或 PDF。只連公開位址，不連私有位址；在有訂閱的網路上可讀到更多內容。",
        hosts=(),
        modules=("sources.fulltext_download", "sources.institutional_fetch"),
        other_paces=(_LIBRARY,),
        fulltext_keys=("institutional", "extended", "pdf_retrieval_fallback"),
        link_keys=("doi_landing_page",),
    ),
    ExternalService(
        key="openurl",
        label="Your library's link resolver (OpenURL)",
        label_zh="貴館的連結解析器（OpenURL）",
        roles=("fulltext", "institutional"),
        does="Gives a link into the subscriptions of your library. The link is only written; "
        "the resolver is contacted when you test the setting.",
        does_zh="產生進入貴館訂閱資源的連結。平時只產生連結，測試設定時才會連線到解析器。",
        hosts=(),
        modules=("sources.openurl",),
        api_docs="https://www.niso.org/publications/z3988-2004-r2010",
        credentials=(Credential(("OPENURL_RESOLVER", "OPENURL_PRESET"), "address", required=True),),
        switches=("OPENURL_ENABLED",),
        search_keys=("openurl",),
        link_keys=("institutional_resolver",),
    ),
    ExternalService(
        key="ezproxy",
        label="Your library's EZproxy",
        label_zh="貴館的 EZproxy",
        roles=("fulltext", "institutional"),
        does="Reads a publisher's page with the session of your own library login.",
        does_zh="以您自己的圖書館登入狀態讀取出版社網頁。",
        hosts=(),
        modules=("sources.institutional_fetch",),
        api_docs="https://help.oclc.org/Library_Management/EZproxy",
        credentials=(
            Credential(("EZPROXY_HOST",), "address", required=True),
            Credential(("EZPROXY_COOKIE_FILE", "EZPROXY_COOKIE"), "login", required=True),
        ),
        switches=("EZPROXY_ENABLED",),
        fulltext_keys=("institutional",),
    ),
    ExternalService(
        key="browser_session",
        label="Your own browser (browser broker)",
        label_zh="您自己的瀏覽器（browser broker）",
        roles=("fulltext", "institutional"),
        does="Opens an article's address in a browser where you are logged in and hands back the PDF, when the download "
        "without it was refused. The address and the numbers of the article go to the broker you set: on this machine, "
        "unless BROWSER_FETCH_REQUIRE_LOCAL is false.",
        does_zh="直接下載被拒時，在您已登入的瀏覽器開啟文章網址並取回 PDF。文章網址與編號會送到您設定的 broker；"
        "只允許本機，除非 BROWSER_FETCH_REQUIRE_LOCAL 設為 false。",
        hosts=(),
        modules=("sources.browser_session",),
        credentials=(
            Credential(("BROWSER_FETCH_BROKER_URL", "BROWSER_FETCH_CONFIG"), "address", required=True),
            Credential(("BROWSER_FETCH_TOKEN", "BROWSER_FETCH_CONFIG"), "login", required=True),
            Credential(("BROWSER_FETCH_ALLOWED_HOSTS", "BROWSER_FETCH_CONFIG"), "address", required=True),
        ),
        switches=("BROWSER_FETCH_ENABLED",),
        fulltext_keys=("pdf_retrieval_fallback",),
    ),
    ExternalService(
        key="openi",
        label="NLM Open-i",
        roles=("figures",),
        does="Searches biomedical images: X-rays, microscopy, photographs, charts.",
        does_zh="檢索生醫圖片：X 光、顯微影像、照片與圖表。",
        hosts=("openi.nlm.nih.gov",),
        modules=("sources.openi",),
        api_docs="https://openi.nlm.nih.gov/services",
        search_keys=("openi",),
        live_check=_LIVE + "test_openi_finds_images",
    ),
    ExternalService(
        key="clinical_trials",
        label="ClinicalTrials.gov",
        roles=("trials",),
        does="Gives registered trials with their dates, outcomes, results and adverse events.",
        does_zh="提供已登錄試驗的日期、結果指標、結果與不良事件。",
        hosts=("clinicaltrials.gov",),
        modules=("sources.clinical_trials",),
        api_docs="https://clinicaltrials.gov/data-api/api",
        search_keys=("clinical_trials",),
        live_check=_LIVE + "test_trial_registry_describes_a_trial",
    ),
    ExternalService(
        key="ncbi_extended",
        label="NCBI Gene, PubChem and ClinVar",
        label_zh="NCBI Gene、PubChem 與 ClinVar",
        roles=("structured_data",),
        does="Describes genes, chemical compounds and genetic variants, and finds the articles linked to them.",
        does_zh="提供基因、化合物與遺傳變異的資料，並找出相關文章。",
        hosts=("eutils.ncbi.nlm.nih.gov",),
        modules=("sources.ncbi_extended",),
        api_docs="https://www.ncbi.nlm.nih.gov/books/NBK25501/",
        credentials=_NCBI,
        search_keys=("ncbi_extended",),
        live_check=_LIVE + "test_ncbi_describes_genes_compounds_and_variants",
    ),
    ExternalService(
        key="pubtator",
        label="PubTator3",
        roles=("vocabulary", "structured_data"),
        does="Recognises the gene, disease, chemical or variant that a search word means.",
        does_zh="辨識檢索詞所指的基因、疾病、化學物質或變異。",
        hosts=("www.ncbi.nlm.nih.gov",),
        modules=("pubtator.client",),
        api_docs="https://www.ncbi.nlm.nih.gov/research/pubtator3/api",
        live_check=_LIVE + "test_pubtator_recognises_a_concept",
    ),
    ExternalService(
        key="mesh_files",
        label="NLM MeSH files",
        label_zh="NLM MeSH 檔案",
        roles=("vocabulary",),
        does="The MeSH vocabulary for use on this machine. The server asks again and again, once a "
        "day unless PUBMED_MESH_UPDATE_INTERVAL_HOURS says otherwise, and downloads a file that has changed.",
        does_zh="供本機使用的 MeSH 詞彙檔。伺服器會定期詢問檔案是否更新，有更新才下載；預設每天一次，"
        "可用 PUBMED_MESH_UPDATE_INTERVAL_HOURS 調整。",
        hosts=("nlmpubs.nlm.nih.gov",),
        modules=("mesh.updater",),
        api_docs="https://www.nlm.nih.gov/databases/download/mesh.html",
        switches=("PUBMED_MESH_AUTO_UPDATE", "PUBMED_MESH_RESOLVER"),
        live_check=_LIVE + "test_nlm_publishes_the_mesh_files_the_updater_asks_for",
    ),
    ExternalService(
        key="scopus",
        label="Scopus",
        roles=("search",),
        does="Searches the Scopus index of your institution's Elsevier contract.",
        does_zh="以貴機構的 Elsevier 合約檢索 Scopus 索引。",
        hosts=("api.elsevier.com",),
        modules=("sources.scopus",),
        api_docs="https://dev.elsevier.com/",
        licensed=True,
        credentials=(
            Credential(("SCOPUS_API_KEY",), "key", required=True),
            Credential(("SCOPUS_INSTTOKEN",), "key"),
        ),
        switches=("SCOPUS_ENABLED",),
        search_keys=("scopus",),
    ),
    ExternalService(
        key="web_of_science",
        label="Web of Science",
        roles=("search",),
        does="Searches the Web of Science index of your institution's Clarivate contract.",
        does_zh="以貴機構的 Clarivate 合約檢索 Web of Science 索引。",
        hosts=("api.clarivate.com",),
        modules=("sources.web_of_science",),
        api_docs="https://developer.clarivate.com/apis/wos-starter",
        licensed=True,
        credentials=(Credential(("WEB_OF_SCIENCE_API_KEY",), "key", required=True),),
        switches=("WEB_OF_SCIENCE_ENABLED",),
        search_keys=("web_of_science",),
    ),
    ExternalService(
        key="clinicalkey_ai",
        label="ClinicalKey AI",
        roles=("identifiers",),
        does="Gives citation metadata of licensed clinical answers. For applications built on this package; "
        "no tool or command asks it.",
        does_zh="提供授權臨床答案的引用書目。供以本套件開發的應用程式使用，沒有工具或指令會呼叫。",
        hosts=("access.identity.elsevier.com", "api-us.digital.elsevier.com"),
        modules=("sources.clinicalkey_ai",),
        api_docs="https://developer.digital.elsevier.com/documentation/knowledge_clinicalkey-ai-public",
        licensed=True,
        credentials=(
            Credential(("CLINICALKEY_AI_CLIENT_ID",), "key", required=True),
            Credential(("CLINICALKEY_AI_CLIENT_SECRET",), "key", required=True),
        ),
        switches=(
            "CLINICALKEY_AI_ENABLED",
            "CLINICALKEY_AI_ENTITLEMENT_CONFIRMED",
            "CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED",
        ),
    ),
    ExternalService(
        key="decision_model",
        label="Your own decision model",
        label_zh="您自己的決策模型",
        roles=("ranking",),
        does="Orders records for screening. Titles and abstracts go to the address you set: this machine, "
        "unless PUBMED_DECISION_MODEL_ALLOW_REMOTE is true.",
        does_zh="為篩選排定紀錄順序。標題與摘要會送到您設定的位址；只允許本機，"
        "除非 PUBMED_DECISION_MODEL_ALLOW_REMOTE 設為 true。",
        hosts=(),
        modules=("decision_model",),
        credentials=(
            Credential(("PUBMED_DECISION_MODEL_URL",), "address", required=True),
            Credential(("PUBMED_DECISION_MODEL_API_KEY",), "key"),
        ),
    ),
)

#: The settings that take one step out of the way to a full text, by the step in the policy registry.
#: They stop no other use of the service behind it: the figures of PubMed Central are still read.
STEP_SWITCHES = {
    "ncbi_metadata": "PUBMED_FULLTEXT_NCBI_PMC_FALLBACK",
    "ncbi_pmc": "PUBMED_FULLTEXT_NCBI_PMC_FALLBACK",
    "pmc_open_access": "PUBMED_FULLTEXT_NCBI_PMC_FALLBACK",
    "pmc_html": "PUBMED_FULLTEXT_PMC_HTML",
    "institutional": "INSTITUTIONAL_DIRECT_FETCH",
}

#: Keys of the search registry that stand for data on this machine.
LOCAL_SEARCH_KEYS = frozenset({"library"})


__all__ = [
    "EXTERNAL_SERVICES",
    "LOCAL_SEARCH_KEYS",
    "ROLES",
    "STEP_SWITCHES",
    "Credential",
    "CredentialKind",
    "ExternalService",
    "OtherPace",
    "Role",
]
