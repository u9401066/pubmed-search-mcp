"""
SemanticEnhancer - Deep Query Understanding via PubTator3

Resolves biomedical terms through an injected PubTator-compatible port and
builds baseline, MeSH-constrained, entity and broad retrieval variants.
The unified planner chooses whether to use this optional enhancement; resolver
failure preserves baseline search. Expected precision/recall fields are static
planning hints, not measurements against relevance judgments.

Every variant carries a precision ``tier``.  Unified deep search is
precision-first: ``exact`` strategies (the caller's own query) run first with
the full per-source budget, and ``semantic``/``broad`` strategies only fill the
slots the exact tier left empty.  ``narrow`` strategies are strict subsets of
the exact query and therefore can never fill such a gap.

"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pubmed_search.shared.tenancy import current_tenant_id

from .question_wording import reword_question

logger = logging.getLogger(__name__)
_ENTITY_CACHE_KEY_SECRET = secrets.token_bytes(32)


def _entity_cache_key(term: str) -> str:
    """Return an opaque, tenant-scoped key for one terminology lookup."""

    normalized = term.casefold().strip()
    payload = f"{current_tenant_id()}\0{normalized}".encode()
    digest = hmac.digest(_ENTITY_CACHE_KEY_SECRET, payload, "sha256").hex()
    return f"entity:v2:{digest}"


# =============================================================================
# Ports and Data Classes
# =============================================================================


@dataclass(frozen=True, slots=True)
class ResolvedEntity:
    """Application-owned normalized biomedical entity."""

    original_text: str
    resolved_name: str
    entity_type: str
    entity_id: str
    mesh_id: str | None = None
    ncbi_id: str | None = None
    # PubMed field of a vocabulary-resolved entity: "MeSH Terms" for a
    # descriptor, "Supplementary Concept" for a supplementary concept record.
    search_field: str | None = None
    # False when the resolver's spelling may differ from the vocabulary heading
    # (PubTator3 drops commas), so the field search alone could match nothing.
    exact_heading: bool = True

    def to_search_term(self) -> str:
        """Generate a PubMed search expression for this entity."""
        if self.mesh_id:
            heading = f'"{self.resolved_name}"[{self.search_field or "MeSH Terms"}]'
            return heading if self.exact_heading else f'({heading} OR "{self.resolved_name}"[All Fields])'
        if self.entity_type == "gene" and self.ncbi_id:
            return f'"{self.resolved_name}"[Title/Abstract]'
        return f'"{self.resolved_name}"'


@dataclass(frozen=True, slots=True)
class MappedConcepts:
    """Vocabulary concepts found in a whole query by exact phrase mapping."""

    entities: tuple[ResolvedEntity, ...] = ()
    covered_words: frozenset[str] = frozenset()
    source: str = "local_mesh"
    note: str | None = None


class ConceptMapperPort(Protocol):
    """Map a whole query to vocabulary concepts without network access.

    Returns ``None`` when the mapper cannot answer now (for example the local
    vocabulary is not installed or is stale) so the enhancer falls back to its
    entity resolver; returns ``MappedConcepts`` (possibly empty) otherwise.
    """

    def map_concepts(self, query: str) -> MappedConcepts | None: ...


class EntityResolverPort(Protocol):
    """Resolve one term through an outer biomedical terminology adapter."""

    async def resolve_entity(self, text: str) -> ResolvedEntity | None:
        """Return a normalized entity, or ``None`` when not resolved."""


class EntityCachePort(Protocol):
    """Minimal cache contract used by semantic enhancement."""

    def get(self, key: str) -> Any | None:
        """Return a cached entity if present."""

    def set(self, key: str, value: Any) -> None:
        """Store one resolved entity."""


@dataclass
class ExpandedTerm:
    """A search term with its expansion source."""

    term: str
    source: str  # "original", "mesh", "pubtator", "synonym"
    confidence: float = 1.0
    mesh_id: str | None = None

    def to_pubmed_query(self, field: str | None = None) -> str:
        """Convert to PubMed query format."""
        if self.mesh_id:
            return f'"{self.term}"[MeSH Terms]'
        if field:
            return f'"{self.term}"[{field}]'
        return f'"{self.term}"'


# Precision tier of one strategy.
#
# ``exact``: the caller's own query for a source (authoritative), and the topic of a
#     question that names trials, among randomized trials.
# ``narrow``: a strict subset of the exact query; it cannot add records.
# ``wording``: a plain-language question without its phrasing.
# ``semantic``: an entity-based reformulation that may drop unresolved concepts.
# ``broad``: a high-recall OR/title-abstract variant.
StrategyTier = Literal["exact", "narrow", "wording", "semantic", "broad"]

# Execution order of fill tiers; ``narrow`` is never executed for filling.
STRATEGY_TIER_RANKS: dict[str, int] = {"exact": 0, "wording": 1, "semantic": 2, "broad": 3}


#: The strategy that answers a question about trials with randomized trials.
QUESTION_TRIALS = "question_trials"


@dataclass
class SearchPlan:
    """A search strategy with query and metadata."""

    name: str  # "original", "mesh_expanded", "entity_semantic", "fulltext"
    query: str  # Actual search query
    source: str  # Target source: "pubmed", "europe_pmc", "core"
    priority: int = 1  # Higher = preferred within its tier
    expected_precision: float = 0.5  # Estimated precision
    expected_recall: float = 0.5  # Estimated recall
    tier: StrategyTier = "exact"  # Precision tier; non-exact variants must say so

    def __lt__(self, other: SearchPlan) -> bool:
        """Sort by priority (descending)."""
        return self.priority > other.priority


@dataclass
class EnhancedQuery:
    """
    Result of semantic enhancement.

    Contains all information needed for deep+wide search.
    """

    # Original query
    original_query: str

    # Resolved biomedical entities
    entities: list[ResolvedEntity] = field(default_factory=list)

    # Expanded search terms
    expanded_terms: list[ExpandedTerm] = field(default_factory=list)

    # Generated search strategies
    strategies: list[SearchPlan] = field(default_factory=list)

    # Detected PICO elements (enhanced)
    pico_elements: dict[str, list[str]] = field(default_factory=dict)

    # Spell corrections (from espell)
    spell_corrections: list[str] = field(default_factory=list)

    # Enhancement metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def has_entities(self) -> bool:
        """Check if any entities were resolved."""
        return len(self.entities) > 0

    @property
    def primary_mesh_terms(self) -> list[str]:
        """Get primary MeSH terms from resolved entities."""
        return [e.mesh_id for e in self.entities if e.mesh_id]

    def get_best_strategy(self) -> SearchPlan | None:
        """Get highest priority strategy."""
        if not self.strategies:
            return None
        return max(self.strategies, key=lambda s: s.priority)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "original_query": self.original_query,
            "entities": [
                {
                    "text": e.original_text,
                    "resolved_name": e.resolved_name,
                    "type": e.entity_type,
                    "mesh_id": e.mesh_id,
                }
                for e in self.entities
            ],
            "expanded_terms": [
                {
                    "term": t.term,
                    "source": t.source,
                    "mesh_id": t.mesh_id,
                }
                for t in self.expanded_terms
            ],
            "strategies": [
                {
                    "name": s.name,
                    "query": s.query,
                    "source": s.source,
                    "priority": s.priority,
                }
                for s in self.strategies
            ],
            "pico_elements": self.pico_elements,
            "spell_corrections": self.spell_corrections,
        }


# =============================================================================
# SemanticEnhancer
# =============================================================================


def _question_strategies(query: str) -> list[SearchPlan]:
    """PubMed queries for a plain-language question, closest first.

    A question that names trials ("placebo", "randomized") is also run as one:
    its topic among records PubMed indexes as randomized trials. Every other
    rewording only fills slots the caller's own query leaves open.
    """
    wording = reword_question(query)
    if wording is None:
        return []
    among_trials = " AND randomized controlled trial[pt]"
    trial_tier: StrategyTier = "exact" if wording.names_trials else "wording"
    rewordings: list[tuple[str, str, StrategyTier]] = []
    if wording.asks_effect:
        rewordings.append((QUESTION_TRIALS, wording.topic + among_trials, trial_tier))
        if wording.wider:
            rewordings.append(("question_wider_trials", wording.wider + among_trials, "wording"))
    rewordings.append(("question_topic", wording.topic, "wording"))
    if wording.wider:
        rewordings.append(("question_wider", wording.wider, "wording"))
    return [
        SearchPlan(
            name=name,
            query=text,
            source="pubmed",
            priority=1,
            expected_precision=0.7,
            expected_recall=0.6,
            tier=tier,
        )
        for name, text, tier in rewordings
    ]


class SemanticEnhancer:
    """
    Enhances queries with semantic understanding via PubTator3.

    For queries selected by the unified planner, optional enhancement provides:
    1. Entity resolution (PubTator3) - Standardize biomedical terms
    2. Term expansion (MeSH, synonyms) - Broaden coverage
    3. Strategy generation - Multiple search approaches

    Simple lookups and explicit provider requests can bypass enhancement.
    Baseline retrieval remains available when the resolver fails or times out.

    Usage:
        enhancer = SemanticEnhancer(entity_resolver=resolver)
        enhanced = await enhancer.enhance("propofol sedation ICU")

        for strategy in enhanced.strategies:
            results = await search(strategy.query, source=strategy.source)
    """

    # Entity types to resolve
    ENTITY_TYPES = ["chemical", "disease", "gene", "species", "variant"]

    # Stop words to skip during entity resolution
    STOP_WORDS = {
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "in",
        "on",
        "at",
        "for",
        "to",
        "of",
        "and",
        "or",
        "with",
        "study",
        "studies",
        "trial",
        "trials",
        "patient",
        "patients",
        "effect",
        "effects",
        "treatment",
        "treatments",
        "therapy",
        "outcome",
        "outcomes",
        "result",
        "results",
        "analysis",
        # Comparison words carry no entity; resolving them spent a lookup slot.
        "versus",
        "vs",
        "compared",
        "comparison",
    }
    # Entity lookups per query when a network resolver is used.
    MAX_RESOLVER_CANDIDATES = 5
    # Gene/protein symbols ("BRCA1", "TP53", "HER2") are rarely MeSH entry
    # terms; after vocabulary mapping only these leftovers go to the resolver.
    MAX_SYMBOL_CANDIDATES = 3
    _SYMBOL = re.compile(r"^(?=(?:.*[A-Z]){2})(?=.*\d)[A-Z][A-Za-z0-9-]{1,11}$")

    def __init__(
        self,
        entity_resolver: EntityResolverPort | None,
        entity_cache: EntityCachePort | None = None,
        timeout: float = 5.0,
        concept_mapper: ConceptMapperPort | None = None,
    ):
        """
        Initialize SemanticEnhancer.

        Args:
            entity_resolver: Outer adapter for PubTator-style entity resolution,
                or ``None`` when only the concept mapper may be used
            entity_cache: Optional tenant-safe entity cache adapter
            timeout: Maximum time for enhancement (seconds)
            concept_mapper: Optional whole-query vocabulary mapper (local MeSH);
                when it answers, the entity resolver is not called
        """
        self._resolver = entity_resolver
        self._cache = entity_cache
        self._timeout = timeout
        self._concept_mapper = concept_mapper

    async def enhance(self, query: str) -> EnhancedQuery:
        """
        Enhance a query with semantic understanding.

        This is the main entry point. Every search query should go through
        this method to get deep semantic understanding.

        Args:
            query: User's search query

        Returns:
            EnhancedQuery with entities, expanded terms, and strategies
        """
        enhanced = EnhancedQuery(original_query=query)

        try:
            # Run the asynchronous enhancement phase with a bounded timeout.
            # Phase 1: Entity resolution + term extraction
            entities, terms, concept_source = await asyncio.wait_for(
                self._resolve_and_expand(query),
                timeout=self._timeout,
            )
            enhanced.entities = entities
            enhanced.expanded_terms = terms

            # Phase 2: Generate search strategies
            enhanced.strategies = self._generate_strategies(query, entities)

            # Add metadata
            enhanced.metadata["enhancement_version"] = "1.0"
            enhanced.metadata["concept_source"] = concept_source
            enhanced.metadata["entity_count"] = len(entities)
            enhanced.metadata["term_count"] = len(terms)
            enhanced.metadata["strategy_count"] = len(enhanced.strategies)

        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("Semantic enhancement timed out (query_length=%s)", len(query))
            # Fall back to basic enhancement
            enhanced = self._basic_enhancement(query)
            enhanced.metadata["timeout"] = True

        except Exception as exc:
            logger.warning("Semantic enhancement failed (%s)", type(exc).__name__)
            # Fall back to basic enhancement
            enhanced = self._basic_enhancement(query)
            enhanced.metadata["error"] = type(exc).__name__

        return enhanced

    async def _resolve_and_expand(
        self,
        query: str,
    ) -> tuple[list[ResolvedEntity], list[ExpandedTerm], str]:
        """
        Resolve entities and expand terms; also name the concept source used.

        Uses PubTator3 for entity resolution with optional caching.
        """
        cache = self._cache

        # Extract candidate terms from query
        candidates = self._extract_candidates(query)

        entities: list[ResolvedEntity] = []
        expanded_terms: list[ExpandedTerm] = []

        # Add original query terms
        for candidate in candidates[:10]:  # Limit candidates
            expanded_terms.append(
                ExpandedTerm(
                    term=candidate,
                    source="original",
                    confidence=1.0,
                )
            )

        # Resolve entities in parallel
        async def resolve_one(term: str) -> ResolvedEntity | None:
            # Check cache first
            cache_key = _entity_cache_key(term)
            if cache is not None:
                cached = cache.get(cache_key)
                if cached is not None:
                    return cached  # type: ignore[no-any-return]

            # Resolve via PubTator3
            if self._resolver is None:  # pragma: no cover - guarded by the caller
                return None
            entity = await self._resolver.resolve_entity(term)

            # Cache result
            if cache is not None and entity:
                cache.set(cache_key, entity)

            return entity

        mapped = self._concept_mapper.map_concepts(query) if self._concept_mapper is not None else None
        concept_source = "pubtator"
        if mapped is not None:
            # Whole-query exact mapping answered: phrases such as "postoperative
            # delirium" map as one concept without a network lookup. Only
            # gene-symbol-like leftovers may still go to the entity resolver.
            for entity in mapped.entities:
                entities.append(entity)
                expanded_terms.append(
                    ExpandedTerm(
                        term=entity.resolved_name, source=mapped.source, confidence=0.95, mesh_id=entity.mesh_id
                    )
                )
            candidates = [
                candidate
                for candidate in candidates
                if self._SYMBOL.match(candidate) and candidate.casefold() not in mapped.covered_words
            ][: self.MAX_SYMBOL_CANDIDATES]
            concept_source = mapped.source
            if not candidates or self._resolver is None:
                return entities, expanded_terms, concept_source
            concept_source = f"{mapped.source}+pubtator"
        elif self._resolver is None:
            return entities, expanded_terms, "none"

        # Run resolutions in parallel (limited concurrency)
        tasks = [resolve_one(term) for term in candidates[: self.MAX_RESOLVER_CANDIDATES]]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for result in results:
            if isinstance(result, ResolvedEntity):
                entities.append(result)

                # Add expanded term from entity
                expanded_terms.append(
                    ExpandedTerm(
                        term=result.resolved_name,
                        source="pubtator",
                        confidence=0.9,
                        mesh_id=result.mesh_id,
                    )
                )

        return entities, expanded_terms, concept_source

    def _extract_candidates(self, query: str) -> list[str]:
        """
        Extract candidate terms for entity resolution.

        Returns terms ordered by likely importance (longer, more specific first).
        """
        import re

        # Field names and Boolean operators are syntax, not biomedical entities.
        query = re.sub(r"\[[^\]]*\]", " ", query)
        # Extract quoted phrases first
        quoted = re.findall(r'"([^"]+)"', query)

        # Extract remaining words
        unquoted = re.sub(r'"[^"]+"', "", query)
        words = re.findall(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*\b", unquoted)

        # Filter stop words
        words = [w for w in words if len(w) >= 2 and w.lower() not in self.STOP_WORDS and w.lower() != "not"]

        # Build candidate list: quoted phrases + long words + short words
        candidates = []
        candidates.extend(quoted)
        # Upper-case acronyms ("EEG", "COPD") are as specific as long words; a
        # length-only order pushed them past the lookup limit.
        specific = [w for w in words if len(w) >= 5 or (w.isupper() and len(w) >= 2)]
        candidates.extend(specific)
        candidates.extend([w for w in words if w not in specific])

        # Remove duplicates while preserving order
        seen = set()
        unique = []
        for c in candidates:
            c_lower = c.lower()
            if c_lower not in seen:
                seen.add(c_lower)
                unique.append(c)

        return unique

    @staticmethod
    def exact_strategies(query: str) -> list[SearchPlan]:
        """The plans that depend on no entity resolution.

        The unified search starts them while PubTator3 resolution is still in
        flight; :meth:`enhance` returns the same plans alongside its own.
        They are the caller's query on each baseline source and the rewordings
        of a plain-language question.
        """
        return [
            SearchPlan(
                name="original",
                query=query,
                source="pubmed",
                priority=1,
                expected_precision=0.7,
                expected_recall=0.5,
            ),
            SearchPlan(
                name="fulltext_epmc",
                query=query,
                source="europe_pmc",
                priority=1,
                expected_precision=0.5,
                expected_recall=0.8,
            ),
            *_question_strategies(query),
        ]

    def _generate_strategies(
        self,
        query: str,
        entities: list[ResolvedEntity],
    ) -> list[SearchPlan]:
        """
        Generate tiered search strategies for precision-first deep search.

        The original query is the authoritative ``exact`` tier. The semantic
        variant is declared as a lower-precision fill tier; the unified
        broker executes them only when the exact tier under-fills the request.
        The returned order is by priority, so ``strategies[0]`` keeps its
        historical meaning for callers such as the pipeline ``expand`` action.
        """
        strategies: list[SearchPlan] = self.exact_strategies(query)

        # Strategy 2: MeSH expanded (if entities have MeSH IDs)
        mesh_terms = [e for e in entities if e.mesh_id]
        if mesh_terms:
            mesh_query = self._build_mesh_query(query, mesh_terms)
            strategies.append(
                SearchPlan(
                    name="mesh_expanded",
                    query=mesh_query,
                    source="pubmed",
                    priority=2,
                    expected_precision=0.8,
                    expected_recall=0.7,
                    # (MeSH) AND (original) is a strict subset of the original
                    # query, so it can never fill slots the original left empty.
                    tier="narrow",
                )
            )

        # Strategy 3: Entity-based semantic search (via PubTator3 IDs). One
        # concept alone matches a whole field, so it is no version of the query.
        if len({entity.mesh_id or entity.resolved_name.casefold() for entity in entities}) > 1:
            entity_query = self._build_entity_query(entities)
            strategies.append(
                SearchPlan(
                    name="entity_semantic",
                    query=entity_query,
                    source="pubmed",
                    priority=3,
                    expected_precision=0.9,
                    expected_recall=0.4,
                    # Unresolved concepts are dropped, so this reformulation
                    # can match records the caller's query would not.
                    tier="semantic",
                )
            )

        return sorted(strategies)

    def _build_mesh_query(
        self,
        original_query: str,
        mesh_entities: list[ResolvedEntity],
    ) -> str:
        """Build query with MeSH term expansion."""
        mesh_parts = []
        for entity in mesh_entities:
            if entity.mesh_id:
                mesh_parts.append(entity.to_search_term())

        if not mesh_parts:
            return original_query

        # Keep the user's complete constraints. Removing resolved words from
        # a Boolean expression can leave dangling AND/NOT or change its scope.
        # The entity strategy is the separate recall variant.
        mesh_clause = " OR ".join(mesh_parts)
        return f"({mesh_clause}) AND ({original_query})"

    def _build_entity_query(self, entities: list[ResolvedEntity]) -> str:
        """Build query using resolved entity names."""
        parts = []
        for entity in entities:
            parts.append(entity.to_search_term())
        return " AND ".join(parts)

    def _basic_enhancement(self, query: str) -> EnhancedQuery:
        """
        Fallback enhancement when PubTator3 is unavailable.

        Still generates multiple strategies for deep+wide search,
        just without entity resolution.
        """
        enhanced = EnhancedQuery(original_query=query)

        # Extract and add original terms
        candidates = self._extract_candidates(query)
        enhanced.expanded_terms = [ExpandedTerm(term=c, source="original", confidence=1.0) for c in candidates[:10]]

        # Generate basic strategies
        enhanced.strategies = [
            SearchPlan(
                name="original",
                query=query,
                source="pubmed",
                priority=1,
                expected_precision=0.6,
                expected_recall=0.5,
            ),
            SearchPlan(
                name="fulltext_epmc",
                query=query,
                source="europe_pmc",
                priority=1,
                expected_precision=0.5,
                expected_recall=0.7,
            ),
        ]

        enhanced.metadata["fallback"] = True
        return enhanced


__all__ = [
    "STRATEGY_TIER_RANKS",
    "ConceptMapperPort",
    "MappedConcepts",
    "EnhancedQuery",
    "EntityCachePort",
    "EntityResolverPort",
    "ExpandedTerm",
    "ResolvedEntity",
    "SearchPlan",
    "SemanticEnhancer",
    "StrategyTier",
]
