"""Research Chronicle MCP tools.

Two thin wrappers over :class:`ChronicleService`:

- ``build_research_chronicle`` creates a new, persisted, evidence-backed
  revision from a topic or an explicit PMID list.
- ``read_research_chronicle`` is the read facade: load, list, diff, narrate,
  milestones, compare, and check (historical claims).

The chronicle's primary axis is chronological; branches are a secondary
organizing dimension. Both are projections of the same stored snapshot, with shared
provenance for ``output="timeline"`` and ``output="tree"``. Projection consistency
does not establish the scientific truth of source claims.

Business logic lives in ``pubmed_search.application.chronicle``; these functions
only validate inputs, call the service, persist an artifact, and format text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated, Any, Literal

from mcp.server.mcpserver import Context  # noqa: TC002 - MCPServer needs runtime access for tool context injection
from pydantic import BaseModel, ConfigDict, Field

from pubmed_search.application.chronicle import (
    CHRONICLE_READ_ORDER,
    ChronicleService,
    ChronicleStore,
    SearcherCitationSource,
    chronology_key,
    entry_max_citations,
    landmark_citation_policy,
    landmark_importance_score,
    landmark_rank_key,
    narrate_chronicle,
    observed_max_citations,
)
from pubmed_search.application.chronicle.claims import MAX_CLAIM_TERMS_CHARS, MAX_CLAIMS, HistoricalClaim
from pubmed_search.application.chronicle.seeds import MAX_SEED_LIMIT, MAX_SEEDS
from pubmed_search.application.chronicle.service import ChronicleNoEvidenceError, ChronicleScopeError
from pubmed_search.application.timeline import LandmarkScorer, MilestoneDetector, TimelineBuilder
from pubmed_search.application.timeline.timeline_builder import TimelineRetrievalError
from pubmed_search.infrastructure.decision_model import decision_model_from_settings
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.presentation.mcp_server.tenancy import durable_storage_denied
from pubmed_search.shared.exceptions import APIError, DataError
from pubmed_search.shared.markdown import escape_markdown_code, escape_markdown_text
from pubmed_search.shared.settings import DEFAULT_DATA_DIR, load_settings

from ._common import InputNormalizer, ResponseFormatter, get_last_search_pmids, get_session_manager
from .artifact_memory import (
    artifact_inline_reference,
    artifact_markdown_note,
    artifact_persistence_enabled,
    persist_tool_artifact,
)
from .tool_input import PMIDBatchInput  # noqa: TC001 - runtime MCP schema annotations
from .tool_runtime import safe_log, safe_report_progress

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.domain.entities.chronicle import ChronicleEntry, ChronicleSnapshot
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)

#: Output modes accepted by ``build_research_chronicle``.
BUILD_OUTPUTS = (
    "summary",
    "json",
    "chronicle_map",
    "timeline",
    "tree",
    "graph",
    "evidence",
    "milestones",
    "mermaid",
    "narrative",
    "structure",
)

#: Read actions accepted by ``read_research_chronicle``.
READ_ACTIONS = ("load", "list", "diff", "narrate", "milestones", "compare", "check")

ChronicleOutput = Literal[
    "summary",
    "json",
    "chronicle_map",
    "timeline",
    "tree",
    "graph",
    "evidence",
    "milestones",
    "mermaid",
    "narrative",
    "structure",
]
NarrativeMode = Literal["brief", "full"]

MaxEvents = Annotated[int, Field(ge=1, le=200, description="Maximum Chronicle events")]
PublicationYear = Annotated[int, Field(ge=1000, le=2100, description="Four-digit publication year")]
PositiveRevision = Annotated[int, Field(ge=1, le=2_000_000_000, description="Positive Chronicle revision")]
ListLimit = Annotated[int, Field(ge=1, le=100, description="Maximum Chronicle records")]
TopicText = Annotated[str, Field(min_length=1, max_length=500, pattern=r".*\S.*")]
RecordedOnText = Annotated[
    str,
    Field(
        min_length=10,
        max_length=40,
        pattern=r"^\d{4}-\d{2}-\d{2}([T ][0-9:.+Z-]+)?$",
        description="ISO date or timestamp; a date means the end of that day (UTC)",
    ),
]
ChronicleIdText = Annotated[
    str,
    Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"),
]
ClaimPMID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$", description="PubMed ID (digits)")]
SeedLimit = Annotated[int, Field(ge=1, le=MAX_SEED_LIMIT, description="Related papers kept besides the seeds")]
ClaimTerms = Annotated[
    str,
    Field(
        min_length=1,
        max_length=MAX_CLAIM_TERMS_CHARS,
        pattern=r".*\S.*",
        description="PubMed clause ANDed with the chronicle's topic, e.g. 'children[mh] OR pediatric[tiab]'",
    ),
]


class _StrictChronicleReadRequest(BaseModel):
    """Base contract for one schema-exact Chronicle read operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ChronicleLoadRequest(_StrictChronicleReadRequest):
    action: Literal["load"]
    chronicle_id: ChronicleIdText
    revision: PositiveRevision | None = None
    recorded_on: RecordedOnText | None = None
    output: ChronicleOutput = "summary"


class ChronicleListRequest(_StrictChronicleReadRequest):
    action: Literal["list"]
    topic: TopicText | None = None
    limit: ListLimit = 20


class ChronicleDiffRequest(_StrictChronicleReadRequest):
    action: Literal["diff"]
    chronicle_id: ChronicleIdText
    from_revision: PositiveRevision
    to_revision: PositiveRevision | None = None


class ChronicleNarrateRequest(_StrictChronicleReadRequest):
    action: Literal["narrate"]
    chronicle_id: ChronicleIdText
    revision: PositiveRevision | None = None
    mode: NarrativeMode = "brief"


class ChronicleMilestonesRequest(_StrictChronicleReadRequest):
    action: Literal["milestones"]
    chronicle_id: ChronicleIdText
    revision: PositiveRevision | None = None


CompareTopics = Annotated[list[TopicText], Field(min_length=2, max_length=5)]
CompareChronicleIds = Annotated[list[ChronicleIdText], Field(min_length=2, max_length=5)]


class ChronicleTopicsSelection(_StrictChronicleReadRequest):
    kind: Literal["topics"]
    values: CompareTopics


class ChronicleIdsSelection(_StrictChronicleReadRequest):
    kind: Literal["chronicle_ids"]
    values: CompareChronicleIds


ChronicleCompareSelection = Annotated[
    ChronicleTopicsSelection | ChronicleIdsSelection,
    Field(discriminator="kind"),
]


class ChronicleCompareRequest(_StrictChronicleReadRequest):
    action: Literal["compare"]
    selection: ChronicleCompareSelection


class PrecedesClaim(_StrictChronicleReadRequest):
    """`earlier` was published before `later` (iCite publication years)."""

    kind: Literal["precedes"]
    earlier: ClaimPMID
    later: ClaimPMID


class BuildsOnClaim(_StrictChronicleReadRequest):
    """`pmid` cites `on` directly (iCite reference list, fixed at publication)."""

    kind: Literal["builds_on"]
    pmid: ClaimPMID
    on: ClaimPMID


