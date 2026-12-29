"""``pubmed-search mesh`` and ``count`` with headings that differ by a plural, a hyphen, a diacritic or a Greek letter.

``fixtures/mesh/look_alikes_2026.json`` holds names and tree numbers of 31 records of NLM's 2026 files. Both
sources answer from it: the local vocabulary built from it, and NCBI's ``db=mesh`` as recorded on 2026-12-24, whose
exact lookup hands out every record with a folded form of the phrase.
"""

# ruff: noqa: F811 - the imported fixtures are the arguments

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import escape

import pytest

from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, match_term, plain_spelling, term_key
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.runtime import reset_mesh_runtimes
from pubmed_search.infrastructure.mesh.store import MeshStoreReader, build_store
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
from pubmed_search.shared.settings import load_settings
from tests.test_shell_command import library, shell  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from tests.test_shell_command import Library

RECORDS = json.loads((Path(__file__).parent / "fixtures" / "mesh" / "look_alikes_2026.json").read_text("utf-8"))


def _xml(kind: str, records: list[dict[str, Any]]) -> str:
    """*records* in the elements of NLM's files the vocabulary reads."""
    parts = []
    for record in records:
        terms = "".join(f"<Term><String>{escape(term)}</String></Term>" for term in record["terms"])
        trees = "".join(f"<TreeNumber>{number}</TreeNumber>" for number in record["trees"])
        parts.append(
            f"<{kind}Record><{kind}{'Record' if kind == 'Supplemental' else ''}UI>{record['ui']}"
            f"</{kind}{'Record' if kind == 'Supplemental' else ''}UI>"
            f"<{kind}{'Record' if kind == 'Supplemental' else ''}Name><String>{escape(record['terms'][0])}</String>"
            f"</{kind}{'Record' if kind == 'Supplemental' else ''}Name>"
            f"<TreeNumberList>{trees}</TreeNumberList>"
            f"<ConceptList><Concept><TermList>{terms}</TermList></Concept></ConceptList></{kind}Record>"
        )
    return f"<{kind}RecordSet>{''.join(parts)}</{kind}RecordSet>"


def _use_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    descriptors, substances = tmp_path / "desc.xml", tmp_path / "supp.xml"
    descriptors.write_text(_xml("Descriptor", [r for r in RECORDS if r["type"] == "descriptor"]), "utf-8")
    substances.write_text(_xml("Supplemental", [r for r in RECORDS if r["type"] != "descriptor"]), "utf-8")
    store = tmp_path / "store.sqlite"
    build_store(store, production_year=2026, sources={"descriptor": descriptors, "supplementary": substances})
    reader = MeshStoreReader(store)
    monkeypatch.setattr(MeshInstallation, "reader", lambda _self: reader)
    monkeypatch.setattr(
        "pubmed_search.infrastructure.mesh.vocabulary.LocalMeshPolicy.active_source", lambda _self: ("local", "local")
    )


