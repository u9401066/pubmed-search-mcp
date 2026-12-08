"""Revision deltas between two chronicle snapshots.

A chronicle is only useful over time if you can see what changed. The differ
reports scope, entry, evidence-role, and branch-structure changes so an agent
can explain what is new without mistaking a changed search scope for retirement.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.domain.entities.chronicle import resolve_chronicle_membership

from .assembler import canonical_topic_key
from .highlights import abstract_digest
from .ordering import chronology_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pubmed_search.domain.entities.chronicle import (
        ChronicleBranch,
        ChronicleEntry,
        ChronicleSnapshot,
        EvidenceArticle,
        EvidenceBundle,
    )


def _mapping_changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return deterministic field-level changes between JSON-ready mappings."""
    return {
        key: {"from": before.get(key), "to": after.get(key)}
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    }


def _evidence_roles(bundle: EvidenceBundle) -> dict[str, list[EvidenceArticle]]:
    """Return evidence articles keyed by their semantic role."""
    return {
        "supporting": bundle.supporting_articles,
        "contradicting": bundle.contradicting_articles,
        "updating": bundle.updating_articles,
    }


def _article_payload(article: EvidenceArticle) -> dict[str, Any]:
    """Return an article for delta reports with its abstract reduced to a digest.

    Abstracts are stored so quoted sentences stay verifiable; a diff only
    needs to show whether the text changed, not repeat it.
    """
    payload = article.to_dict()
    if isinstance(article.abstract, str):
        payload["abstract"] = {"sha256": abstract_digest(article.abstract), "chars": len(article.abstract)}
    return payload


def _article_index(articles: Iterable[EvidenceArticle]) -> dict[str, EvidenceArticle]:
    """Index evidence articles by stable identifier."""
    return {article.evidence_id: article for article in articles}


def _article_updates(
    before: dict[str, EvidenceArticle],
    after: dict[str, EvidenceArticle],
) -> list[dict[str, Any]]:
    """Return metadata changes for evidence IDs present on both sides."""
    updates: list[dict[str, Any]] = []
    for evidence_id in sorted(before.keys() & after.keys()):
        changes = _mapping_changes(_article_payload(before[evidence_id]), _article_payload(after[evidence_id]))
        if changes:
            updates.append({"evidence_id": evidence_id, "changes": changes})
    return updates


def _evidence_changes(before: EvidenceBundle, after: EvidenceBundle) -> dict[str, Any]:
    """Return union, role, article metadata, and bundle metadata changes."""
    before_roles = {role: _article_index(articles) for role, articles in _evidence_roles(before).items()}
    after_roles = {role: _article_index(articles) for role, articles in _evidence_roles(after).items()}
    before_all = _article_index(before.all_articles)
    after_all = _article_index(after.all_articles)

    role_deltas: dict[str, Any] = {}
    for role in _evidence_roles(before):
        before_role = before_roles[role]
        after_role = after_roles[role]
        updated = _article_updates(before_role, after_role)
        added_ids = sorted(after_role.keys() - before_role.keys())
        removed_ids = sorted(before_role.keys() - after_role.keys())
        if added_ids or removed_ids or updated:
            role_deltas[role] = {
                "added": added_ids,
                "removed": removed_ids,
                "added_articles": [_article_payload(after_role[evidence_id]) for evidence_id in added_ids],
                "removed_articles": [_article_payload(before_role[evidence_id]) for evidence_id in removed_ids],
                "updated": updated,
            }

    role_changes: list[dict[str, Any]] = []
    for evidence_id in sorted(before_all.keys() & after_all.keys()):
        roles_before = sorted(role for role, articles in before_roles.items() if evidence_id in articles)
        roles_after = sorted(role for role, articles in after_roles.items() if evidence_id in articles)
        if roles_before != roles_after:
            role_changes.append(
                {
                    "evidence_id": evidence_id,
                    "from": roles_before,
                    "to": roles_after,
                }
            )

    bundle_before = {
        "verification_summary": before.verification_summary,
        "source_coverage": before.source_coverage,
    }
    bundle_after = {
        "verification_summary": after.verification_summary,
        "source_coverage": after.source_coverage,
    }
    bundle_changes = _mapping_changes(bundle_before, bundle_after)
    added = sorted(after_all.keys() - before_all.keys())
    removed = sorted(before_all.keys() - after_all.keys())
    metadata_updates = _article_updates(before_all, after_all)

    if not (added or removed or role_deltas or role_changes or metadata_updates or bundle_changes):
        return {}
    return {
        # Preserve the original union-level keys for existing consumers.
        "added": added,
        "removed": removed,
        "roles": role_deltas,
        "role_changes": role_changes,
        "updated": metadata_updates,
        "bundle_metadata": bundle_changes,
    }