class OnMainPathClaim(_StrictChronicleReadRequest):
    """`pmid` lies on this revision's main path."""

    kind: Literal["on_main_path"]
    pmid: ClaimPMID
    path: Literal["all_literature", "primary_studies"] = "all_literature"


class RootClaim(_StrictChronicleReadRequest):
    """`pmid` is one of this revision's roots: a reference outside the query that the topic builds on."""

    kind: Literal["root"]
    pmid: ClaimPMID


class PublishedByClaim(_StrictChronicleReadRequest):
    """`pmid` was published by the end of `year`."""

    kind: Literal["published_by"]
    pmid: ClaimPMID
    year: PublicationYear


class EarliestClaim(_StrictChronicleReadRequest):
    """`pmid` is from the first publication year of this revision's population."""

    kind: Literal["earliest_in_population"]
    pmid: ClaimPMID


class NeverCocitedClaim(_StrictChronicleReadRequest):
    """No paper cites both `pmid` and `other` (by `year`, else by the chronicle's cut) in iCite."""

    kind: Literal["never_cocited"]
    pmid: ClaimPMID
    other: ClaimPMID
    year: PublicationYear | None = None


class NoStudyBeforeClaim(_StrictChronicleReadRequest):
    """PubMed has no record of the chronicle's topic matching `terms` (and `design`) published by `year`."""

    kind: Literal["no_study_before"]
    terms: ClaimTerms
    year: PublicationYear
    design: Literal["any", "rct", "primary", "secondary"] = "any"


HistoricalClaimInput = Annotated[
    PrecedesClaim
    | BuildsOnClaim
    | OnMainPathClaim
    | RootClaim
    | PublishedByClaim
    | EarliestClaim
    | NeverCocitedClaim
    | NoStudyBeforeClaim,
    Field(discriminator="kind"),
]


class ChronicleCheckRequest(_StrictChronicleReadRequest):
    action: Literal["check"]
    chronicle_id: ChronicleIdText
    revision: PositiveRevision | None = None
    claims: Annotated[list[HistoricalClaimInput], Field(min_length=1, max_length=MAX_CLAIMS)]


ChronicleReadRequest = Annotated[
    ChronicleLoadRequest
    | ChronicleListRequest
    | ChronicleDiffRequest
    | ChronicleNarrateRequest
    | ChronicleMilestonesRequest
    | ChronicleCompareRequest
    | ChronicleCheckRequest,
    Field(discriminator="action"),
]


def _historical_claim(claim: HistoricalClaimInput) -> HistoricalClaim:
    """Translate one validated claim into the application's claim value."""
    if isinstance(claim, PrecedesClaim):
        return HistoricalClaim(kind="precedes", pmid=claim.earlier, other=claim.later)
    if isinstance(claim, BuildsOnClaim):
        return HistoricalClaim(kind="builds_on", pmid=claim.pmid, other=claim.on)
    if isinstance(claim, OnMainPathClaim):
        return HistoricalClaim(kind="on_main_path", pmid=claim.pmid, path=claim.path)
    if isinstance(claim, PublishedByClaim):
        return HistoricalClaim(kind="published_by", pmid=claim.pmid, year=claim.year)
    if isinstance(claim, NeverCocitedClaim):
        return HistoricalClaim(kind="never_cocited", pmid=claim.pmid, other=claim.other, year=claim.year)
    if isinstance(claim, NoStudyBeforeClaim):
        return HistoricalClaim(
            kind="no_study_before", pmid=None, year=claim.year, terms=claim.terms.strip(), design=claim.design
        )
    return HistoricalClaim(kind=claim.kind, pmid=claim.pmid)


#: How many spine entries the default summary shows.
_SPINE_LIMIT = 12

#: Maximum explicit evidence set accepted in one request.
_MAX_PMIDS = 500

#: Machine-readable Chronicle projections. Errors for these modes remain JSON.
_STRUCTURED_OUTPUTS = frozenset(
    {"json", "chronicle_map", "timeline", "tree", "graph", "evidence", "milestones", "structure"}
)

#: Permit ahead-of-print records dated one year beyond the server clock.
_MAX_PUBLICATION_YEAR = datetime.now(timezone.utc).year + 1

_SAFE_CHRONICLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _tenant_root() -> str:
    """Return the storage root of the current request's tenant.

    Callers that cannot own durable storage are turned away by
    ``durable_storage_denied`` before reaching here, so the root is never None.
    """
    manager = get_session_manager()
    return str(getattr(manager, "data_dir", None) or DEFAULT_DATA_DIR)


def _chronicle_store() -> ChronicleStore:
    """Return the chronicle revision store for the tenant of the current request."""
    return ChronicleStore(f"{_tenant_root()}/chronicles")


def _integrity_lines(learned: list[dict[str, Any]] | None) -> list[str]:
    """Render integrity facts a revision does not reflect as a Markdown section."""
    if not learned:
        return []
    lines = ["", "## Integrity learned outside this revision", ""]
    for item in learned[:20]:
        when = {"after": "after this revision", "before": "before this revision, which missed it"}.get(
            str(item.get("when")), "at an unknown time"
        )
        lines.append(
            f"- PMID {escape_markdown_text(str(item.get('pmid')))}: {escape_markdown_text(str(item.get('status')))}, "
            f"recorded {escape_markdown_text(str(item.get('recorded_at'))[:10])} by "
            f"{escape_markdown_text(str(item.get('producer')))} ({when})"
        )
    if len(learned) > 20:
        lines.append(f"- … {len(learned) - 20} more")
    lines.append("")
    lines.append("The stored revision is not rewritten; rebuild the chronicle to recompute it with these facts.")
    return lines


def _resolve_pmids(pmids: PMIDBatchInput | None) -> list[str]:
    """Parse strict PMID tokens, resolving the ``last`` sentinel via session.

    Chronicle evidence scope must be reproducible.  In particular, DOI text or
    arbitrary mixed identifiers must never be converted to a PMID by deleting
    their non-digit characters.
    """
    if pmids is None:
        return []

    normalized = InputNormalizer.normalize_pmids(pmids)
    if normalized == ["last"]:
        resolved = get_last_search_pmids()
        if not resolved:
            return []
        return InputNormalizer.normalize_pmids(resolved, allow_last=False)
    return normalized


def _build_response_format(output: str) -> str:
    """Return the formatter mode appropriate for a Chronicle build output."""
    return "json" if output in _STRUCTURED_OUTPUTS else "markdown"


def _read_response_format(request: ChronicleReadRequest) -> str:
    """Keep errors machine-readable for read actions whose success is JSON."""
    if isinstance(
        request,
        ChronicleListRequest
        | ChronicleDiffRequest
        | ChronicleMilestonesRequest
        | ChronicleCompareRequest
        | ChronicleCheckRequest,
    ):
        return "json"
    if isinstance(request, ChronicleLoadRequest) and request.output in _STRUCTURED_OUTPUTS:
        return "json"
    return "markdown"


