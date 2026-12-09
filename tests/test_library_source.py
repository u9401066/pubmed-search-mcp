"""The tenant library is a unified_search source like any provider.

Text registered with ``register_fulltext`` is searched through the same broker
as PubMed: the same routing, PMID/DOI merge and fusion apply, and nothing is
searched unless the caller asks for ``library``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

from pubmed_search.application.fulltext.supplied import (
    SuppliedFulltextProvenance,
    SuppliedFulltextRecord,
    SuppliedFulltextStore,
)
from pubmed_search.application.search.library_search import (
    LIBRARY_SOURCE,
    library_article,
    library_runner,
    library_terms,
    search_library,
)
from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
from pubmed_search.domain.entities.article import SourceMetadata, UnifiedArticle
from pubmed_search.infrastructure.sources.registry import get_source_registry
from pubmed_search.infrastructure.sources.unified_broker import UnifiedSourceBroker, build_default_search_functions
from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
from pubmed_search.shared.source_contracts import SourceAdapterResult

if TYPE_CHECKING:
    from pathlib import Path


def _rid(digit: str) -> str:
    return "sft-" + digit * 32


def _record(
    record_id: str,
    *,
    title: str,
    abstract: str = "",
    body: str = "",
    pmid: str | None = None,
    registered_at: str = "2026-12-01T00:00:00Z",
) -> SuppliedFulltextRecord:
    return SuppliedFulltextRecord(
        record_id=record_id,
        origin="user_supplied",
        identifiers={"pmid": pmid} if pmid else {},
        provenance=SuppliedFulltextProvenance.create(
            retrieval_method="user_upload", retrieved_at=registered_at, source_file="paper.pdf"
        ),
        content_format="markdown",
        sections=({"title": "Results", "content": body},) if body else (),
        registered_at=registered_at,
        content_sha256="0" * 64,
        title=title,
        abstract=abstract,
    )


def test_query_terms_drop_operators_and_field_tags() -> None:
    assert library_terms('remimazolam[tiab] AND ("delirium" OR sedation) NOT a') == [
        "remimazolam",
        "delirium",
        "sedation",
    ]


def test_every_term_must_match_and_title_ranks_above_body() -> None:
    records = [
        _record(_rid("1"), title="Sedation outcomes", body="remimazolam lowered delirium"),
        _record(_rid("2"), title="Remimazolam and delirium", abstract="A trial."),
        _record(_rid("3"), title="Remimazolam pharmacology"),
    ]

    result = search_library(records, "remimazolam delirium", limit=10)

    assert [article.sources[0].raw_data["record_id"] for article in result.items] == [_rid("2"), _rid("1")]
    assert result.total_count == 2
    assert all(article.primary_source == LIBRARY_SOURCE for article in result.items)
    assert result.items[0].sources[0].raw_data["origin"] == "user_supplied"


def test_year_filter_is_disclosed_not_silently_applied() -> None:
    result = search_library([_record(_rid("c"), title="Remimazolam")], "remimazolam", limit=5, min_year=2020)

    assert len(result.items) == 1
    assert "year filter was not applied" in result.metadata["warnings"][0]


async def test_no_tenant_store_returns_an_explained_empty_result() -> None:
    result = await library_runner(lambda: None)("remimazolam", 10, None, None, {})

    assert result.items == []
    assert "No tenant library" in result.metadata["warnings"][0]


async def test_runner_reads_the_tenant_store(tmp_path: Path) -> None:
    store = SuppliedFulltextStore(tmp_path / "supplied")
    store.save(_record(_rid("a"), title="Remimazolam for bronchoscopy", pmid="111"))

    result = await library_runner(lambda: store)("remimazolam", 10, None, None, {})

    assert [article.pmid for article in result.items] == ["111"]


def test_library_is_selectable_but_never_auto_dispatched() -> None:
    registry = get_source_registry()

    assert LIBRARY_SOURCE in registry.list_unified_sources()
    assert registry.resolve_unified_sources("pubmed,library", auto_sources=["pubmed"]).sources == (
        "pubmed",
        LIBRARY_SOURCE,
    )
    assert LIBRARY_SOURCE not in registry.resolve_unified_sources("auto", auto_sources=["pubmed"]).sources


def test_tenant_runner_replaces_the_unbound_default_and_overrides_replace_both() -> None:
    tenant = library_runner(lambda: None)
    override = library_runner(lambda: None)

    assert LIBRARY_SOURCE in build_default_search_functions(AsyncMock())
    bound = UnifiedSourceBroker(AsyncMock(), internal_search_functions={LIBRARY_SOURCE: tenant})
    assert bound.build_search_functions()[LIBRARY_SOURCE] is tenant
    overridden = UnifiedSourceBroker(
        AsyncMock(),
        search_functions_override={LIBRARY_SOURCE: override},
        internal_search_functions={LIBRARY_SOURCE: tenant},
    )
    assert overridden.build_search_functions()[LIBRARY_SOURCE] is override


class _Analyzer:
    def analyze(self, query: str) -> AnalyzedQuery:
        return AnalyzedQuery(
            original_query=query,
            normalized_query=query,
            complexity=QueryComplexity.SIMPLE,
            intent=QueryIntent.EXPLORATION,
        )


class _NoEntities:
    async def resolve_entity(self, _text: str) -> None:
        return None


class _PubMed:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(
        self, query: str, limit: int, min_year: int | None, max_year: int | None, _options: dict[str, Any]
    ) -> SourceAdapterResult[UnifiedArticle]:
        self.calls += 1
        article = UnifiedArticle(
            title="Remimazolam for bronchoscopy",
            primary_source="pubmed",
            pmid="111",
            sources=[SourceMetadata(source="pubmed")],
        )
        return SourceAdapterResult(source="pubmed", operation="search", items=[article], total_count=1, status="ok")


async def _run(tmp_path: Path, sources: str, output_format: str) -> str:
    store = SuppliedFulltextStore(tmp_path / "supplied")
    store.save(_record(_rid("a"), title="Remimazolam for bronchoscopy", pmid="111", body="remimazolam outcomes"))
    store.save(_record(_rid("b"), title="Remimazolam in the ICU"))
    return await run_unified_search(
        searcher=AsyncMock(),
        query="remimazolam",
        sources=sources,
        output_format=output_format,
        options="shallow",
        analyzer_factory=_Analyzer,
        enhancer_factory=lambda: SemanticEnhancer(entity_resolver=_NoEntities()),
        search_functions={"pubmed": _PubMed(), LIBRARY_SOURCE: library_runner(lambda: store)},
    )


async def _search(tmp_path: Path, sources: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(await _run(tmp_path, sources, "json"))
    return payload


def _articles(payload: dict[str, Any]) -> list[dict[str, Any]]:
    articles: list[dict[str, Any]] = payload["articles"]
    return articles


async def test_library_result_merges_with_the_pubmed_record_by_pmid(tmp_path: Path) -> None:
    payload = await _search(tmp_path, "pubmed,library")
    articles = _articles(payload)

    merged = [article for article in articles if article.get("pmid") == "111"]
    assert len(merged) == 1
    assert merged[0]["source"] == "pubmed"
    assert set(merged[0]["sources"]) == {"pubmed", LIBRARY_SOURCE}
    assert merged[0]["registered_fulltext"] == {"record_id": _rid("a"), "origin": "user_supplied", "has_body": True}
    # The record PubMed does not know stays as a library-only result, and its
    # record id is the only handle that reads it back.
    library_only = [article for article in articles if article.get("title") == "Remimazolam in the ICU"]
    assert len(library_only) == 1
    assert library_only[0]["registered_fulltext"] == {
        "record_id": _rid("b"),
        "origin": "user_supplied",
        "has_body": False,
    }


async def test_markdown_names_the_registered_record_and_its_origin(tmp_path: Path) -> None:
    text = await _run(tmp_path, "pubmed,library", "markdown")

    assert f"**Registered full text**: `{_rid('b')}` (user\\_supplied, not provider-verified)" in text
    assert f"`{_rid('a')}`" in text


def test_registered_fulltext_survives_a_merge_into_the_provider_record() -> None:
    pubmed = UnifiedArticle(title="T", primary_source="pubmed", pmid="111", sources=[SourceMetadata(source="pubmed")])
    library = library_article(_record(_rid("c"), title="T", pmid="111", body="text"))

    pubmed.merge_from(library)

    assert pubmed.registered_fulltext is not None
    assert pubmed.to_dict()["registered_fulltext"] == {
        "record_id": _rid("c"),
        "origin": "user_supplied",
        "has_body": True,
    }
    assert "registered_fulltext" not in UnifiedArticle(title="T", primary_source="pubmed").to_dict()


async def test_library_is_not_searched_unless_requested(tmp_path: Path) -> None:
    payload = await _search(tmp_path, "pubmed")

    assert all(article.get("title") != "Remimazolam in the ICU" for article in _articles(payload))
