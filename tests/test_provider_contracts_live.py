"""Live contracts: what providers send today still maps to correct articles.

Offline tests pin the payload a provider sent when they were written, so they
stay green when the provider changes its format. These tests ask the real
services and check the values the rest of the server relies on. They run weekly
(`.github/workflows/provider-contracts.yml`) and with:

    PUBMED_RUN_LIVE_TESTS=1 uv run pytest -q -m integration tests/test_provider_contracts_live.py

A provider that is down, rate limited or needs a key is skipped with its reason.
Anything else fails: a refused request, a payload the client rejects, or an
exception while mapping it.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.search.result_aggregator import ResultAggregator
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.sources.unified_broker import UnifiedSourceBroker
from pubmed_search.shared.async_utils import RetryableOperationError

if TYPE_CHECKING:
    from pubmed_search.domain.entities.article import UnifiedArticle
    from pubmed_search.shared.source_contracts import SourceAdapterError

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
