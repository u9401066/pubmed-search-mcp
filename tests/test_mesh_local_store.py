"""Local MeSH store: parsing real NLM records, exact lookups and incremental updates.

Fixtures are verbatim excerpts of NLM's 2026 desc/supp XML (11 descriptors,
3 supplementary concepts).
"""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

import pytest

from pubmed_search.domain.services.mesh_phrase_matching import matches_for, term_key
from pubmed_search.infrastructure.mesh.records import MeshSourceError, iter_records
from pubmed_search.infrastructure.mesh.store import MeshStoreError, MeshStoreReader, build_store, read_meta

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"
DESC = FIXTURES / "desc2026_sample.xml"
SUPP = FIXTURES / "supp2026_sample.xml"


def _build(tmp_path: Path, name: str = "store.sqlite", **kwargs) -> Path:
    target = tmp_path / name
    build_store(target, production_year=2026, sources={"descriptor": DESC, "supplementary": SUPP}, **kwargs)
    return target


def _lookup(reader: MeshStoreReader, phrase: str) -> list[tuple[str, str, str]]:
    records = [record.to_mesh_record() for record in reader.records_for_keys([term_key(phrase)])[term_key(phrase)]]
    return [
        (match.record.preferred, match.record.record_type, match.matched_on) for match in matches_for(phrase, records)
    ]


def test_descriptor_records_match_the_e_utilities_reduction() -> None:
    records = {record.ui: record for record in iter_records(DESC, "descriptor")}

    delirium = records["D003693"]
    assert delirium.record_type == "descriptor"
    assert delirium.preferred == "Delirium"
    assert "Delirium, Subacute" in delirium.entry_terms
    assert delirium.tree_numbers[0] == "C10.597.606.337.500"
    assert "prevention and control" in delirium.allowed_qualifiers  # "&" written as "and"
    assert delirium.last_updated == "2024-11-06"
    assert records["D016449"].record_type == "publication_type"
    assert records["D016449"].allowed_qualifiers == ()
    assert records["D000071257"].to_mesh_record().mesh_ui == "D000071257"


def test_supplementary_concepts_carry_no_trees_or_qualifiers() -> None:
    records = {record.ui: record for record in iter_records(SUPP, "supplementary")}

    assert set(records) == {"C000002", "C522201", "C000657744"}
    scr = records["C000657744"]
    assert scr.record_type == "supplementary_concept"
    assert scr.preferred == "postintensive care syndrome"
    assert "post-intensive care syndrome" in scr.entry_terms
    assert scr.tree_numbers == ()
    assert scr.allowed_qualifiers == ()


def test_gzip_sources_parse_and_truncated_gzip_fails_closed(tmp_path: Path) -> None:
    packed = tmp_path / "desc.gz"
    packed.write_bytes(gzip.compress(DESC.read_bytes()))
    assert len(list(iter_records(packed, "descriptor"))) == 11

    truncated = tmp_path / "truncated.gz"
    truncated.write_bytes(packed.read_bytes()[:-200])
    with pytest.raises(MeshSourceError):
        list(iter_records(truncated, "descriptor"))


def test_wrong_file_kind_is_rejected() -> None:
    with pytest.raises(MeshSourceError, match="Expected <SupplementalRecordSet>"):
        list(iter_records(DESC, "supplementary"))


def test_lookups_apply_the_exact_term_rules(tmp_path: Path) -> None:
    reader = MeshStoreReader(_build(tmp_path))
    try:
        assert _lookup(reader, "postoperative delirium") == [("Emergence Delirium", "descriptor", "entry_term")]
        assert _lookup(reader, "Deliriums") == [("Delirium", "descriptor", "preferred")]
        assert _lookup(reader, "EEG") == [("Electroencephalography", "descriptor", "entry_term")]
        assert _lookup(reader, "post-intensive care syndrome") == [
            ("postintensive care syndrome", "supplementary_concept", "entry_term")
        ]
        assert _lookup(reader, "Randomized Controlled Trial") == [
            ("Randomized Controlled Trial", "publication_type", "preferred")
        ]
        assert _lookup(reader, "intensive care") == [("Critical Care", "descriptor", "entry_term")]
        # An abbreviation or a word that only starts a term never matches.
        assert _lookup(reader, "ICU") == []
        assert _lookup(reader, "intensive") == []
        assert reader.production_year == 2026
    finally:
        reader.close()


