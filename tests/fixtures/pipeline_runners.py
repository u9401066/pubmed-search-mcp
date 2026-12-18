"""Source runners for pipeline tests.

A pipeline search step reaches a provider only through the canonical
unified_search runners. Tests keep the production PubMed runner and replace
the provider beneath it (a fake ``searcher`` with ``search_page``), or pass a
runner that returns prepared articles for any other source.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from pubmed_search.application.pipeline.executor import PipelineExecutor
from pubmed_search.infrastructure.sources.unified_broker import _search_pubmed_adapter
from pubmed_search.shared.source_contracts import SourceAdapterResult

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pubmed_search.application.pipeline.executor import SourceRunner
    from pubmed_search.domain.entities.article import UnifiedArticle


def pubmed_runner(searcher: Any) -> SourceRunner:
    """The production PubMed runner over a fake ``searcher``."""
    return partial(_search_pubmed_adapter, searcher)


def article_runner(source: str, articles: Iterable[UnifiedArticle], *, total: int | None = None) -> SourceRunner:
    """A runner that answers every query with ``articles``."""
    prepared = list(articles)

    async def run(
        query: str, limit: int, _min_year: int | None, _max_year: int | None, _filters: dict[str, Any]
    ) -> SourceAdapterResult[UnifiedArticle]:
        items = prepared[:limit]
        return SourceAdapterResult(
            source=source,
            operation="search",
            items=items,
            total_count=len(prepared) if total is None else total,
            status="ok" if items else "empty",
            metadata={"logical_query": query, "physical_query": query, "query_executed": True},
            provenance={"logical_query": query, "physical_query": query},
        )

    return run


def pipeline_executor(searcher: Any = None, **kwargs: Any) -> PipelineExecutor:
    """An executor whose PubMed search steps run the production runner over ``searcher``."""
    runners = dict(kwargs.pop("source_runners", None) or {})
    if searcher is not None:
        runners.setdefault("pubmed", pubmed_runner(searcher))
    return PipelineExecutor(searcher=searcher, source_runners=runners, **kwargs)


__all__ = ["article_runner", "pipeline_executor", "pubmed_runner"]
