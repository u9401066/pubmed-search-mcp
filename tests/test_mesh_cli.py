"""``pubmed-search-mcp-mesh`` status, lookup and verify over a fixture installation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.store import build_store
from pubmed_search.presentation import mesh_cli

if TYPE_CHECKING:
    import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "mesh"


def _install(root: Path) -> MeshInstallation:
    installation = MeshInstallation(root)
    target = installation.new_version_path(2026)
    build_store(
        target,
        production_year=2026,
        sources={"descriptor": FIXTURES / "desc2026_sample.xml", "supplementary": FIXTURES / "supp2026_sample.xml"},
    )
    installation.publish(target)
    return installation


def test_status_before_install_reports_not_installed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert mesh_cli.main(["--dir", str(tmp_path / "mesh"), "--json", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["installed"] is False


def test_lookup_reports_exact_matches_with_mesh_ui(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _install(tmp_path / "mesh")

    assert mesh_cli.main(["--dir", str(tmp_path / "mesh"), "--json", "lookup", "postoperative delirium", "ICU"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["results"]["ICU"] == []
    [match] = payload["results"]["postoperative delirium"]
    assert match["mesh_ui"] == "D000071257"
    assert match["preferred"] == "Emergence Delirium"
    assert match["matched_on"] == "entry_term"


def test_verify_rejects_an_incomplete_vocabulary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _install(tmp_path / "mesh")

    assert mesh_cli.main(["--dir", str(tmp_path / "mesh"), "--json", "verify"]) == 1

    outcome = json.loads(capsys.readouterr().out)
    assert outcome["ok"] is False
    assert any("descriptors" in problem for problem in outcome["problems"])
    assert not any("Delirium" in problem for problem in outcome["problems"])  # known lookups still resolve


def test_verify_without_installation_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert mesh_cli.main(["--dir", str(tmp_path / "none"), "--json", "verify"]) == 1
    assert json.loads(capsys.readouterr().out)["problems"] == ["No local MeSH vocabulary is installed"]
