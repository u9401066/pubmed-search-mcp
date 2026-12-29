"""Live contracts: what providers send today still maps to correct articles.

Offline tests pin the payload a provider sent when they were written, so they
stay green when the provider changes its format. These tests ask the real
services and check the values the rest of the server relies on. They run weekly
(`.github/workflows/provider-contracts.yml`) and with:

    PUBMED_RUN_LIVE_TESTS=1 uv run pytest -q -m integration tests/test_provider_contracts_live.py

Every open service of `infrastructure/sources/service_catalog.py` names its check here
(`tests/test_service_catalog.py` asks for one). Each check sends as few requests as it can.

A provider that is down, rate limited or needs a key is skipped with its reason.
Anything else fails: a refused request, a payload the client rejects, or an
exception while mapping it.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.parsers import expat

import pytest

from pubmed_search.application.search.result_aggregator import ResultAggregator
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.entrez_xml import SHAPES
from pubmed_search.infrastructure.sources.unified_broker import UnifiedSourceBroker
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.source_contracts import execute_source_adapter_call, normalize_source_adapter_error

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pubmed_search.domain.entities.article import UnifiedArticle
    from pubmed_search.shared.source_contracts import SourceAdapterError, SourceAdapterResult

pytestmark = pytest.mark.integration

QUERY = "remimazolam hypotension induction"
SOURCES = ("pubmed", "europe_pmc", "openalex", "semantic_scholar", "core")
_FORMATS = {
    "pmid": re.compile(r"[1-9][0-9]{0,8}"),
    "pmc": re.compile(r"PMC[1-9][0-9]*"),
    "doi": re.compile(r"10\.[0-9]{4,9}/\S+"),
}


@pytest.fixture
def searcher() -> LiteratureSearcher:
    return LiteratureSearcher(email=os.environ.get("NCBI_EMAIL", "test@example.com"))


def _is_outage(error: SourceAdapterError) -> bool:
    if error.kind == "http" and error.status_code is not None:
        return error.status_code in {401, 403, 408, 425, 429} or error.status_code >= 500
    return error.kind in {"timeout", "transport", "retryable"}


@contextmanager
def _skipped_when_down(service: str) -> Iterator[None]:
    """Turns an outage into a skip with its reason; a refused request or a changed format stays a failure."""
    try:
        yield
    except Exception as error:
        if _comes_from_an_outage(error):
            pytest.skip(f"{service} is unavailable: {error}")
        raise


def _comes_from_an_outage(error: Exception) -> bool:
    chain = [error, *([error.__cause__] if isinstance(error.__cause__, Exception) else [])]
    return any(_is_outage(normalize_source_adapter_error("provider", "live", one)) for one in chain)


def _answered(result: SourceAdapterResult[Any]) -> list[Any]:
    """The items of an adapter that reports failures in place of raising them."""
    unexpected = [f"{error.kind}: {error.message}" for error in result.errors if not _is_outage(error)]
    assert unexpected == [], f"{result.source} no longer answers as expected"
    if result.errors:
        pytest.skip(f"{result.source} is unavailable: {result.errors[0].message}")
    return list(result.items)


async def _search(searcher: LiteratureSearcher, source: str, query: str = QUERY) -> list[UnifiedArticle]:
    runner = UnifiedSourceBroker(searcher).build_search_functions()[source]
    try:
        result = await runner(query, 20, None, None, {})
    except RetryableOperationError as error:  # still rate limited or down after the client's own retries
        pytest.skip(f"{source} is unavailable: {error}")
    unexpected = [f"{error.kind}: {error.message}" for error in result.errors if not _is_outage(error)]
    assert unexpected == [], f"{source} no longer answers as expected"
    if not result.items and result.errors:
        pytest.skip(f"{source} is unavailable: {result.errors[0].message}")
    assert result.items, f"{source} returned nothing for {query!r}"
    return list(result.items)


@pytest.mark.parametrize("source", SOURCES)
async def test_search_results_map_to_usable_articles(searcher: LiteratureSearcher, source: str) -> None:
    articles = await _search(searcher, source)

    malformed = [
        (field, value)
        for article in articles
        for field, pattern in _FORMATS.items()
        if (value := getattr(article, field)) and not pattern.fullmatch(str(value))
    ]
    assert malformed == []

    def share(field: str) -> float:
        return sum(bool(getattr(article, field)) for article in articles) / len(articles)

    assert share("title") == 1
    assert share("year") >= 0.9
    assert share("authors") >= 0.8
    if source != "core":  # repositories often carry none of these
        assert any(article.article_type.value != "unknown" for article in articles)
        assert share("doi") >= 0.8
        assert share("journal") >= 0.8


async def test_one_article_from_several_sources_is_one_result(searcher: LiteratureSearcher) -> None:
    lists = [await _search(searcher, source) for source in ("pubmed", "europe_pmc", "openalex")]

    merged, stats = ResultAggregator().aggregate(lists)

    assert stats.duplicates_removed > 0
    for field in _FORMATS:
        values = Counter(value for article in merged if (value := getattr(article, field)))
        assert [value for value, count in values.items() if count > 1] == [], f"the same {field} appears twice"


async def test_citation_links_and_similarity_scores(searcher: LiteratureSearcher) -> None:
    pmid = "32417965"
    rows: Any = await searcher.get_citation_metrics([pmid])
    assert rows, "iCite returned no record"
    related = await searcher.get_related_articles(pmid, limit=5)
    assert related and all(_FORMATS["pmid"].fullmatch(str(row["pmid"])) for row in related)


_REPLIES = {
    "eSearchResult": ("esearch.fcgi", "db=pubmed&term=asthma&retmax=1"),
    "eSpellResult": ("espell.fcgi", "db=pubmed&term=asthmma"),
    "eInfoResult": ("einfo.fcgi", "db=mesh"),
    "eLinkResult": ("elink.fcgi", "dbfrom=pubmed&id=32417965&linkname=pubmed_pmc"),
    "eSummaryResult": ("esummary.fcgi", "db=mesh&id=68015242"),
    "PubmedArticleSet": ("efetch.fcgi", "db=pubmed&id=32417965&retmode=xml"),
}


def _children(model: Any, repeats: bool = False) -> dict[str, bool]:
    """The elements that a content model of expat names, each with whether it may repeat."""
    _, quantifier, name, parts = model
    repeats = repeats or quantifier in (expat.model.XML_CQUANT_REP, expat.model.XML_CQUANT_PLUS)
    found = {} if name is None else {name: repeats}
    for part in parts:
        found.update(_children(part, repeats))
    return found


def _declared_shapes(
    dtd: str, root: str
) -> tuple[set[str], dict[str, set[str]], dict[str, set[str]], dict[str, dict[str, str]]]:
    """Texts, lists, records and default attributes of the elements under *root*, as ``entrez_xml.SHAPES`` has them."""
    dtd = re.sub(r"<!--.*?-->", "", dtd, flags=re.DOTALL)
    for name, text in re.findall(r'<!ENTITY\s+%\s+(\S+)\s+"([^"]*)"', dtd):
        dtd = dtd.replace(f"%{name};", text)
    models: dict[str, Any] = {}
    given: dict[str, dict[str, str]] = {}

    def attribute(tag: str, name: str, _type: str, default: str | None, _required: int) -> None:
        if default is not None:
            given.setdefault(tag, {})[name] = default

    parser = expat.ParserCreate()
    parser.ElementDeclHandler = models.__setitem__
    parser.AttlistDeclHandler = attribute
    declarations = "".join(re.findall(r"<!(?:ELEMENT|ATTLIST)\s[^>]*>", dtd))
    parser.Parse(f"<!DOCTYPE {root} [{declarations}]><{root}/>".encode(), True)

    texts: set[str] = set()
    lists: dict[str, set[str]] = {}
    records: dict[str, set[str]] = {}
    seen, waiting = {root}, [root]
    while waiting:
        tag = waiting.pop()
        if models[tag][0] in (expat.model.XML_CTYPE_MIXED, expat.model.XML_CTYPE_EMPTY):
            texts.add(tag)
            continue
        children = {name: repeats for name, repeats in _children(models[tag]).items() if name != "ERROR"}
        repeated = {name for name, repeats in children.items() if repeats}
        model = models[tag]
        while len(model[3]) == 1 and model[1] == expat.model.XML_CQUANT_NONE:  # parentheses around one thing
            model = model[3][0]
        one_kind = len(children) == 1 or model[1] in (expat.model.XML_CQUANT_REP, expat.model.XML_CQUANT_PLUS)
        (lists if repeated and one_kind else records)[tag] = repeated
        waiting += children.keys() - seen
        seen |= children.keys()
    if root == "eSummaryResult":  # an Item says its name itself
        records["DocSum"].discard("Item")
    return texts, lists, records, {tag: attributes for tag, attributes in given.items() if tag in seen}


@pytest.mark.parametrize("root", SHAPES)
def test_shapes_of_ncbi_replies_are_those_of_their_dtd(root: str) -> None:
    """The table that says which elements there are, and which of them are lists, still matches the DTD that NCBI's replies name."""
    import httpx

    program, query = _REPLIES[root]
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        try:
            reply = client.get(
                f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{program}?{query}&tool=pubmed-search-mcp"
            )
            if reply.status_code != 200:
                pytest.skip(f"NCBI is unavailable: HTTP {reply.status_code}")
            address = re.search(rf'<!DOCTYPE {root} PUBLIC "[^"]*" "(https://[^"]+)"', reply.text)
            assert address, "The reply names no DTD any more"
            dtd = client.get(address[1])
        except httpx.HTTPError as error:
            pytest.skip(f"NCBI is unavailable: {type(error).__name__}")
    assert dtd.status_code == 200
    texts, lists, records, defaults = _declared_shapes(dtd.text, root)

    known = SHAPES[root]
    assert known.texts == texts
    assert {tag: set(items) for tag, items in known.lists.items()} == lists
    assert {tag: set(repeated) for tag, repeated in known.records.items()} == records
    assert known.defaults == defaults


