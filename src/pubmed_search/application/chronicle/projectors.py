"""Projections derived from a chronicle snapshot.

The chronicle is the source of truth; timeline, lineage tree, and graph views
are read models generated here. Every projection references the same
``entry_id`` values so agents can cross-link between views.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.entities.chronicle import resolve_chronicle_membership
from pubmed_search.domain.value_objects.article_identifiers import (
    try_normalize_doi,
    try_normalize_pmcid,
    try_normalize_pmid,
)

from .divergence import project_divergence_review
from .flow_branches import align_lexical_branches
from .mermaid import MermaidRenderResult, render_chronicle_mermaid_projection
from .ordering import chronology_key

if TYPE_CHECKING:
    from pubmed_search.domain.entities.chronicle import (
        ChronicleBranch,
        ChronicleEntry,
        ChronicleSnapshot,
        EvidenceArticle,
    )

_MAX_LINEAGE_TREE_DEPTH = 128
_MAX_LINEAGE_TREE_BRANCHES = 10_000
_HISTORICAL_REVIEW_PUBLICATION_TYPES = frozenset(
    {
        "Comparative Study",
        "Consensus Statement",
        "Consensus Development Conference",
        "Consensus Development Conference, NIH",
    }
)


@dataclass(frozen=True)
class _LineageProjectionIndex:
    """Occurrence-aware, cycle-free branch hierarchy used by projections."""

    parent_indices: tuple[int | None, ...]
    child_indices: tuple[tuple[int, ...], ...]
    root_indices: tuple[int, ...]
    traversal_order: tuple[int, ...]
    depths: tuple[int, ...]
    diagnostics: dict[str, Any]


def _index_lineage(branches: list[ChronicleBranch]) -> _LineageProjectionIndex:
    """Resolve branch parents without collapsing duplicate branch IDs."""
    occurrences: dict[str, list[int]] = {}
    for index, branch in enumerate(branches):
        occurrences.setdefault(branch.branch_id, []).append(index)

    duplicate_ids = sorted(branch_id for branch_id, indices in occurrences.items() if len(indices) > 1)
    parent_indices: list[int | None] = [None] * len(branches)
    ambiguous_references: list[dict[str, Any]] = []
    orphan_references: list[dict[str, Any]] = []

    for index, branch in enumerate(branches):
        parent_id = branch.parent_branch_id
        if parent_id is None:
            continue
        candidates = occurrences.get(parent_id, [])
        if len(candidates) == 1:
            parent_indices[index] = candidates[0]
        elif candidates:
            ambiguous_references.append(
                {
                    "branch_index": index,
                    "branch_id": branch.branch_id,
                    "parent_branch_id": parent_id,
                    "candidate_branch_indices": list(candidates),
                }
            )
        else:
            orphan_references.append(
                {
                    "branch_index": index,
                    "branch_id": branch.branch_id,
                    "parent_branch_id": parent_id,
                }
            )

    cycles_broken: list[dict[str, Any]] = []
    resolved: set[int] = set()
    for start in range(len(branches)):
        if start in resolved:
            continue
        path: list[int] = []
        positions: dict[int, int] = {}
        current: int | None = start
        while current is not None and current not in resolved and current not in positions:
            positions[current] = len(path)
            path.append(current)
            current = parent_indices[current]

        if current is not None and current in positions:
            cycle = path[positions[current] :]
            detached = min(cycle)
            parent_indices[detached] = None
            cycles_broken.append(
                {
                    "branch_indices": list(cycle),
                    "branch_ids": [branches[index].branch_id for index in cycle],
                    "detached_branch_index": detached,
                }
            )
        resolved.update(path)

    child_lists: list[list[int]] = [[] for _branch in branches]
    root_indices: list[int] = []
    for index, parent_index in enumerate(parent_indices):
        if parent_index is None:
            root_indices.append(index)
        else:
            child_lists[parent_index].append(index)

    depths = [0] * len(branches)
    traversal_order: list[int] = []
    pending = list(reversed(root_indices))
    while pending:
        index = pending.pop()
        traversal_order.append(index)
        parent_index = parent_indices[index]
        depths[index] = 0 if parent_index is None else depths[parent_index] + 1
        pending.extend(reversed(child_lists[index]))

    max_depth = max(depths, default=0)
    diagnostics = {
        "branch_count": len(branches),
        "duplicate_branch_ids": duplicate_ids,
        "duplicate_branch_id_counts": {branch_id: len(occurrences[branch_id]) for branch_id in duplicate_ids},
        "ambiguous_parent_references": ambiguous_references,
        "orphan_parent_references": orphan_references,
        "cycles_broken": cycles_broken,
        "max_depth": max_depth,
        "depth_limit": _MAX_LINEAGE_TREE_DEPTH,
        "depth_limit_exceeded": max_depth > _MAX_LINEAGE_TREE_DEPTH,
    }
    return _LineageProjectionIndex(
        parent_indices=tuple(parent_indices),
        child_indices=tuple(tuple(indices) for indices in child_lists),
        root_indices=tuple(root_indices),
        traversal_order=tuple(traversal_order),
        depths=tuple(depths),
        diagnostics=diagnostics,
    )


def _entry_sort_key(entry: Any) -> tuple[int, int, int, int, int]:
    """Return the stable ordering shared by Chronicle map rows."""
    return chronology_key(entry)


def _sources_for_review(entries: list[ChronicleEntry]) -> list[dict[str, Any]]:
    """Surface indexed comparisons and consensus documents even when topics cannot be separated."""
    result = []
    for entry in entries:
        types = entry.provenance.get("publication_types")
        if not isinstance(types, list):
            continue
        matches = sorted({t for t in types if isinstance(t, str) and t in _HISTORICAL_REVIEW_PUBLICATION_TYPES})
        if matches:
            result.append(
                {
                    "entry_id": entry.entry_id,
                    "time_start": entry.time_start,
                    "matched_publication_types": matches,
                    "evidence_ids": sorted({article.evidence_id for article in entry.evidence.supporting_articles}),
                }
            )
    return result


def _map_entry_row(entry: Any, global_order: int, branch_order: int | None) -> dict[str, Any]:
    """Return one complete Chronicle map entry row."""
    articles = entry.evidence.all_articles
    return {
        "entry_id": entry.entry_id,
        "year": entry.year,
        "time_start": entry.time_start,
        "title": entry.title,
        "paper_title": articles[0].title if articles else entry.title,
        "entry_type": entry.entry_type.value,
        "status": entry.status.value,
        "global_order": global_order,
        "branch_order": branch_order,
        "evidence_ids": [article.evidence_id for article in articles],
    }


def project_timeline(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Project the chronicle as a chronological timeline.

    Args:
        snapshot: The revision to project.

    Returns:
        A JSON-ready dict with ordered events and per-year counts.
    """
    membership = resolve_chronicle_membership(snapshot)
    ordered_indices = sorted(range(len(snapshot.entries)), key=lambda index: chronology_key(snapshot.entries[index]))
    events: list[dict[str, Any]] = []
    for entry_index in ordered_indices:
        entry = snapshot.entries[entry_index]
        branch_index = membership.branch_index_by_entry[entry_index]
        event = {
            "entry_id": entry.entry_id,
            "year": entry.year,
            "time_start": entry.time_start,
            "time_end": entry.time_end,
            "title": entry.title,
            "entry_type": entry.entry_type.value,
            "status": entry.status.value,
            "branch_id": snapshot.branches[branch_index].branch_id if branch_index is not None else None,
            "declared_branch_id": entry.branch_id,
            "confidence": round(entry.confidence, 3),
            "summary_claim": entry.summary_claim,
            "evidence_ids": [a.evidence_id for a in entry.evidence.all_articles],
        }
        reasons = membership.repair_reasons_by_entry[entry_index]
        if reasons:
            event["membership_repair_reasons"] = list(reasons)
        events.append(event)

    activity: dict[str, int] = {}
    for event in events:
        if event["year"] is not None:
            activity[str(event["year"])] = activity.get(str(event["year"]), 0) + 1

    year_range = snapshot.year_range
    return {
        "projection": "timeline",
        "chronicle_id": snapshot.chronicle_id,
        "revision": snapshot.revision,
        "topic": snapshot.topic,
        "year_range": list(year_range) if year_range else None,
        "total_events": len(events),
        "activity_by_year": activity,
        "events": events,
    }