def _edited_descriptors(tmp_path: Path) -> Path:
    """The same file with Delirium renamed, Propofol removed and one new descriptor."""
    text = DESC.read_text(encoding="utf-8")
    text = text.replace("<String>Delirium of Mixed Origin</String>", "<String>Mixed-Origin Delirium Syndrome</String>")
    start = text.index('<DescriptorRecord DescriptorClass = "1">\n  <DescriptorUI>D015742</DescriptorUI>')
    end = text.index("</DescriptorRecord>", start) + len("</DescriptorRecord>")
    propofol = text[start:end]
    text = text[:start] + text[end:]
    added = propofol.replace("D015742", "D999999").replace("<String>Propofol</String>", "<String>Novofol</String>")
    text = text.replace("</DescriptorRecordSet>", added + "\n</DescriptorRecordSet>")
    edited = tmp_path / "desc_edited.xml"
    edited.write_text(text, encoding="utf-8")
    return edited


def test_incremental_update_reports_and_applies_only_the_diff(tmp_path: Path) -> None:
    base = _build(tmp_path, "base.sqlite", source_metadata={"desc2026.gz": {"etag": "a"}})
    target = tmp_path / "next.sqlite"

    report = build_store(
        target,
        production_year=2026,
        sources={"descriptor": _edited_descriptors(tmp_path)},
        base=base,
        source_metadata={"desc2026.gz": {"etag": "b"}},
    )

    assert report.incremental is True
    assert (report.added, report.changed, report.removed, report.unchanged) == (1, 1, 1, 9)
    reader = MeshStoreReader(target)
    try:
        assert _lookup(reader, "propofol") == []
        assert _lookup(reader, "novofol") == [("Novofol", "descriptor", "preferred")]
        assert _lookup(reader, "mixed-origin delirium syndrome") == [("Delirium", "descriptor", "entry_term")]
        assert _lookup(reader, "delirium of mixed origin") == []
        # Supplementary concepts were not re-read and are kept from the base.
        assert _lookup(reader, "remimazolam") == [("remimazolam", "supplementary_concept", "preferred")]
    finally:
        reader.close()
    assert '"etag": "b"' in read_meta(target)["sources"]


def test_incremental_base_must_be_the_same_production_year(tmp_path: Path) -> None:
    base = _build(tmp_path, "base.sqlite")
    with pytest.raises(MeshStoreError, match="another production year"):
        build_store(tmp_path / "next.sqlite", production_year=2027, sources={"descriptor": DESC}, base=base)
    assert not (tmp_path / "next.sqlite").exists()


def test_failed_build_leaves_no_partial_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.xml"
    broken.write_text(DESC.read_text(encoding="utf-8")[:5000], encoding="utf-8")

    with pytest.raises(MeshSourceError):
        build_store(tmp_path / "store.sqlite", production_year=2026, sources={"descriptor": broken})

    assert not (tmp_path / "store.sqlite").exists()


def test_reader_rejects_another_schema_version(tmp_path: Path) -> None:
    store = _build(tmp_path)
    with sqlite3.connect(store) as db:
        db.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")

    with pytest.raises(MeshStoreError, match="schema version"):
        MeshStoreReader(store)


@pytest.mark.parametrize(
    ("entrez_uid", "record_type", "mesh_ui"),
    [
        ("68003693", "descriptor", "D003693"),
        ("68016449", "publication_type", "D016449"),
        ("67522201", "supplementary_concept", "C522201"),
        ("2016453", "descriptor", None),  # D000071257 Emergence Delirium: not derivable
        ("2050315", "supplementary_concept", None),  # C000657744
        ("67522201", "descriptor", None),
    ],
)
def test_network_records_expose_the_mesh_ui_only_when_the_uid_encodes_it(
    entrez_uid: str, record_type: str, mesh_ui: str | None
) -> None:
    from pubmed_search.infrastructure.ncbi.strategy import _mesh_ui_from_entrez_uid

    assert _mesh_ui_from_entrez_uid(entrez_uid, record_type) == mesh_ui  # type: ignore[arg-type]
