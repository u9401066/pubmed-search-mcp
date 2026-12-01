"""Per-search agreement between mapped concepts and PubMed automatic term mapping."""

from __future__ import annotations

from pubmed_search.application.search.semantic_enhancer import ResolvedEntity
from pubmed_search.application.unified.mesh_agreement import concept_agreement
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics, TranslationEntry

# Shaped like PubMed's TranslationSet. The EEG and postoperative delirium
# targets match a live ESearch of this repository's test topics; the other
# two entries add a text-only step and a supplementary concept.
DIAGNOSTICS = PubMedQueryDiagnostics(
    translation_set=(
        TranslationEntry(
            "EEG", '"electroencephalography"[MeSH Terms] OR "electroencephalography"[All Fields] OR "eeg"[All Fields]'
        ),
        TranslationEntry(
            "postoperative delirium",
            '"emergence delirium"[MeSH Terms] OR ("emergence"[All Fields] AND "delirium"[All Fields])',
        ),
        TranslationEntry("monitoring", '"monitor"[All Fields] OR "monitoring"[All Fields]'),
        TranslationEntry("remimazolam", '"remimazolam"[Supplementary Concept] OR "remimazolam"[All Fields]'),
    )
)


def _entity(text: str, name: str, mesh_id: str | None = "D000001") -> ResolvedEntity:
    return ResolvedEntity(text, name, "disease", mesh_id or text, mesh_id=mesh_id)


def test_vocabulary_mappings_keep_only_mesh_and_supplementary_targets() -> None:
    assert DIAGNOSTICS.vocabulary_mappings() == (
        ("EEG", ("electroencephalography",)),
        ("postoperative delirium", ("emergence delirium",)),
        ("remimazolam", ("remimazolam",)),
    )


def test_agreement_counts_agreeing_differing_and_unmapped_concepts() -> None:
    entities = [
        _entity("EEG", "Electroencephalography"),
        _entity("postoperative delirium", "Delirium"),
        _entity("older adults", "Aged"),
        _entity("BRCA1", "BRCA1", mesh_id=None),  # a gene from PubTator has no vocabulary heading
    ]

    agreement = concept_agreement(entities, DIAGNOSTICS, concept_source="local_mesh")

    assert agreement == {
        "concept_source": "local_mesh",
        "concepts": 3,
        "agrees": 1,
        "differs": [{"phrase": "postoperative delirium", "mapped": "Delirium", "atm": ["emergence delirium"]}],
        "atm_unmapped": ["older adults"],
    }


def test_no_agreement_without_diagnostics_or_vocabulary_concepts() -> None:
    assert concept_agreement([_entity("EEG", "Electroencephalography")], None, concept_source="local_mesh") is None
    assert concept_agreement([_entity("x", "y", mesh_id=None)], DIAGNOSTICS, concept_source="pubtator") is None


async def test_unified_search_json_reports_concept_agreement() -> None:
    """Real planner, executor and formatter; only provider I/O and the concept mapper are stubs."""
    import json
    from typing import Any
    from unittest.mock import AsyncMock, patch

    from pubmed_search.application.search.query_analyzer import AnalyzedQuery, QueryComplexity, QueryIntent
    from pubmed_search.application.search.semantic_enhancer import MappedConcepts, SemanticEnhancer
    from pubmed_search.domain.entities.article import UnifiedArticle
    from pubmed_search.presentation.mcp_server.tools.unified_runner import run_unified_search
    from pubmed_search.shared.source_contracts import SourceAdapterResult

    query = "EEG to prevent postoperative delirium"

    class Mapper:
        def map_concepts(self, _query: str) -> MappedConcepts:
            return MappedConcepts(
                entities=(
                    _entity("EEG", "Electroencephalography", "D004569"),
                    _entity("postoperative delirium", "Emergence Delirium", "D000071257"),
                )
            )

    class Analyzer:
        def analyze(self, text: str) -> AnalyzedQuery:
            return AnalyzedQuery(
                original_query=text,
                normalized_query=text,
                complexity=QueryComplexity.MODERATE,
                intent=QueryIntent.COMPARISON,
            )

    async def pubmed(q: str, limit: int, *_args: Any) -> SourceAdapterResult[UnifiedArticle]:
        items = [UnifiedArticle(title=f"Record {i}", primary_source="pubmed", pmid=str(100 + i)) for i in range(limit)]
        return SourceAdapterResult(
            source="pubmed",
            operation="search",
            items=items,
            total_count=50,
            metadata={
                "total_available": 50,
                "physical_query": q,
                "query_executed": True,
                "provider_metadata": {"query_diagnostics": DIAGNOSTICS.to_dict()},
            },
        )

    with patch(
        "pubmed_search.infrastructure.sources.clinical_trials.search_related_trials",
        new_callable=AsyncMock,
        return_value=[],
    ):
        raw = await run_unified_search(
            searcher=AsyncMock(),
            query=query,
            limit=5,
            sources="pubmed",
            output_format="json",
            analyzer_factory=Analyzer,
            enhancer_factory=lambda: SemanticEnhancer(entity_resolver=None, concept_mapper=Mapper()),
            search_functions={"pubmed": pubmed},
        )

    agreement = json.loads(raw)["source_metadata"]["pubmed"]["mesh_concept_agreement"]
    assert agreement == {
        "concept_source": "local_mesh",
        "concepts": 2,
        "agrees": 2,
        "differs": [],
        "atm_unmapped": [],
    }