def project_lineage_tree(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Project the chronicle as a nested branch/lineage tree.

    Args:
        snapshot: The revision to project.

    Returns:
        A JSON-ready dict with root branches, nested children, and any entries
        that could not be assigned to a branch.
    """
    membership = resolve_chronicle_membership(snapshot)
    global_rank = {
        entry_index: order
        for order, entry_index in enumerate(
            sorted(range(len(snapshot.entries)), key=lambda index: chronology_key(snapshot.entries[index]))
        )
    }
    lineage = _index_lineage(snapshot.branches)

    def _node(branch_index: int) -> dict[str, Any]:
        branch = snapshot.branches[branch_index]
        entry_indices = list(membership.branch_entry_indices[branch_index])
        entry_indices.sort(key=lambda index: (chronology_key(snapshot.entries[index]), global_rank[index]))
        entries = [snapshot.entries[index] for index in entry_indices]
        return {
            "branch_id": branch.branch_id,
            "name": branch.name,
            "description": branch.description,
            "parent_branch_id": branch.parent_branch_id,
            "confidence": round(branch.confidence, 3),
            "tags": list(branch.tags),
            "lineage_basis": _tag_value(branch.tags, "lineage_basis"),
            "entry_count": len(entries),
            "entries": [
                {
                    "entry_id": entry.entry_id,
                    "year": entry.year,
                    "title": entry.title,
                    "entry_type": entry.entry_type.value,
                    "status": entry.status.value,
                }
                for entry in entries
            ],
            "children": [],
        }

    roots: list[dict[str, Any]] = []
    projected_indices: set[int] = set()
    pending: list[tuple[int, list[dict[str, Any]], int]] = [
        (branch_index, roots, 0) for branch_index in reversed(lineage.root_indices)
    ]
    while pending and len(projected_indices) < _MAX_LINEAGE_TREE_BRANCHES:
        branch_index, target, depth = pending.pop()
        if depth > _MAX_LINEAGE_TREE_DEPTH:
            continue
        node = _node(branch_index)
        target.append(node)
        projected_indices.add(branch_index)
        if depth == _MAX_LINEAGE_TREE_DEPTH:
            continue
        pending.extend(
            (child_index, node["children"], depth + 1) for child_index in reversed(lineage.child_indices[branch_index])
        )

    projection_diagnostics = dict(lineage.diagnostics)
    truncated_count = len(snapshot.branches) - len(projected_indices)
    projection_diagnostics.update(
        {
            "projected_branch_count": len(projected_indices),
            "truncated_branch_count": truncated_count,
            "branch_limit": _MAX_LINEAGE_TREE_BRANCHES,
            "truncated": truncated_count > 0,
        }
    )
    unassigned_indices = sorted(membership.repaired_entry_indices, key=lambda index: global_rank[index])
    unassigned = [snapshot.entries[index].entry_id for index in unassigned_indices]
    return {
        "projection": "lineage_tree",
        "chronicle_id": snapshot.chronicle_id,
        "revision": snapshot.revision,
        "topic": snapshot.topic,
        "branches": roots,
        "unassigned_entry_ids": unassigned,
        "unassigned_entries": [
            {
                "entry_id": snapshot.entries[index].entry_id,
                "year": snapshot.entries[index].year,
                "time_start": snapshot.entries[index].time_start,
                "title": snapshot.entries[index].title,
                "entry_type": snapshot.entries[index].entry_type.value,
                "status": snapshot.entries[index].status.value,
                "global_order": global_rank[index] + 1,
                "repair_reasons": list(membership.repair_reasons_by_entry[index]),
            }
            for index in unassigned_indices
        ],
        "membership_diagnostics": _membership_diagnostics(snapshot, membership),
        "lineage_diagnostics": snapshot.metadata.get("lineage_diagnostics", {}),
        "projection_diagnostics": projection_diagnostics,
    }


def project_chronicle_map(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Project one horizontal time spine with auditable lineage branches.

    Unlike the separate timeline and tree projections, this read model keeps
    both dimensions in one coordinate contract.  Year anchors form the primary
    horizontal spine.  Every branch records the year at which its first dated
    paper appears, and every paper records both global and within-branch order.
    Renderers use those dates as layout anchors. The review fields expose
    evidence for investigating possible historical divergence separately.
    """
    membership = resolve_chronicle_membership(snapshot)
    ordered_entry_indices = sorted(
        range(len(snapshot.entries)), key=lambda index: _entry_sort_key(snapshot.entries[index])
    )
    ordered_entries = [snapshot.entries[index] for index in ordered_entry_indices]
    global_order = {entry_index: order for order, entry_index in enumerate(ordered_entry_indices, start=1)}
    year_entries: dict[int, list[str]] = {}
    for entry in ordered_entries:
        if entry.year is not None:
            year_entries.setdefault(entry.year, []).append(entry.entry_id)

    lineage = _index_lineage(snapshot.branches)
    branch_entry_indices: list[list[int]] = []
    earliest_descendant: list[tuple[int, Any] | None] = []
    for branch_index, _branch in enumerate(snapshot.branches):
        indices = list(membership.branch_entry_indices[branch_index])
        indices.sort(key=lambda index: (_entry_sort_key(snapshot.entries[index]), global_order[index]))
        branch_entry_indices.append(indices)
        earliest_descendant.append(
            min(
                ((index, snapshot.entries[index]) for index in indices if snapshot.entries[index].year is not None),
                key=lambda item: (_entry_sort_key(item[1]), global_order[item[0]]),
                default=None,
            )
        )

    for branch_index in reversed(lineage.traversal_order):
        parent_index = lineage.parent_indices[branch_index]
        candidate = earliest_descendant[branch_index]
        if parent_index is None or candidate is None:
            continue
        current = earliest_descendant[parent_index]
        if current is None or (_entry_sort_key(candidate[1]), global_order[candidate[0]]) < (
            _entry_sort_key(current[1]),
            global_order[current[0]],
        ):
            earliest_descendant[parent_index] = candidate

    branch_rows: list[dict[str, Any]] = []
    for branch_index, branch in enumerate(snapshot.branches):
        entry_indices = branch_entry_indices[branch_index]
        first_pair = earliest_descendant[branch_index]
        first_index = first_pair[0] if first_pair else None
        first_entry = first_pair[1] if first_pair else None
        branch_rows.append(
            {
                "branch_id": branch.branch_id,
                "name": branch.name,
                "description": branch.description,
                "parent_branch_id": branch.parent_branch_id,
                "lineage_basis": _tag_value(branch.tags, "lineage_basis"),
                "confidence": round(branch.confidence, 3),
                "branch_point": {
                    "year": first_entry.year if first_entry else None,
                    "entry_id": first_entry.entry_id if first_entry else None,
                    "global_order": global_order.get(first_index) if first_index is not None else None,
                },
                "entries": [
                    _map_entry_row(snapshot.entries[index], global_order[index], branch_order)
                    for branch_order, index in enumerate(entry_indices, start=1)
                ],
                "child_branch_ids": [
                    snapshot.branches[child_index].branch_id for child_index in lineage.child_indices[branch_index]
                ],
            }
        )

    repaired_indices = sorted(membership.repaired_entry_indices, key=lambda index: global_order[index])
    repaired_rows = [_map_entry_row(snapshot.entries[index], global_order[index], None) for index in repaired_indices]
    root_branch_ids = [snapshot.branches[index].branch_id for index in lineage.root_indices]
    if repaired_rows:
        first_repaired = next((row for row in repaired_rows if row["year"] is not None), None)
        repair_branch_id = "projection-repaired-unassigned"
        branch_rows.append(
            {
                "branch_id": repair_branch_id,
                "name": "Unassigned / Repaired",
                "description": "Entries whose redundant branch ownership could not be reconciled without guessing.",
                "parent_branch_id": None,
                "lineage_basis": "projection_repair",
                "confidence": 0.0,
                "branch_point": {
                    "year": first_repaired["year"] if first_repaired else None,
                    "entry_id": first_repaired["entry_id"] if first_repaired else None,
                    "global_order": first_repaired["global_order"] if first_repaired else None,
                },
                "entries": repaired_rows,
                "child_branch_ids": [],
                "synthetic": True,
            }
        )
        root_branch_ids.append(repair_branch_id)

    for row in branch_rows:
        years = Counter(entry["year"] for entry in row["entries"])
        row["direct_activity"] = {
            "total_entries": len(row["entries"]),
            "undated_entries": years.pop(None, 0),
            "by_year": [
                {"year": year, "branch_entries": count, "all_revision_entries": len(year_entries[year])}
                for year, count in sorted(years.items())
            ],
        }

    branch_rows.sort(
        key=lambda branch: (
            branch["branch_point"]["global_order"] or len(snapshot.entries) + 1,
            branch["name"].casefold(),
            branch["branch_id"],
        )
    )
    return {
        "projection": "chronicle_map",
        "layout": "horizontal_time_spine_with_lineage_branches",
        "branch_point_semantics": "earliest_dated_entry_in_branch_or_descendants",
        "divergence_review": project_divergence_review(snapshot, membership),
        "chronicle_id": snapshot.chronicle_id,
        "revision": snapshot.revision,
        "topic": snapshot.topic,
        "year_range": list(snapshot.year_range) if snapshot.year_range else None,
        "spine": {
            "orientation": "horizontal",
            "activity_scope": "Counts use direct entry assignments within each year of this revision.",
            "undated_entries": len(ordered_entries) - sum(len(ids) for ids in year_entries.values()),
            "ordered_entry_ids": [entry.entry_id for entry in ordered_entries],
            "year_anchors": [
                {"year": year, "entry_ids": entry_ids} for year, entry_ids in sorted(year_entries.items())
            ],
        },
        "root_branch_ids": root_branch_ids,
        "branches": branch_rows,
        "sources_for_review": _sources_for_review(ordered_entries),
        "unassigned_entry_ids": [snapshot.entries[index].entry_id for index in repaired_indices],
        "unassigned_entries": repaired_rows,
        "membership_diagnostics": _membership_diagnostics(snapshot, membership),
        "lineage_diagnostics": snapshot.metadata.get("lineage_diagnostics", {}),
        "projection_diagnostics": lineage.diagnostics,
        "mermaid_validation": snapshot.metadata.get("mermaid_validation", {}),
    }


def project_graph(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Project the typed provenance graph with invariant violations attached.

    Args:
        snapshot: The revision to project.

    Returns:
        A JSON-ready dict containing nodes, edges, and any invariant violations.
    """
    payload = snapshot.graph.to_dict()
    payload.update(
        {
            "projection": "graph",
            "chronicle_id": snapshot.chronicle_id,
            "revision": snapshot.revision,
            "topic": snapshot.topic,
            "violations": snapshot.graph.validate(),
        }
    )
    return payload


def _fulltext_lookup_source(articles: list[EvidenceArticle]) -> dict[str, str] | None:
    """Choose a consistent identifier from all occurrences of one evidence ID."""
    for kind, normalize in (("pmcid", try_normalize_pmcid), ("pmid", try_normalize_pmid), ("doi", try_normalize_doi)):
        normalized = (normalize(getattr(article, kind)) for article in articles)
        values = {value for value in normalized if value is not None}
        if len(values) == 1:
            return {"kind": kind, "value": values.pop()}
    return None


def project_evidence(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Project the deduplicated evidence table backing the chronicle.

    Args:
        snapshot: The revision to project.

    Returns:
        A JSON-ready dict mapping every evidence article to the entries it backs.
    """
    occurrences: dict[str, list[tuple[str, EvidenceArticle]]] = {}
    for entry in snapshot.entries:
        for article in entry.evidence.all_articles:
            occurrences.setdefault(article.evidence_id, []).append((entry.entry_id, article))

    articles = []
    linked_count = 0
    for group in occurrences.values():
        records = [article for _, article in group]
        row = records[0].to_dict()
        row["backs_entry_ids"] = [entry_id for entry_id, _ in group]
        row["fulltext_lookup_source"] = _fulltext_lookup_source(records)
        for record in records:
            uri = record.fulltext_artifact_uri
            if isinstance(uri, str) and uri.strip():
                row["fulltext_artifact_uri"] = uri
                linked_count += 1
                break
        articles.append(row)
    return {
        "projection": "evidence",
        "chronicle_id": snapshot.chronicle_id,
        "revision": snapshot.revision,
        "topic": snapshot.topic,
        "total_articles": len(articles),
        "articles": articles,
        "fulltext_coverage": {
            "total_evidence_ids": len(articles),
            "with_stored_artifact_uri": linked_count,
            "scope": "stored_artifact_links_in_this_revision",
        },
    }


def render_chronicle_mermaid(snapshot: ChronicleSnapshot) -> str:
    """Render a repaired horizontal time spine with branching research lines."""
    return render_chronicle_mermaid_result(snapshot).source


def render_chronicle_mermaid_result(snapshot: ChronicleSnapshot) -> MermaidRenderResult:
    """Return Mermaid source together with normalization and fallback diagnostics."""
    projection = project_chronicle_map(snapshot)
    # Repaired entries are represented by a visible synthetic branch. Prevent
    # the renderer from also counting them as hidden/unassigned content.
    projection["unassigned_entry_ids"] = []
    return render_chronicle_mermaid_projection(projection)


def _tag_value(tags: list[str], prefix: str) -> str | None:
    marker = f"{prefix}:"
    return next((tag[len(marker) :] for tag in tags if tag.startswith(marker)), None)


def _membership_diagnostics(snapshot: ChronicleSnapshot, membership: Any) -> dict[str, Any]:
    """Return JSON-ready ownership repairs without dropping entry occurrences."""
    repaired = [
        {
            "entry_index": index,
            "entry_id": snapshot.entries[index].entry_id,
            "declared_branch_id": snapshot.entries[index].branch_id,
            "reasons": list(membership.repair_reasons_by_entry[index]),
        }
        for index in membership.repaired_entry_indices
    ]
    return {
        "status": "repaired" if repaired or membership.dangling_memberships else "valid",
        "repaired_entries": repaired,
        "dangling_branch_memberships": [
            {
                "branch_index": branch_index,
                "branch_id": snapshot.branches[branch_index].branch_id,
                "entry_id": entry_id,
            }
            for branch_index, entry_id in membership.dangling_memberships
        ],
    }


def project_structure(snapshot: ChronicleSnapshot) -> dict[str, Any]:
    """Return the revision's knowledge-flow structure with both time axes.

    Valid time is the population's cut (``time_model.valid_time.cut_year``,
    ``None`` for the live topic); transaction time is when this revision was
    recorded. Together they place the structure on the bitemporal plane:
    "what this server recorded at ``recorded_at`` about the topic as published
    by ``cut_year``".
    """
    stored = snapshot.metadata.get("knowledge_flow")
    header: dict[str, Any] = {
        "chronicle_id": snapshot.chronicle_id,
        "revision": snapshot.revision,
        "topic": snapshot.topic,
    }
    transaction_time = {"recorded_at": snapshot.updated_at, "revision": snapshot.revision}
    if not isinstance(stored, dict):
        return {
            **header,
            "status": "not_computed",
            "reason": "This revision was recorded without a citation source, so it has no knowledge-flow structure.",
            "time_model": {"transaction_time": transaction_time},
            "next": "Rebuild the chronicle to record a structure for the current population.",
        }
    structure = dict(stored)
    time_model = dict(structure.get("time_model") or {})
    time_model["transaction_time"] = transaction_time
    structure["time_model"] = time_model
    entry_by_pmid: dict[str, str] = {}
    for entry in sorted(snapshot.entries, key=chronology_key):
        for article in entry.evidence.all_articles:
            if article.pmid:
                entry_by_pmid.setdefault(article.pmid, entry.entry_id)
    raw_papers = structure.get("papers")
    if isinstance(raw_papers, dict):
        structure["papers"] = {
            pmid: {**paper, "entry_id": entry_by_pmid[pmid]} if pmid in entry_by_pmid else paper
            for pmid, paper in raw_papers.items()
            if isinstance(paper, dict)
        }
        paths = value if isinstance(value := structure.get("main_path"), dict) else {}
        structure["entry_coverage"] = {
            name: {
                "papers": len(path),
                "chronicle_entries": sum(1 for pmid in path if pmid in entry_by_pmid),
            }
            for name in ("all_literature", "primary_studies")
            if isinstance(path := paths.get(name), list)
        }
    branches = structure.get("branches")
    entry_papers = branches.get("entry_papers") if isinstance(branches, dict) else None
    by_branch = entry_papers.get("by_branch") if isinstance(entry_papers, dict) else None
    if isinstance(branches, dict) and isinstance(by_branch, dict):
        entries_by_id = {entry.entry_id: entry for entry in snapshot.entries}
        lexical = [
            (
                branch.branch_id,
                branch.name,
                [
                    article.pmid
                    for entry_id in branch.entry_ids
                    if (member := entries_by_id.get(entry_id)) is not None
                    for article in member.evidence.all_articles
                    if article.pmid
                ],
            )
            for branch in snapshot.branches
        ]
        structure["branches"] = {
            **branches,
            "lexical_alignment": align_lexical_branches(
                lexical, {str(key): [str(pmid) for pmid in value] for key, value in by_branch.items()}
            ),
        }
    return {**header, **structure}


__all__ = [
    "project_chronicle_map",
    "project_evidence",
    "project_graph",
    "project_lineage_tree",
    "project_structure",
    "project_timeline",
    "render_chronicle_mermaid",
    "render_chronicle_mermaid_result",
]
