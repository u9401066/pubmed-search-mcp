"""The MeSH vocabulary evaluation runs offline against a fixture store."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from scripts.evaluate_mesh_vocabulary import evaluate

from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.store import build_store
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshVocabulary
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator

if TYPE_CHECKING:
    import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"


async def test_identical_sources_give_full_parity_and_count_atm_agreement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = MeshInstallation(tmp_path / "mesh")
    target = installation.new_version_path(2026)
    build_store(
        target,
        production_year=2026,
        sources={"descriptor": FIXTURES / "desc2026_sample.xml", "supplementary": FIXTURES / "supp2026_sample.xml"},
    )
    installation.publish(target)
    local = LocalMeshVocabulary(installation)

    async def same_as_local(self, phrases):
        return local.lookup_sync(phrases)

    async def atm(self, topic):
        return {"translation_set": [{"From": "postoperative delirium", "To": '"emergence delirium"[MeSH Terms]'}]}

    monkeypatch.setattr(SearchStrategyGenerator, "lookup_mesh_records", same_as_local)
    monkeypatch.setattr(SearchStrategyGenerator, "analyze_query", atm)
    corpus = tmp_path / "corpus.json"
    corpus.write_text(
        json.dumps(
            {"topics": [{"id": "t1", "topic": "EEG to prevent postoperative delirium"}, {"id": "t2", "topic": "ICU"}]}
        )
    )

    report = await evaluate(corpus, tmp_path / "mesh", "test@example.com", None)

    assert (report["topics"], report["parity_topics"], report["topics_with_record_differences"]) == (2, 2, 0)
    assert report["local_mappings"] == 2
    assert report["atm"]["agrees"] == 1
    assert report["atm"]["not_mapped"] == 1
    assert report["rows"][1]["local_mappings"] == {}