def _entry_summary(entry: ChronicleEntry) -> dict[str, Any]:
    """Return the compact entry shape used inside delta reports."""
    role_articles = _evidence_roles(entry.evidence)
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "year": entry.year,
        "time_start": entry.time_start,
        "time_end": entry.time_end,
        "entry_type": entry.entry_type.value,
        "status": entry.status.value,
        "branch_id": entry.branch_id,
        "evidence_ids": sorted({article.evidence_id for article in entry.evidence.all_articles}),
        "evidence_by_role": {
            role: sorted(article.evidence_id for article in articles) for role, articles in role_articles.items()
        },
    }


def _entry_changes(before: ChronicleEntry, after: ChronicleEntry) -> dict[str, Any]:
    """Return all material field-level changes for one stable entry ID."""
    before_fields = {
        "title": before.title,
        "time_start": before.time_start,
        "time_end": before.time_end,
        "summary_claim": before.summary_claim,
        "entry_type": before.entry_type.value,
        "status": before.status.value,
        "branch_id": before.branch_id,
        "confidence": round(before.confidence, 3),
        "tags": list(before.tags),
        "provenance": before.provenance,
    }
    after_fields = {
        "title": after.title,
        "time_start": after.time_start,
        "time_end": after.time_end,
        "summary_claim": after.summary_claim,
        "entry_type": after.entry_type.value,
        "status": after.status.value,
        "branch_id": after.branch_id,
        "confidence": round(after.confidence, 3),
        "tags": list(after.tags),
        "provenance": after.provenance,
    }
    changes: dict[str, Any] = _mapping_changes(before_fields, after_fields)
    evidence_changes = _evidence_changes(before.evidence, after.evidence)
    if evidence_changes:
        changes["evidence"] = evidence_changes
    return changes


def _branch_summary(branch: ChronicleBranch) -> dict[str, Any]:
    """Return the complete branch structure used in delta details."""
    return branch.to_dict()


def _publication_years(entries: Iterable[ChronicleEntry]) -> dict[str, int]:
    """Return a year only when all dated occurrences of the evidence ID agree."""
    observations: dict[str, set[int]] = {}
    for entry in entries:
        for article in entry.evidence.all_articles:
            if article.year is not None:
                observations.setdefault(article.evidence_id, set()).add(article.year)
    return {evidence_id: next(iter(years)) for evidence_id, years in observations.items() if len(years) == 1}


def _added_branch_details(
    snapshot: ChronicleSnapshot, added_branch_ids: list[str], before_evidence: dict[str, EvidenceArticle]
) -> list[dict[str, Any]]:
    """Trace each added branch's direct membership to evidence in the compared revisions."""
    if not added_branch_ids:
        return []
    publication_years = _publication_years(snapshot.entries)
    membership = resolve_chronicle_membership(snapshot)
    uncertain_owners = {
        entry.branch_id
        for entry, owner in zip(snapshot.entries, membership.branch_index_by_entry, strict=True)
        if owner is None
    }
    positions: dict[str, int] = {}
    for index, branch in enumerate(snapshot.branches):
        if branch.branch_id in positions:
            uncertain_owners.add(branch.branch_id)
        positions[branch.branch_id] = index

    details = []
    for branch_id in added_branch_ids:
        index = positions[branch_id]
        branch = snapshot.branches[index]
        entries = [snapshot.entries[i] for i in membership.branch_entry_indices[index]]
        evidence_ids = {article.evidence_id for entry in entries for article in entry.evidence.all_articles}
        previously_observed: list[dict[str, str | int | None]] = []
        newly_observed: list[dict[str, str | int | None]] = []
        for evidence_id in sorted(evidence_ids):
            target = previously_observed if evidence_id in before_evidence else newly_observed
            target.append({"evidence_id": evidence_id, "publication_year": publication_years.get(evidence_id)})

        if (
            not evidence_ids
            or branch_id in uncertain_owners
            or len(entries) != len(branch.entry_ids)
            or any(entry.evidence.is_empty for entry in entries)
        ):
            basis = "undetermined"
        elif previously_observed and newly_observed:
            basis = "mixed"
        elif previously_observed:
            basis = "previously_observed_only"
        else:
            basis = "newly_observed_only"
        details.append(
            {
                **_branch_summary(branch),
                "evidence_observation": {
                    "basis": basis,
                    "previously_observed": previously_observed,
                    "newly_observed": newly_observed,
                },
            }
        )
    return details


