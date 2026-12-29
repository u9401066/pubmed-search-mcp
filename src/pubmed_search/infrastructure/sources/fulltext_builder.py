"""Wire the fulltext service to its source clients, the same way for every caller.

``get_fulltext`` and the shell command read an article through the same
sources and policies. What differs is passed in: the caches of a tenant's
session, text a user registered, and which access routes this caller may use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext import FulltextService
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.infrastructure.sources.runtime import get_source_runtime

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from pubmed_search.application.fulltext.cache import XMLFetcher
    from pubmed_search.application.fulltext.plan import FulltextAccessContext
    from pubmed_search.application.fulltext.service import SuppliedFulltextLookup
    from pubmed_search.shared.settings import AppSettings


async def _registered_doi(doi: str) -> dict[str, Any] | None:
    """What Crossref says the DOI is of; None when it does not know the DOI."""
    from pubmed_search.infrastructure.sources import get_crossref_client

    client = get_crossref_client()
    work = await client.get_work(doi)
    if work is None:
        return None
    titles = work.get("title")
    return {
        "title": " ".join(map(str, titles[:1])) if isinstance(titles, list) else "",
        "volume": work.get("volume"),
        "pages": work.get("page"),
        "year": client.extract_publication_date(work)[0],
        "type": work.get("type"),
        "authors": [author.get("family") or author.get("name") or "" for author in work.get("author") or ()],
    }


def build_fulltext_service(
    settings: AppSettings,
    *,
    europe_pmc_client: Any,
    unpaywall_client_factory: Callable[[], Any],
    core_client_factory: Callable[[], Any],
    include_figures: bool = False,
    caches: Mapping[str, Callable[[XMLFetcher], XMLFetcher]] | None = None,
    cached_structured_sources: Callable[[str], frozenset[str]] | None = None,
    supplied_fulltext_lookup: SuppliedFulltextLookup | None = None,
    access_context: Callable[[bool], FulltextAccessContext] | None = None,
    hedge_seconds: float = DEFAULT_STRUCTURED_HEDGE_SECONDS,
    record_reader: Callable[[str], Awaitable[Mapping[str, Any] | None]] | None = None,
) -> FulltextService:
    """Compose the service inside a bound source runtime.

    Args:
        settings: Which optional sources the operator enabled.
        europe_pmc_client: The client that also parses the structured XML.
        unpaywall_client_factory: Returns the Unpaywall client.
        core_client_factory: Returns the CORE client.
        include_figures: Whether figures are read too.
        caches: Per structured source, a wrapper that serves its fetches from a cache.
        cached_structured_sources: Tells which sources those caches can answer for.
        supplied_fulltext_lookup: Finds text a user registered.
        access_context: Describes the access routes, given whether PMC article pages may be read.
        hedge_seconds: How long the preferred source may take before the next one is asked too.
        record_reader: Gives PubMed's record of a PMID: its DOI, and the abstract of an article without readable text.
    """
    from pubmed_search.infrastructure.sources.figure_client import get_figure_client
    from pubmed_search.infrastructure.sources.fulltext_download import FulltextDownloader
    from pubmed_search.infrastructure.sources.institutional_fulltext import InstitutionalFulltextClient
    from pubmed_search.infrastructure.sources.ncbi_pmc import get_ncbi_pmc_client
    from pubmed_search.infrastructure.sources.pmc_html import get_pmc_article_page_client
    from pubmed_search.infrastructure.sources.pmc_oa_storage import get_pmc_open_access_client

    def cached(source: str, fetch: XMLFetcher) -> XMLFetcher:
        return caches[source](fetch) if caches else fetch

    # Structured sources run as concurrent child tasks that see a copy of this context: resolve the
    # context-local runtime and the clients here so every task shares them.
    get_source_runtime()
    # One switch for both of NCBI's copies: without it only Europe PMC's is read.
    ncbi_pmc_factory = get_ncbi_pmc_client if settings.fulltext_ncbi_pmc_fallback else None
    pmc_files_factory = get_pmc_open_access_client if settings.fulltext_ncbi_pmc_fallback else None
    return FulltextService(
        europe_pmc_client_factory=lambda: europe_pmc_client,
        unpaywall_client_factory=unpaywall_client_factory,
        core_client_factory=core_client_factory,
        downloader_factory=FulltextDownloader,
        figure_client_factory=get_figure_client if include_figures else None,
        institutional_client_factory=InstitutionalFulltextClient if settings.institutional_direct_fetch else None,
        structured_xml_fetcher=cached("europe_pmc", europe_pmc_client.get_fulltext_xml),
        ncbi_pmc_client_factory=ncbi_pmc_factory,
        ncbi_xml_fetcher=cached("ncbi_pmc", ncbi_pmc_factory().get_article_xml) if ncbi_pmc_factory else None,
        pmc_files_client_factory=pmc_files_factory,
        pmc_files_xml_fetcher=(
            cached("pmc_open_access", pmc_files_factory().get_article_xml) if pmc_files_factory else None
        ),
        cached_structured_sources=cached_structured_sources,
        article_page_fetcher=(
            cached("pmc_html", get_pmc_article_page_client().fetch_article_document)
            if settings.fulltext_pmc_html
            else None
        ),
        supplied_fulltext_lookup=supplied_fulltext_lookup,
        access_context=access_context(settings.fulltext_pmc_html) if access_context else None,
        deadline_seconds=settings.fulltext_deadline_seconds,
        structured_hedge_seconds=hedge_seconds,
        record_reader=record_reader,
        file_addresses=lambda pmcid, images, others, on_page: get_figure_client().image_urls(
            pmcid, images, others=others, on_page=on_page
        ),
        registered_doi=_registered_doi,
    )


__all__ = ["build_fulltext_service"]