def _use_ncbi(monkeypatch: pytest.MonkeyPatch) -> None:
    by_uid = {str(number): record for number, record in enumerate(RECORDS, start=1)}

    async def exact(_self: Any, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        records = [
            MeshRecord(
                uid=uid,
                preferred=record["terms"][0],
                entry_terms=tuple(record["terms"][1:]),
                tree_numbers=tuple(record["trees"]),
                record_type=record["type"],
            )
            for uid, record in by_uid.items()
        ]
        return {term_key(phrase): tuple(r for r in records if match_term(phrase, r)) for phrase in phrases}

    def esearch(**parameters: Any) -> io.StringIO:
        words = re.findall(r"([^\s*\[]+)(\*?)\[WORD\]", parameters["term"])
        found = [
            uid
            for uid, record in by_uid.items()
            if all(
                re.search(rf"\b{re.escape(word)}" + ("" if cut else r"\b"), " ".join(record["terms"]), re.IGNORECASE)
                for word, cut in words
            )
        ]
        # NCBI's own word search also reads the scope notes: more records than terms with the word.
        noted = ["22"] if "22" not in found else []
        return io.StringIO(
            json.dumps({"esearchresult": {"count": str(len(found) + len(noted)), "idlist": found + noted}})
        )

    def esummary(**parameters: Any) -> io.StringIO:
        uids = parameters["id"].split(",")
        return io.StringIO(
            json.dumps(
                {
                    "result": {
                        uid: {
                            "ds_recordtype": "descriptor"
                            if by_uid[uid]["type"] == "descriptor"
                            else "supplemental-record",
                            "ds_meshui": by_uid[uid]["ui"],
                            "ds_meshterms": by_uid[uid]["terms"],
                            "ds_idxlinks": [
                                {"parent": "0", "treenum": number, "children": []} for number in by_uid[uid]["trees"]
                            ],
                        }
                        for uid in uids
                        if uid in by_uid
                    }
                    | {"0": {"ds_meshterms": ["Above"]}}
                }
            )
        )

    monkeypatch.setattr(SearchStrategyGenerator, "lookup_mesh_records", exact)
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.entrez.esearch", esearch)
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.entrez.esummary", esummary)


@pytest.fixture(params=["local", "ncbi"])
def source(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    reset_mesh_runtimes()
    if request.param == "local":
        _use_local(monkeypatch, tmp_path)
    else:
        _use_ncbi(monkeypatch)
    yield request.param
    reset_mesh_runtimes()


def _answers(out: list[str]) -> dict[str, dict[str, Any]]:
    return {row["term"]: row for row in map(json.loads, out)}


def test_the_spelling_as_given_decides_before_a_folded_one(library: Library, source: str, shell: Any) -> None:
    given = {
        "Insulin": ("heading", "Insulin"),
        "insulins": ("heading", "Insulins"),
        "Pharmacy": ("heading", "Pharmacy"),
        "Pharmacies": ("heading", "Pharmacies"),
        "Retin-A": ("entry_term", "Tretinoin"),
        "Tumor Necrosis Factor": ("entry_term", "Tumor Necrosis Factor-alpha"),
        "Nicotinic Acid": ("entry_term", "Niacin"),
        "Taxanes": ("entry_term", "Taxoids"),
        "(-)-Ketamine": ("entry_term", "Esketamine"),
        # Without a literal match the folded one still counts, and matched_term shows the difference.
        "retinas": ("heading", "Retina"),
    }
    code, out, err = shell("mesh", *given, "--format", "jsonl")
    assert code == 0, err
    rows = _answers(out)
    assert {term: (row["match"], row["heading"]) for term, row in rows.items()} == given
    assert rows["retinas"]["matched_term"] == "Retina"


def test_diacritics_and_greek_letters_are_read_as_pubmed_reads_them(library: Library, source: str, shell: Any) -> None:
    given = {
        "Sjögren's Syndrome": "Sjogren's Syndrome",
        "Behçet Syndrome": "Behcet Syndrome",
        "TNF-α": "Tumor Necrosis Factor-alpha",
        "β-lactamases": "beta-Lactamases",
        "Sjögren-Mikulicz syndrome": "Sjögren-Mikulicz syndrome",
    }
    code, out, err = shell("mesh", *given, "Sjögren", "--format", "jsonl")
    assert code == 0, err
    rows = _answers(out)
    assert {term: rows[term]["heading"] for term in given} == given
    assert rows["Sjögren"]["candidates"][0] == "Sjogren's Syndrome"
    assert "Sjögren-Mikulicz syndrome [supplementary]" in rows["Sjögren"]["candidates"]


def test_plain_spelling_leaves_other_text_alone() -> None:
    assert plain_spelling("IFN-γ µ-opioid Ménière Sjøgren Łódź") == "IFN-gamma mu-opioid Meniere Sjogren Lodz"
    assert plain_spelling("Guillain–Barré “x”") == "Guillain–Barre “x”"


def test_a_short_word_has_to_be_a_whole_word(library: Library, source: str, shell: Any) -> None:
    code, out, err = shell("mesh", "flu", "MS", "Hypertens", "--format", "jsonl")
    assert code == 0
    rows = _answers(out)
    assert rows["flu"]["candidates"] == ["Influenza, Human"]
    assert rows["MS"]["candidates"] == ["Wortmannin", "Multiple Sclerosis"]
    assert rows["Hypertens"]["candidates"] == ["Hypertension"]
    # NCBI also found a record without the word in its terms, which is no candidate.
    assert not any("candidates listed" in line for line in err)


def test_count_advises_on_what_pubmed_reports(library: Library, source: str, shell: Any) -> None:
    reported = {
        '"flu"[Mesh:NoExp]': '"flu"[Mesh:NoExp]',
        '"TNF-α"[Mesh]': '"TNF-alpha"[Mesh]',
        '"Retin-A"[Mesh]': '"Retin-A"[Mesh]',
        '"Hypertension/treatment"[Mesh]': '"Hypertension/treatment"[Mesh]',
        '"adverse effects"[Mesh]': '"adverse effects"[Mesh]',
        # PubMed names a phrase the query does not have in these words.
        '"tumour necrosis x"[Mesh]': '"Insulin y"[Mesh]',
        '"MS"[Mesh]': '"MS"[Mesh]',
    }
    for query, phrase in reported.items():
        library.diagnostics[query] = {"provider_warnings": {"quoted_phrases_not_found": [phrase]}}
    code, _, err = shell("count", *reported)
    assert code == 0
    said = "\n".join(err)
    assert 'line 1: "flu"[Mesh:NoExp] is not a heading; the closest are: Influenza, Human\n' in said
    assert 'line 2: "TNF-α"[Mesh] is not a heading; MeSH has it as "Tumor Necrosis Factor-alpha"[Mesh]' in said
    assert 'line 3: "Retin-A"[Mesh] is not a heading; MeSH has it as "Tretinoin"[Mesh]' in said
    assert "the heading \"Hypertension\"[MeSH Terms] exists, but 'treatment' is not a MeSH qualifier" in said
    assert '"adverse effects"[Mesh] is a subheading, not a heading: "adverse effects"[Subheading]' in said
    assert 'line 6: "Insulin y"[Mesh] is not a heading; the closest are: Insulin' in said
    assert "the closest are: Wortmannin; Multiple Sclerosis" in said


def test_a_subheading_is_named_as_one(library: Library, source: str, shell: Any) -> None:
    code, _, err = shell("mesh", "Adverse effects")
    assert code == 0
    assert any('a subheading, not a heading; it is searched as "adverse effects"[Subheading]' in line for line in err)


def test_records_ncbi_did_not_hand_over_are_not_called_candidates(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_mesh_runtimes()
    _use_ncbi(monkeypatch)
    monkeypatch.setattr(
        "pubmed_search.infrastructure.ncbi.entrez.esearch",
        lambda **_: io.StringIO(json.dumps({"esearchresult": {"count": "1200", "idlist": ["1"]}})),
    )
    _, out, err = shell("mesh", "Insul", "--format", "jsonl")
    assert json.loads(out[0])["candidates"] == ["Insulin"]
    assert any("1199 more records of the word search were not read" in line for line in err)
    assert not any("--candidates" in line for line in err)


@pytest.mark.parametrize("damaged", [True, False])
def test_an_unusable_installed_vocabulary_is_not_called_absent(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damaged: bool
) -> None:
    _use_ncbi(monkeypatch)
    monkeypatch.setenv("PUBMED_MESH_DIR", str(tmp_path))
    monkeypatch.setattr("pubmed_search.shared.settings.get_settings", load_settings)
    if damaged:
        (tmp_path / "versions").mkdir(parents=True)
        (tmp_path / "versions" / "mesh-2026.sqlite").write_bytes(b"\x07\x01" * 4096)
        (tmp_path / "current.json").write_text('{"file": "versions/mesh-2026.sqlite"}', "utf-8")
    reset_mesh_runtimes()
    code, _, err = shell("mesh", "Insulin")
    assert code == 0
    assert ("the installed vocabulary could not be read" in err[-1]) is damaged
    assert ("no local vocabulary is installed" in err[-1]) is not damaged

    monkeypatch.setenv("PUBMED_MESH_RESOLVER", "local")
    reset_mesh_runtimes()
    code, out, err = shell("mesh", "Insulin")
    assert (code, out) == (3, [])
    assert "PUBMED_MESH_RESOLVER=local" in err[-1] and "pubmed-search-mcp-mesh update" in err[-1]
    reset_mesh_runtimes()
