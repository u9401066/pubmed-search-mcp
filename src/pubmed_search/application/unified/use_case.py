"""Application-owned orchestration for a normal unified-search run.

The use case coordinates request-independent planning and execution through
explicit ports. It deliberately knows nothing about MCP contexts, serialized
tool responses, session journals, or artifact persistence; those are adapter
concerns handled after this use case returns its typed outcome.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from pubmed_search.application.search.mesh_correction import MeshCorrectionService
    from pubmed_search.application.search.query_analyzer import QueryAnalyzer
    from pubmed_search.application.search.semantic_enhancer import EnhancedQuery, SearchPlan
    from pubmed_search.application.search.source_models import SourceSearchPage
    from pubmed_search.domain.entities.article import UnifiedArticle
    from pubmed_search.shared.source_contracts import SourceAdapterError, SourceAdapterResult

    from .execution import UnifiedSearchExecutionResult
    from .helpers import RelaxationResult, SearchDepthMetrics
    from .mesh_correction import ExactQueryCorrector
    from .planning import UnifiedSearchPlan
    from .request import UnifiedSearchRequest

    #: ``runner(query, limit, min_year, max_year, options)``: one source search.
    SearchRunner = Callable[
        [str, int, int | None, int | None, dict[str, Any]],
        Awaitable[SourceAdapterResult[UnifiedArticle]],
    ]
    #: Fill tiers whose entity resolution was still running when the exact tier started.
    DeferredStrategies = Callable[[], Awaitable[tuple[EnhancedQuery, list[SearchPlan]] | None]]
    #: ``(results, depth_metrics, pubmed_total, source_api_counts, source_errors)``.
    DeepSearchOutcome = tuple[
        list[list[UnifiedArticle]],
        SearchDepthMetrics,
        int | None,
        dict[str, tuple[int, int | None]],
        list[SourceAdapterError],
    ]


class ProgressPort(Protocol):
    """Report bounded use-case progress without depending on MCP."""

    async def __call__(self, progress: float, total: float, message: str) -> None:
        """Report one progress update."""


class PlanObserverPort(Protocol):
    """Observe a completed plan before external source execution starts."""

    async def __call__(self, plan: UnifiedSearchPlan) -> None:
        """Receive one immutable planning handoff."""


class SourceBrokerPort(Protocol):
    """Execute source I/O through an outer-layer adapter."""

    def build_search_functions(self) -> Mapping[str, SearchRunner]:
        """Return exact source-key to typed-runner bindings."""

    async def execute_deep_search(
        self,
        enhanced_query: EnhancedQuery,
        limit: int,
        min_year: int | None,
        max_year: int | None,
        advanced_filters: dict[str, Any],
        *,
        strategies: list[SearchPlan],
        eligibility: Callable[[UnifiedArticle], bool] | None = None,
        allow_broadening: bool = True,
        exact_query_corrector: ExactQueryCorrector | None = None,
        deferred_strategies: DeferredStrategies | None = None,
    ) -> DeepSearchOutcome:
        """Execute a bounded precision-first multi-strategy search."""

    async def auto_relax(
        self,
        query: str,
        limit: int,
        min_year: int | None,
        max_year: int | None,
        advanced_filters: dict[str, Any],
    ) -> RelaxationResult | None:
        """Execute bounded PubMed query relaxation through the broker's PubMed runner."""

    async def why_nothing(self, query: str) -> list[str]:
        """Say which part of a PubMed query without hits empties it, one line per finding."""

    async def search_related_trials(self, query: str, *, limit: int) -> SourceSearchPage[dict[str, Any]]:
        """Execute the optional ClinicalTrials.gov adjunct."""


SourceAutoDispatchProfile = Literal[
    "lookup_identifier",
    "lookup",
    "simple",
    "moderate",
    "complex_comparison",
    "complex_systematic",
    "complex_default",
    "ambiguous",
]


class SourceRegistryPort(Protocol):
    """Application view of source capabilities and exact source selection."""

    def list_auto_dispatch_sources(self, profile: SourceAutoDispatchProfile) -> list[str]:
        """Return enabled sources for one application dispatch profile."""

    def filter_unified_sources(self, sources: list[str]) -> list[str]:
        """Return enabled canonical sources from an ordered candidate list."""

    def resolve_unified_sources(self, expression: str, *, auto_sources: list[str]) -> Any:
        """Resolve an exact source expression."""

    def list_unified_sources(self) -> list[str]:
        """Return enabled selectable source keys."""

    def get(self, value: str) -> Any:
        """Return one source definition, if registered."""

    def is_enabled(self, value: str) -> bool:
        """Return whether one canonical source is enabled."""


class EnrichmentReportPort(Protocol):
    """Typed diagnostic projection returned by an enrichment adapter."""

    def to_diagnostic(self) -> dict[str, Any]:
        """Return stable non-sensitive coverage diagnostics."""


