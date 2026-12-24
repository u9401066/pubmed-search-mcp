"""Semantic analysis and source planning for unified_search.

Design:
    The planning stage transforms a normalized request into an executable
    search plan. It owns query analysis, semantic enhancement, ICD expansion,
    source selection, and ranking-configuration decisions.

Maintenance:
    Keep search-strategy decisions here and execution concerns in the sibling
    ``execution`` module. This separation lets MCP and non-MCP entry points use
    the same application-owned policy.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pubmed_search.application.pipeline.full_set import exhaustive_pipeline_hint
from pubmed_search.application.search.channel_fusion import DEFAULT_CHANNEL_WEIGHTS, HYBRID_CHANNELS
from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryAnalyzer
from pubmed_search.application.search.query_dialect import neutralize_pubmed_query
from pubmed_search.application.search.query_validator import pubmed_field_tags
from pubmed_search.application.search.semantic_enhancer import (
    QUESTION_TRIALS,
    EnhancedQuery,
    SearchPlan,
    SemanticEnhancer,
)

from .decisions import EnhancementDecision, PlanDecision, SourceChoice, plan_decisions
from .helpers import DispatchStrategy, detect_and_expand_icd_codes, expand_icd_matches, ranking_config_for
from .tiering import strategy_tier
from .use_case import SourceSelectionError as _SourceSelectionError

if TYPE_CHECKING:
    from pubmed_search.application.search.result_aggregator import RankingConfig

    from .request import UnifiedSearchRequest

logger = logging.getLogger(__name__)

ProgressReporter = Callable[[float, float, str], Awaitable[None]]


@dataclass
class UnifiedSearchPlan:
    """Planned search execution derived from a normalized request."""

    request: UnifiedSearchRequest
    query: str
    provider_neutral_query: str
    analysis: AnalyzedQuery
    icd_matches: list[dict[str, Any]]
    enhanced_query: EnhancedQuery | None
    deep_strategies: list[SearchPlan]
    matched_entity_names: list[str]
    user_sources: list[str] | None
    dispatch_sources: list[str]
    ranking_config: RankingConfig
    effective_min_year: int | None
    effective_max_year: int | None
    # Hybrid search only: content terms for the semantic channel and the
    # restriction clauses that had no provider-neutral equivalent.
    hybrid_semantic_query: str = ""
    hybrid_dropped_clauses: tuple[str, ...] = ()
    # PubTator3 entity resolution still in flight.  ``deep_strategies`` then
    # holds only the entity-independent exact tier; ``resolve_enhancement``
    # completes the plan before any step that reads entities.
    pending_enhancement: asyncio.Task[DeferredEnhancement | None] | None = None
    # Every choice the planner made, who made it and the argument that changes it.
    decisions: tuple[PlanDecision, ...] = ()
    # Whether execution runs the tiered deep search; decided once by the
    # planner so the ``deep_search`` decision describes what actually runs.
    runs_deep: bool = False

    @property
    def broker_strategies(self) -> list[SearchPlan]:
        """The planned strategies the tiered deep search runs."""
        return deep_tier_strategies(self.request, self.deep_strategies)

    @property
    def enriches_open_access(self) -> bool:
        """Whether execution adds Unpaywall open-access links to the results."""
        return self.request.include_oa_links and DispatchStrategy.should_enrich_with_unpaywall(self.analysis)

    async def resolve_enhancement(self) -> DeferredEnhancement | None:
        """Wait for deferred entity resolution and fold it into this plan.

        Idempotent; safe to call from every consumer.  The task bounds its own
        time, so this never waits longer than the enhancement budget.
        """
        task = self.pending_enhancement
        if task is None:
            return None
        try:
            resolved = await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            resolved = None
        if resolved is not None and self.enhanced_query is not resolved.enhanced_query:
            self.enhanced_query = resolved.enhanced_query
            self.matched_entity_names = list(resolved.matched_entity_names)
            if self.matched_entity_names:
                self.ranking_config.matched_entities = list(self.matched_entity_names)
        if resolved is not None:
            # Persisted artifacts list ``deep_strategies`` as the planned
            # inventory; it must include the fill tiers that resolved late.
            # A new list, so a consumer holding the exact-tier list is unaffected.
            known = {id(strategy) for strategy in self.deep_strategies}
            added = [strategy for strategy in resolved.fill_strategies if id(strategy) not in known]
            if added:
                self.deep_strategies = [*self.deep_strategies, *added]
        return resolved

    def cancel_pending_enhancement(self) -> None:
        """Stop unfinished entity resolution when execution ends early."""
        if self.pending_enhancement is not None and not self.pending_enhancement.done():
            self.pending_enhancement.cancel()


@dataclass(frozen=True)
class DeferredEnhancement:
    """Entity resolution that finished after the exact tier was planned."""

    enhanced_query: EnhancedQuery
    matched_entity_names: tuple[str, ...]
    fill_strategies: tuple[SearchPlan, ...]


ENHANCEMENT_TIMEOUT_SECONDS = 3.0


def deep_tier_strategies(request: UnifiedSearchRequest, strategies: list[SearchPlan]) -> list[SearchPlan]:
    """Strategies the tiered deep search runs for this request.

    Hybrid search keeps the precision-first PubMed retrieval (exact query
    first, disclosed fill tiers) as its primary channel and runs the
    provider-neutral channels beside it, one ranked request each.

    A reworded question never runs beside the caller's query when the caller
    turned automatic changes off, nor when its records would compete with the
    query's own matches on citations; it can then only fill open slots.
    """
    if not request.auto_relax or request.ranking == "impact":
        strategies = [
            replace(strategy, tier="wording") if strategy.name == QUESTION_TRIALS else strategy
            for strategy in strategies
        ]
    if request.hybrid:
        return [strategy for strategy in strategies if strategy.source == "pubmed"]
    return list(strategies)


def _single_pass_basis(
    request: UnifiedSearchRequest,
    *,
    enhancement: EnhancementDecision,
    enhancement_basis: str,
    enhanced_query: EnhancedQuery | None,
) -> str | None:
    """Why a request that allows deep search still runs a single pass, if it does."""
    if not request.deep_search:
        return None
    if enhancement == "skipped":
        return f"{enhancement_basis}; each source runs the query once"
    if enhanced_query is None:
        return "semantic enhancement returned no strategies; each source runs the query once"
    return "hybrid search without PubMed runs each channel once"


def _build_provider_neutral_icd_query(
    original_query: str,
    icd_matches: list[dict[str, Any]],
    *,
    semantic: bool,
) -> str:
    """Expand detected ICD codes without leaking PubMed field syntax.

    PubMed benefits from ``[MeSH]`` field tags, while other providers either
    interpret those characters literally or reject the query.  Keep the
    PubMed-specific query in ``UnifiedSearchPlan.query`` and compile this
    provider-neutral sibling for every non-PubMed search leg.
    """

    return expand_icd_matches(original_query, icd_matches, dialect="semantic" if semantic else "boolean")


def _build_deep_strategies(
    *,
    query: str,
    provider_neutral_query: str | None = None,
    enhanced_query: EnhancedQuery | None,
    dispatch_sources: list[str],
    registry: Any,
) -> list[SearchPlan]:
    """Preserve every planned primary source while retaining semantic variants.

    Semantic enhancement contributes query variants; it must not silently
    narrow the source set selected by the planner.  Each planned primary or
    preprint source therefore receives at least one ``exact`` baseline
    strategy carrying the caller's query.

    Deep search is precision-first, so the finalized plan omits variants that
    can never fill a gap the exact query left: ``narrow`` strategies (strict
    subsets of the exact query) and fill-tier strategies whose query is
    identical to that source's exact query.
    """
    if enhanced_query is None:
        return []

    primary_sources = [
        source
        for source in dispatch_sources
        if (definition := registry.get(source)) is not None and definition.supports_primary_search
    ]
    neutral_query = provider_neutral_query or query
    strategies = []
    for strategy in enhanced_query.strategies:
        if strategy.source not in primary_sources or strategy_tier(strategy) == "narrow":
            continue
        # SemanticEnhancer currently receives the PubMed-shaped query.  Its
        # baseline Europe PMC strategy therefore carries that exact string as
        # well.  Copy (rather than mutate) such a baseline so PubMed field tags
        # never leak into a provider-neutral deep-search leg.
        if strategy.source != "pubmed" and strategy.query == query:
            strategies.append(replace(strategy, query=neutral_query))
        else:
            strategies.append(strategy)
    covered_sources = {strategy.source for strategy in strategies if strategy_tier(strategy) == "exact"}

    for source in primary_sources:
        if source in covered_sources:
            continue
        strategies.append(
            SearchPlan(
                name=f"source_baseline_{source}",
                query=query if source == "pubmed" else neutral_query,
                source=source,
                priority=1,
                expected_precision=0.5,
                expected_recall=0.5,
                tier="exact",
            )
        )

    exact_queries = {(strategy.source, strategy.query) for strategy in strategies if strategy_tier(strategy) == "exact"}
    return [
        strategy
        for strategy in strategies
        if strategy_tier(strategy) == "exact" or (strategy.source, strategy.query) not in exact_queries
    ]


def _apply_retrieval_capabilities(
    *,
    request: UnifiedSearchRequest,
    dispatch_sources: list[str],
    registry: Any,
) -> list[str]:
    """Validate or select sources for an explicit provider-native mode.

    With automatic source selection, unsupported primary adapters are removed
    and an enabled capable adapter is selected.  With an explicit source
    expression, capability mismatch is a user-facing error instead of a
    silent downgrade.
    """

    retrieval_mode = request.retrieval_mode
    if retrieval_mode == "auto":
        return dispatch_sources

    def supports(source: str) -> bool:
        definition = registry.get(source)
        if definition is None or not definition.supports_primary_search:
            return True
        return retrieval_mode in definition.capabilities.search_modes

    unsupported = [source for source in dispatch_sources if not supports(source)]
    if request.sources is not None and unsupported:
        available = [
            source
            for source in registry.list_unified_sources()
            if (definition := registry.get(source)) is not None
            and definition.supports_primary_search
            and retrieval_mode in definition.capabilities.search_modes
        ]
        raise _SourceSelectionError(
            f"Retrieval mode '{retrieval_mode}' is not supported by: {', '.join(unsupported)}"
            + _pubmed_complete_set_hint(request, retrieval_mode, unsupported),
            unavailable_sources=tuple(unsupported),
            available_sources=tuple(available),
        )

    selected = [source for source in dispatch_sources if supports(source)]
    if request.sources is not None:
        return selected

    capable_primary = [
        source
        for source in registry.list_unified_sources()
        if (definition := registry.get(source)) is not None
        and definition.supports_primary_search
        and retrieval_mode in definition.capabilities.search_modes
    ]
    for source in capable_primary:
        if source not in selected:
            selected.append(source)
    if not any(
        (definition := registry.get(source)) is not None and definition.supports_primary_search for source in selected
    ):
        raise _SourceSelectionError(
            f"No enabled source supports retrieval mode '{retrieval_mode}'",
            available_sources=tuple(registry.list_unified_sources()),
        )
    return selected


def _pubmed_complete_set_hint(request: UnifiedSearchRequest, retrieval_mode: str, refused: list[str]) -> str:
    """Point a refused PubMed systematic search at the exhaustive pipeline that does it."""
    if retrieval_mode != "systematic" or "pubmed" not in refused:
        return ""
    return " " + exhaustive_pipeline_hint(request.query, min_year=request.min_year, max_year=request.max_year)


def _restrict_auto_sources_to_query_dialect(
    *,
    request: UnifiedSearchRequest,
    dispatch_sources: list[str],
    registry: Any,
) -> list[str]:
    """Search only PubMed when automatic selection meets PubMed field syntax.

    Field tags such as ``[tiab]`` or ``[MeSH Terms]`` exist only in PubMed, so
    a caller who wrote them asked for PubMed.  An explicit source expression
    that mixes providers still fails closed in :func:`_validate_query_dialect`.
    """
    if request.sources is not None or not pubmed_field_tags(request.query) or not registry.is_enabled("pubmed"):
        return dispatch_sources
    retrieval_mode = request.retrieval_mode
    pubmed = registry.get("pubmed")
    if retrieval_mode != "auto" and pubmed is not None and retrieval_mode not in pubmed.capabilities.search_modes:
        # Narrowing to PubMed would silently turn an explicit provider-native
        # mode into a keyword search; the two requests contradict each other.
        raise _SourceSelectionError(
            f"PubMed field tags need PubMed, which does not support retrieval mode '{retrieval_mode}'. "
            "Remove the field tags or drop the native_semantic/systematic option."
            + _pubmed_complete_set_hint(request, retrieval_mode, ["pubmed"]),
            unavailable_sources=("pubmed",),
            available_sources=tuple(
                source
                for source in dispatch_sources
                if (definition := registry.get(source)) is not None and definition.supports_primary_search
            ),
        )
    restricted = [
        source
        for source in dispatch_sources
        if source == "pubmed" or (definition := registry.get(source)) is None or not definition.supports_primary_search
    ]
    if "pubmed" not in restricted:
        restricted.insert(0, "pubmed")
    if restricted != dispatch_sources:
        logger.info("PubMed field tags: automatic source selection restricted to PubMed")
    return restricted


def _validate_query_dialect(
    *,
    request: UnifiedSearchRequest,
    dispatch_sources: list[str],
    registry: Any,
) -> None:
    """Fail closed when PubMed field syntax would leak to another provider."""

    pubmed_tags = pubmed_field_tags(request.query)
    if not pubmed_tags:
        return

    incompatible = [
        source
        for source in dispatch_sources
        if source != "pubmed"
        and (definition := registry.get(source)) is not None
        and definition.supports_primary_search
    ]
    if incompatible:
        raise _SourceSelectionError(
            "PubMed field tags cannot be federated to provider-neutral source(s): "
            f"{', '.join(incompatible)}. Use sources='pubmed' or split provider-specific queries in a pipeline.",
            unavailable_sources=tuple(incompatible),
            available_sources=("pubmed",),
        )


async def build_unified_search_plan(
    request: UnifiedSearchRequest,
    *,
    progress: ProgressReporter,
    analyzer_factory: Callable[[], QueryAnalyzer] = QueryAnalyzer,
    enhancer_factory: Callable[[], Any],
    source_registry_factory: Callable[[], Any],
) -> UnifiedSearchPlan:
    """Analyze the query and resolve an execution plan."""
    query = request.pubmed_query
    provider_neutral_query = request.query
    icd_matches: list[dict[str, Any]] = []
    expanded_query, icd_matches = detect_and_expand_icd_codes(query)
    if icd_matches:
        query = expanded_query
        provider_neutral_query = _build_provider_neutral_icd_query(
            request.query,
            icd_matches,
            semantic=request.retrieval_mode == "semantic",
        )
        logger.info("ICD-aware search planning enabled for %s code(s)", len(icd_matches))

    await progress(1, 10, "Analyzing query...")
    analyzer = analyzer_factory()
    analysis = analyzer.analyze(query if icd_matches else request.query)
    logger.info("Query analysis: complexity=%s, intent=%s", analysis.complexity.value, analysis.intent.value)

    enhanced_query: EnhancedQuery | None = None
    matched_entity_names: list[str] = []
    # Explicit provider-native modes are a complete retrieval contract.  Do
    # not add an undeclared PubTator request or let process-wide entity-cache
    # state influence their ranking/query plan.
    skip_enhancement = (
        request.retrieval_mode != "auto" or analysis.complexity.value == "simple" or analysis.intent.value == "lookup"
    )

    enhancer: Any = None
    defer_enhancement = False
    enhancement: EnhancementDecision = "run"
    if request.retrieval_mode != "auto":
        enhancement_basis = f"retrieval mode '{request.retrieval_mode}' is a complete provider contract"
    elif analysis.intent.value == "lookup":
        enhancement_basis = "lookup queries need no entity expansion"
    elif analysis.complexity.value == "simple":
        enhancement_basis = "simple queries need no entity expansion"
    else:
        enhancement_basis = "PubTator3 entities for synonym variants and ranking"
    if skip_enhancement:
        enhancement = "skipped"
        logger.info("Skipping semantic enhancement for the selected retrieval policy")
    else:
        await progress(2, 10, "Enhancing query with PubTator3...")
        enhancer = enhancer_factory()
        # Deep search runs the caller's exact query first and needs entities
        # only to broaden and to rank, so resolution can overlap the exact
        # tier instead of delaying every provider request.
        defer_enhancement = request.deep_search and callable(getattr(enhancer, "exact_strategies", None))
        if defer_enhancement:
            enhancement = "deferred"
            enhancement_basis += "; resolved while the exact query runs"
        else:
            enhanced_query = await _enhance_within_budget(enhancer, query)
            if enhanced_query and enhanced_query.entities:
                matched_entity_names = [entity.resolved_name for entity in enhanced_query.entities]

    registry = source_registry_factory()
    dispatch_profile = DispatchStrategy.get_auto_dispatch_profile(analysis)
    auto_sources = DispatchStrategy.get_sources(analysis, registry=registry)
    user_sources: list[str] | None = None
    excluded_sources: set[str] = set()

    if request.sources is not None:
        selection = registry.resolve_unified_sources(request.sources, auto_sources=auto_sources)
        user_sources = list(selection.sources)
        excluded_sources = set(selection.excluded)
        logger.info(
            "User-specified sources resolved to %s (mode=%s, excluded=%s)",
            user_sources,
            selection.mode,
            list(selection.excluded),
        )

    dispatch_sources = user_sources or auto_sources
    hybrid_semantic_query = ""
    hybrid_dropped_clauses: tuple[str, ...] = ()
    if request.hybrid:
        neutral = neutralize_pubmed_query(provider_neutral_query)
        provider_neutral_query = neutral.boolean
        hybrid_semantic_query = neutral.semantic
        hybrid_dropped_clauses = neutral.dropped
        if user_sources is None:
            enrichment_only = [source for source in auto_sources if source not in HYBRID_CHANNELS]
            dispatch_sources = [
                source for source in HYBRID_CHANNELS if registry.is_enabled(source) and source not in excluded_sources
            ] + enrichment_only
        if not provider_neutral_query:
            # Only restriction clauses were given: nothing to send to a neutral channel.
            dispatch_sources = [source for source in dispatch_sources if source in {"pubmed", "crossref"}]
    if not dispatch_sources:
        msg = "No enabled sources are available for unified_search"
        raise ValueError(msg)

    # options="preprints" → first-class merge of arXiv/medRxiv/bioRxiv into
    # main aggregation. Cross-source merging still requires a compatible
    # stable identifier; a shared title alone cannot establish version identity.
    # Only inject when the user didn't already select them explicitly.
    preprints_added: list[str] = []
    if request.include_preprints:
        preprint_keys = ("arxiv", "medrxiv", "biorxiv")
        for key in preprint_keys:
            if registry.is_enabled(key) and key not in dispatch_sources and key not in excluded_sources:
                dispatch_sources.append(key)
                preprints_added.append(key)

    dispatch_sources = _apply_retrieval_capabilities(
        request=request,
        dispatch_sources=dispatch_sources,
        registry=registry,
    )
    restricted_to_pubmed_syntax = False
    if not request.hybrid:
        # Hybrid search translates the query per channel instead of narrowing
        # or rejecting it; every other request keeps PubMed syntax on PubMed.
        before_restriction = list(dispatch_sources)
        dispatch_sources = _restrict_auto_sources_to_query_dialect(
            request=request,
            dispatch_sources=dispatch_sources,
            registry=registry,
        )
        restricted_to_pubmed_syntax = dispatch_sources != before_restriction
        _validate_query_dialect(
            request=request,
            dispatch_sources=dispatch_sources,
            registry=registry,
        )
    if not any(
        (definition := registry.get(source)) is not None and definition.supports_primary_search
        for source in dispatch_sources
    ):
        raise _SourceSelectionError(
            "No enabled primary search source is available; enrichment-only sources cannot run a search",
            available_sources=tuple(registry.list_unified_sources()),
        )

    pending_enhancement: asyncio.Task[DeferredEnhancement | None] | None = None
    if defer_enhancement:
        exact_only = EnhancedQuery(original_query=query, strategies=list(enhancer.exact_strategies(query)))
        enhanced_query = exact_only
        exact_strategies = _build_deep_strategies(
            query=query,
            provider_neutral_query=provider_neutral_query,
            enhanced_query=exact_only,
            dispatch_sources=dispatch_sources,
            registry=registry,
        )
        pending_enhancement = asyncio.create_task(
            _deferred_enhancement(
                enhancer,
                query=query,
                provider_neutral_query=provider_neutral_query,
                dispatch_sources=list(dispatch_sources),
                registry=registry,
                exact_strategies=exact_strategies,
            )
        )
        deep_strategies = exact_strategies
    else:
        deep_strategies = _build_deep_strategies(
            query=query,
            provider_neutral_query=provider_neutral_query,
            enhanced_query=enhanced_query,
            dispatch_sources=dispatch_sources,
            registry=registry,
        )

    runs_deep = bool(
        request.deep_search and enhanced_query is not None and deep_tier_strategies(request, deep_strategies)
    )

    await progress(3, 10, f"Sources: {', '.join(dispatch_sources)}")
    logger.info("Selected sources: %s", dispatch_sources)

    ranking_mode = request.ranking if request.ranking != "balanced" else DispatchStrategy.get_ranking_mode(analysis)
    ranking_config = ranking_config_for(ranking_mode)

    if matched_entity_names:
        ranking_config.matched_entities = matched_entity_names

    return UnifiedSearchPlan(
        request=request,
        query=query,
        provider_neutral_query=provider_neutral_query,
        analysis=analysis,
        icd_matches=icd_matches,
        enhanced_query=enhanced_query,
        deep_strategies=deep_strategies,
        matched_entity_names=matched_entity_names,
        user_sources=user_sources,
        dispatch_sources=dispatch_sources,
        ranking_config=ranking_config,
        effective_min_year=request.min_year or analysis.year_from,
        effective_max_year=request.max_year or analysis.year_to,
        pending_enhancement=pending_enhancement,
        hybrid_semantic_query=hybrid_semantic_query,
        hybrid_dropped_clauses=hybrid_dropped_clauses,
        runs_deep=runs_deep,
        decisions=plan_decisions(
            request=request,
            analysis=analysis,
            dispatch_sources=dispatch_sources,
            source_choice=SourceChoice(
                profile=dispatch_profile,
                auto_sources=tuple(auto_sources),
                restricted_to_pubmed_syntax=restricted_to_pubmed_syntax,
                preprints_added=tuple(preprints_added),
                hybrid_channels=request.hybrid and user_sources is None,
            ),
            enhancement=enhancement,
            enhancement_basis=enhancement_basis,
            single_pass_basis=None
            if runs_deep
            else _single_pass_basis(
                request,
                enhancement=enhancement,
                enhancement_basis=enhancement_basis,
                enhanced_query=enhanced_query,
            ),
            ranking_mode=ranking_mode,
            channel_weights=_hybrid_channel_weights(dispatch_sources) if request.hybrid else None,
        ),
    )


class _OfflineEnhancer:
    """Plans the entity-independent exact tier and resolves no entities.

    The PubTator3 enhancer resolves entities over the network; a preview that
    must not search uses this stand-in, so planning takes the same branches
    (deferred enhancement, deep tiers) without any provider request.
    """

    exact_strategies = staticmethod(SemanticEnhancer.exact_strategies)

    async def enhance(self, _query: str) -> EnhancedQuery | None:
        return None


async def _no_progress(_current: float, _total: float, _message: str) -> None:
    return None


async def plan_unified_search_offline(
    request: UnifiedSearchRequest,
    *,
    source_registry_factory: Callable[[], Any],
    analyzer_factory: Callable[[], QueryAnalyzer] = QueryAnalyzer,
) -> UnifiedSearchPlan:
    """The plan ``request`` would run, built without any network request.

    Sources, ranking and every decision come from the same planner a search
    uses; only entity resolution is left out, so entity-derived fill tiers are
    absent from ``deep_strategies``.
    """
    plan = await build_unified_search_plan(
        request,
        progress=_no_progress,
        analyzer_factory=analyzer_factory,
        enhancer_factory=_OfflineEnhancer,
        source_registry_factory=source_registry_factory,
    )
    try:
        await plan.resolve_enhancement()
    finally:
        plan.cancel_pending_enhancement()
    return plan


def _hybrid_channel_weights(dispatch_sources: list[str]) -> dict[str, float]:
    """The fusion weight each dispatched hybrid channel receives."""
    return {
        source: DEFAULT_CHANNEL_WEIGHTS.get(source, 1.0) for source in dispatch_sources if source in HYBRID_CHANNELS
    }


async def _enhance_within_budget(enhancer: Any, query: str) -> EnhancedQuery | None:
    """Run PubTator3 enhancement under the planning budget; never raise."""
    try:
        enhanced_query: EnhancedQuery | None = await asyncio.wait_for(
            enhancer.enhance(query), timeout=ENHANCEMENT_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logger.warning("Semantic enhancement timeout - continuing without")
        return None
    except Exception as exc:
        logger.debug("Semantic enhancement skipped (%s)", type(exc).__name__)
        return None
    if enhanced_query and enhanced_query.entities:
        logger.info(
            "Semantic enhancement: %s entities, %s strategies",
            len(enhanced_query.entities),
            len(enhanced_query.strategies),
        )
    return enhanced_query


async def _deferred_enhancement(
    enhancer: Any,
    *,
    query: str,
    provider_neutral_query: str,
    dispatch_sources: list[str],
    registry: Any,
    exact_strategies: list[SearchPlan],
) -> DeferredEnhancement | None:
    """Resolve entities and derive the fill tiers the exact plan left out."""
    enhanced_query = await _enhance_within_budget(enhancer, query)
    if enhanced_query is None:
        return None
    full = _build_deep_strategies(
        query=query,
        provider_neutral_query=provider_neutral_query,
        enhanced_query=enhanced_query,
        dispatch_sources=dispatch_sources,
        registry=registry,
    )
    planned = {(strategy.source, strategy.query, strategy_tier(strategy)) for strategy in exact_strategies}
    fill = tuple(
        strategy
        for strategy in full
        if strategy_tier(strategy) != "exact"
        and (strategy.source, strategy.query, strategy_tier(strategy)) not in planned
    )
    return DeferredEnhancement(
        enhanced_query=enhanced_query,
        matched_entity_names=tuple(entity.resolved_name for entity in enhanced_query.entities),
        fill_strategies=fill,
    )


__all__ = [
    "DeferredEnhancement",
    "UnifiedSearchPlan",
    "_apply_retrieval_capabilities",
    "_build_deep_strategies",
    "_validate_query_dialect",
    "build_unified_search_plan",
    "deep_tier_strategies",
    "plan_unified_search_offline",
    "ProgressReporter",
]
