"""The choices one unified search makes, recorded as data.

Design:
    The planner makes choices the caller never sees: which sources an
    exploratory query reaches, whether a year range was read out of the query
    text, whether the query is broadened when it finds nothing, which ranking
    a comparison gets.  Each choice becomes one :class:`PlanDecision` stating
    what was chosen, who chose it, why, and the existing ``unified_search``
    argument that changes it.

    The table is the contract between the server and whoever decides: the
    built-in defaults, the calling agent, a configuration, or an optional
    decision model.  ``dry_run`` returns it before any source is searched, so
    an agent can amend a decision through its override argument and run the
    search; the run journal and the search artifact keep it for
    reproducibility.

Maintenance:
    A decision describes a choice; it never makes one.  Planning code decides,
    then calls :func:`plan_decisions` with what it decided.  Invariants
    (validation, quotas, data rights, identity, output bounds) are not
    decisions and never appear here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from pubmed_search.application.search.query_analyzer import AnalyzedQuery

    from .request import UnifiedSearchRequest

DecisionOrigin = Literal["default", "agent", "config", "model"]
EnhancementDecision = Literal["run", "deferred", "skipped"]

DECISION_POINTS = (
    "sources",
    "year_range",
    "semantic_enhancement",
    "deep_search",
    "broadening",
    "mesh_correction",
    "ranking",
    "channel_weights",
)


@dataclass(frozen=True, slots=True)
class PlanDecision:
    """One choice in a search plan, with who made it and how to change it."""

    point: str
    value: Any
    decided_by: DecisionOrigin
    basis: str
    override: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "point": self.point,
            "value": list(self.value) if isinstance(self.value, tuple) else self.value,
            "decided_by": self.decided_by,
            "basis": self.basis,
        }
        if self.override:
            payload["override"] = self.override
        return payload


@dataclass(frozen=True, slots=True)
class SourceChoice:
    """How the planner arrived at the dispatched source list."""

    profile: str
    auto_sources: tuple[str, ...]
    restricted_to_pubmed_syntax: bool = False
    preprints_added: tuple[str, ...] = ()
    hybrid_channels: bool = False


def plan_decisions(
    *,
    request: UnifiedSearchRequest,
    analysis: AnalyzedQuery,
    dispatch_sources: list[str],
    source_choice: SourceChoice,
    enhancement: EnhancementDecision,
    enhancement_basis: str,
    ranking_mode: str,
    channel_weights: dict[str, float] | None,
    single_pass_basis: str | None = None,
) -> tuple[PlanDecision, ...]:
    """Describe the choices a finished plan made, in :data:`DECISION_POINTS` order.

    ``single_pass_basis`` is the planner's reason when a request that allows
    deep search still runs one pass per source (``plan.runs_deep`` is false).
    """
    decisions = [
        _sources_decision(request, analysis, dispatch_sources, source_choice),
    ]
    year = _year_decision(request, analysis)
    if year is not None:
        decisions.append(year)
    decisions.append(
        PlanDecision(
            point="semantic_enhancement",
            value=enhancement,
            decided_by="default",
            basis=enhancement_basis,
        )
    )
    decisions.append(_deep_search_decision(request, single_pass_basis))
    decisions.append(_broadening_decision(request))
    if "pubmed" in dispatch_sources:
        decisions.append(_mesh_correction_decision(request))
    decisions.append(_ranking_decision(request, analysis, ranking_mode))
    if request.hybrid and channel_weights is not None:
        decisions.append(
            PlanDecision(
                point="channel_weights",
                value=dict(channel_weights),
                decided_by="default",
                basis="PubMed's controlled indexing counts double when channels are fused by rank; others count once",
            )
        )
    return tuple(decisions)


def _analysis_label(analysis: AnalyzedQuery) -> str:
    return f"complexity={analysis.complexity.value}, intent={analysis.intent.value}"


def _sources_decision(
    request: UnifiedSearchRequest,
    analysis: AnalyzedQuery,
    dispatch_sources: list[str],
    choice: SourceChoice,
) -> PlanDecision:
    if request.sources is not None:
        basis = f"sources={request.sources!r} from the request"
        decided_by: DecisionOrigin = "agent"
    else:
        basis = f"profile '{choice.profile}' ({_analysis_label(analysis)})"
        decided_by = "default"
    notes = []
    if choice.hybrid_channels:
        notes.append("hybrid channels")
    if choice.preprints_added:
        notes.append(f"preprints added: {', '.join(choice.preprints_added)}")
    if choice.restricted_to_pubmed_syntax:
        notes.append("PubMed field tags keep the search on PubMed")
    if request.retrieval_mode != "auto":
        notes.append(f"limited to sources supporting retrieval mode '{request.retrieval_mode}'")
    if notes:
        basis = f"{basis}; {'; '.join(notes)}"
    return PlanDecision(
        point="sources",
        value=tuple(dispatch_sources),
        decided_by=decided_by,
        basis=basis,
        override='sources="pubmed,openalex" or sources="auto,-semantic_scholar"',
    )


def _year_decision(request: UnifiedSearchRequest, analysis: AnalyzedQuery) -> PlanDecision | None:
    min_year = request.min_year or analysis.year_from
    max_year = request.max_year or analysis.year_to
    if min_year is None and max_year is None:
        return None
    requested = request.min_year is not None or request.max_year is not None
    inferred = (request.min_year is None and analysis.year_from is not None) or (
        request.max_year is None and analysis.year_to is not None
    )
    if requested and not inferred:
        decided_by: DecisionOrigin = "agent"
        basis = "year filter from the request"
    elif requested:
        decided_by = "agent"
        basis = "year filter from the request, completed from the query text"
    else:
        decided_by = "default"
        basis = "read from the query text"
    return PlanDecision(
        point="year_range",
        value={"min_year": min_year, "max_year": max_year},
        decided_by=decided_by,
        basis=basis,
        override='filters="year:2015-2024"',
    )


def _deep_search_decision(request: UnifiedSearchRequest, single_pass_basis: str | None) -> PlanDecision:
    if request.deep_search and single_pass_basis is not None:
        return PlanDecision(point="deep_search", value="off", decided_by="default", basis=single_pass_basis)
    if request.deep_search:
        return PlanDecision(
            point="deep_search",
            value="on",
            decided_by="default",
            basis="each planned source runs the exact query first; variants only fill gaps",
            override='options="shallow"',
        )
    if request.retrieval_mode != "auto":
        basis = f"retrieval mode '{request.retrieval_mode}' is a complete provider contract"
    else:
        basis = "options shallow or compact"
    return PlanDecision(point="deep_search", value="off", decided_by="agent", basis=basis)


def _broadening_decision(request: UnifiedSearchRequest) -> PlanDecision:
    if request.auto_relax:
        return PlanDecision(
            point="broadening",
            value="precision_first",
            decided_by="default",
            basis="broaden only when the exact query leaves the requested limit unfilled; disclosed per tier",
            override='options="no_relax"',
        )
    if request.runs_as_written and request.retrieval_mode != "systematic":
        return PlanDecision(
            point="broadening",
            value="off",
            decided_by="default",
            basis="field tags and Boolean operators are searched as written",
            override='options="relax"',
        )
    basis = "systematic retrieval never broadens" if request.retrieval_mode == "systematic" else "options no_relax"
    return PlanDecision(point="broadening", value="off", decided_by="agent", basis=basis)


def _mesh_correction_decision(request: UnifiedSearchRequest) -> PlanDecision:
    if request.mesh_correction:
        return PlanDecision(
            point="mesh_correction",
            value="on",
            decided_by="default",
            basis="MeSH clauses PubMed cannot resolve are corrected and disclosed",
            override='options="no_mesh_correction"',
        )
    return PlanDecision(
        point="mesh_correction",
        value="off",
        decided_by="agent",
        basis="options no_mesh_correction",
    )


def _ranking_decision(request: UnifiedSearchRequest, analysis: AnalyzedQuery, mode: str) -> PlanDecision:
    if request.ranking != "balanced":
        return PlanDecision(
            point="ranking",
            value=mode,
            decided_by="agent",
            basis=f"ranking={request.ranking!r} from the request",
            override='ranking="balanced" restores the automatic choice',
        )
    return PlanDecision(
        point="ranking",
        value=mode,
        decided_by="default",
        basis=f"chosen from the query ({_analysis_label(analysis)})",
        override='ranking="impact", "recency" or "quality"',
    )


def decisions_payload(decisions: Any) -> list[dict[str, Any]]:
    """Serialize a plan's decisions; tolerate plans built before decisions existed."""
    return [decision.to_dict() for decision in list(decisions or ()) if isinstance(decision, PlanDecision)]


__all__ = [
    "DECISION_POINTS",
    "DecisionOrigin",
    "EnhancementDecision",
    "PlanDecision",
    "SourceChoice",
    "decisions_payload",
    "plan_decisions",
]
