"""Edge contracts for deterministic article identity keys."""

from __future__ import annotations

from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.shared.article_identity import (
    canonical_article_key,
    normalize_article_doi,
    normalize_article_title,
)


def test_provider_identifier_precedes_title_fallback() -> None:
    article = UnifiedArticle(
        title="",
        primary_source="openalex",
        openalex_id="https://openalex.org/W12345",
    )

    assert canonical_article_key(article) == "openalex:W12345"


def test_titleless_fallback_is_stable_and_uses_available_metadata() -> None:
    first = UnifiedArticle(
        title="",
        primary_source="core",
        journal="Example Journal",
        year=2024,
        abstract="First record",
    )
    equivalent = UnifiedArticle(
        title="",
        primary_source="core",
        journal="Example Journal",
        year=2024,
        abstract="First record",
    )
    different = UnifiedArticle(
        title="",
        primary_source="core",
        journal="Example Journal",
        year=2024,
        abstract="Second record",
    )

    assert canonical_article_key(first) == canonical_article_key(equivalent)
    assert canonical_article_key(first).startswith("fallback:")
    assert canonical_article_key(first) != canonical_article_key(different)


def test_doi_normalization_drops_resolver_prefixes_and_case() -> None:
    assert normalize_article_doi("10.1000/test") == "10.1000/test"
    assert normalize_article_doi("https://doi.org/10.1000/test") == "10.1000/test"
    assert normalize_article_doi("http://doi.org/10.1000/TEST") == "10.1000/test"
    assert normalize_article_doi("doi:10.1000/test") == "10.1000/test"
    assert normalize_article_doi("  10.1000/test  ") == "10.1000/test"


def test_title_normalization_ignores_case_punctuation_and_spacing() -> None:
    assert normalize_article_title("Hello World") == "hello world"
    assert normalize_article_title("Hello, World!") == "hello world"
    assert normalize_article_title("  Multiple   Spaces  ") == "multiple spaces"
    assert normalize_article_title("") == ""
    assert normalize_article_title(None) == ""
