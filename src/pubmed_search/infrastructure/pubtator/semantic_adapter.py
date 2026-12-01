"""Outer-layer composition for the semantic-enhancement application service."""

from __future__ import annotations

from pubmed_search.application.search.semantic_enhancer import SemanticEnhancer
from pubmed_search.infrastructure.cache import get_entity_cache
from pubmed_search.infrastructure.pubtator.client import get_pubtator_client
from pubmed_search.infrastructure.sources.runtime import get_source_runtime


def get_semantic_enhancer() -> SemanticEnhancer:
    """Return the runtime-owned enhancer for the configured MeSH resolver.

    ``hybrid`` maps concepts from the local MeSH store when it is installed
    and fresh and falls back to PubTator3 otherwise; ``local`` never calls
    PubTator3; ``network`` uses PubTator3 only.
    """
    from pubmed_search.infrastructure.mesh.concepts import LocalMeshConceptMapper
    from pubmed_search.infrastructure.mesh.runtime import get_mesh_runtime

    runtime = get_mesh_runtime()

    def _build() -> SemanticEnhancer:
        return SemanticEnhancer(
            entity_resolver=get_pubtator_client() if runtime.mode != "local" else None,
            entity_cache=get_entity_cache(),
            concept_mapper=LocalMeshConceptMapper(runtime.policy) if runtime.mode != "network" else None,
        )

    return get_source_runtime().get_or_create_client(("semantic_enhancer", runtime.mode), _build)


__all__ = ["get_semantic_enhancer"]
