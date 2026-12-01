"""Per-search agreement between vocabulary-mapped concepts and PubMed's ATM.

Every PubMed ESearch reports how its automatic term mapping (ATM) translated
the query. Comparing that with the concepts semantic enhancement mapped (from
the local MeSH store or PubTator3) costs no request and turns every search
into a quality sample: ``agrees`` when ATM mapped the same phrase to the same
heading, ``differs`` when ATM chose another heading, ``atm_unmapped`` when ATM
did not map the phrase to MeSH at all. ATM is broader than exact term
matching, so disagreement is a signal to inspect, not an error.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.mesh_phrase_matching import term_key

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pubmed_search.application.search.semantic_enhancer import ResolvedEntity
    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

MAX_LISTED = 10


def concept_agreement(
    entities: Sequence[ResolvedEntity],
    diagnostics: PubMedQueryDiagnostics | None,
    *,
    concept_source: str | None,
) -> dict[str, Any] | None:
    """Compare mapped entities with ATM's MeSH mappings; ``None`` without data."""
    vocabulary_entities = [entity for entity in entities if entity.mesh_id]
    if diagnostics is None or not vocabulary_entities:
        return None
    atm: dict[str, set[str]] = {}
    for phrase, names in diagnostics.vocabulary_mappings():
        atm.setdefault(term_key(phrase), set()).update(name.casefold() for name in names)
    agrees = 0
    differs: list[dict[str, Any]] = []
    unmapped: list[str] = []
    for entity in vocabulary_entities:
        proposed = atm.get(term_key(entity.original_text), set())
        if entity.resolved_name.casefold() in proposed:
            agrees += 1
        elif proposed:
            differs.append({"phrase": entity.original_text, "mapped": entity.resolved_name, "atm": sorted(proposed)})
        else:
            unmapped.append(entity.original_text)
    return {
        "concept_source": concept_source,
        "concepts": len(vocabulary_entities),
        "agrees": agrees,
        "differs": differs[:MAX_LISTED],
        "atm_unmapped": unmapped[:MAX_LISTED],
    }


__all__ = ["concept_agreement"]