def test_nlm_publishes_the_mesh_files_the_updater_asks_for() -> None:
    """NLM moves a year's files to an archive directory every December."""
    import httpx

    from pubmed_search.infrastructure.mesh.installation import MeshInstallation
    from pubmed_search.infrastructure.mesh.updater import MeshDownloadError, MeshUpdater

    with httpx.Client(timeout=30, follow_redirects=False) as client:
        try:
            year, directory = MeshUpdater(MeshInstallation(Path("unused")))._locate(client, None)
            supplementary = client.head(f"{directory}supp{year}.gz")
        except httpx.HTTPError as error:
            pytest.skip(f"NLM is unavailable: {type(error).__name__}")
        except MeshDownloadError as error:
            pytest.fail(str(error))
    assert supplementary.status_code == 200


ARTICLE = {"pmid": "33301246", "pmcid": "PMC7745181", "doi": "10.1056/nejmoa2034577"}
OPEN_ARTICLE = {"pmcid": "PMC8782303", "doi": "10.1371/journal.pone.0262601"}


async def test_ncbi_matches_a_citation_to_its_pmid(searcher: LiteratureSearcher) -> None:
    citation = {"journal": "N Engl J Med", "year": "2020", "volume": "383", "first_page": "2603", "author": "Polack FP"}
    with _skipped_when_down("NCBI Citation Matcher"):
        rows = await searcher.verify_references([citation])
    assert [row["pmid"] for row in rows] == [ARTICLE["pmid"]]


