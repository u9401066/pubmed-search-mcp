"""Whole-query concept mapping for semantic enhancement from the local MeSH store.

Design:
    The query is split by the domain phrase parser (longest stopword-bounded
    phrases first) and each phrase is accepted only when it equals a preferred
    or entry term, exactly as ``generate_search_queries`` maps MeSH. So
    "postoperative delirium" becomes the one concept Emergence Delirium,
    abbreviations such as "ICU" or "ED" never become unrelated records, and no
    network request is made.

    Only subject concepts become entities. Persons and age groups (``M``),
    publication types (``V``), geographic names (``Z``) and the humanities,
    information-science and technology branches (``H``-``L``) are exact MeSH
    terms too, but AND-ing "Adult" or "Patients" into an entity query or
    boosting them in ranking narrows a search in ways PubMed indexing does
    not support.

Maintenance:
    ``map_concepts`` returns ``None`` whenever the policy says the local store
    should not answer, so the enhancer keeps its PubTator fallback.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pubmed_search.application.search.semantic_enhancer import MappedConcepts, ResolvedEntity
from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, parse_topic, select_mappings

from .vocabulary import LocalMeshUnavailableError

if TYPE_CHECKING:
    from .vocabulary import LocalMeshPolicy

logger = logging.getLogger(__name__)

# MeSH tree categories whose descriptors are subject concepts.
ENTITY_TREE_CATEGORIES: dict[str, str] = {
    "A": "anatomy",
    "B": "organism",
    "C": "disease",
    "D": "chemical",
    "E": "procedure",
    "F": "psychology",
    "G": "process",
    "N": "health_care",
}


def entity_type(record: MeshRecord) -> str | None:
    """Entity type for a subject concept, or ``None`` for records that must not become entities."""
    if record.record_type == "supplementary_concept":
        return "supplementary_concept"
    if record.record_type != "descriptor":
        return None
    for tree in record.tree_numbers:
        category = ENTITY_TREE_CATEGORIES.get(tree[:1])
        if category is not None:
            return category
    return None


class LocalMeshConceptMapper:
    """``ConceptMapperPort`` backed by the local MeSH store."""

    def __init__(self, policy: LocalMeshPolicy) -> None:
        self.policy = policy

    def map_concepts(self, query: str) -> MappedConcepts | None:
        source, reason = self.policy.active_source()
        if source != "local":
            return None
        phrases = parse_topic(query)
        try:
            records = self.policy.local.lookup_sync(candidate.text for candidate in phrases.candidates)
        except LocalMeshUnavailableError:
            if self.policy.mode == "local":
                return MappedConcepts(note=f"local MeSH vocabulary unavailable ({reason})")
            self.policy.invalidate()
            return None
        except Exception as exc:  # store read failure: fall back like the router does
            if self.policy.mode == "local":
                return MappedConcepts(note=f"local MeSH vocabulary failed ({type(exc).__name__})")
            self.policy.degrade(type(exc).__name__)
            return None

        selection = select_mappings(phrases, records)
        entities: dict[str, ResolvedEntity] = {}
        covered: set[str] = set()
        for mapping in selection.confirmed:
            record = mapping.match.record
            kind = entity_type(record)
            if kind is None:
                continue
            identifier = record.mesh_ui or record.uid
            covered.update(word.casefold() for word in mapping.phrase.text.split())
            entities.setdefault(
                identifier,
                ResolvedEntity(
                    original_text=mapping.phrase.text,
                    resolved_name=record.preferred,
                    entity_type=kind,
                    entity_id=identifier,
                    mesh_id=identifier,
                    search_field=record.search_field,
                ),
            )
        return MappedConcepts(entities=tuple(entities.values()), covered_words=frozenset(covered))


__all__ = ["ENTITY_TREE_CATEGORIES", "LocalMeshConceptMapper", "entity_type"]
