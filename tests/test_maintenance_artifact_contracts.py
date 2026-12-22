"""Prevent misplaced files, unsupported paper inputs, and accidental source uploads."""

from __future__ import annotations

import csv
import json
import re
import zipfile
from pathlib import Path

import pytest
import yaml
from scripts.build_publication import (
    baseline_comparisons,
    load_evidence,
    prepare,
    source_bundle,
    stopping_summary,
    validate_citations,
)
from scripts.check_repository_layout import inventory, write_document_catalog

ROOT = Path(__file__).resolve().parents[1]


def test_layout_detects_new_and_ambiguous_files_but_excludes_ignored_output(git_repository: Path) -> None:
    tmp_path = git_repository
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build/private.log").write_text("local output", encoding="utf-8")
    (tmp_path / "stray.md").touch()
    layout = {"categories": [{"name": "config", "status": "current", "files": [".gitignore"]}]}
    result = inventory(tmp_path, layout)
    assert result["total_files"] == 2
    assert result["errors"] == [{"path": "stray.md", "matching_categories": []}]
    layout["categories"].extend({"name": name, "status": "current", "files": ["stray.md"]} for name in ("a", "b"))
    assert inventory(tmp_path, layout)["errors"] == [{"path": "stray.md", "matching_categories": ["a", "b"]}]


def test_published_markdown_catalog_covers_tracked_documents(tmp_path: Path) -> None:
    layout = json.loads((ROOT / "docs/repository-layout.json").read_text(encoding="utf-8"))
    result = inventory(ROOT, layout, documents_only=True)
    assert not result["errors"]
    output = tmp_path / "catalog.csv"
    write_document_catalog(ROOT, output, result["files"])
    assert output.read_bytes() == (ROOT / "docs/reports/markdown-catalog.csv").read_bytes()
    with output.open(encoding="utf-8", newline="") as stream:
        docs = {row["path"]: row for row in csv.DictReader(stream)}
    assert docs["docs/site-content/overview.md"]["source"] == "README.md"
    assert docs["docs/archive/research/roadmap-through-v090.md"]["status"] == "historical"
    guide = "plugins/pubmed-search/skills/pipeline-persistence/references/pipeline-tutorial.md"
    assert docs[guide]["source"] == "docs/guides/PIPELINE_MODE_TUTORIAL.en.md"


@pytest.mark.parametrize("escape", [False, True])
def test_publication_rejects_tampered_or_out_of_scope_evidence(tmp_path: Path, escape: bool) -> None:
    publication = tmp_path / "docs/publication"
    publication.mkdir(parents=True)
    reports = tmp_path / "docs/reports"
    reports.mkdir()
    record = {"path": "docs/reports/result.json", "sha256": "0" * 64}
    (reports / "result.json").write_text('{"invented_score": 1.0}', encoding="utf-8")
    if escape:
        record["path"] = "../outside.json"
    (publication / "evidence.json").write_text(json.dumps({"records": {"test": record}}), encoding="utf-8")
    with pytest.raises(ValueError, match="outside docs/reports" if escape else "hash mismatch"):
        load_evidence(tmp_path)


def test_publication_rejects_broken_and_duplicate_citations() -> None:
    with pytest.raises(ValueError, match=r"missing=.*absent"):
        validate_citations(r"\citep{absent}", "@article{actual, title={An article}}")
    with pytest.raises(ValueError, match="Duplicate"):
        validate_citations(r"\citep{same}", "@article{same, title={One}}\n@misc{same, title={Two}}")