async def test_ncbi_exports_a_citation() -> None:
    from pubmed_search.infrastructure.ncbi.citation_exporter import NCBICitationExporter

    async with NCBICitationExporter() as exporter:
        result = await exporter.export_citations([ARTICLE["pmid"]], format="ris")
    refused = re.search(r"HTTP (4[0-9]{2})", str(result.error))
    if not result.success and "request failed" in str(result.error) and not (refused and refused[1] != "429"):
        pytest.skip(f"NCBI Literature Citation Exporter is unavailable: {result.error}")
    assert result.success, result.error
    assert result.content.startswith("TY  - JOUR") and ARTICLE["doi"] in result.content.lower()


async def test_europe_pmc_serves_article_xml() -> None:
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient

    async with EuropePMCClient() as client:
        with _skipped_when_down("Europe PMC"):
            xml = await client.get_fulltext_xml(OPEN_ARTICLE["pmcid"])
    assert xml and "<body" in xml and OPEN_ARTICLE["doi"] in xml


async def test_europe_pmc_annotations_name_concepts() -> None:
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient

    async with EuropePMCClient() as client:
        with _skipped_when_down("Europe PMC Annotations"):
            rows = await client.get_text_mined_terms("MED", ARTICLE["pmid"], "DISEASE")
    assert any("covid" in str(row["term"]).lower() for row in rows)
    assert any(row["tags"] for row in rows)


