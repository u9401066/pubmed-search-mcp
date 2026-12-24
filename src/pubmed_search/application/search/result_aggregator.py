"""
ResultAggregator - Multi-Source Result Merging and Ranking

This module provides intelligent result aggregation from multiple academic sources:
1. Deduplication (DOI > PMID > Title fuzzy match) using Union-Find for O(n) complexity
2. Multi-dimensional ranking (relevance, quality, recency, impact, source_trust)
3. Score normalization and weighting

Architecture Decision:
    ResultAggregator operates on UnifiedArticle objects.
    It does NOT make API calls - purely processes existing results.

    Ranking uses a weighted multi-dimensional scoring system that can be
    customized for different use cases (systematic review vs quick lookup).

Example:
    >>> from pubmed_search.domain.entities import UnifiedArticle
    >>> from pubmed_search.application.search import ResultAggregator, RankingConfig
    >>>
    >>> aggregator = ResultAggregator()
    >>> articles = aggregator.aggregate([
    ...     article_from_pubmed,
    ...     article_from_crossref,
    ...     article_from_openalex,
    ... ])
    >>>
    >>> # With custom ranking
    >>> config = RankingConfig(impact_weight=0.4, recency_weight=0.3)
    >>> ranked = aggregator.rank(articles, config)
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, cast

from pubmed_search.domain.services.study_design import FAMILY_PROTOCOL, classify_study_design
from pubmed_search.shared.article_identity import (
    canonical_article_key,
    normalize_article_doi,
    normalize_article_identifier,
    normalize_article_title,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pubmed_search.domain.entities.article import UnifiedArticle

# Lazy imports for ranking algorithms (avoid circular)
_ranking_algorithms: Any | None = None


def _get_ranking_algorithms() -> Any:
    """Lazy import ranking_algorithms module."""
    global _ranking_algorithms
    if _ranking_algorithms is None:
        from pubmed_search.application.search import ranking_algorithms as _ra

        _ranking_algorithms = _ra
    return _ranking_algorithms


def _article_key(article: UnifiedArticle) -> str:
    """Get a stable ranking key for an article."""
    return canonical_article_key(article)


# =============================================================================
# Constants
# =============================================================================

# Article type quality weights (higher = better quality evidence)
ARTICLE_TYPE_WEIGHTS: dict[str, float] = {
    "meta-analysis": 0.30,
    "systematic-review": 0.25,
    "randomized-controlled-trial": 0.20,
    "clinical-trial": 0.15,
    "review": 0.10,
    "journal-article": 0.05,
    "preprint": 0.02,
    "other": 0.0,
    "unknown": 0.0,
}

# Default source trust levels
DEFAULT_SOURCE_TRUST: dict[str, float] = {
    "pubmed": 1.0,
    "crossref": 0.9,
    "openalex": 0.85,
    "semantic_scholar": 0.85,
    "europe_pmc": 0.9,
    "core": 0.7,
    "arxiv": 0.6,
    "medrxiv": 0.65,
    "biorxiv": 0.65,
}


# =============================================================================
# Enums
# =============================================================================


class RankingDimension(Enum):
    """
    Ranking dimensions for multi-dimensional scoring.

    Each dimension contributes to the final ranking score.
    Weights can be customized via RankingConfig.
    """

    RELEVANCE = "relevance"  # How well does it match the query?
    QUALITY = "quality"  # Publication quality indicators
    RECENCY = "recency"  # How recent is the publication?
    IMPACT = "impact"  # Citation metrics, field influence
    SOURCE_TRUST = "source_trust"  # Trust level of data source
    ENTITY_MATCH = "entity_match"  # Phase 3: PubTator3 entity matching


class DeduplicationStrategy(Enum):
    """
    Strategy for handling duplicate articles.

    STRICT: Only DOI/PMID exact matches are considered duplicates
    MODERATE: DOI/PMID + normalized title match
    AGGRESSIVE: Include fuzzy title matching (shorter title threshold)
    """

    STRICT = "strict"
    MODERATE = "moderate"
    AGGRESSIVE = "aggressive"


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class RankingConfig:
    """
    Configuration for result ranking.

    Weights must sum to 1.0 (will be normalized if not).

    Presets:
    - DEFAULT: Balanced weights
    - IMPACT_FOCUSED: Orders by citation count alone
    - RECENCY_FOCUSED: Emphasizes recent publications
    - QUALITY_FOCUSED: Emphasizes publication quality
    - ENTITY_FOCUSED: Emphasizes PubTator3 entity matching (Phase 3)
    """

    # Dimension weights (should sum to 1.0)
    relevance_weight: float = 0.25
    quality_weight: float = 0.20
    recency_weight: float = 0.15
    impact_weight: float = 0.20
    source_trust_weight: float = 0.10
    entity_match_weight: float = 0.10  # Phase 3: PubTator3 entity match

    # Order by citation count; the weighted ranking only breaks ties.
    by_citations: bool = False

    # Deduplication settings
    dedup_strategy: DeduplicationStrategy = DeduplicationStrategy.MODERATE

    # Recency settings
    recency_half_life_years: float = 5.0  # Score halves every N years

    # Quality indicators (optional custom weights)
    quality_journal_weights: dict[str, float] = field(default_factory=dict)
    quality_article_type_weights: dict[str, float] = field(default_factory=dict)

    # Source trust levels (0-1)
    source_trust_levels: dict[str, float] = field(default_factory=DEFAULT_SOURCE_TRUST.copy)

    # Minimum score to include in results
    min_score: float = 0.0

    # Maximum results to return
    max_results: int | None = None

    # Title match minimum length (for deduplication)
    title_min_length: int = 20

    # Phase 3: Entity context for entity_match scoring
    matched_entities: list[str] = field(default_factory=list)

    # === v0.4.2: Advanced ranking algorithms ===
    use_bm25: bool = True  # Use BM25 for relevance (replaces term overlap)
    use_rrf: bool = True  # Use Reciprocal Rank Fusion for score combination
    use_mmr: bool = False  # Use MMR for diversity (opt-in)
    mmr_lambda: float = 0.7  # MMR relevance/diversity balance (1.0=pure relevance)

    @classmethod
    def default(cls) -> RankingConfig:
        """Get default balanced configuration."""
        return cls()

    @classmethod
    def impact_focused(cls) -> RankingConfig:
        """Order by citation count, most cited first and unknown counts last."""
        return cls(by_citations=True)

    @classmethod
    def recency_focused(cls) -> RankingConfig:
        """Get recency-focused configuration (emphasizes recent publications)."""
        return cls(
            relevance_weight=0.20,
            quality_weight=0.10,
            recency_weight=0.40,
            impact_weight=0.10,
            source_trust_weight=0.10,
            entity_match_weight=0.10,
            recency_half_life_years=3.0,
        )

    @classmethod
    def quality_focused(cls) -> RankingConfig:
        """Get quality-focused configuration (emphasizes journal quality)."""
        return cls(
            relevance_weight=0.20,
            quality_weight=0.35,
            recency_weight=0.10,
            impact_weight=0.15,
            source_trust_weight=0.10,
            entity_match_weight=0.10,
        )

    @classmethod
    def entity_focused(cls) -> RankingConfig:
        """Get entity-focused configuration (emphasizes PubTator3 entity matching)."""
        return cls(
            relevance_weight=0.20,
            quality_weight=0.15,
            recency_weight=0.10,
            impact_weight=0.15,
            source_trust_weight=0.10,
            entity_match_weight=0.30,
        )

    def normalized_weights(self) -> dict[str, float]:
        """Get normalized weights that sum to 1.0."""
        weights = {
            "relevance": self.relevance_weight,
            "quality": self.quality_weight,
            "recency": self.recency_weight,
            "impact": self.impact_weight,
            "source_trust": self.source_trust_weight,
            "entity_match": self.entity_match_weight,
        }
        if any(not math.isfinite(weight) or weight < 0 for weight in weights.values()):
            raise ValueError("Ranking weights must be finite and non-negative")
        total = sum(weights.values()) or 1.0
        return {dimension: weight / total for dimension, weight in weights.items()}

    def get_article_type_weight(self, article_type: str) -> float:
        """Get weight for article type, using custom or default."""
        if self.quality_article_type_weights:
            return self.quality_article_type_weights.get(article_type, 0.0)
        return ARTICLE_TYPE_WEIGHTS.get(article_type, 0.0)


def most_cited_first(articles: Iterable[UnifiedArticle]) -> list[UnifiedArticle]:
    """Order by known citation count; records without one keep their order at the end."""

    def count(article: UnifiedArticle) -> int:
        metrics = getattr(article, "citation_metrics", None)
        value = getattr(metrics, "citation_count", None)
        return value if isinstance(value, int) else -1

    return sorted(articles, key=count, reverse=True)


def _is_protocol(article: UnifiedArticle) -> bool:
    """Whether the record is indexed as a protocol or titled as one."""
    # PubMed indexes some protocols as the trial they announce; the title still says so.
    designs = classify_study_design(article.publication_types), classify_study_design(title=article.title)
    return any(design.family == FAMILY_PROTOCOL for design in designs)


def _studies_before_protocols(articles: list[UnifiedArticle], query: str | None) -> list[UnifiedArticle]:
    """Put study protocols, which report no results, after completed studies."""
    if query and "protocol" in query.casefold():
        return articles
    return sorted(articles, key=_is_protocol)


@dataclass
class AggregationStats:
    """Statistics from aggregation process."""

    total_input: int = 0
    unique_articles: int = 0
    duplicates_removed: int = 0
    merged_records: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    dedup_by_doi: int = 0
    dedup_by_pmid: int = 0
    dedup_by_identifier: int = 0
    dedup_by_title: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "total_input": self.total_input,
            "unique_articles": self.unique_articles,
            "duplicates_removed": self.duplicates_removed,
            "merged_records": self.merged_records,
            "by_source": self.by_source,
            "dedup_by_doi": self.dedup_by_doi,
            "dedup_by_pmid": self.dedup_by_pmid,
            "dedup_by_identifier": self.dedup_by_identifier,
            "dedup_by_title": self.dedup_by_title,
        }


# =============================================================================
# Union-Find for O(n) Deduplication
# =============================================================================


class UnionFind:
    """
    Union-Find (Disjoint Set Union) data structure for efficient deduplication.

    Time Complexity:
    - find: O(α(n)) ≈ O(1) amortized (inverse Ackermann)
    - union: O(α(n)) ≈ O(1) amortized

    This replaces the O(n²) nested loop in the original implementation.
    """

    def __init__(self, n: int):
        """Initialize with n elements (0 to n-1)."""
        self.parent = list(range(n))
        self.rank = [0] * n
        self.size = [1] * n

    def find(self, x: int) -> int:
        """Find root with path compression."""
        if self.parent[x] != x:
            self.parent[x] = self.find(self.parent[x])
        return self.parent[x]

    def union(self, x: int, y: int) -> bool:
        """
        Union by rank. Returns True if x and y were in different sets.
        """
        px, py = self.find(x), self.find(y)
        if px == py:
            return False

        # Union by rank
        if self.rank[px] < self.rank[py]:
            px, py = py, px
        self.parent[py] = px
        self.size[px] += self.size[py]

        if self.rank[px] == self.rank[py]:
            self.rank[px] += 1

        return True

    def get_groups(self) -> dict[int, list[int]]:
        """Get all groups as {root: [members]}."""
        groups: dict[int, list[int]] = {}
        for i in range(len(self.parent)):
            root = self.find(i)
            if root not in groups:
                groups[root] = []
            groups[root].append(i)
        return groups

    def add(self) -> int:
        """Append one singleton element and return its index."""
        index = len(self.parent)
        self.parent.append(index)
        self.rank.append(0)
        self.size.append(1)
        return index


_PROVIDER_IDENTIFIER_FIELDS: tuple[tuple[str, str], ...] = (
    ("pmc", "pmc"),
    ("openalex_id", "openalex"),
    ("s2_id", "s2"),
    ("core_id", "core"),
    ("arxiv_id", "arxiv"),
)


def _article_identity(article: UnifiedArticle) -> dict[str, str]:
    """Normalized strong identifiers of one record, keyed by identifier kind."""
    return {
        kind: value
        for kind, value in (
            ("doi", normalize_article_doi(article.doi)),
            ("pmid", str(article.pmid or "").strip()),
            *(
                (kind, normalize_article_identifier(kind, getattr(article, attr, None)))
                for attr, kind in _PROVIDER_IDENTIFIER_FIELDS
            ),
        )
        if value
    }


class ArticleIdentityIndex:
    """Incremental record-identity grouping shared by aggregation and deep-search fill.

    Records are added in order. Each one is united with the earliest record
    that registered one of its keys -- DOI, PMID, provider identifiers, and,
    only for a record without any identifier, its normalized title of at
    least ``title_min_length`` characters -- unless the two groups carry
    different DOIs or PMIDs, or share neither and differ in a provider
    identifier. ``ResultAggregator``
    deduplicates through this index, so a caller counting with it (the
    precision-first ``DeepFillTracker``) sees exactly the unique records the
    aggregator will keep.
    """

    def __init__(
        self,
        strategy: DeduplicationStrategy = DeduplicationStrategy.MODERATE,
        *,
        title_min_length: int = 20,
    ) -> None:
        self._uf = UnionFind(0)
        self._identities: list[dict[str, str]] = []
        self._first_index: dict[tuple[str, str], int] = {}
        self._use_title = strategy in (DeduplicationStrategy.MODERATE, DeduplicationStrategy.AGGRESSIVE)
        self._title_min_length = 15 if strategy == DeduplicationStrategy.AGGRESSIVE else title_min_length

    def __len__(self) -> int:
        return len(self._identities)

    def _keys(self, article: UnifiedArticle, identity: dict[str, str]) -> list[tuple[str, tuple[str, str]]]:
        """(merge reason, index key) pairs in the order the aggregator applies them."""
        keys: list[tuple[str, tuple[str, str]]] = [
            (kind, (kind, identity[kind])) for kind in ("doi", "pmid") if kind in identity
        ]
        keys.extend(
            ("identifier", (kind, identity[kind])) for _attr, kind in _PROVIDER_IDENTIFIER_FIELDS if kind in identity
        )
        if self._use_title and article.title and not identity:
            title = normalize_article_title(article.title)
            if len(title) >= self._title_min_length:
                keys.append(("title", ("title", title)))
        return keys

    @staticmethod
    def _compatible(left: dict[str, str], right: dict[str, str]) -> bool:
        differing = {key for key, value in right.items() if key in left and left[key] != value}
        if differing & {"doi", "pmid"}:
            return False
        # Sources assign their own work ids and sometimes hold one article twice,
        # so those ids do not separate records that share a DOI or PMID.
        return not differing or any(left.get(key) == right.get(key) is not None for key in ("doi", "pmid"))

    def add(self, article: UnifiedArticle) -> list[str]:
        """Index ``article``; return the reason (doi/pmid/identifier/title) of each merge it caused."""
        index = self._uf.add()
        identity = _article_identity(article)
        self._identities.append(identity)
        reasons: list[str] = []
        for reason, key in self._keys(article, identity):
            first = self._first_index.get(key)
            if first is None:
                self._first_index[key] = index
            elif self._union(index, first):
                reasons.append(reason)
        return reasons

    def _union(self, left: int, right: int) -> bool:
        left_root, right_root = self._uf.find(left), self._uf.find(right)
        if left_root == right_root:
            return False
        left_ids, right_ids = self._identities[left_root], self._identities[right_root]
        if not self._compatible(left_ids, right_ids):
            return False
        self._uf.union(left_root, right_root)
        self._identities[self._uf.find(left_root)] = {**left_ids, **right_ids}
        return True

    def identity_of(self, index: int) -> dict[str, str]:
        """Merged identifiers of the group containing record ``index``."""
        return self._identities[self._uf.find(index)]

    def groups(self) -> dict[int, list[int]]:
        """Groups of record indexes in first-member order, as ``{root: [members]}``."""
        return self._uf.get_groups()


# =============================================================================
# ResultAggregator
# =============================================================================


class ResultAggregator:
    """
    Aggregates and ranks results from multiple sources.

    Responsibilities:
    1. Deduplicate articles across sources (O(n) with Union-Find)
    2. Merge data from same article in different sources
    3. Calculate multi-dimensional ranking scores
    4. Sort and filter results

    Usage:
        aggregator = ResultAggregator()

        # Aggregate from multiple sources
        articles, stats = aggregator.aggregate([
            pubmed_results,
            crossref_results,
            openalex_results,
        ])

        # Rank with custom config
        config = RankingConfig.impact_focused()
        ranked = aggregator.rank(articles, config)
    """

    def __init__(self, config: RankingConfig | None = None):
        """
        Initialize ResultAggregator.

        Args:
            config: Default ranking configuration (can be overridden per call)
        """
        self._config = config or RankingConfig.default()

    def aggregate(
        self,
        article_lists: list[list[UnifiedArticle]],
        dedup_strategy: DeduplicationStrategy | None = None,
        *,
        copy_merged_records: bool = False,
    ) -> tuple[list[UnifiedArticle], AggregationStats]:
        """
        Aggregate articles from multiple sources.

        Deduplicates and merges articles, preserving the best data from each source.
        Uses Union-Find algorithm for O(n) deduplication.

        Args:
            article_lists: List of article lists from different sources
            dedup_strategy: Override default deduplication strategy
            copy_merged_records: Merge duplicates into a deep copy of the
                primary record instead of the record itself, for callers whose
                input lists are shared (a pipeline step's upstream results).
                Unduplicated records are returned as they are.

        Returns:
            Tuple of (deduplicated articles, aggregation statistics)
        """
        strategy = dedup_strategy or self._config.dedup_strategy
        stats = AggregationStats()

        # Flatten input
        all_articles: list[UnifiedArticle] = []
        for articles in article_lists:
            all_articles.extend(articles)
            for article in articles:
                source = article.primary_source
                stats.by_source[source] = stats.by_source.get(source, 0) + 1

        stats.total_input = len(all_articles)

        if not all_articles:
            return [], stats

        # Deduplicate using Union-Find
        unique_articles = self._deduplicate_union_find(
            all_articles, strategy, stats, copy_merged_records=copy_merged_records
        )

        stats.unique_articles = len(unique_articles)
        stats.duplicates_removed = stats.total_input - stats.unique_articles

        return unique_articles, stats

    def rank(
        self,
        articles: list[UnifiedArticle],
        config: RankingConfig | None = None,
        query: str | None = None,
    ) -> list[UnifiedArticle]:
        """
        Rank articles using multi-dimensional scoring.

        v0.4.2 ranking pipeline:
        1. BM25 relevance scoring (replaces term-overlap if enabled)
        2. Calculate all dimension scores (quality, recency, impact, etc.)
        3. RRF fusion across dimensions (replaces weighted sum if enabled)
        4. MMR diversification (optional post-processing)

        Args:
            articles: Articles to rank
            config: Ranking configuration (uses default if not provided)
            query: Original query (used for relevance scoring)

        Returns:
            Sorted list of articles (highest score first)
        """
        config = config or self._config
        weights = config.normalized_weights()
        ra = _get_ranking_algorithms()

        if not articles:
            return []

        canonical_keys = [_article_key(article) for article in articles]
        has_key_collisions = len(set(canonical_keys)) != len(canonical_keys)
        ranking_keys = {
            id(article): f"row:{index}" if has_key_collisions else canonical_keys[index]
            for index, article in enumerate(articles)
        }

        def ranking_key(article: UnifiedArticle) -> str:
            return ranking_keys[id(article)]

        # === Step 1: BM25 corpus statistics (if enabled) ===
        bm25_corpus = None
        bm25_scores: dict[str, float] = {}
        if config.use_bm25 and query and ra:
            bm25_corpus = ra.BM25Corpus.from_articles(articles)
            # Pre-compute raw BM25 scores for all articles
            for article in articles:
                key = ranking_key(article)
                bm25_scores[key] = ra.bm25_score(article, query, bm25_corpus)
            max_bm25 = max(bm25_scores.values()) if bm25_scores else 1.0
        else:
            max_bm25 = 1.0

        # === Step 2: Calculate dimension scores for each article ===
        article_dim_scores: dict[str, dict[str, float]] = {}
        use_bm25_relevance = bool(config.use_bm25 and query and ra and max_bm25 > 0)
        for article in articles:
            key = ranking_key(article)
            bm25_relevance = None
            if use_bm25_relevance:
                raw_bm25 = bm25_scores.get(key, 0.0)
                bm25_relevance = min(raw_bm25 / max_bm25, 1.0)

            scores = self._calculate_dimension_scores(article, config, query, relevance_score=bm25_relevance)

            article_dim_scores[key] = scores

            # Store individual scores on article
            article.relevance_score = scores.get("relevance", 0.5)
            article.quality_score = scores.get("quality", 0.5)

        # === Step 3: Ranking — RRF or weighted sum ===
        sorted_articles: list[UnifiedArticle]
        dimension_rankings: dict[str, list[str]] = {}
        if config.use_rrf and ra and len(articles) > 1 and not has_key_collisions:
            # Rank only dimensions with nonzero weight and differing scores.
            for dim_name in ("relevance", "quality", "recency", "impact", "source_trust", "entity_match"):
                if weights[dim_name] <= 0:
                    continue
                dimension_values = [article_dim_scores[key].get(dim_name, 0.0) for key in article_dim_scores]
                if len({round(value, 12) for value in dimension_values}) <= 1:
                    continue

                # Sort article keys by this dimension's score (descending)
                sorted_keys = sorted(
                    article_dim_scores.keys(),
                    key=lambda k: article_dim_scores[k].get(dim_name, 0.0),
                    reverse=True,
                )
                dimension_rankings[dim_name] = sorted_keys

        if dimension_rankings:
            rrf_result = ra.reciprocal_rank_fusion(
                articles,
                dimension_rankings,
                dimension_weights=weights,
            )

            # Store RRF score as ranking_score
            max_rrf = max(rrf_result.rrf_scores.values()) if rrf_result.rrf_scores else 1.0
            for article in rrf_result.ranked_articles:
                key = ranking_key(article)
                raw_rrf = rrf_result.rrf_scores.get(key, 0.0)
                article.ranking_score = raw_rrf / max_rrf if max_rrf > 0 else 0.0

            sorted_articles = cast("list[UnifiedArticle]", rrf_result.ranked_articles)
        else:
            # Fallback: weighted sum (original method)
            for article in articles:
                key = ranking_key(article)
                scores = article_dim_scores.get(key, {})
                final_score = (
                    scores.get("relevance", 0.5) * weights["relevance"]
                    + scores.get("quality", 0.5) * weights["quality"]
                    + scores.get("recency", 0.5) * weights["recency"]
                    + scores.get("impact", 0.5) * weights["impact"]
                    + scores.get("source_trust", 0.5) * weights["source_trust"]
                    + scores.get("entity_match", 0.5) * weights["entity_match"]
                )
                article.ranking_score = final_score

            sorted_articles = sorted(
                articles,
                key=lambda a: getattr(a, "ranking_score", 0) or 0,
                reverse=True,
            )

        # === Step 4: MMR Diversification (optional) ===
        if config.use_mmr and ra and query and len(sorted_articles) > 1:
            mmr_result = ra.mmr_diversify(
                sorted_articles,
                query,
                lambda_param=config.mmr_lambda,
            )
            sorted_articles = cast("list[UnifiedArticle]", mmr_result.articles)

        sorted_articles = _studies_before_protocols(sorted_articles, query)
        if config.by_citations:
            sorted_articles = most_cited_first(sorted_articles)

        # Filter by minimum score
        if config.min_score > 0:
            sorted_articles = [a for a in sorted_articles if (getattr(a, "ranking_score", 0) or 0) >= config.min_score]

        # Limit results
        if config.max_results is not None:
            if config.max_results < 0:
                raise ValueError("max_results must be non-negative")
            sorted_articles = sorted_articles[: config.max_results]

        return sorted_articles

    def aggregate_and_rank(
        self,
        article_lists: list[list[UnifiedArticle]],
        config: RankingConfig | None = None,
        query: str | None = None,
    ) -> tuple[list[UnifiedArticle], AggregationStats]:
        """
        Convenience method: aggregate and rank in one call.

        Args:
            article_lists: List of article lists from different sources
            config: Ranking configuration
            query: Original query for relevance scoring

        Returns:
            Tuple of (ranked articles, aggregation statistics)
        """
        aggregator = self if config is None else ResultAggregator(config)
        articles, stats = aggregator.aggregate(article_lists)
        ranked = aggregator.rank(articles, query=query)
        return ranked, stats

    # =========================================================================
    # Deduplication (Union-Find based)
    # =========================================================================

    def _deduplicate_union_find(
        self,
        articles: list[UnifiedArticle],
        strategy: DeduplicationStrategy,
        stats: AggregationStats,
        *,
        copy_merged_records: bool = False,
    ) -> list[UnifiedArticle]:
        """
        Deduplicate articles using Union-Find for O(n) complexity.

        Grouping is delegated to :class:`ArticleIdentityIndex` (DOI, PMID,
        provider identifiers, then identifier-free titles; conflicting
        identifiers never merge) so deep-search fill accounting can count
        unique records with exactly the same rules. Each group is then merged
        into its most complete record.
        """
        if not articles:
            return []

        index = ArticleIdentityIndex(strategy, title_min_length=self._config.title_min_length)
        for article in articles:
            for reason in index.add(article):
                if reason == "doi":
                    stats.dedup_by_doi += 1
                elif reason == "pmid":
                    stats.dedup_by_pmid += 1
                elif reason == "identifier":
                    stats.dedup_by_identifier += 1
                else:
                    stats.dedup_by_title += 1

        unique: list[UnifiedArticle] = []
        for member_indices in index.groups().values():
            if len(member_indices) == 1:
                unique.append(articles[member_indices[0]])
                continue
            # Multiple duplicates - select primary and merge
            duplicates = [articles[i] for i in member_indices]
            selected = self._select_primary(duplicates)
            primary = copy.deepcopy(selected) if copy_merged_records else selected
            # The component was checked for conflicting identifiers before
            # every union. Transitive identity evidence is therefore
            # sufficient even without a direct pair match.
            merge_identifiers = bool(index.identity_of(member_indices[0]))
            for dup in duplicates:
                if dup is not selected:
                    primary.merge_from(dup, merge_identifiers=merge_identifiers)
                    stats.merged_records += 1
            unique.append(primary)

        return unique

    def _select_primary(self, articles: list[UnifiedArticle]) -> UnifiedArticle:
        """
        Select the primary article from duplicates.

        Prefers articles with:
        1. More identifiers
        2. More complete metadata
        3. Higher source trust
        """

        def score(article: UnifiedArticle) -> tuple[int, int, float]:
            # Count identifiers
            id_count = sum(
                1
                for x in [
                    article.pmid,
                    article.doi,
                    article.pmc,
                    getattr(article, "openalex_id", None),
                    getattr(article, "s2_id", None),
                    getattr(article, "core_id", None),
                ]
                if x
            )

            # Count metadata completeness
            meta_count = sum(
                1
                for x in [
                    article.abstract,
                    article.journal,
                    article.year,
                    article.volume,
                    article.issue,
                    article.pages,
                ]
                if x
            )

            # Source trust
            trust = self._config.source_trust_levels.get(article.primary_source, 0.5)

            return (id_count, meta_count, trust)

        return max(articles, key=score)

    # =========================================================================
    # Scoring Functions
    # =========================================================================

    def _calculate_dimension_scores(
        self,
        article: UnifiedArticle,
        config: RankingConfig,
        query: str | None,
        *,
        relevance_score: float | None = None,
    ) -> dict[str, float]:
        """Calculate scores for each ranking dimension."""
        return {
            "relevance": relevance_score if relevance_score is not None else self._calculate_relevance(article, query),
            "quality": self._calculate_quality(article, config),
            "recency": self._calculate_recency(article, config),
            "impact": self._calculate_impact(article),
            "source_trust": self._calculate_source_trust(article, config),
            "entity_match": self._calculate_entity_match(article, config),
        }

    def _calculate_relevance(
        self,
        article: UnifiedArticle,
        query: str | None,
    ) -> float:
        """
        Calculate relevance score based on query match.

        Without query, returns 0.5 (neutral).
        """
        if not query:
            return 0.5

        from pubmed_search.application.search.ranking_algorithms import (
            tokenize_relevance_query,
            tokenize_relevance_text,
        )

        query_terms = set(tokenize_relevance_query(query))

        if not query_terms:
            return 0.5

        # Check title match
        title_lower = article.title.lower() if article.title else ""
        title_terms = set(tokenize_relevance_text(title_lower))
        title_overlap = len(query_terms & title_terms) / len(query_terms)

        # Check abstract match
        abstract_lower = article.abstract.lower() if article.abstract else ""
        abstract_terms = set(tokenize_relevance_text(abstract_lower))
        abstract_overlap = len(query_terms & abstract_terms) / len(query_terms)

        # Check keyword/MeSH match
        keywords = getattr(article, "keywords", []) or []
        mesh_terms = getattr(article, "mesh_terms", []) or []
        keywords_lower = " ".join(keywords + mesh_terms).lower()
        keywords_terms = set(tokenize_relevance_text(keywords_lower))
        keywords_overlap = len(query_terms & keywords_terms) / len(query_terms)

        # Weighted combination (title most important)
        relevance = title_overlap * 0.5 + abstract_overlap * 0.3 + keywords_overlap * 0.2

        return min(relevance, 1.0)

    def _calculate_quality(
        self,
        article: UnifiedArticle,
        config: RankingConfig,
    ) -> float:
        """
        Calculate quality score based on publication indicators.

        Factors:
        - Article type (meta-analysis > RCT > review > other)
        - Has peer review (assumed for journal articles)
        - Metadata completeness
        - Open access (small boost)
        """
        score = 0.5  # Base score

        # Article type boost
        article_type = (
            article.article_type.value if hasattr(article, "article_type") and article.article_type else "unknown"
        )
        score += config.get_article_type_weight(article_type)

        # Metadata completeness boost
        completeness = (
            sum(
                1
                for x in [
                    article.abstract,
                    article.doi,
                    article.journal,
                    article.volume,
                    article.issue,
                    article.pages,
                    article.year,
                ]
                if x
            )
            / 7
        )
        score += completeness * 0.1

        # Open access boost (small)
        if getattr(article, "has_open_access", False):
            score += 0.05

        return min(score, 1.0)

    def _calculate_recency(
        self,
        article: UnifiedArticle,
        config: RankingConfig,
    ) -> float:
        """
        Calculate recency score based on publication year.

        Uses exponential decay with configurable half-life.
        """
        if not article.year:
            return 0.3  # Unknown year gets low score

        current_year = datetime.now(tz=timezone.utc).year
        age = current_year - article.year

        age = max(age, 0)  # Future publication (preprint?)

        # Exponential decay
        half_life = config.recency_half_life_years
        if not math.isfinite(half_life) or half_life <= 0:
            raise ValueError("recency_half_life_years must be positive and finite")
        return float(0.5 ** (age / half_life))

    def _calculate_impact(self, article: UnifiedArticle) -> float:
        """
        Calculate impact score based on citation metrics.

        Uses available metrics:
        - NIH percentile (best)
        - Relative Citation Ratio
        - Raw citation count
        """
        metrics = getattr(article, "citation_metrics", None)
        if not metrics:
            return 0.3  # Unknown impact gets low-neutral score

        def metric_value(value: Any) -> float | None:
            if isinstance(value, bool):
                return None
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            return number if math.isfinite(number) and number >= 0 else None

        percentile = metric_value(getattr(metrics, "nih_percentile", None))
        if percentile is not None:
            return min(percentile / 100, 1.0)
        rcr = metric_value(getattr(metrics, "relative_citation_ratio", None))
        if rcr is not None:
            return rcr / (rcr + 2.0)
        citations = metric_value(getattr(metrics, "citation_count", None))
        if citations is not None:
            return min(math.log10(citations + 1) / 3, 1.0) if citations else 0.1
        return 0.3

    def _calculate_source_trust(
        self,
        article: UnifiedArticle,
        config: RankingConfig,
    ) -> float:
        """
        Calculate source trust score.

        Based on configured trust levels for each data source.
        Multi-source articles get boosted trust.
        """
        base_trust = config.source_trust_levels.get(article.primary_source, 0.5)

        # Boost for multi-source verification
        sources = getattr(article, "sources", []) or []
        num_sources = len(sources)
        if num_sources > 1:
            boost = min(0.1 * (num_sources - 1), 0.2)  # Max 0.2 boost
            base_trust = min(base_trust + boost, 1.0)

        return base_trust

    def _calculate_entity_match(
        self,
        article: UnifiedArticle,
        config: RankingConfig,
    ) -> float:
        """
        Calculate entity match score based on PubTator3 resolved entities.

        Phase 3: Checks if article's title/abstract/keywords contain
        the resolved entity names from semantic enhancement.

        If no entities were resolved (fallback mode), returns neutral score.
        """
        # If no matched entities provided, return neutral score
        if not config.matched_entities:
            return 0.5

        # Combine article text fields for matching
        article_text = ""
        if article.title:
            article_text += article.title.lower() + " "
        if article.abstract:
            article_text += article.abstract.lower() + " "

        # Check keywords/MeSH terms
        keywords = getattr(article, "keywords", []) or []
        mesh_terms = getattr(article, "mesh_terms", []) or []
        article_text += " ".join(keywords + mesh_terms).lower()

        if not article_text.strip():
            return 0.5

        # Count entity matches
        matched_count = 0
        total_entities = len(config.matched_entities)

        for entity_name in config.matched_entities:
            entity_lower = entity_name.lower()
            if entity_lower and re.search(r"(?<!\w)" + re.escape(entity_lower) + r"(?!\w)", article_text):
                matched_count += 1

        # Calculate score (0-1)
        if total_entities == 0:
            return 0.5

        # Base score from match ratio
        match_ratio = matched_count / total_entities

        # Boost if article mentions most/all entities
        if match_ratio >= 0.8:
            return min(1.0, 0.7 + match_ratio * 0.3)
        if match_ratio >= 0.5:
            return 0.5 + match_ratio * 0.3
        return 0.3 + match_ratio * 0.4
