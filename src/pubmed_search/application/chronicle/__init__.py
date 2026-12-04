"""Research Chronicle application services.

The chronicle is the durable, versioned, evidence-backed record of how a
research topic evolved. Timeline, lineage tree, provenance graph, narrative,
and delta reports are projections of a stored ``ChronicleSnapshot``.

Usage:
    >>> service = ChronicleService(timeline_builder, ChronicleStore(data_dir))
    >>> snapshot = await service.build(topic="remimazolam")
    >>> service.render(snapshot, "timeline")["total_events"]
"""

from __future__ import annotations

from .analytics import (
    analyze_milestones,
    compare_chronicles,
    entry_max_citations,
    landmark_citation_policy,
    landmark_importance_score,
    landmark_rank_key,
    observed_max_citations,
)
from .assembler import assemble_chronicle, derive_chronicle_id
from .audit import REQUIRED_ARTIFACT_FILES, audit_chronicle
from .citation_source import SearcherCitationSource
from .differ import diff_chronicles
from .graph import build_chronicle_graph
from .lineage import build_chronicle_lineage
from .mermaid import (
    MermaidRenderResult,
    mermaid_label,
    render_chronicle_mermaid_projection,
    validate_mermaid_source,
)
from .narrator import narrate_chronicle
from .ordering import chronology_key
from .projectors import (
    project_chronicle_map,
    project_evidence,
    project_graph,
    project_lineage_tree,
    project_structure,
    project_timeline,
    render_chronicle_mermaid,
    render_chronicle_mermaid_result,
)
from .service import (
    CHRONICLE_ARTIFACT_FILES,
    CHRONICLE_READ_ORDER,
    ChronicleCitationSource,
    ChronicleEvidenceProvider,
    ChronicleService,
)
from .store import ChronicleStore

__all__ = [
    "CHRONICLE_ARTIFACT_FILES",
    "CHRONICLE_READ_ORDER",
    "REQUIRED_ARTIFACT_FILES",
    "ChronicleCitationSource",
    "ChronicleEvidenceProvider",
    "MermaidRenderResult",
    "ChronicleService",
    "ChronicleStore",
    "analyze_milestones",
    "assemble_chronicle",
    "audit_chronicle",
    "build_chronicle_lineage",
    "build_chronicle_graph",
    "compare_chronicles",
    "entry_max_citations",
    "landmark_citation_policy",
    "chronology_key",
    "derive_chronicle_id",
    "diff_chronicles",
    "narrate_chronicle",
    "mermaid_label",
    "landmark_importance_score",
    "landmark_rank_key",
    "observed_max_citations",
    "project_chronicle_map",
    "project_evidence",
    "project_graph",
    "project_lineage_tree",
    "project_structure",
    "project_timeline",
    "render_chronicle_mermaid",
    "render_chronicle_mermaid_projection",
    "render_chronicle_mermaid_result",
    "SearcherCitationSource",
    "validate_mermaid_source",
]
