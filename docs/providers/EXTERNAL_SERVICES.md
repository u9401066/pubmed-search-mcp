<!-- Generated from src/pubmed_search/infrastructure/sources/service_catalog.py by scripts/build_external_services.py -->

# External Services

[繁體中文](EXTERNAL_SERVICES.zh-TW.md)

Every service that PubMed Search can contact, on the internet or at an address you set: 37 entries, 29 of which work without any setting. This page is written by `scripts/build_external_services.py` from the code; do not edit it by hand. `pubmed-search sources` prints the same list and says what is on, off or lacks a setting on your own machine. An image address that you give to `prepare_figure_search` is read as well.

## Search and data services

Asked when you search, look something up, follow citations or want figures. Settings are names of environment variables.

| Service | Used for | What it does | What it needs |
| --- | --- | --- | --- |
| [PubMed (NCBI E-utilities)](https://www.ncbi.nlm.nih.gov/books/NBK25501/) | literature search, citation links and metrics, medical vocabulary | Searches PubMed, reads its records, finds similar, citing and cited articles, checks spelling and looks up MeSH terms. | nothing; optional: `NCBI_API_KEY`, `NCBI_EMAIL` |
| [NCBI Citation Matcher (ECitMatch)](https://www.ncbi.nlm.nih.gov/books/NBK25499/) | identifiers and metadata | Finds the PMID of a reference from its journal, year, volume, page and first author. | nothing; optional: `NCBI_API_KEY`, `NCBI_EMAIL` |
| [NCBI Literature Citation Exporter](https://pmc.ncbi.nlm.nih.gov/api/ctxp/) | identifiers and metadata | Writes the official RIS, MEDLINE and CSL records of PubMed articles for export. | nothing; optional: `NCBI_API_KEY` |
| [NIH iCite](https://icite.od.nih.gov/) | citation links and metrics | Gives citation counts, the field-adjusted citation ratio, and who cites whom. | nothing |
| [Europe PMC](https://europepmc.org/RestfulWebService) | literature search, full text, identifiers and metadata | Searches biomedical articles and preprints, and says which PMID, PMCID and DOI belong together. | nothing |
| [Europe PMC article files](https://europepmc.org/RestfulWebService) | full text, figures and images | Gives the full text of open-access articles with its sections, when NCBI fails, is slow or has none. Europe PMC allows 3 requests a second and 80 a minute for these files. | nothing |
| [Europe PMC Annotations](https://europepmc.org/AnnotationsApi) | genes, compounds, variants, annotations | Lists the genes, diseases, chemicals and organisms that text mining found in an article. | nothing |
| [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | full text, figures and images, identifiers and metadata | Gives the full text of PMC articles that are not among the open files, where the publisher allows it, and the PMCID of a PMID or DOI. | nothing; optional: `NCBI_API_KEY`, `NCBI_EMAIL` |
| [PubMed Central article page](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | full text, figures and images | Reads the public page of one article when no full-text file has its body, and finds image addresses there. Only some pages an hour, and never for a batch. | nothing; optional: `NCBI_EMAIL` |
| [PMC open-data storage (Amazon S3)](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/) | full text, figures and images | Holds open-access PMC articles and author manuscripts as files: the full text with its sections, tables and references, the PDF, images and supplements. | nothing |
| [PubMed Central image server](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | figures and images | Serves the figure images of PMC articles. | nothing |
| [NCBI BioC for PMC](https://www.ncbi.nlm.nih.gov/research/bionlp/APIs/BioC-PMC/) | figures and images | Gives figure captions when the two other full-text sources have none. | nothing |
| [CORE](https://api.core.ac.uk/docs/v3) | literature search, full text | Searches papers in thousands of university and subject repositories, and gives the text they hold. | nothing; optional: `CORE_API_KEY` |
| [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | identifiers and metadata, citation links and metrics, full text | Is the register of DOIs: title, authors, journal, references and corrections of a work, and links to the publisher's files. | nothing; optional: `CROSSREF_EMAIL` or `NCBI_EMAIL` |
| [OpenAlex](https://help.openalex.org/) | literature search, citation links and metrics, full text | Searches articles of all fields, with authors, topics, citation counts and links to free copies. | nothing; optional: `OPENALEX_API_KEY` |
| [Semantic Scholar](https://api.semanticscholar.org/api-docs/) | literature search, citation links and metrics, full text | Searches articles of all fields, with citation links and links to free PDFs. | nothing; optional: `SEMANTIC_SCHOLAR_API_KEY` |
| [Semantic Scholar Datasets](https://api.semanticscholar.org/api-docs/datasets) | identifiers and metadata | Lists the releases of the Semantic Scholar paper corpus and their files. For operators; no tool or command asks it. | nothing; optional: `SEMANTIC_SCHOLAR_API_KEY` |
| [arXiv](https://info.arxiv.org/help/api/index.html) | literature search, full text | Searches preprints in physics, computing, statistics and quantitative biology, and serves their PDFs. | nothing |
| [NLM Open-i](https://openi.nlm.nih.gov/services) | figures and images | Searches biomedical images: X-rays, microscopy, photographs, charts. | nothing |
| [ClinicalTrials.gov](https://clinicaltrials.gov/data-api/api) | trial registry | Gives registered trials with their dates, outcomes, results and adverse events. | nothing |
| [NCBI Gene, PubChem and ClinVar](https://www.ncbi.nlm.nih.gov/books/NBK25501/) | genes, compounds, variants, annotations | Describes genes, chemical compounds and genetic variants, and finds the articles linked to them. | nothing; optional: `NCBI_API_KEY`, `NCBI_EMAIL` |
| [PubTator3](https://www.ncbi.nlm.nih.gov/research/pubtator3/api) | medical vocabulary, genes, compounds, variants, annotations | Recognises the gene, disease, chemical or variant that a search word means. | nothing |
| [NLM MeSH files](https://www.nlm.nih.gov/databases/download/mesh.html) | medical vocabulary | The MeSH vocabulary for use on this machine. The server asks again and again, once a day unless PUBMED_MESH_UPDATE_INTERVAL_HOURS says otherwise, and downloads a file that has changed. | nothing |
| [Scopus](https://dev.elsevier.com/) | literature search | Searches the Scopus index of your institution's Elsevier contract. | a contract, and `SCOPUS_ENABLED`, `SCOPUS_API_KEY` |
| [Web of Science](https://developer.clarivate.com/apis/wos-starter) | literature search | Searches the Web of Science index of your institution's Clarivate contract. | a contract, and `WEB_OF_SCIENCE_ENABLED`, `WEB_OF_SCIENCE_API_KEY` |
| [ClinicalKey AI](https://developer.digital.elsevier.com/documentation/knowledge_clinicalkey-ai-public) | identifiers and metadata | Gives citation metadata of licensed clinical answers. For applications built on this package; no tool or command asks it. | a contract, and `CLINICALKEY_AI_ENABLED`, `CLINICALKEY_AI_ENTITLEMENT_CONFIRMED`, `CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED`, `CLINICALKEY_AI_CLIENT_ID`, `CLINICALKEY_AI_CLIENT_SECRET` |
| Your own decision model | ranking help | Orders records for screening. Titles and abstracts go to the address you set: this machine, unless PUBMED_DECISION_MODEL_ALLOW_REMOTE is true. | `PUBMED_DECISION_MODEL_URL` |

## Reading full text: who is asked, in which order

`get_fulltext` and `pubmed-search fulltext` go down this list. The next one is asked as soon as the one before fails, has no text or is slow, so a later one can start before an earlier one has answered; a copy from PubMed Central with sections and tables is preferred to any PDF. A text that you registered yourself is served before anybody is asked. The three columns say who is asked when you start from that kind of number. PubMed and Crossref are asked beside the list, to make sure that the DOI and the PMID belong to one article.

| Order | Who is asked | PMCID | PMID | DOI | What it gives |
| --- | --- | --- | --- | --- | --- |
| 1 | [Europe PMC](https://europepmc.org/RestfulWebService) | - | yes | yes | finds the other numbers of the article |
| 1 | [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | - | yes | yes | finds the other numbers of the article |
| 2 | [PMC open-data storage (Amazon S3)](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/) | yes | once the PMCID is known | once the PMCID is known | Holds open-access PMC articles and author manuscripts as files: the full text with its sections, tables and references, the PDF, images and supplements. `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK=false` leaves this step out. |
| 3 | [PubMed Central (E-utilities)](https://pmc.ncbi.nlm.nih.gov/tools/developers/) | yes | once the PMCID is known | once the PMCID is known | Gives the full text of PMC articles that are not among the open files, where the publisher allows it, and the PMCID of a PMID or DOI. `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK=false` leaves this step out. |
| 4 | [Europe PMC article files](https://europepmc.org/RestfulWebService) | yes | once the PMCID is known | once the PMCID is known | Gives the full text of open-access articles with its sections, when NCBI fails, is slow or has none. Europe PMC allows 3 requests a second and 80 a minute for these files. |
| 5 | [PubMed Central article page](https://pmc.ncbi.nlm.nih.gov/about/copyright/) | yes | once the PMCID is known | once the PMCID is known | Reads the public page of one article when no full-text file has its body, and finds image addresses there. Only some pages an hour, and never for a batch. `PUBMED_FULLTEXT_PMC_HTML=false` leaves this step out. |
| 6 | [Unpaywall](https://unpaywall.org/products/api) | once the DOI is known | once the DOI is known | yes | Says where a legal free copy of an article is. Only with `UNPAYWALL_EMAIL` or `NCBI_EMAIL`. |
| 7 | [doi.org](https://www.doi.org/the-identifier/resources/factsheets/doi-resolution-documentation) | once the DOI is known | once the DOI is known | yes | Leads from a DOI to the page of the publisher. `INSTITUTIONAL_DIRECT_FETCH=false` leaves this step out. |
| 7 | Publisher and repository sites | once the DOI is known | once the DOI is known | yes | The site that a link of an article leads to; its page or PDF is read. Any public address, never a private one. It shows more on a network with a subscription. `INSTITUTIONAL_DIRECT_FETCH=false` leaves this step out. |
| 7 | [Your library's EZproxy](https://help.oclc.org/Library_Management/EZproxy) | once the DOI is known | once the DOI is known | yes | Reads a publisher's page with the session of your own library login. Only with `EZPROXY_ENABLED`, `EZPROXY_HOST`, `EZPROXY_COOKIE_FILE` or `EZPROXY_COOKIE`. `INSTITUTIONAL_DIRECT_FETCH=false` leaves this step out. |
| 8 | [CORE](https://api.core.ac.uk/docs/v3) | once the DOI is known | once the DOI is known | yes | Searches papers in thousands of university and subject repositories, and gives the text they hold. |
| 9 | [PubMed LinkOut](https://www.ncbi.nlm.nih.gov/books/NBK25499/) | once the PMID is known | yes | once the PMID is known | Lists the publisher and repository pages that PubMed knows for an article. |
| 9 | [Your library's link resolver (OpenURL)](https://www.niso.org/publications/z3988-2004-r2010) | once the PMID / DOI is known | yes | yes | Gives a link into the subscriptions of your library. The link is only written; the resolver is contacted when you test the setting. Only with `OPENURL_RESOLVER` or `OPENURL_PRESET`. |
| 9 | [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | once the DOI is known | once the DOI is known | yes | Is the register of DOIs: title, authors, journal, references and corrections of a work, and links to the publisher's files. |
| 9 | [Semantic Scholar](https://api.semanticscholar.org/api-docs/) | once the DOI is known | once the DOI is known | yes | Searches articles of all fields, with citation links and links to free PDFs. |
| 9 | [OpenAlex](https://help.openalex.org/) | once the DOI is known | once the DOI is known | yes | Searches articles of all fields, with authors, topics, citation counts and links to free copies. |
| 9 | [DOAJ](https://doaj.org/api/docs) | once the DOI is known | once the DOI is known | yes | Gives links to articles in open-access journals. |
| 9 | [Zenodo](https://developers.zenodo.org/) | once the DOI is known | once the DOI is known | yes | Gives files that authors deposited in the Zenodo repository. |
| 9 | [arXiv](https://info.arxiv.org/help/api/index.html) | once a DOI of its own is known | once a DOI of its own is known | only a DOI of its own | Searches preprints in physics, computing, statistics and quantitative biology, and serves their PDFs. |
| 9 | [bioRxiv and medRxiv](https://www.biorxiv.org/tdm) | once a DOI of its own is known | once a DOI of its own is known | only a DOI of its own | Serve the PDF of a preprint. Searching them goes through Europe PMC. |
| 10 | Publisher and repository sites | yes | yes | yes | reads the best links that the step before found |
| 10 | Your own browser (browser broker) | yes | yes | yes | Opens an article's address in a browser where you are logged in and hands back the PDF, when the download without it was refused. The address and the numbers of the article go to the broker you set: on this machine, unless BROWSER_FETCH_REQUIRE_LOCAL is false. Only with `BROWSER_FETCH_ENABLED`, `BROWSER_FETCH_BROKER_URL` or `BROWSER_FETCH_CONFIG`, `BROWSER_FETCH_TOKEN` or `BROWSER_FETCH_CONFIG`, `BROWSER_FETCH_ALLOWED_HOSTS` or `BROWSER_FETCH_CONFIG`. |

Step 9 asks these at the same time, and Europe PMC, PubMed Central article page, PMC open-data storage (Amazon S3), doi.org, Publisher and repository sites, Unpaywall, CORE again, for links to a copy. With `extended_sources=true` the last two steps are also done when a text was found already.

## For maintainers

Pace is what the client keeps between two requests, read from its own constant; requests that keep another pace are named. `pubmed`, `ncbi_citation_matcher`, `ncbi_citation_exporter`, `ncbi_pmc` and `ncbi_extended` share one budget; other clients count for themselves, so on one host the paces add up. Weekly check is the live test that `.github/workflows/provider-contracts.yml` runs; services without one need a contract or have an address that only the operator knows, and one that needs a contact address is skipped until the repository has the Actions variable `NCBI_EMAIL`. `PUBMED_SEARCH_DISABLED_SOURCES` takes the search keys: `unified_search` then leaves these sources out. The shell commands, full text and other lookups still ask the service.

| Key | Hosts | Settings | Pace | Search key | Weekly check | Module |
| --- | --- | --- | --- | --- | --- | --- |
| `pubmed` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 3 a second; 10 a second with a key | `pubmed` | `test_search_results_map_to_usable_articles` | `ncbi.base` |
| `ncbi_citation_matcher` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 3 a second; 10 a second with a key | - | `test_ncbi_matches_a_citation_to_its_pmid` | `ncbi.base`, `ncbi.utils` |
| `ncbi_citation_exporter` | `pmc.ncbi.nlm.nih.gov` | `NCBI_API_KEY` | 3 a second; 10 a second with a key | - | `test_ncbi_exports_a_citation` | `ncbi.base`, `ncbi.citation_exporter` |
| `icite` | `icite.od.nih.gov` | - | none fixed | - | `test_citation_links_and_similarity_scores` | `ncbi.icite` |
| `europe_pmc` | `www.ebi.ac.uk`, `europepmc.org` | - | 10 a second | `europe_pmc`, `medrxiv`, `biorxiv` | `test_search_results_map_to_usable_articles` | `sources.europe_pmc`, `sources.fulltext_discovery` |
| `europe_pmc_files` | `www.ebi.ac.uk` | - | 1.2 a second | - | `test_europe_pmc_serves_article_xml` | `sources.europe_pmc_files` |
| `europe_pmc_annotations` | `www.ebi.ac.uk` | - | 10 a second | - | `test_europe_pmc_annotations_name_concepts` | `sources.europe_pmc` |
| `ncbi_pmc` | `eutils.ncbi.nlm.nih.gov` | `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK` (on), `NCBI_API_KEY`, `NCBI_EMAIL` | 3 a second; 10 a second with a key | - | `test_ncbi_pmc_serves_article_xml` | `sources.ncbi_pmc` |
| `pmc_article_page` | `pmc.ncbi.nlm.nih.gov`, `www.ncbi.nlm.nih.gov` | `PUBMED_FULLTEXT_PMC_HTML` (on), `NCBI_EMAIL` | 1 a second; figures: 5 a second | - | `test_pmc_article_page_has_the_body` | `sources.pmc_html`, `sources.figure_client`, `sources.fulltext_discovery`, `ncbi.pdf` |
| `pmc_open_data` | `pmc-oa-opendata.s3.amazonaws.com` | `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK` (on) | 10 a second; figures: 5 a second; links to a full text: none fixed; image files: none fixed; supplementary files: none fixed | - | `test_pmc_storage_lists_the_files_of_an_article` | `sources.pmc_oa_storage`, `sources.figure_client`, `sources.fulltext_discovery`, `sources.supplement_files` |
| `pmc_images` | `cdn.ncbi.nlm.nih.gov` | - | none fixed | - | `test_pmc_figures_have_images` | `sources.figure_client` |
| `ncbi_bioc` | `www.ncbi.nlm.nih.gov` | - | 5 a second | - | `test_bioc_has_figure_captions` | `sources.figure_client` |
| `pubmed_linkout` | `eutils.ncbi.nlm.nih.gov` | - | none fixed | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `unpaywall` | `api.unpaywall.org` | `UNPAYWALL_EMAIL` or `NCBI_EMAIL` (required) | 20 a second | `unpaywall` | `test_link_sources_answer_in_the_known_format` (needs `UNPAYWALL_EMAIL` or `NCBI_EMAIL`) | `sources.unpaywall` |
| `core` | `api.core.ac.uk` | `CORE_API_KEY` | one in 6 s; one in 2.5 s with a key | `core` | `test_search_results_map_to_usable_articles` | `sources.core` |
| `crossref` | `api.crossref.org` | `CROSSREF_EMAIL` or `NCBI_EMAIL` | 8.3 a second; searches: 2.9 a second; links to a full text: none fixed | `crossref` | `test_crossref_describes_a_registered_work` | `sources.crossref`, `sources.fulltext_discovery` |
| `openalex` | `api.openalex.org` | `OPENALEX_API_KEY` | 10 a second; searches by meaning: 1 a second | `openalex` | `test_search_results_map_to_usable_articles` | `sources.openalex` |
| `semantic_scholar` | `api.semanticscholar.org` | `SEMANTIC_SCHOLAR_API_KEY` | 1 a second | `semantic_scholar` | `test_search_results_map_to_usable_articles` | `sources.semantic_scholar` |
| `semantic_scholar_datasets` | `api.semanticscholar.org` | `SEMANTIC_SCHOLAR_API_KEY` | 1 a second | - | `test_semantic_scholar_lists_its_dataset_releases` | `sources.semantic_scholar_datasets` |
| `arxiv` | `export.arxiv.org`, `arxiv.org` | - | one in 3 s; files: 5 a second | `arxiv` | `test_arxiv_finds_preprints` | `sources.preprints`, `sources.fulltext_discovery`, `sources.fulltext_download` |
| `preprint_servers` | `www.biorxiv.org`, `www.medrxiv.org` | - | 5 a second | - | `test_preprint_servers_serve_a_pdf` | `sources.fulltext_download`, `sources.fulltext_discovery` |
| `doaj` | `doaj.org` | - | none fixed | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `zenodo` | `zenodo.org` | - | none fixed | - | `test_link_sources_answer_in_the_known_format` | `sources.fulltext_discovery` |
| `doi_resolver` | `doi.org` | `INSTITUTIONAL_DIRECT_FETCH` (on) | 5 a second; library access: none fixed | - | `test_doi_org_leads_to_the_publisher` | `sources.fulltext_download`, `sources.institutional_fetch` |
| `publisher_sites` | varies | `INSTITUTIONAL_DIRECT_FETCH` (on) | 5 a second; library access: none fixed | - | - | `sources.fulltext_download`, `sources.institutional_fetch` |
| `openurl` | varies | `OPENURL_ENABLED` (on), `OPENURL_RESOLVER` or `OPENURL_PRESET` (required) | none fixed | `openurl` | - | `sources.openurl` |
| `ezproxy` | varies | `EZPROXY_ENABLED` (off), `INSTITUTIONAL_DIRECT_FETCH` (on), `EZPROXY_HOST` (required), `EZPROXY_COOKIE_FILE` or `EZPROXY_COOKIE` (required) | none fixed | - | - | `sources.institutional_fetch` |
| `browser_session` | varies | `BROWSER_FETCH_ENABLED` (off), `BROWSER_FETCH_BROKER_URL` or `BROWSER_FETCH_CONFIG` (required), `BROWSER_FETCH_TOKEN` or `BROWSER_FETCH_CONFIG` (required), `BROWSER_FETCH_ALLOWED_HOSTS` or `BROWSER_FETCH_CONFIG` (required) | none fixed | - | - | `sources.browser_session` |
| `openi` | `openi.nlm.nih.gov` | - | 1 a second | `openi` | `test_openi_finds_images` | `sources.openi` |
| `clinical_trials` | `clinicaltrials.gov` | - | one in 1.2 s | `clinical_trials` | `test_trial_registry_describes_a_trial` | `sources.clinical_trials` |
| `ncbi_extended` | `eutils.ncbi.nlm.nih.gov` | `NCBI_API_KEY`, `NCBI_EMAIL` | 2.9 a second; 10 a second with a key | `ncbi_extended` | `test_ncbi_describes_genes_compounds_and_variants` | `sources.ncbi_extended` |
| `pubtator` | `www.ncbi.nlm.nih.gov` | - | 3 a second | - | `test_pubtator_recognises_a_concept` | `pubtator.client` |
| `mesh_files` | `nlmpubs.nlm.nih.gov` | `PUBMED_MESH_AUTO_UPDATE` (on), `PUBMED_MESH_RESOLVER` (on) | none fixed | - | `test_nlm_publishes_the_mesh_files_the_updater_asks_for` | `mesh.updater` |
| `scopus` | `api.elsevier.com` | `SCOPUS_ENABLED` (off), `SCOPUS_API_KEY` (required), `SCOPUS_INSTTOKEN` | 5 a second | `scopus` | - | `sources.scopus` |
| `web_of_science` | `api.clarivate.com` | `WEB_OF_SCIENCE_ENABLED` (off), `WEB_OF_SCIENCE_API_KEY` (required) | 5 a second | `web_of_science` | - | `sources.web_of_science` |
| `clinicalkey_ai` | `access.identity.elsevier.com`, `api-us.digital.elsevier.com` | `CLINICALKEY_AI_ENABLED` (off), `CLINICALKEY_AI_ENTITLEMENT_CONFIRMED` (off), `CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED` (off), `CLINICALKEY_AI_CLIENT_ID` (required), `CLINICALKEY_AI_CLIENT_SECRET` (required) | none fixed | - | - | `sources.clinicalkey_ai` |
| `decision_model` | varies | `PUBMED_DECISION_MODEL_URL` (required), `PUBMED_DECISION_MODEL_API_KEY` | none fixed | - | - | `decision_model` |

[Source contracts](../architecture/SOURCE_CONTRACTS.md) explains rights, provenance and what to promise a reader. To add a service, follow [Adding a source connector](../development/DEVELOPER_GUIDE.md#adding-a-source-connector).