def test_current_manuscript_build_packages_only_portable_sources(tmp_path: Path) -> None:
    receipt = prepare(ROOT, tmp_path)
    assert receipt["status"] == "prepared; not compiled or submitted"
    # Compilation is explicit, never a side effect of validating evidence.
    assert not (tmp_path / "main.pdf").exists()
    with pytest.raises(ValueError, match=r"main\.bbl"):
        source_bundle(tmp_path)
    (tmp_path / "main.bbl").write_text("resolved bibliography fixture", encoding="utf-8")
    (tmp_path / "main.pdf").write_bytes(b"not an upload source")
    (tmp_path / "private-notes.txt").write_text("must not be uploaded", encoding="utf-8")
    with zipfile.ZipFile(source_bundle(tmp_path)) as archive:
        names = archive.namelist()
        assert "main.bbl" in names and "references.bib" in names
        assert "main.pdf" not in names and "private-notes.txt" not in names
        assert all(Path(name).name == name for name in names)
        assert archive.read("main.tex") == (ROOT / "docs/publication/main.tex").read_bytes()
    # Even an allowlisted name must not pull in a symlink's external contents.
    (tmp_path / "main.bbl").unlink()
    try:
        (tmp_path / "main.bbl").symlink_to(tmp_path / "private-notes.txt")
    except OSError:
        return  # Windows installations may not grant symlink creation.
    with pytest.raises(ValueError, match="unsafe"):
        source_bundle(tmp_path)


def test_manuscript_uses_every_generated_number(tmp_path: Path) -> None:
    prepare(ROOT, tmp_path)
    manuscript = (ROOT / "docs/publication/main.tex").read_text(encoding="utf-8")
    macros = re.findall(r"\\newcommand\{\\(\w+)\}", (tmp_path / "evidence.tex").read_text(encoding="utf-8"))
    assert len(macros) == len(set(macros)) > 0
    assert [name for name in macros if f"\\{name}{{}}" not in manuscript] == []


def test_baseline_comparison_names_only_effects_beyond_rounding() -> None:
    cells = {
        ("S8", "Haiku"): "0.47 ±0.31 · $0.026 | 1.00 ±0.00 · $0.016",
        ("S8", "Sonnet"): "0.98 ±0.01 · $0.100 | 1.00 ±0.00 · $0.200",
        ("S2b", "Sonnet"): "0.64 ±0.04 · $0.089 | 0.30 ±0.10 · $0.249",
    }
    lines = [
        f"| {task} | {model} | {cells.get((task, model), '0.50 ±0.10 · $0.100 | 0.55 ±0.10 · $0.100')} | – |"
        for task in ("S2a", "S2b", "S7", "S8", "S9")
        for model in ("Haiku", "Sonnet", "Opus")
    ]
    rows = {(row["task"], row["model"]): row for row in baseline_comparisons("\n".join(lines))}
    assert rows["S8", "Haiku"]["effect"] == "gain"
    assert rows["S2b", "Sonnet"]["effect"] == "loss"
    assert rows["S8", "Sonnet"]["effect"] == "none"  # 0.02 ± 0.01 could be rounding alone
    assert rows["S8", "Sonnet"]["cost_ratio"] == pytest.approx(2.0)
    with pytest.raises(ValueError, match="Expected 15"):
        baseline_comparisons("\n".join(lines[1:]))


def test_stopping_summary_takes_the_earlier_rule_and_counts_unstopped_topics_as_fully_read() -> None:
    topics = {
        "both": {
            "candidates": 2000,
            "stops": {
                "budget": {"screened": 800, "fraction": 0.4, "recall": 1.0},
                "run100": {"screened": 400, "fraction": 0.2, "recall": 0.9},
            },
        },
        "neither": {"candidates": 60, "stops": {"run50": {"screened": 55, "fraction": 0.9, "recall": 0.5}}},
    }
    summary = stopping_summary({"topics": topics})
    assert summary["mean"] == pytest.approx(0.6)
    assert summary["large_topics"] == 1 and summary["large_mean"] == pytest.approx(0.2)
    assert summary["min_recall"] == pytest.approx(0.9)


def test_author_and_archive_identity_remain_consistent() -> None:
    citation = yaml.safe_load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert citation["authors"] == citation["preferred-citation"]["authors"]
    manuscript = (ROOT / "docs/publication/main.tex").read_text(encoding="utf-8")
    for author in citation["authors"]:
        assert f"{author['given-names']} {author['family-names']}" in manuscript
        assert author["affiliation"] in manuscript
    # Archived drafts have a stable checksum record independent of future Git history.
    manifest = json.loads((ROOT / "docs/archive/publication/originals.json").read_text(encoding="utf-8"))
    from hashlib import sha256

    for name, expected in manifest["sha256"].items():
        assert sha256((ROOT / "docs/archive/publication" / name).read_bytes()).hexdigest() == expected