class EnrichmentPort(Protocol):
    """Apply optional provider enrichments outside the application layer."""

    async def enrich(
        self,
        articles: list[UnifiedArticle],
        *,
        include_crossref: bool,
        include_journal_metrics: bool,
        include_unpaywall: bool,
    ) -> EnrichmentReportPort:
        """Enrich selected candidates and report typed coverage."""


@dataclass(eq=False)
class SourceSelectionError(ValueError):
    """Application error for invalid or unavailable source selections."""

    message: str
    invalid_sources: tuple[str, ...] = field(default_factory=tuple)
    unavailable_sources: tuple[str, ...] = field(default_factory=tuple)
    available_sources: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        super().__init__(self.message)


class UnifiedSearchPlannerPort(Protocol):
    """Turn one normalized request into an executable plan."""

    async def __call__(
        self,
        request: UnifiedSearchRequest,
        *,
        progress: ProgressPort,
        analyzer_factory: Callable[[], QueryAnalyzer],
        enhancer_factory: Callable[[], Any],
        source_registry_factory: Callable[[], Any],
    ) -> UnifiedSearchPlan:
        """Build a plan through injected analysis and registry boundaries."""


class UnifiedSearchExecutorPort(Protocol):
    """Execute one application plan through typed source runners."""

    async def __call__(
        self,
        plan: UnifiedSearchPlan,
        *,
        progress: ProgressPort,
        source_broker: SourceBrokerPort,
        enrichment: EnrichmentPort,
        source_registry: Any,
        mesh_correction: MeshCorrectionService | None = None,
    ) -> UnifiedSearchExecutionResult:
        """Return typed execution state without formatting or persistence."""


@dataclass(frozen=True, slots=True)
class UnifiedSearchOutcome:
    """Typed handoff from the application use case to an outer adapter."""

    request: UnifiedSearchRequest
    plan: UnifiedSearchPlan
    execution: UnifiedSearchExecutionResult


class UnifiedSearchUseCase:
    """Coordinate planning, source binding, and execution for unified search."""

    def __init__(
        self,
        *,
        planner: UnifiedSearchPlannerPort,
        executor: UnifiedSearchExecutorPort,
        source_broker: SourceBrokerPort,
        enrichment: EnrichmentPort,
        analyzer_factory: Callable[[], QueryAnalyzer],
        enhancer_factory: Callable[[], Any],
        source_registry_factory: Callable[[], Any],
        fulltext_prefetch: Callable[[Sequence[UnifiedArticle]], dict[str, Any]] | None = None,
        mesh_correction: MeshCorrectionService | None = None,
    ) -> None:
        self._planner = planner
        self._executor = executor
        self._source_broker = source_broker
        self._enrichment = enrichment
        self._analyzer_factory = analyzer_factory
        self._enhancer_factory = enhancer_factory
        self._source_registry_factory = source_registry_factory
        self._fulltext_prefetch = fulltext_prefetch
        self._mesh_correction = mesh_correction

    async def plan(self, request: UnifiedSearchRequest, *, progress: ProgressPort) -> UnifiedSearchPlan:
        """Propose a plan and its decisions without searching any source.

        Entity resolution that planning deferred is completed (within its own
        budget) so the proposal lists every strategy the search would run.
        """
        plan = await self._planner(
            request,
            progress=progress,
            analyzer_factory=self._analyzer_factory,
            enhancer_factory=self._enhancer_factory,
            source_registry_factory=self._source_registry_factory,
        )
        try:
            await plan.resolve_enhancement()
        finally:
            plan.cancel_pending_enhancement()
        return plan

    async def execute(
        self,
        request: UnifiedSearchRequest,
        *,
        progress: ProgressPort,
        plan_observer: PlanObserverPort | None = None,
    ) -> UnifiedSearchOutcome:
        """Plan and execute a normal search without presentation side effects."""
        registry = self._source_registry_factory()
        plan = await self._planner(
            request,
            progress=progress,
            analyzer_factory=self._analyzer_factory,
            enhancer_factory=self._enhancer_factory,
            source_registry_factory=lambda: registry,
        )
        if plan_observer is not None:
            await plan_observer(plan)
        execution = await self._executor(
            plan,
            progress=progress,
            source_broker=self._source_broker,
            enrichment=self._enrichment,
            source_registry=registry,
            mesh_correction=self._mesh_correction,
        )
        if request.fulltext == "prefetch" and self._fulltext_prefetch is not None:
            try:
                metadata = self._fulltext_prefetch(execution.ranked)
            except Exception:
                # Optional speculation must not turn successful search results into an error.
                metadata = {"mode": "prefetch", "status": "unavailable", "articles": []}
            execution.enrichment_metadata["fulltext_prefetch"] = metadata
        return UnifiedSearchOutcome(request=request, plan=plan, execution=execution)


__all__ = [
    "EnrichmentPort",
    "EnrichmentReportPort",
    "PlanObserverPort",
    "ProgressPort",
    "SourceSelectionError",
    "SourceBrokerPort",
    "SourceRegistryPort",
    "UnifiedSearchExecutorPort",
    "UnifiedSearchOutcome",
    "UnifiedSearchPlannerPort",
    "UnifiedSearchUseCase",
]
