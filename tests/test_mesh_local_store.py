"""Local MeSH store: parsing real NLM records, exact lookups and incremental updates.

Fixtures are verbatim excerpts of NLM's 2026 desc/supp XML (11 descriptors,
3 supplementary concepts).
"""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

import pytest

from pubmed_search.application.search.mesh_lookup import introduced_year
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


def as_schema(version: str, store: Path) -> None:
    """Turn *store* into one of an earlier version: 1 has no year and previous indexing, 2 no headings of a substance."""
    missing = ["mapped_to", "pharmacological_actions"]
    if version == "1":
        missing += ["year_introduced", "previous_indexing"]
    with sqlite3.connect(store) as db:
        for column in missing:
            db.execute(f"ALTER TABLE record DROP COLUMN {column}")
        db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (version,))


def test_a_store_has_the_year_and_previous_indexing_of_a_heading(tmp_path: Path) -> None:
    reader = MeshStoreReader(_build(tmp_path))
    try:
        emergence, delirium = reader.record("D000071257"), reader.record("D003693")
        assert emergence and delirium
        assert emergence.year_introduced == "2017"
        assert emergence.previous_indexing[0] == "Anesthesia, General/adverse effects (1967-2016)"
        # NLM's note on it names no year.
        assert (delirium.year_introduced, delirium.previous_indexing) == (None, ())
    finally:
        reader.close()


def test_a_store_has_the_headings_of_a_substance(tmp_path: Path) -> None:
    reader = MeshStoreReader(_build(tmp_path))
    try:
        propofol, bevonium = reader.record("D015742"), reader.record("C000002")
        assert propofol and bevonium
        assert propofol.pharmacological_actions == ("Hypnotics and Sedatives", "Anesthetics, Intravenous")
        assert (propofol.mapped_to, bevonium.mapped_to) == ((), ("Benzilates",))
    finally:
        reader.close()


@pytest.mark.parametrize(("version", "year"), [("1", None), ("2", "2017")])
def test_a_store_of_an_earlier_schema_is_read_without_them_and_is_no_base(
    tmp_path: Path, version: str, year: str | None
) -> None:
    store = _build(tmp_path, "base.sqlite")
    as_schema(version, store)
    reader = MeshStoreReader(store)
    try:
        assert _lookup(reader, "postoperative delirium") == [("Emergence Delirium", "descriptor", "entry_term")]
        emergence = reader.record("D000071257")
        assert emergence and emergence.year_introduced == year
        assert ("year_introduced" in reader.lacks) == (year is None) and "mapped_to" in reader.lacks
    finally:
        reader.close()
    with pytest.raises(MeshStoreError, match="earlier schema"):
        build_store(tmp_path / "next.sqlite", production_year=2026, sources={"descriptor": DESC}, base=store)
    assert not (tmp_path / "next.sqlite").exists()


@pytest.mark.parametrize(
    ("history", "year"),
    [
        # The notes of NLM's 2026 file, and the years NCBI's MeSH database shows for them (2026-12-26).
        ("2017", "2017"),
        ("68; HEMOGLOBINURIA, BACILLARY was heading 1968-81", "1968"),
        ("91(69); was see under CLOSTRIDIUM INFECTIONS 1969-90", "1991(1969)"),
        ("2005 (1966); was check tag only (not a descriptor) 1966-2004", "2005(1966)"),
        ("2016(68)", "2016(1968)"),
        ("91(Aug 77); was see under HOSPITAL DEPARTMENTS 1977-90", "1991(Aug 1977)"),
        ("97,75-93; was ALEUTIAN MINK DISEASE PARVOVIRUS 1994-96", "1997,1975-1993"),
        ("2007 (1974-1977); for TUMOR NECROSIS FACTOR-BETA", "2007(1974-1977)"),
        ("2004, 1963-1993; use CARCINOMA, INFILTRATING DUCT 1994-2003", "2004, 1963-1993"),
        ("91(86)63; was see under TREES 1986-90; was heading 1963-85", "1991(1986)1963"),
        ("91(75)72(66-71); was see under ANTIBODIES 1975-90", "1991(1975)1972(1966-1971)"),
        ("91(82)73(66 only); was see under ANTIGENS, HETEROPHILE 1983-90", "1991(1982)1973(1966 only)"),
        ("2008 (1968,1963)", "2008(1968,1963)"),
        # NCBI shows the first part of these.
        ("2011; 1963-1977; use FAMILY PRACTICE 1978-2010", "2011; 1963-1977"),
        ("2011; 1997-2010 use Mind-Body Relations (Metaphysics)", "2011"),
        ("92; 5-LIPOXYGENASE INHIBITORS was see LIPOXYGENASE INHIBITORS 1992", "1992"),
        ("1992, use NATRIURETIC PEPTIDES, ATRIAL 1986-1991", "1992"),
        ("2000(1992) was EPILEPSY, MYOCLONUS 1977-1991", "2000(1992)"),
        ("95: was 5-OXOPROLYL-PEPTIDASE 1991-94", "1995"),
        ("20090 (1998)", None),
        ("was in Cat F & J 1967-82, was in Cat F & I 1963-66", None),
        ("/blood was BLOOD ACID PHOSPHATASE 1963-67", None),
        ("", None),
    ],
)
def test_the_year_introduced_is_what_the_history_note_begins_with(history: str, year: str | None) -> None:
    assert introduced_year(history) == year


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