def _branch_changes(before: ChronicleBranch, after: ChronicleBranch) -> dict[str, Any]:
    """Return changes in branch labels, ancestry, membership, and confidence."""
    before_fields = before.to_dict()
    after_fields = after.to_dict()
    before_fields.pop("branch_id", None)
    after_fields.pop("branch_id", None)
    return _mapping_changes(before_fields, after_fields)


def diff_chronicles(before: ChronicleSnapshot, after: ChronicleSnapshot) -> dict[str, Any]:
    """Compare two forward revisions of the same continuous chronicle.

    Args:
        before: The earlier revision.
        after: The later revision.

    Returns:
        A JSON-ready delta report describing scope, entries, evidence roles and
        metadata, branch structure, and the audit status transition.

    Raises:
        ValueError: If identity/topic continuity fails or revisions are not
            strictly increasing.
    """
    if before.chronicle_id != after.chronicle_id:
        msg = f"Cannot diff different chronicles: {before.chronicle_id} vs {after.chronicle_id}"
        raise ValueError(msg)
    if canonical_topic_key(before.topic) != canonical_topic_key(after.topic):
        msg = f"Cannot diff a topic discontinuity: {before.topic!r} vs {after.topic!r}"
        raise ValueError(msg)
    if before.revision >= after.revision:
        msg = f"Chronicle diffs must be forward and strictly increasing: revision {before.revision} -> {after.revision}"
        raise ValueError(msg)

    before_scope = before.input_scope.to_dict()
    after_scope = after.input_scope.to_dict()
    scope_changes = _mapping_changes(before_scope, after_scope)
    scope_changed = bool(scope_changes)

    before_index = before.entry_index
    after_index = after.entry_index
    added_ids = after_index.keys() - before_index.keys()
    absent_ids = before_index.keys() - after_index.keys()
    added = [_entry_summary(entry) for entry in after.entries if entry.entry_id in added_ids]
    not_observed = [_entry_summary(entry) for entry in before.entries if entry.entry_id in absent_ids]

    updated: list[dict[str, Any]] = []
    for key in before_index.keys() & after_index.keys():
        changes = _entry_changes(before_index[key], after_index[key])
        if changes:
            updated.append({"entry_id": key, "title": after_index[key].title, "changes": changes})

    added.sort(key=lambda item: chronology_key(item["time_start"]))
    not_observed.sort(key=lambda item: chronology_key(item["time_start"]))
    updated.sort(key=lambda item: item["entry_id"])

    before_branches = {branch.branch_id: branch for branch in before.branches}
    after_branches = {branch.branch_id: branch for branch in after.branches}
    added_branch_ids = sorted(after_branches.keys() - before_branches.keys())
    removed_branch_ids = sorted(before_branches.keys() - after_branches.keys())
    updated_branches: list[dict[str, Any]] = []
    for branch_id in sorted(before_branches.keys() & after_branches.keys()):
        changes = _branch_changes(before_branches[branch_id], after_branches[branch_id])
        if changes:
            updated_branches.append(
                {
                    "branch_id": branch_id,
                    "name": after_branches[branch_id].name,
                    "changes": changes,
                }
            )

    before_evidence = _article_index(before.evidence_articles)
    after_evidence = _article_index(after.evidence_articles)
    added_evidence_ids = sorted(after_evidence.keys() - before_evidence.keys())
    removed_evidence_ids = sorted(before_evidence.keys() - after_evidence.keys())
    evidence_updates = _article_updates(before_evidence, after_evidence)

    scope_note = (
        "Input scope changed; added or missing entries may reflect retrieval scope rather than a research-state change."
        if scope_changed
        else (
            "Input parameters are unchanged, but the ranked/capped source result can still change as PubMed indexing, "
            "citation metrics, and ranking evolve. Absence is not evidence of retirement."
        )
    )
    return {
        "chronicle_id": after.chronicle_id,
        "topic": after.topic,
        "from_revision": before.revision,
        "to_revision": after.revision,
        "scope_changed": scope_changed,
        "scope": {
            "changed": scope_changed,
            "from": before_scope,
            "to": after_scope,
            "changes": scope_changes,
        },
        "interpretation": {
            "scope_changed": scope_changed,
            "absence_is_conclusive": False,
            "absence_semantics": "not_observed_in_revision",
            "branch_evidence_semantics": (
                "An added branch groups evidence attached to its direct entries in to_revision. "
                "Previously/newly observed compares evidence IDs against all entries in from_revision. "
                "Publication year dates the article and is null when undated or conflicting in to_revision. "
                "Observation is relative to these two snapshots. "
                "The cause of the grouping and the historical origin of the research line remain unknown."
            ),
            "note": scope_note,
        },
        "entries": {
            "added": added,
            "not_observed_in_revision": not_observed,
            "updated": updated,
            "unchanged": len(before_index.keys() & after_index.keys()) - len(updated),
        },
        "branches": {
            "added": added_branch_ids,
            "removed": removed_branch_ids,
            "added_details": _added_branch_details(after, added_branch_ids, before_evidence),
            "removed_details": [_branch_summary(before_branches[key]) for key in removed_branch_ids],
            "updated": updated_branches,
        },
        "evidence": {
            "added": added_evidence_ids,
            "removed": removed_evidence_ids,
            "added_details": [_article_payload(after_evidence[key]) for key in added_evidence_ids],
            "removed_details": [_article_payload(before_evidence[key]) for key in removed_evidence_ids],
            "updated": evidence_updates,
            "total_before": len(before_evidence),
            "total_after": len(after_evidence),
        },
        "audit": {"from": before.audit.status, "to": after.audit.status},
        "unresolved_warnings": after.audit.warnings,
    } | _structure_section(before, after)