async def test_ncbi_pmc_serves_article_xml() -> None:
    from pubmed_search.infrastructure.sources.ncbi_pmc import NCBIPMCClient

    async with NCBIPMCClient(email=os.environ.get("NCBI_EMAIL")) as client:
        with _skipped_when_down("PubMed Central"):
            xml = await client.get_article_xml(OPEN_ARTICLE["pmcid"])
            ids = await client.find_article_ids(ARTICLE["doi"])
    assert xml and "<body" in xml and OPEN_ARTICLE["doi"] in xml
    assert ids and (ids["pmid"], ids["pmc_id"]) == (ARTICLE["pmid"], ARTICLE["pmcid"])


async def test_pmc_article_page_has_the_body() -> None:
    from pubmed_search.infrastructure.sources.pmc_html import PMCArticlePageClient

    client = PMCArticlePageClient(email=os.environ.get("NCBI_EMAIL"))
    try:
        with _skipped_when_down("PubMed Central article page"):
            document = await client.fetch_article_document("PMC6439616")
    finally:
        await client.close()
    assert document and "157 of 604" in document


async def test_pmc_storage_lists_the_files_of_an_article() -> None:
    links = await _links("pmc_open_access", pmcid=OPEN_ARTICLE["pmcid"])
    assert links and all(link.is_direct_pdf and link.url.endswith(".pdf") for link in links)

    from pubmed_search.infrastructure.sources.pmc_oa_storage import PMCOpenAccessClient

    async with PMCOpenAccessClient() as client:
        with _skipped_when_down("PMC Open Access files"):
            xml = await client.get_article_xml(OPEN_ARTICLE["pmcid"])
    assert xml and "<body" in xml and OPEN_ARTICLE["doi"] in xml


async def test_pmc_figures_have_images(monkeypatch: pytest.MonkeyPatch) -> None:
    """The XML names each image on the image server, and the server has it."""
    from pubmed_search.infrastructure.sources.figure_client import PMC_CDN_BASE, FigureClient

    failures: list[Exception] = []  # the client asks the next source and does not say why the last one failed
    answers = 0
    send = FigureClient._make_request

    async def recorded(self: FigureClient, *args: Any, **kwargs: Any) -> Any:
        nonlocal answers
        try:
            answer = await send(self, *args, **kwargs)
        except Exception as error:
            failures.append(error)
            raise
        answers += 1
        return answer

    monkeypatch.setattr(FigureClient, "_make_request", recorded)
    async with FigureClient() as client:
        result = await client.get_article_figures("PMC7096777")
        if not result.figures and not answers and all(map(_comes_from_an_outage, failures)):
            pytest.skip(f"No source of the figures answered: {failures}")
        assert result.figures, f"{answers} sources answered without figures, and failed: {failures}"
        urls = [figure.image_url for figure in result.figures if figure.image_url]
        assert any(url.startswith(PMC_CDN_BASE) for url in urls), urls
        image = await client.read_image(next(url for url in urls if url.startswith(PMC_CDN_BASE)), 5_000_000)
    assert image[:3] == b"\xff\xd8\xff" or image[:4] in {b"\x89PNG", b"GIF8"}