def _validate_year_range(min_year: int | None, max_year: int | None) -> str | None:
    """Validate publication bounds without silently changing the requested scope."""
    for label, year in (("min_year", min_year), ("max_year", max_year)):
        if year is None:
            continue
        if isinstance(year, bool) or not isinstance(year, int):
            return f"{label} must be an integer year"
        if not 1000 <= year <= _MAX_PUBLICATION_YEAR:
            return f"{label} must be between 1000 and {_MAX_PUBLICATION_YEAR}"
    if min_year is not None and max_year is not None and min_year > max_year:
        return "min_year cannot be later than max_year"
    return None


def _parse_recorded_on(value: str) -> datetime | None:
    """Parse a transaction-time bound; a bare date means the end of that day in UTC."""
    text = value.strip()
    try:
        if len(text) == 10:
            day = datetime.fromisoformat(text)
            return day.replace(hour=23, minute=59, second=59, microsecond=999_999, tzinfo=timezone.utc)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _validate_as_of_year(as_of_year: int | None, *, max_year: int | None, has_pmids: bool) -> str | None:
    """Validate the valid-time cut against the rest of the build scope."""
    if as_of_year is None:
        return None
    if isinstance(as_of_year, bool) or not isinstance(as_of_year, int):
        return "as_of_year must be an integer year"
    if not 1000 <= as_of_year <= _MAX_PUBLICATION_YEAR:
        return f"as_of_year must be between 1000 and {_MAX_PUBLICATION_YEAR}"
    if has_pmids:
        return "as_of_year applies to topic chronicles; it cannot cut an explicit PMID or seed set"
    if max_year is not None and max_year > as_of_year:
        return "max_year cannot be later than as_of_year"
    return None


def _validate_seeds(
    raw: object, seeds: list[str], *, has_pmids: bool, seed_limit: object, has_chronicle_id: bool = False
) -> str | None:
    """Validate seed-mode inputs before retrieval begins.

    ``seed_limit`` alone is accepted with a ``chronicle_id``: the stored
    chronicle may be a seed chronicle, and the service checks that once it has
    loaded the stored scope.
    """
    if seed_limit is not None and (
        isinstance(seed_limit, bool) or not isinstance(seed_limit, int) or not 1 <= seed_limit <= MAX_SEED_LIMIT
    ):
        return f"seed_limit must be an integer between 1 and {MAX_SEED_LIMIT}"
    if not raw:
        if seed_limit is not None and not has_chronicle_id:
            return "seed_limit applies only with seed_pmids or the chronicle_id of a seed chronicle"
        return None
    if not seeds:
        return "No usable seed PMIDs resolved"
    if has_pmids:
        return "Pass either pmids or seed_pmids, not both"
    if len(seeds) > MAX_SEEDS:
        return f"At most {MAX_SEEDS} seed PMIDs can be expanded at once"
    return None


def _validate_chronicle_id(chronicle_id: str | None) -> str | None:
    """Validate an optional Chronicle identifier before retrieval begins."""
    if chronicle_id is None:
        return None
    if not isinstance(chronicle_id, str):
        return "chronicle_id must be a string"
    if len(chronicle_id) > 200 or not _SAFE_CHRONICLE_ID_RE.fullmatch(chronicle_id):
        return "chronicle_id must be 1-200 characters using only letters, numbers, '.', '_' or '-'"
    return None


def _optional_string_error(name: str, value: Any, *, max_length: int | None = None) -> str | None:
    """Return a user-facing error for an optional direct-call string input."""
    if value is None:
        return None
    if not isinstance(value, str):
        return f"{name} must be a string"
    if max_length is not None and len(value) > max_length:
        return f"{name} must contain at most {max_length} characters"
    return None


def _artifact_failure() -> dict[str, str]:
    """Return the structured marker used when optional artifact persistence fails."""
    return {
        "status": "failed",
        "warning": "The Chronicle revision was saved, but its session artifact could not be persisted.",
    }


def _format_changes(changes: dict[str, Any]) -> list[str]:
    """Format existing differ categories without treating absence as retirement."""
    entries = changes["entries"]
    evidence = changes["evidence"]
    branches = changes["branches"]
    previous_revision = changes["from_revision"]
    if not (
        entries["added"]
        or entries["not_observed_in_revision"]
        or entries["updated"]
        or evidence["added"]
        or evidence["removed"]
        or evidence["updated"]
        or branches["added"]
        or branches["removed"]
        or branches["updated"]
        or changes["scope_changed"]
        or changes["audit"]["from"] != changes["audit"]["to"]
    ):
        return [f"No changes since revision {previous_revision}.", ""]
    lines = [
        f"## Changes since revision {previous_revision}",
        "",
        f"- Entries: {len(entries['added'])} added, "
        f"{len(entries['not_observed_in_revision'])} not observed, {len(entries['updated'])} updated",
        f"- Evidence: {len(evidence['added'])} added, "
        f"{len(evidence['removed'])} removed, {len(evidence['updated'])} updated",
    ]
    if branches["added"] or branches["removed"] or branches["updated"]:
        lines.append(
            f"- Branches: {len(branches['added'])} added, "
            f"{len(branches['removed'])} removed, {len(branches['updated'])} updated"
        )
    for branch in branches["added_details"]:
        observation = branch["evidence_observation"]
        name = escape_markdown_text(branch["name"])
        if observation["basis"] == "undetermined":
            lines.append(f"- {name}: evidence membership is uncertain. See the revision diff.")
        else:
            lines.append(
                f"- {name}: {len(observation['previously_observed'])} evidence records already in "
                f"revision {previous_revision}, {len(observation['newly_observed'])} newly observed "
                "in this comparison."
            )
    if changes["scope_changed"]:
        lines.append("- Input scope changed; differences may reflect retrieval scope.")
    if changes["audit"]["from"] != changes["audit"]["to"]:
        lines.append(
            f"- Audit: {escape_markdown_text(changes['audit']['from'])}"
            f" to {escape_markdown_text(changes['audit']['to'])}"
        )
    for entry in entries["added"][:5]:
        lines.append(f"- {escape_markdown_text(entry['title'])} `[{escape_markdown_code(entry['entry_id'])}]`")
    lines.append("")
    return lines


