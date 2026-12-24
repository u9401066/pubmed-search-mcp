"""iCite's citation counts on the article entity; ``application.records`` reads them."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import citation_count, metric_value

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pubmed_search.domain.entities.article import UnifiedArticle

ICITE_SOURCE = "icite"


def apply_icite_metrics(article: UnifiedArticle, row: Mapping[str, Any]) -> bool:
    """Use iCite's count for a PubMed record, replacing another provider's."""
    from pubmed_search.domain.entities.article import CitationMetrics

    count = citation_count(row)
    if count is None:
        return False
    metrics = article.citation_metrics or CitationMetrics()
    metrics.citation_count = count
    metrics.count_source = ICITE_SOURCE
    metrics.relative_citation_ratio = metric_value(row, "relative_citation_ratio")
    metrics.nih_percentile = metric_value(row, "nih_percentile")
    article.citation_metrics = metrics
    return True


__all__ = ["ICITE_SOURCE", "apply_icite_metrics"]