async def test_bioc_has_figure_captions() -> None:
    from pubmed_search.infrastructure.sources.figure_client import FigureClient

    async with FigureClient() as client:
        with _skipped_when_down("NCBI BioC"):
            answer = await client._make_request(
                f"https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{OPEN_ARTICLE['pmcid']}/unicode"
            )
        collections = answer if isinstance(answer, list) else [answer]
        captions = [figure.caption_text for row in collections for figure in client._parse_bioc_figures(row)]
    assert any(captions)


async def _links(source: str, **ids: str) -> list[Any]:
    from pubmed_search.infrastructure.sources.fulltext_download import FulltextDownloader

    calls = FulltextDownloader()._build_link_source_calls(ids.get("pmid"), ids.get("pmcid"), ids.get("doi"))
    return _answered(await execute_source_adapter_call(next(call for call in calls if call.source == source)))


@pytest.mark.parametrize(
    ("source", "ids"),
    [
        ("pubmed_linkout", {"pmid": ARTICLE["pmid"]}),
        ("doaj", {"doi": OPEN_ARTICLE["doi"]}),
        ("zenodo", {"doi": "10.5281/zenodo.7016255"}),
        ("unpaywall", {"doi": OPEN_ARTICLE["doi"]}),
    ],
)
async def test_link_sources_answer_in_the_known_format(source: str, ids: dict[str, str]) -> None:
    from pubmed_search.infrastructure.sources.contact import is_configured_contact

    if source == "unpaywall" and not is_configured_contact(
        os.environ.get("UNPAYWALL_EMAIL") or os.environ.get("NCBI_EMAIL")
    ):
        pytest.skip("Unpaywall answers only a client with a contact address: set UNPAYWALL_EMAIL or NCBI_EMAIL")
    links = await _links(source, **ids)
    assert links and all(link.url.startswith("http") for link in links)


async def test_crossref_describes_a_registered_work() -> None:
    from pubmed_search.infrastructure.sources.crossref import CrossRefClient

    async with CrossRefClient() as client:
        with _skipped_when_down("Crossref"):
            work = await client.get_work(ARTICLE["doi"])
    assert work and work["DOI"].lower() == ARTICLE["doi"]
    assert work["title"][0].startswith("Safety and Efficacy of the BNT162b2")
    assert work["author"][0]["family"] == "Polack" and work["container-title"] and work["issued"]["date-parts"]