def _citation_metrics(snapshot: ChronicleSnapshot) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the stored retrieval provenance and its iCite coverage envelope."""
    timeline_metadata = snapshot.metadata.get("timeline_metadata")
    retrieval = timeline_metadata.get("retrieval") if isinstance(timeline_metadata, dict) else None
    retrieval = retrieval if isinstance(retrieval, dict) else {}
    coverage = retrieval.get("citation_metrics")
    return retrieval, coverage if isinstance(coverage, dict) else {}


def _citation_metrics_line(snapshot: ChronicleSnapshot) -> str | None:
    """Summarize iCite coverage and what the metrics were used for."""
    retrieval, coverage = _citation_metrics(snapshot)
    if not coverage:
        return None
    use = (
        "landmark scoring; the explicit PMID set is not re-ranked"
        if retrieval.get("mode") == "explicit_pmids"
        else f"effective ranking: {retrieval.get('ranking')}"
    )
    return (
        f"Citation metrics (NIH iCite): {coverage.get('status')}, {coverage.get('applied')} of "
        f"{coverage.get('requested')} records with validated metrics ({use})"
    )


def _study_design_line(snapshot: ChronicleSnapshot) -> str | None:
    """Summarize study-design labels and how many are text heuristics."""
    counts: dict[str, int] = {}
    heuristic = 0
    for entry in snapshot.entries:
        design = entry.provenance.get("study_design")
        if not isinstance(design, dict) or design.get("basis") == "no_indexing_metadata":
            continue
        label = str(design.get("label") or "Unclassified")
        counts[label] = counts.get(label, 0) + 1
        heuristic += design.get("heuristic") is True
    if not counts:
        return None
    parts = ", ".join(
        f"{label} {count}" for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    basis = "PubMed publication types and MeSH" + (f"; {heuristic} text heuristic" if heuristic else "")
    return f"Study designs ({basis}): {parts}"


def _highlight_ranking_note(entry: ChronicleEntry, *, coverage_status: Any) -> str:
    """Explain why an entry ranks among the highlights, disclosing missing metrics."""
    importance = landmark_importance_score(entry)
    citations = entry_max_citations(entry)
    if importance is not None:
        policy = landmark_citation_policy(entry)
        if policy in {None, "none"}:
            return f"landmark importance {importance:.2f}; no citation metric for this paper"
        # A field-normalized metric (RCR, NIH percentile) can exist without a
        # citation count; an unobserved count is unknown, never zero.
        observed = observed_max_citations(entry)
        count = f"{observed} iCite citations" if observed is not None else "citation count unknown"
        return f"landmark importance {importance:.2f} (citation impact from {policy}); {count}"
    if citations:
        return f"citation-count fallback {citations}"
    if coverage_status in {"error", "empty"}:
        return "chronological tie-break (iCite metrics unavailable)"
    return "chronological tie-break (citation count zero or unknown)"


def _knowledge_flow_line(snapshot: ChronicleSnapshot) -> str | None:
    """Summarize the stored knowledge-flow structure in one line."""
    structure = snapshot.metadata.get("knowledge_flow")
    if not isinstance(structure, dict):
        return None
    cut = (structure.get("time_model") or {}).get("valid_time", {}).get("cut_year")
    cut_note = f" as published by {cut}" if cut else ""
    if structure.get("status") != "ok":
        reason = structure.get("reason") or "no citation links inside the population"
        return f"Knowledge flow{cut_note}: not available ({reason})"
    population = structure.get("population") or {}
    paths = structure.get("main_path") or {}
    roots = structure.get("roots") or []
    raw_branches = structure.get("branches")
    lines = (raw_branches.get("items") if isinstance(raw_branches, dict) else None) or []
    branch_note = f"; {len(lines)} citation branches" if lines else ""
    return (
        f"Knowledge flow{cut_note}: {population.get('papers', 0)} papers in the population; main path "
        f"{len(paths.get('all_literature') or [])} papers ({len(paths.get('primary_studies') or [])} on the "
        f"primary-study path); {len(roots)} roots outside the query{branch_note}. "
        'Read it with output="structure"'
    )


def _valid_time_line(snapshot: ChronicleSnapshot) -> str | None:
    """Flag a historical reconstruction and what in it is still observed today."""
    valid_time = snapshot.metadata.get("valid_time")
    if not isinstance(valid_time, dict) or valid_time.get("cut_year") is None:
        return None
    return (
        f"As of {valid_time['cut_year']} (historical reconstruction): entries are selected by PubMed relevance, not by "
        "later citations; citation counts shown on entries are observed at build time"
    )


def _format_summary(
    snapshot: ChronicleSnapshot,
    *,
    changes: dict[str, Any] | None = None,
    include_changes: bool = False,
) -> str:
    """Render the compact Markdown index card for a chronicle revision."""
    year_range = snapshot.year_range
    span = f"{year_range[0]}\u2013{year_range[1]}" if year_range else "n/a"
    lineage = snapshot.metadata.get("lineage_diagnostics", {})
    lineage_basis = lineage.get("basis", "unknown") if isinstance(lineage, dict) else "unknown"
    semantic_coverage = lineage.get("semantic_coverage_ratio", 0.0) if isinstance(lineage, dict) else 0.0
    lineage_label = (
        f"semantic topic signals ({float(semantic_coverage):.0%} entry coverage)"
        if lineage_basis == "topic_signals"
        else "research-stage fallback (not semantic topic clustering)"
        if lineage_basis == "research_stage_fallback"
        else str(lineage_basis)
    )
    lines = [
        f"# Research Chronicle: {escape_markdown_text(snapshot.topic)}",
        "",
        f"- Chronicle ID: `{escape_markdown_code(snapshot.chronicle_id)}`",
        f"- Revision: {snapshot.revision} (mode: {escape_markdown_text(snapshot.input_scope.mode)})",
        f"- Entries: {len(snapshot.entries)} across {len(snapshot.branches)} branches",
        f"- Evidence articles: {len(snapshot.evidence_articles)}",
        f"- Year span: {span}",
        f"- Graph: {len(snapshot.graph.nodes)} nodes, {len(snapshot.graph.edges)} edges",
        f"- Lineage basis: {escape_markdown_text(lineage_label)}",
    ]
    for optional_line in (
        _study_design_line(snapshot),
        _citation_metrics_line(snapshot),
        _knowledge_flow_line(snapshot),
        _valid_time_line(snapshot),
    ):
        if optional_line:
            lines.append(f"- {escape_markdown_text(optional_line)}")
    lines.extend([f"- Audit: **{escape_markdown_text(snapshot.audit.status)}**", ""])

    if include_changes and snapshot.revision > 1:
        lines.extend(
            _format_changes(changes)
            if changes is not None
            else ["Change summary unavailable: previous revision could not be read", ""]
        )

    spine = sorted(snapshot.entries, key=chronology_key)
    if spine:
        lines.append("## Chronological Spine")
        lines.append("")
        for entry in spine[:_SPINE_LIMIT]:
            branch_note = f" ({escape_markdown_text(entry.branch_id)})" if entry.branch_id else ""
            lines.append(
                f"- **{escape_markdown_text(entry.time_start)}** {escape_markdown_text(entry.title)}"
                f"{branch_note} `[{escape_markdown_code(entry.entry_id)}]`"
            )
        if len(spine) > _SPINE_LIMIT:
            lines.append(f'- _{len(spine) - _SPINE_LIMIT} further entries; use `output="timeline"` for all._')
        lines.append("")

    if snapshot.branches:
        lines.append("## Research Lines")
        lines.append("")
        for branch in snapshot.branches:
            if branch.entry_ids:
                lines.append(f"- **{escape_markdown_text(branch.name)}** \u2014 {len(branch.entry_ids)} entries")
        lines.append("")

    highlights = sorted(snapshot.entries, key=landmark_rank_key)[:5]
    if highlights:
        coverage_status = _citation_metrics(snapshot)[1].get("status")
        lines.append("## Evidence-informed Highlights")
        lines.append("")
        lines.append(
            "_Quoted sentences are verbatim from each paper's PubMed abstract (extractive, not interpretation); "
            'character offsets index the stored abstract in `output="evidence"`._'
        )
        lines.append("")
        for entry in highlights:
            citations = ", ".join(escape_markdown_code(a.evidence_id) for a in entry.evidence.all_articles)
            citations = citations or "no evidence"
            ranking_note = _highlight_ranking_note(entry, coverage_status=coverage_status)
            lines.append(
                f"- {escape_markdown_text(entry.summary_claim)} "
                f"`[{escape_markdown_code(entry.entry_id)}; {citations}; {escape_markdown_code(ranking_note)}]`"
            )
        lines.append("")

    if snapshot.audit.warnings:
        lines.append("## Completeness Caveats")
        lines.append("")
        lines.extend(f"- {escape_markdown_text(warning)}" for warning in snapshot.audit.warnings)
        lines.append("")

    next_hint = (
        'Next: `read_research_chronicle(request={"action":"load",'
        f'"chronicle_id":"{snapshot.chronicle_id}","output":"mermaid"}})` '
        'for the diagram. Use `output="chronicle_map"` for dated fork candidates, '
        'earlier alternatives and sources to read, or `output="milestones"` for branch representatives.'
    )
    if snapshot.revision > 1:
        next_hint += (
            ' Compare revisions with `read_research_chronicle(request={"action":"diff",'
            f'"chronicle_id":"{snapshot.chronicle_id}","from_revision":{snapshot.revision - 1}}})`'
        )
    lines.append(next_hint)
    return "\n".join(lines)


def _dump_json(payload: Any) -> str:
    """Serialize a JSON rendering, without indentation when it exceeds the response budget.

    A structure for a topic of a thousand papers is tens of thousands of
    characters; a host that saves an oversized result to a file makes the
    agent page through it with file tools. Indentation is the part that can be
    dropped without losing a field.
    """
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    budget = load_settings().response_budget_chars
    if budget and len(text) > budget:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text


def _render_output(snapshot: ChronicleSnapshot, output: str) -> str:
    """Render a snapshot in the requested output mode as tool text."""
    if output == "summary":
        return _format_summary(snapshot)
    rendered = ChronicleService.render(snapshot, output)
    if isinstance(rendered, str):
        return rendered
    return _dump_json(rendered)


def _with_artifact_note(
    body: str,
    artifact: dict[str, Any] | None,
    *,
    output: str,
    persistence_failed: bool = False,
) -> str:
    """Keep outputs parseable while exposing artifact success or failure."""
    note = artifact_markdown_note(artifact)
    if output == "mermaid":
        rendered = _markdown_response_body(body, output=output) + note
        if persistence_failed:
            rendered += "\n\n> ⚠️ The Chronicle revision was saved, but its session artifact could not be persisted."
        return rendered
    if not note:
        if not persistence_failed:
            return body
        if output in _STRUCTURED_OUTPUTS:
            payload = json.loads(body)
            if isinstance(payload, dict):
                payload["artifact"] = _artifact_failure()
                return _dump_json(payload)
        return body + "\n\n> ⚠️ The Chronicle revision was saved, but its session artifact could not be persisted."
    if output in _STRUCTURED_OUTPUTS and artifact:
        payload = json.loads(body)
        if isinstance(payload, dict):
            payload["artifact"] = artifact_inline_reference(artifact)
            return _dump_json(payload)
    return body + note


def _markdown_response_body(body: str, *, output: str) -> str:
    """Wrap Mermaid renderings for Markdown artifacts without altering source files."""
    return f"```mermaid\n{body}\n```" if output == "mermaid" else body


async def _persist_chronicle_artifact(
    snapshot: ChronicleSnapshot,
    *,
    response_markdown: str,
) -> dict[str, Any] | None:
    """Persist the full chronicle revision as a session artifact."""
    files = ChronicleService.build_artifact_files(snapshot, narrative=narrate_chronicle(snapshot, mode="full"))
    files["response.md"] = response_markdown
    raw_lineage = snapshot.metadata.get("lineage_diagnostics")
    lineage_basis = raw_lineage.get("basis") if isinstance(raw_lineage, dict) else None
    return await persist_tool_artifact(
        tool="build_research_chronicle",
        kind="research_chronicle",
        files=files,
        primary_file="snapshot.json",
        summary={
            "schema_version": snapshot.schema_version,
            "chronicle_id": snapshot.chronicle_id,
            "revision": snapshot.revision,
            "topic": snapshot.topic,
            "entry_count": len(snapshot.entries),
            "evidence_count": len(snapshot.evidence_articles),
            "audit_status": snapshot.audit.status,
            "audit": snapshot.audit.to_dict(),
            "lineage_basis": lineage_basis,
            "read_order": list(CHRONICLE_READ_ORDER),
        },
        metadata={
            "schema_version": "research-chronicle-artifact/v1",
            "chronicle_id": snapshot.chronicle_id,
            "revision": snapshot.revision,
        },
    )


def register_chronicle_tools(mcp: MCPServer, searcher: LiteratureSearcher) -> None:
    """Register the research chronicle tools (2 tools)."""
    builder = TimelineBuilder(searcher, MilestoneDetector(), LandmarkScorer())
    citation_source = SearcherCitationSource.from_searcher(searcher)
    # The design classifier's training sample needs PubMed records; without them it trains on the timeline only.
    design_records = searcher if callable(getattr(searcher, "fetch_details", None)) else None

    def service() -> ChronicleService:
        # Resolved per call: the store and the event log are tenant-scoped, so they cannot be captured.
        settings = load_settings()
        return ChronicleService(
            builder,
            _chronicle_store(),
            citation_source,
            SQLiteEventLog(_tenant_root()),
            decision_model=decision_model_from_settings(settings),
            model_design_min_probability=settings.decision_model_design_min_probability,
            design_records=design_records,
            design_classifier=settings.design_classifier,
        )

    @mcp.tool()
    async def build_research_chronicle(
        topic: TopicText | None = None,
        pmids: PMIDBatchInput | None = None,
        max_events: MaxEvents | None = None,
        min_year: PublicationYear | None = None,
        max_year: PublicationYear | None = None,
        chronicle_id: ChronicleIdText | None = None,
        output: ChronicleOutput = "summary",
        as_of_year: PublicationYear | None = None,
        seed_pmids: PMIDBatchInput | None = None,
        seed_limit: SeedLimit | None = None,
        ctx: Context | None = None,
    ) -> str:
        """
        Build a persisted, versioned, evidence-backed Research Chronicle.

        A chronicle is the durable record of how a research topic evolved, and
        the single entry point for research-evolution work (it replaces the older
        one-shot timeline tools). It is stored with a monotonic revision number,
        so re-running it later produces revision N+1 and you can diff revisions
        to see exactly what changed.

        The primary axis is chronological; research branches are a secondary
        organizing dimension. Both come from the same stored snapshot, and
        preserve shared provenance in `output="timeline"` and `output="tree"`.
        Agreement between projections is not independent evidence verification.
        Use `output="chronicle_map"` for potential forks, earlier counterexamples,
        comparative or consensus documents, and annual counts within this revision.

        Every entry carries:
        - a study-design label from PubMed publication types or MeSH design
          descriptors; text-pattern labels are a marked [heuristic] fallback
        - a one-line claim quoting the paper's own abstract conclusion sentence
          (verbatim, with section and character offsets into the stored
          abstract), or a conservative template when no abstract exists
        - supporting / contradicting / updating evidence articles
        - a research branch (lineage) assignment
        - provenance and a confidence score

        Topic and explicit-PMID builds both apply validated NIH iCite metrics
        and report their coverage; an explicit PMID set is never re-ranked.
        Descriptors that restate the topic cannot form branches. The typed
        provenance graph links Topic → Branch → Entry → EvidenceArticle and is
        validated against edge invariants. The audit reports evidence,
        identifier, branch and citation-metric coverage, heuristic labels,
        quote integrity, graph integrity, and chronology gaps, so you always
        know how complete the picture is.

        Each revision also records the knowledge-flow structure of the topic's
        whole PubMed population (not only the ranked entries): the citation
        main paths of all literature and of primary studies (without PubMed
        secondary literature), key routes, roots outside the query (a check on
        its boundary), the research front attached by shared references, the
        translational trajectory, and retracted papers on a main path. Read it
        with `output="structure"`.

        The structure also lists research-gap candidates (`gaps`): pairs of
        lines that share title vocabulary but rarely cite each other, lines
        whose primary studies slowed to a quarter of their earlier rate while
        recent papers still cite them, and gap sentences quoted verbatim from
        recent reviews. Each candidate shows the counts it came from; they are
        leads to judge, not conclusions. Verify the gap statements you write
        with `read_research_chronicle` action "check" (`never_cocited`,
        `no_study_before`).

        `seed_pmids` starts from 1-20 known papers instead of a topic (like a
        citation map): the population becomes the seeds and their most related
        papers by co-citation and shared references (iCite), and the same
        structure, lines and gap candidates are computed on it.

        Args:
            topic: Research topic (drug, gene, disease, intervention).
                   Required unless `pmids` or a stored `chronicle_id` is supplied.
            pmids: Delimited PMIDs, a string array or JSON array string, or "last" to chronicle the previous
                   search results instead of running a new search.
            max_events: Maximum timeline events to consider (topic mode).
                        Omit to inherit the continued revision's value, else 30.
            min_year: Earliest publication year to include (topic mode).
            max_year: Latest publication year to include (topic mode).
            chronicle_id: Continue an existing chronicle (creates revision N+1)
                          instead of deriving the ID from the topic. Passing it
                          alone re-runs the stored scope. Changes can reflect
                          revised indexing as well as newly retrieved papers.
            output: "summary" (default compact Markdown with the chronological
                    spine), "json", "chronicle_map", "timeline", "tree",
                    "graph", "evidence", "milestones", "mermaid" (horizontal
                    time spine with lineage branches), "narrative", or
                    "structure" (knowledge-flow structure of the population).
                    "json", "chronicle_map", "timeline", "tree", "graph",
                    "evidence", "milestones", and "structure" return JSON; the
                    rest return Markdown.
            as_of_year: Rebuild the topic as published by the end of this year
                    (topic mode). Search, population and citation graph stop
                    there; hindsight signals such as retractions stay labelled.
                    Stored as a separate chronicle, so a live history and each
                    historical cut keep their own revisions.
            seed_pmids: 1-20 seed PMIDs (delimited string or array, or "last").
                    Expands them to related papers by co-citation and
                    bibliographic coupling; not combinable with `pmids` or
                    `as_of_year`. `topic` then only names the chronicle.
            seed_limit: Related papers kept besides the seeds (default 300,
                    up to 500). With a seed chronicle's `chronicle_id` alone it
                    re-expands the stored seeds to this size.

        Returns:
            The requested rendering plus an artifact reference (ID, URI, files
            and the call that reads the first) when durable artifact
            persistence is enabled and succeeds. The artifact contains the full
            snapshot, projections, evidence table, milestone analysis, and
            audit regardless of `output`. JSON renderings larger than the
            response budget are sent without indentation. Artifact failure is
            reported but does not roll back the already saved Chronicle
            revision.

        Examples:
            build_research_chronicle(topic="remimazolam")
            build_research_chronicle(pmids="last", topic="My Reading List")
            build_research_chronicle(topic="CAR-T therapy", output="mermaid")
            build_research_chronicle(topic="remimazolam", output="structure")
            build_research_chronicle(topic="remimazolam", as_of_year=2019, output="structure")
            build_research_chronicle(seed_pmids="30292760,32417976", topic="Remimazolam trials", output="structure")
            build_research_chronicle(chronicle_id="remimazolam-9f2b1c4d")
        """
        if not isinstance(output, str):
            return ResponseFormatter.error(
                error="output must be a string",
                suggestion=f"Choose one of: {', '.join(BUILD_OUTPUTS)}",
                tool_name="build_research_chronicle",
            )
        if output not in BUILD_OUTPUTS:
            return ResponseFormatter.error(
                error=f"Unsupported output: {output!r}",
                suggestion=f"Choose one of: {', '.join(BUILD_OUTPUTS)}",
                tool_name="build_research_chronicle",
            )

        response_format = _build_response_format(output)
        for name, value, max_length in (
            ("topic", topic, 500),
            ("chronicle_id", chronicle_id, 200),
        ):
            string_error = _optional_string_error(name, value, max_length=max_length)
            if string_error:
                return ResponseFormatter.error(
                    error=string_error,
                    suggestion="Pass text values exactly as documented by the tool schema",
                    tool_name="build_research_chronicle",
                    output_format=response_format,
                )
        topic = topic.strip() if topic else None
        if max_events is not None and (
            isinstance(max_events, bool) or not isinstance(max_events, int) or not 1 <= max_events <= 200
        ):
            return ResponseFormatter.error(
                error="max_events must be an integer between 1 and 200",
                suggestion="Use 30 for a compact Chronicle or up to 200 for broader coverage",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        year_error = _validate_year_range(min_year, max_year)
        if year_error:
            return ResponseFormatter.error(
                error=year_error,
                suggestion="Use a valid chronological range without reversing its bounds",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        id_error = _validate_chronicle_id(chronicle_id)
        if id_error:
            return ResponseFormatter.error(
                error=id_error,
                suggestion="Use the ID returned by build/list, or omit it to derive one safely",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        as_of_error = _validate_as_of_year(as_of_year, max_year=max_year, has_pmids=bool(pmids or seed_pmids))
        if as_of_error:
            return ResponseFormatter.error(
                error=as_of_error,
                suggestion='Use as_of_year with a topic, e.g. topic="remimazolam", as_of_year=2019',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )

        try:
            pmid_list = list(dict.fromkeys(_resolve_pmids(pmids)))
        except ValueError as exc:
            return ResponseFormatter.error(
                error=str(exc),
                suggestion='Pass explicit PubMed IDs such as pmids="12345678,PMID:23456789"',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        try:
            seed_list = list(dict.fromkeys(_resolve_pmids(seed_pmids)))
        except ValueError as exc:
            return ResponseFormatter.error(
                error=str(exc),
                suggestion='Pass seed PubMed IDs such as seed_pmids="30292760,32417976"',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        seed_error = _validate_seeds(
            seed_pmids, seed_list, has_pmids=bool(pmids), seed_limit=seed_limit, has_chronicle_id=bool(chronicle_id)
        )
        if seed_error:
            return ResponseFormatter.error(
                error=seed_error,
                suggestion='Example: build_research_chronicle(seed_pmids="30292760,32417976", output="structure")',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        if pmids and not pmid_list:
            return ResponseFormatter.error(
                error="No usable PMIDs resolved",
                suggestion='Run a search first, or pass explicit PMIDs like pmids="12345678,23456789"',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        if len(pmid_list) > _MAX_PMIDS:
            return ResponseFormatter.error(
                error=f"At most {_MAX_PMIDS} unique PMIDs can be chronicled at once",
                suggestion="Split the evidence set into narrower topics or smaller saved searches",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        if not topic and not pmid_list and not seed_list and not chronicle_id:
            return ResponseFormatter.error(
                error="Must provide either 'topic' or 'pmids' (or an existing 'chronicle_id' to continue)",
                suggestion='Examples: topic="remimazolam", pmids="last", or chronicle_id="remimazolam-intraoperative-08c229f3"',
                tool_name="build_research_chronicle",
                output_format=response_format,
            )

        denied = durable_storage_denied("build_research_chronicle", output_format=response_format)
        if denied:
            return denied

        try:
            await safe_report_progress(ctx, 1, 3, "Retrieving chronicle evidence...")
            chronicle_service = service()
            snapshot = await chronicle_service.build(
                topic=topic,
                pmids=pmid_list or None,
                max_events=max_events,
                min_year=min_year,
                max_year=max_year,
                chronicle_id=chronicle_id,
                as_of_year=as_of_year,
                seed_pmids=seed_list or None,
                seed_limit=seed_limit,
            )
            await safe_log(
                ctx,
                "info",
                f"Chronicle {snapshot.chronicle_id} revision {snapshot.revision}: "
                f"{len(snapshot.entries)} entries, audit={snapshot.audit.status}",
                logger_name=__name__,
            )

            await safe_report_progress(ctx, 2, 3, "Rendering chronicle projection...")
            if output == "summary":
                changes = await asyncio.to_thread(chronicle_service.changes_since_previous, snapshot)
                body = _format_summary(snapshot, changes=changes, include_changes=True)
            else:
                body = _render_output(snapshot, output)

            await safe_report_progress(ctx, 3, 3, "Persisting chronicle artifact...")
            persistence_expected = artifact_persistence_enabled()
            persistence_failed = False
            try:
                artifact = await _persist_chronicle_artifact(
                    snapshot,
                    response_markdown=_markdown_response_body(body, output=output),
                )
                persistence_failed = persistence_expected and artifact is None
            except Exception as exc:
                logger.warning(
                    "Chronicle revision saved, but artifact preparation or persistence failed (%s)",
                    type(exc).__name__,
                )
                artifact = None
                persistence_failed = True
            return _with_artifact_note(
                body,
                artifact,
                output=output,
                persistence_failed=persistence_failed,
            )

        except (ChronicleNoEvidenceError, TimelineRetrievalError) as exc:
            public_error: DataError | APIError
            if isinstance(exc, ChronicleNoEvidenceError) and seed_list:
                public_error = DataError(
                    "The seeds could not be expanded: iCite has no record of them or could not be read. "
                    "This build saved no revision."
                )
            elif isinstance(exc, ChronicleNoEvidenceError):
                public_error = DataError("The search returned no article evidence. This build saved no revision.")
            else:
                public_error = APIError(
                    "PubMed evidence retrieval failed. This build saved no revision.", retryable=False
                )
            # A stored revision can be read independently of provider availability.
            request = {"action": "load", "chronicle_id": chronicle_id} if chronicle_id else {"action": "list"}
            return ResponseFormatter.error(
                error=public_error,
                suggestion="Use a stored revision if available and cite its revision number.",
                example=f"read_research_chronicle(request={json.dumps(request)})",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        except ChronicleScopeError as exc:
            return ResponseFormatter.error(
                error=str(exc),
                suggestion="Pass seed_limit only when building or rebuilding a seed chronicle",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        except ValueError as exc:
            logger.warning("Chronicle build request failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="Research Chronicle request could not be completed",
                suggestion="Check the topic, PMIDs, and output format",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )
        except Exception as exc:
            logger.warning("Chronicle build failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="Research Chronicle evidence retrieval or persistence failed",
                suggestion="Try a narrower topic or check network connectivity",
                tool_name="build_research_chronicle",
                output_format=response_format,
            )

    @mcp.tool()
    async def read_research_chronicle(
        request: ChronicleReadRequest,
        ctx: Context | None = None,
    ) -> str:
        """
        Read stored Research Chronicles: load, list, diff, narrate, analyze, compare, check.

        This is the read facade over chronicles created by
        `build_research_chronicle`. Chronicles persist across sessions, so you
        can revisit a topic weeks later and see precisely what moved. Because the
        evidence is already stored, analysis and comparison are instant and do
        not re-run any search.

        Actions:
        - "load": read one revision (defaults to latest) in any output format.
          `recorded_on` (ISO date or timestamp) instead loads the revision that
          was current then: what this server had recorded by that time.
          `output="structure"` returns the knowledge-flow structure.
        - "list": list stored chronicles, most recently updated first
        - "diff": compare two revisions — added, not observed/removed from the
          later view, and updated entries, evidence, branches and audit status.
          For each added branch, inspect evidence already in the earlier revision
          and evidence newly observed in this comparison, with publication years.
        - "narrate": render evidence-backed Markdown where every claim carries
          its entry ID and article identifiers
        - "milestones": inspect landmark ranking inputs and a reading sample
          from each branch with evidence, alongside activity and evidence quality
        - "compare": compare 2-5 chronicles side by side, including the evidence
          articles they share and, when they have structures, their main paths
          (compare a live chronicle with its as_of_year cut by Chronicle ID)
        - "check": verify up to 25 historical claims you plan to write, each
          with a verdict (supported, contradicted, not_supported,
          unverifiable) and its evidence. Kinds: precedes (earlier, later),
          builds_on (pmid cites on directly), on_main_path (pmid, path),
          root (pmid), published_by (pmid, year), earliest_in_population
          (pmid), and two gap kinds: never_cocited (pmid, other, optional
          year: no paper cites both, from iCite citing-paper lists) and
          no_study_before (terms, year, design any|rct|primary|secondary:
          PubMed count of the topic AND terms by that year; topic chronicles
          only, the query is returned). Structure claims use the revision's
          stored structure; year and citation claims use iCite. "Supported"
          for a gap claim means the record shows none, not that none exist.
          In an as_of_year chronicle, papers published after the cut are
          flagged as hindsight.

        The required ``request`` discriminator makes invalid field combinations
        unrepresentable. ``compare`` takes one typed ``selection`` containing
        either 2-5 topic strings or 2-5 Chronicle IDs.

        Returns:
            Markdown or JSON text depending on the action and output format.

        Examples:
            read_research_chronicle(request={"action":"list"})
            read_research_chronicle(request={"action":"load","chronicle_id":"remimazolam-9f2b1c4d","output":"tree"})
            read_research_chronicle(request={"action":"load","chronicle_id":"remimazolam-9f2b1c4d","recorded_on":"2026-06-30","output":"structure"})
            read_research_chronicle(request={"action":"diff","chronicle_id":"remimazolam-9f2b1c4d","from_revision":1})
            read_research_chronicle(request={"action":"narrate","chronicle_id":"remimazolam-9f2b1c4d","mode":"full"})
            read_research_chronicle(request={"action":"milestones","chronicle_id":"remimazolam-9f2b1c4d"})
            read_research_chronicle(request={"action":"compare","selection":{"kind":"topics","values":["remimazolam","propofol"]}})
            read_research_chronicle(request={"action":"check","chronicle_id":"remimazolam-9f2b1c4d","claims":[{"kind":"builds_on","pmid":"30292760","on":"26363333"},{"kind":"on_main_path","pmid":"17585216"}]})
            read_research_chronicle(request={"action":"check","chronicle_id":"remimazolam-9f2b1c4d","claims":[{"kind":"no_study_before","terms":"child[mh] OR pediatric[tiab]","year":2020,"design":"rct"}]})
        """
        response_format = _read_response_format(request)

        denied = durable_storage_denied("read_research_chronicle", output_format=response_format)
        if denied:
            return denied

        chronicle_service = service()
        try:
            if isinstance(request, ChronicleListRequest):
                records = await asyncio.to_thread(
                    chronicle_service.list_chronicles,
                    topic=request.topic.strip() if request.topic else None,
                    limit=request.limit,
                )
                if not records:
                    return json.dumps({"total": 0, "chronicles": []}, indent=2, ensure_ascii=False)
                return json.dumps({"total": len(records), "chronicles": records}, indent=2, ensure_ascii=False)

            if isinstance(request, ChronicleCompareRequest):
                requested_topics = (
                    [topic.strip() for topic in request.selection.values]
                    if isinstance(request.selection, ChronicleTopicsSelection)
                    else []
                )
                requested_ids = (
                    list(request.selection.values) if isinstance(request.selection, ChronicleIdsSelection) else []
                )
                requested: list[str] = []
                if requested_topics:
                    match_sets = await asyncio.gather(
                        *(
                            asyncio.to_thread(chronicle_service.find_chronicle_ids_by_topic, requested_topic)
                            for requested_topic in requested_topics
                        )
                    )
                    for requested_topic, matches in zip(requested_topics, match_sets, strict=True):
                        if not matches:
                            return ResponseFormatter.error(
                                error=f"No stored chronicle for exact topic: {requested_topic}",
                                suggestion="Use action='list' to inspect stored topic names, or build it first",
                                tool_name="read_research_chronicle",
                                output_format=response_format,
                            )
                        if len(matches) > 1:
                            return ResponseFormatter.error(
                                error=f"Topic is ambiguous: {requested_topic}",
                                suggestion=f"Pass one of these chronicle IDs explicitly: {', '.join(matches)}",
                                tool_name="read_research_chronicle",
                                output_format=response_format,
                            )
                        requested.append(matches[0])
                else:
                    requested = requested_ids
                requested = list(dict.fromkeys(requested))
                if len(requested) < 2:
                    return ResponseFormatter.error(
                        error="Need at least 2 chronicles to compare, and they must be distinct",
                        suggestion="Pass 2-5 distinct values in the typed comparison selection",
                        tool_name="read_research_chronicle",
                        output_format=response_format,
                    )
                comparison = await asyncio.to_thread(chronicle_service.compare, requested)
                return json.dumps(comparison, indent=2, ensure_ascii=False)

            if isinstance(request, ChronicleDiffRequest):
                delta = await asyncio.to_thread(
                    chronicle_service.diff,
                    request.chronicle_id,
                    request.from_revision,
                    request.to_revision,
                )
                return json.dumps(delta, indent=2, ensure_ascii=False)

            chronicle_id = request.chronicle_id
            revision = request.revision
            recorded_on = request.recorded_on if isinstance(request, ChronicleLoadRequest) else None
            if recorded_on is not None:
                moment = _parse_recorded_on(recorded_on)
                if revision is not None or moment is None:
                    return ResponseFormatter.error(
                        error=(
                            "Pass either revision or recorded_on, not both"
                            if revision is not None
                            else f"recorded_on is not a valid ISO date or timestamp: {recorded_on}"
                        ),
                        suggestion='Example: {"action":"load","chronicle_id":"...","recorded_on":"2026-06-30"}',
                        tool_name="read_research_chronicle",
                        output_format=response_format,
                    )
                snapshot = await asyncio.to_thread(chronicle_service.load_recorded_on, chronicle_id, moment)
                if snapshot is None:
                    revisions = await asyncio.to_thread(chronicle_service.list_revisions, chronicle_id)
                    return ResponseFormatter.error(
                        error=f"No revision of {chronicle_id} had been recorded by {recorded_on}",
                        suggestion=f"Stored revisions: {revisions}" if revisions else "Build the chronicle first",
                        tool_name="read_research_chronicle",
                        output_format=response_format,
                    )
            else:
                snapshot = await asyncio.to_thread(chronicle_service.load, chronicle_id, revision)
            if snapshot is None:
                revisions = await asyncio.to_thread(chronicle_service.list_revisions, chronicle_id)
                return ResponseFormatter.error(
                    error=f"Chronicle revision not found: {chronicle_id} rev {revision or 'latest'}",
                    suggestion=f"Stored revisions: {revisions}" if revisions else "Build the chronicle first",
                    tool_name="read_research_chronicle",
                    output_format=response_format,
                )

            await safe_log(
                ctx,
                "info",
                f"Loaded chronicle {chronicle_id} revision {snapshot.revision}",
                logger_name=__name__,
            )
            if isinstance(request, ChronicleCheckRequest):
                report = await chronicle_service.check(snapshot, [_historical_claim(claim) for claim in request.claims])
                return json.dumps(report, indent=2, ensure_ascii=False)
            if isinstance(request, ChronicleNarrateRequest):
                return chronicle_service.narrate(snapshot, mode=request.mode)
            if isinstance(request, ChronicleMilestonesRequest):
                return _render_output(snapshot, "milestones")
            body = _render_output(snapshot, request.output)
            if request.output in {"summary", "structure"}:
                learned = await asyncio.to_thread(chronicle_service.integrity_learned_elsewhere, snapshot)
                if learned and request.output == "summary":
                    body = "\n".join([body.rstrip("\n"), *_integrity_lines(learned)]) + "\n"
                elif learned is not None and request.output == "structure":
                    payload = json.loads(body)
                    if isinstance(payload, dict):
                        payload["integrity_learned_elsewhere"] = learned
                        body = _dump_json(payload)
            return _markdown_response_body(body, output=request.output)

        except ValueError as exc:
            logger.warning("Chronicle read request failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="Research Chronicle read request could not be completed",
                suggestion="Check the chronicle ID and revision numbers",
                tool_name="read_research_chronicle",
                output_format=response_format,
            )
        except Exception as exc:
            logger.warning("Chronicle read failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="Research Chronicle storage read failed",
                suggestion="Verify the chronicle store is writable",
                tool_name="read_research_chronicle",
                output_format=response_format,
            )

    logger.info("Registered 2 research chronicle tools")


__all__ = ["BUILD_OUTPUTS", "READ_ACTIONS", "register_chronicle_tools"]
