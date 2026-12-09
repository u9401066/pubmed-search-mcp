"""Ground truth and today's fallback for decision point B, using the repo's own classifier.

Run from the repository directory so the repo package is imported (never copied):
    cd "$REPO" && uv run --frozen python <this file> <design_records.json> <out.json>

truth     = classify_study_design(publication_types, mesh_terms)          (indexed only)
heuristic = classify_study_design([], [], title=title, abstract=abstract) (today's fallback)
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pubmed_search
from pubmed_search.domain.services.study_design import (
    FAMILY_UNSPECIFIED,
    INDEXED_BASES,
    classify_study_design,
)

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
data = json.loads(src.read_text())
rows = []
for topic, block in data["topics"].items():
    for rank, rec in enumerate(block["records"]):
        truth = classify_study_design(rec["publication_types"], rec["mesh_terms"])
        heur = classify_study_design([], [], title=rec["title"], abstract=rec["abstract"])
        rows.append({
            "topic": topic,
            "rank": rank,
            "pmid": rec["pmid"],
            "truth_family": truth.family,
            "truth_key": truth.key,
            "truth_basis": truth.basis,
            "truth_indexed": truth.basis in INDEXED_BASES and truth.family != FAMILY_UNSPECIFIED,
            "heuristic_family": None if heur.family == FAMILY_UNSPECIFIED else heur.family,
            "heuristic_key": heur.key,
            "heuristic_matched": list(heur.matched),
        })
try:
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
except Exception:  # noqa: BLE001
    commit = None
dst.write_text(json.dumps({"repo_commit": commit, "pubmed_search_file": pubmed_search.__file__,
                           "python": sys.version, "rows": rows}, indent=1))
n_idx = sum(r["truth_indexed"] for r in rows)
print(f"rows={len(rows)} indexed_truth={n_idx} commit={commit}")