async def test_semantic_scholar_lists_its_dataset_releases() -> None:
    from pubmed_search.infrastructure.sources.semantic_scholar_datasets import SemanticScholarDatasetsClient

    async with SemanticScholarDatasetsClient() as client:
        with _skipped_when_down("Semantic Scholar Datasets"):
            releases = await client.list_releases()
    assert releases and all(re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", release) for release in releases)


async def test_arxiv_finds_preprints() -> None:
    from pubmed_search.infrastructure.sources.preprints import ArXivClient

    async with ArXivClient() as client:
        with _skipped_when_down("arXiv"):
            paper = await client.get_by_id("1706.03762")
    assert paper and paper.title == "Attention Is All You Need"
    assert paper.authors and paper.published and paper.pdf_url


async def test_preprint_servers_serve_a_pdf() -> None:
    from pubmed_search.application.fulltext.coverage import LINK_NOT_OPENED
    from pubmed_search.infrastructure.sources.fulltext_download import FulltextDownloader

    link = (await _links("preprints", doi="10.1101/2020.03.24.004655"))[0]
    downloader = FulltextDownloader()
    result = await downloader._fetch_phase.download_with_retry(link.url, link.source)
    await downloader.close()
    status = re.search(r"HTTP ([0-9]{3})", str(result.error))
    # openRxiv shows many programs a browser check. An address that is gone or no PDF is a change.
    refused = status and (status[1] in {"401", "403", "429"} or status[1] >= "500")
    no_answer = result.error == LINK_NOT_OPENED or re.search(r"timeout|PDF download failed", str(result.error))
    if refused or no_answer:
        pytest.skip(f"bioRxiv is unavailable: {result.error}")
    assert result.is_pdf, result.error


async def test_doi_org_leads_to_the_publisher() -> None:
    import httpx

    from pubmed_search.shared.article_identity import doi_resolver_url

    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        with _skipped_when_down("doi.org"):
            response = await client.get(doi_resolver_url(OPEN_ARTICLE["doi"]))
            if response.status_code >= 500 or response.status_code == 429:
                response.raise_for_status()
    assert response.is_redirect and httpx.URL(response.headers["location"]).host.endswith("plos.org")


async def test_openi_finds_images() -> None:
    """Under maintenance Open-i sends a web page with HTTP 200, which is an outage and no changed format."""
    from pubmed_search.application.image_search.source_adapters import OpenIImageSourceAdapter
    from pubmed_search.infrastructure.sources.openi import OpenIClient

    async with OpenIClient(timeout=30) as client:
        adapter = OpenIImageSourceAdapter(client_factory=lambda: client)
        options: Any = dict.fromkeys(
            (
                "image_type",
                "sort_by",
                "article_type",
                "specialty",
                "license_type",
                "subset",
                "search_fields",
                "hmp_type",
            )
        )
        with _skipped_when_down("Open-i"):
            result = await adapter.search(query="pneumonia", collection="cxr", limit=3, video_only=False, **options)
    images = _answered(result)
    assert images and all(image.image_url.startswith("https://openi.nlm.nih.gov/") for image in images)
    assert any(image.caption for image in images)


async def test_trial_registry_describes_a_trial() -> None:
    from pubmed_search.infrastructure.sources.clinical_trials import ClinicalTrialsClient

    async with ClinicalTrialsClient() as client:
        with _skipped_when_down("ClinicalTrials.gov"):
            rows = await client.registered_studies(["NCT04368728"])
    assert [row["nct"] for row in rows] == ["NCT04368728"]
    assert rows[0]["title"] and rows[0]["status"]


async def test_ncbi_describes_genes_compounds_and_variants() -> None:
    from pubmed_search.infrastructure.sources.ncbi_extended import NCBIExtendedClient

    async with NCBIExtendedClient(email=os.environ.get("NCBI_EMAIL")) as client:
        with _skipped_when_down("NCBI Gene, PubChem and ClinVar"):
            gene = await client.get_gene("672")
            compound = await client.get_compound("4943")
            variants = await client.search_clinvar("BRCA1", limit=2)
    assert gene and gene["symbol"] == "BRCA1"
    assert compound and "propofol" in str(compound).lower()
    assert variants and all(row["title"] for row in variants)


async def test_pubtator_recognises_a_concept() -> None:
    from pubmed_search.infrastructure.pubtator.client import PubTatorClient

    client = PubTatorClient()
    try:
        with _skipped_when_down("PubTator3"):
            found = await client.find_entity("propofol", concept="chemical", limit=3)
            gone = client._entity_autocomplete_disabled
    finally:
        await client.close()
    assert not gone, "The concept search of PubTator3 answered 404: it has moved"
    assert found and found[0].entity_id == "@CHEMICAL_Propofol"