def _main_paths(snapshot: ChronicleSnapshot) -> dict[str, list[str]] | None:
    """Return the stored main paths when the revision has a computed structure."""
    structure = snapshot.metadata.get("knowledge_flow")
    if not isinstance(structure, dict) or structure.get("status") != "ok":
        return None
    paths = structure.get("main_path")
    if not isinstance(paths, dict):
        return None
    return {name: [str(pmid) for pmid in paths.get(name) or []] for name in ("all_literature", "primary_studies")}


def _structure_section(before: ChronicleSnapshot, after: ChronicleSnapshot) -> dict[str, Any]:
    """Describe how the main paths were rewritten between two revisions."""
    if not any(isinstance(item.metadata.get("knowledge_flow"), dict) for item in (before, after)):
        return {}
    before_paths, after_paths = _main_paths(before), _main_paths(after)
    if before_paths is None or after_paths is None:
        return {
            "structure": {
                "comparable": False,
                "note": "Only revisions that both computed a knowledge-flow structure can be compared.",
            }
        }
    changes: dict[str, Any] = {"comparable": True}
    for name, after_path in after_paths.items():
        before_set, after_set = set(before_paths[name]), set(after_path)
        changes[name] = {
            "joined": [pmid for pmid in after_path if pmid not in before_set],
            "left": [pmid for pmid in before_paths[name] if pmid not in after_set],
            "kept": len(before_set & after_set),
        }
    before_branches, after_branches = _branch_sizes(before), _branch_sizes(after)
    if before_branches is not None and after_branches is not None:
        changes["branches"] = {
            "appeared": [
                {"id": branch, "papers": size}
                for branch, size in after_branches.items()
                if branch not in before_branches
            ],
            "dissolved": [
                {"id": branch, "papers": size}
                for branch, size in before_branches.items()
                if branch not in after_branches
            ],
            "grew": [
                {"id": branch, "from": before_branches[branch], "to": size}
                for branch, size in after_branches.items()
                if branch in before_branches and size > before_branches[branch]
            ],
            "note": (
                "A branch is identified by its hub paper (the paper its members cite most). A line whose hub changed "
                "appears once as dissolved and once as appeared."
            ),
        }
    changes["note"] = (
        "A main path is recomputed on each revision's whole population. Papers join or leave it when new papers "
        "or newly linked references shift the flow of citations, or when the scope changed; leaving the path "
        "does not mean a paper was refuted."
    )
    return {"structure": changes}


def _branch_sizes(snapshot: ChronicleSnapshot) -> dict[str, int] | None:
    """Return flow branch sizes by ID, or ``None`` for a revision without branches."""
    structure = snapshot.metadata.get("knowledge_flow")
    branches = structure.get("branches") if isinstance(structure, dict) else None
    items = branches.get("items") if isinstance(branches, dict) else None
    if not isinstance(items, list):
        return None
    return {
        str(item["id"]): int(item.get("papers") or 0) for item in items if isinstance(item, dict) and item.get("id")
    }


__all__ = ["diff_chronicles"]
