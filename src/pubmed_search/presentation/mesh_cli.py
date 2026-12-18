"""``pubmed-search-mcp-mesh``: install, update, inspect and verify the local MeSH vocabulary.

Commands print JSON with ``--json`` and readable lines otherwise. ``update``
downloads only files NLM changed since the last check; ``verify`` exits
non-zero when the installed store fails integrity or sanity checks.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from typing import Any

from pubmed_search.domain.services.mesh_phrase_matching import matches_for, term_key
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.updater import MeshUpdater
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshVocabulary
from pubmed_search.shared.proxy_env import sanitize_no_proxy_env
from pubmed_search.shared.settings import load_settings

# Records every complete production year contains; a store missing one is not usable.
SANITY_PHRASES = {
    "delirium": ("Delirium", "descriptor"),
    "randomized controlled trial": ("Randomized Controlled Trial", "publication_type"),
    "adults": ("Adult", "descriptor"),
}
MIN_DESCRIPTORS = 25_000
MIN_SUPPLEMENTARY = 200_000


def _write(line: str) -> None:
    sys.stdout.write(line + "\n")


def _print(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        _write(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    for key, value in payload.items():
        shown = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
        _write(f"{key}: {shown}")


def verify(installation: MeshInstallation) -> dict[str, Any]:
    """Integrity, record counts and known exact lookups of the published store."""
    reader = installation.reader()
    if reader is None:
        return {"ok": False, "problems": ["No local MeSH vocabulary is installed"]}
    problems: list[str] = []
    with sqlite3.connect(f"file:{reader.path}?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            problems.append("SQLite integrity_check failed")
        counts = dict(db.execute("SELECT record_type, COUNT(*) FROM record GROUP BY record_type").fetchall())
    if counts.get("descriptor", 0) < MIN_DESCRIPTORS:
        problems.append(f"Only {counts.get('descriptor', 0)} descriptors")
    if counts.get("supplementary_concept", 0) < MIN_SUPPLEMENTARY:
        problems.append(f"Only {counts.get('supplementary_concept', 0)} supplementary concepts")
    for phrase, (preferred, record_type) in SANITY_PHRASES.items():
        records = [record.to_mesh_record() for record in reader.records_for_keys([term_key(phrase)])[term_key(phrase)]]
        found = {(match.record.preferred, match.record.record_type) for match in matches_for(phrase, records)}
        if (preferred, record_type) not in found:
            problems.append(f"{phrase!r} does not resolve to {preferred} ({record_type})")
    return {
        "ok": not problems,
        "production_year": reader.production_year,
        "record_counts": counts,
        "problems": problems,
    }


def lookup(installation: MeshInstallation, phrases: list[str]) -> dict[str, Any]:
    reader = installation.reader()
    if reader is None:
        return {"installed": False, "results": {}}
    found = LocalMeshVocabulary(installation).lookup_sync(phrases)
    results: dict[str, Any] = {}
    for phrase in phrases:
        records = found.get(term_key(phrase), ())
        results[phrase] = [
            {
                "mesh_ui": match.record.mesh_ui,
                "preferred": match.record.preferred,
                "record_type": match.record.record_type,
                "search_field": match.record.search_field,
                "matched_on": match.matched_on,
                "matched_term": match.matched_term,
            }
            for match in matches_for(phrase, records)
        ]
    return {"installed": True, "production_year": reader.production_year, "results": results}


def main(argv: list[str] | None = None) -> int:
    sanitize_no_proxy_env(os.environ)
    parser = argparse.ArgumentParser(prog="pubmed-search-mcp-mesh", description=__doc__)
    parser.add_argument("--dir", help="installation directory (default: PUBMED_MESH_DIR or <PUBMED_DATA_DIR>/mesh)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show the installed version and the last update check")
    update = commands.add_parser("update", help="download changed NLM files and rebuild incrementally")
    update.add_argument("--force", action="store_true", help="download both files and rebuild from scratch")
    update.add_argument("--year", type=int, help="pin a MeSH production year (default: PUBMED_MESH_YEAR or current)")
    commands.add_parser("verify", help="check integrity, record counts and known lookups")
    lookup_parser = commands.add_parser("lookup", help="show exact local MeSH matches for phrases")
    lookup_parser.add_argument("phrases", nargs="+")
    args = parser.parse_args(argv)

    settings = load_settings()
    from pathlib import Path

    installation = MeshInstallation(Path(args.dir).expanduser() if args.dir else settings.mesh_root)
    if args.command == "status":
        _print(installation.status(), as_json=args.json)
        return 0
    if args.command == "update":
        if not args.json:
            _write("Checking NLM for MeSH updates (a first install downloads about 65 MB and builds for a minute)...")
        result = MeshUpdater(installation).update(force=args.force, year=args.year or settings.mesh_year)
        _print(result.to_dict(), as_json=args.json)
        return 0 if result.status in {"installed", "updated", "up_to_date"} else 1
    if args.command == "verify":
        outcome = verify(installation)
        _print(outcome, as_json=args.json)
        return 0 if outcome["ok"] else 1
    _print(lookup(installation, args.phrases), as_json=args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
