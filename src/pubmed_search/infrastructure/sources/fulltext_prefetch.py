"""One cheap attempt at an article's XML, at the source that get_fulltext asks first."""

from __future__ import annotations

from pubmed_search.application.fulltext.cache import MAX_XML_CACHE_ITEM_BYTES

from .contact import get_source_contact_email
from .europe_pmc import EuropePMCClient
from .pmc_oa_storage import PMCOpenAccessClient
from .runtime import get_source_runtime


class PrefetchFilesClient(PMCOpenAccessClient):
    """One attempt, small response cap; never discover links or download PDFs."""

    _MAX_RETRIES = 0

    def __init__(self) -> None:
        super().__init__(timeout=10)
        self._max_response_bytes = MAX_XML_CACHE_ITEM_BYTES


class PrefetchEuropePMCClient(EuropePMCClient):
    """The same for Europe PMC, asked where NCBI is switched off for full text."""

    _MAX_RETRIES = 0

    def __init__(self) -> None:
        super().__init__(email=get_source_contact_email(), timeout=10)
        self._max_response_bytes = MAX_XML_CACHE_ITEM_BYTES


async def prefetch_pmc_files_xml(pmcid: str) -> str | None:
    """XML of PMC's open-access files, within the pace and cooldown of every other read of them."""
    client = get_source_runtime().get_or_create_client(("pmc_open_access_prefetch",), PrefetchFilesClient)
    return await client.get_article_xml(pmcid)


async def prefetch_europe_pmc_xml(pmcid: str) -> str | None:
    """XML of Europe PMC, within the pace and cooldown of every other read of its article files."""
    client = get_source_runtime().get_or_create_client(("europe_pmc_prefetch",), PrefetchEuropePMCClient)
    return await client.get_fulltext_xml(pmcid)
