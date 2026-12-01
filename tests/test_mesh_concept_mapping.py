"""Semantic enhancement from the local MeSH store, and the PubTator candidate fixes."""

from __future__ import annotations

from pathlib import Path

import pytest

from pubmed_search.application.search.semantic_enhancer import (
    MappedConcepts,
    ResolvedEntity,
    SemanticEnhancer,
)
from pubmed_search.infrastructure.mesh.concepts import LocalMeshConceptMapper
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.store import build_store
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshPolicy, LocalMeshVocabulary

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"
QUERY = "processed EEG monitoring to prevent postoperative delirium in older adults"


def _installed(root: Path) -> MeshInstallation:
    installation = MeshInstallation(root)
    target = installation.new_version_path(2026)
    build_store(
        target,
        production_year=2026,
        sources={"descriptor": FIXTURES / "desc2026_sample.xml", "supplementary": FIXTURES / "supp2026_sample.xml"},
    )
    installation.publish(target)
    installation.write_state({"sources": {}, "last_success": "2099-01-01T00:00:00Z"})
    return installation


def _mapper(installation: MeshInstallation, mode: str = "hybrid") -> LocalMeshConceptMapper:
    return LocalMeshConceptMapper(
        LocalMeshPolicy(mode=mode, local=LocalMeshVocabulary(installation), max_age_days=45)  # type: ignore[arg-type]
    )


class RecordingResolver:
    def __init__(self) -> None:
        self.terms: list[str] = []

    async def resolve_entity(self, text: str) -> ResolvedEntity | None:
        self.terms.append(text)
        if text == "BRCA1":
            return ResolvedEntity("BRCA1", "BRCA1", "gene", "@GENE_BRCA1", ncbi_id="672")
        return None


def test_whole_query_mapping_keeps_phrases_and_skips_person_terms(tmp_path: Path) -> None:
    mapped = _mapper(_installed(tmp_path / "mesh")).map_concepts(QUERY)

    assert mapped is not None
    assert {(entity.original_text, entity.resolved_name, entity.entity_type) for entity in mapped.entities} == {
        ("postoperative delirium", "Emergence Delirium", "disease"),
        ("EEG", "Electroencephalography", "procedure"),
    }
    # "adults" is an exact entry term of Adult (M01), but persons never become entities.
    assert "Adult" not in {entity.resolved_name for entity in mapped.entities}
    assert {"postoperative", "delirium", "eeg"} <= mapped.covered_words


def test_abbreviations_without_an_exact_term_map_to_nothing(tmp_path: Path) -> None:
    mapped = _mapper(_installed(tmp_path / "mesh")).map_concepts("ICU ED OR outcomes")

    assert mapped == MappedConcepts(entities=(), covered_words=frozenset())


def test_supplementary_concepts_search_their_own_field(tmp_path: Path) -> None:
    mapped = _mapper(_installed(tmp_path / "mesh")).map_concepts("remimazolam sedation")

    assert mapped is not None
    [entity] = mapped.entities
    assert entity.entity_type == "supplementary_concept"
    assert entity.to_search_term() == '"remimazolam"[Supplementary Concept]'


def test_mapper_declines_when_hybrid_has_no_local_store(tmp_path: Path) -> None:
    assert _mapper(MeshInstallation(tmp_path / "missing")).map_concepts(QUERY) is None


def test_local_mode_without_store_answers_empty_instead_of_falling_back(tmp_path: Path) -> None:
    mapped = _mapper(MeshInstallation(tmp_path / "missing"), mode="local").map_concepts(QUERY)

    assert mapped is not None
    assert mapped.entities == ()
    assert mapped.note is not None


async def test_enhancer_uses_local_concepts_and_only_sends_gene_symbols_to_pubtator(tmp_path: Path) -> None:
    resolver = RecordingResolver()
    enhancer = SemanticEnhancer(entity_resolver=resolver, concept_mapper=_mapper(_installed(tmp_path / "mesh")))

    enhanced = await enhancer.enhance("BRCA1 and postoperative delirium after propofol")

    names = {entity.resolved_name for entity in enhanced.entities}
    assert names == {"Emergence Delirium", "Propofol", "BRCA1"}
    assert resolver.terms == ["BRCA1"]
    assert enhanced.metadata["concept_source"] == "local_mesh+pubtator"
    [entity_query] = [strategy.query for strategy in enhanced.strategies if strategy.name == "entity_semantic"]
    assert '"Emergence Delirium"[MeSH Terms]' in entity_query


async def test_enhancer_without_symbols_never_calls_the_resolver(tmp_path: Path) -> None:
    resolver = RecordingResolver()
    enhancer = SemanticEnhancer(entity_resolver=resolver, concept_mapper=_mapper(_installed(tmp_path / "mesh")))

    enhanced = await enhancer.enhance(QUERY)

    assert resolver.terms == []
    assert enhanced.metadata["concept_source"] == "local_mesh"


async def test_enhancer_falls_back_to_the_resolver_when_the_mapper_declines(tmp_path: Path) -> None:
    resolver = RecordingResolver()
    enhancer = SemanticEnhancer(entity_resolver=resolver, concept_mapper=_mapper(MeshInstallation(tmp_path / "none")))

    enhanced = await enhancer.enhance("propofol versus dexmedetomidine EEG")

    assert enhanced.metadata["concept_source"] == "pubtator"
    assert "versus" not in resolver.terms
    assert "EEG" in resolver.terms


def test_pubtator_candidates_skip_comparison_words_and_keep_acronyms() -> None:
    enhancer = SemanticEnhancer(entity_resolver=RecordingResolver())

    candidates = enhancer._extract_candidates(QUERY)

    assert candidates.index("EEG") < SemanticEnhancer.MAX_RESOLVER_CANDIDATES
    assert "versus" not in enhancer._extract_candidates("propofol versus dexmedetomidine")


@pytest.mark.parametrize(
    ("mode", "mapper", "resolver"),
    [("hybrid", True, True), ("local", True, False), ("network", False, True)],
)
def test_semantic_enhancer_composition_follows_the_resolver_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, mapper: bool, resolver: bool
) -> None:
    from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
    from pubmed_search.infrastructure.pubtator.semantic_adapter import get_semantic_enhancer
    from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime
    from pubmed_search.shared.settings import reset_settings_cache

    monkeypatch.setenv("PUBMED_MESH_RESOLVER", mode)
    monkeypatch.setenv("PUBMED_MESH_DIR", str(tmp_path / "mesh"))
    reset_settings_cache()
    reset_mesh_runtimes()
    try:
        with bind_source_runtime(SourceRuntime()):
            enhancer = get_semantic_enhancer()
        assert (enhancer._concept_mapper is not None) is mapper
        assert (enhancer._resolver is not None) is resolver
    finally:
        reset_settings_cache()
        reset_mesh_runtimes()
