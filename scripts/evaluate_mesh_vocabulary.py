"""Compare the local MeSH vocabulary with NCBI on real review topics.

Three checks per topic, using production code paths:

* parity   -- confirmed exact mappings from the local store vs the NCBI
  ``db=mesh`` adapter. Both apply the same acceptance rules, so any
  difference is a bug or a vocabulary-version difference; each one is listed.
* ATM      -- how often PubMed's automatic term mapping (from the topic's own
  ESearch) agrees with a local mapping. ATM is broader by design; this is a
  reference rate, not a target.
* latency  -- local lookup time vs NCBI lookup time per topic.

``corpus`` builds a reproducible topic list from Cochrane review titles in
PubMed (PMIDs and retrieval date are saved). ``run`` evaluates a corpus and
writes a JSON report. Requires network access to NCBI and an installed local
vocabulary (``pubmed-search-mcp-mesh update``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from pubmed_search.domain.services.mesh_phrase_matching import parse_topic, select_mappings, term_key
from pubmed_search.infrastructure.mesh.installation import MeshInstallation
from pubmed_search.infrastructure.mesh.vocabulary import LocalMeshVocabulary
from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator, _atm_proposals

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
EXTRA_TOPICS = [
    "propofol versus dexmedetomidine sedation and delirium in mechanically ventilated ICU patients",
    "processed EEG monitoring to prevent postoperative delirium in older adults",
    "remimazolam for procedural sedation in elderly patients",
    "BRCA1 mutation breast cancer risk",
    "sepsis biomarkers procalcitonin emergency department",
    "heart attack outcomes after bispectral index guided anesthesia",
    "Ischemia/Reperfusion Injury in kidney transplantation",
    "Diabetes Mellitus, Type 2 and SGLT2 inhibitors heart failure",
    "COVID-19 post-intensive care syndrome",
    "low-dose aspirin for primary prevention of cardiovascular disease",
]


def build_corpus(output: Path, size: int, email: str) -> None:
    params: dict[str, str | int] = {
        "db": "pubmed",
        "term": '"Cochrane Database Syst Rev"[Journal] AND systematic review[pt] AND 2025:2026[dp]',
        "retmax": size,
        "retmode": "json",
        "email": email,
        "tool": "pubmed-search-mcp-evaluation",
    }
    with httpx.Client(timeout=60) as client:
        pmids = client.get(f"{EUTILS}/esearch.fcgi", params=params).json()["esearchresult"]["idlist"]
        time.sleep(0.4)
        summary = client.post(
            f"{EUTILS}/esummary.fcgi",
            data={"db": "pubmed", "id": ",".join(pmids), "retmode": "json", "email": email},
        ).json()["result"]
    topics = [{"id": f"pmid:{pmid}", "topic": summary[pmid]["title"].rstrip(".")} for pmid in pmids if pmid in summary]
    topics += [{"id": f"extra:{index}", "topic": topic} for index, topic in enumerate(EXTRA_TOPICS)]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {
                "source": "PubMed: Cochrane Database Syst Rev systematic reviews 2025-2026, relevance order",
                "retrieved": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "topics": topics,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    sys.stdout.write(f"{len(topics)} topics written to {output}\n")


def _mapping_view(selection: Any) -> dict[str, str]:
    return {term_key(item.phrase.text): item.match.record.preferred for item in selection.confirmed}


async def evaluate(corpus: Path, mesh_dir: Path, email: str, api_key: str | None) -> dict[str, Any]:
    topics = json.loads(corpus.read_text())["topics"]
    local = LocalMeshVocabulary(MeshInstallation(mesh_dir))
    version = local.installation.current()
    if version is None:
        raise SystemExit("No local MeSH vocabulary installed; run pubmed-search-mcp-mesh update")
    network = SearchStrategyGenerator(email=email, api_key=api_key)
    rows: list[dict[str, Any]] = []
    atm_counts = {"agrees": 0, "differs": 0, "not_mapped": 0}
    local_ms: list[float] = []
    network_ms: list[float] = []
    for item in topics:
        phrases = parse_topic(item["topic"])
        lookups = [candidate.text for candidate in phrases.candidates]
        started = time.perf_counter()
        local_records = local.lookup_sync(lookups)
        local_ms.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        network_records = await network.lookup_mesh_records(lookups)
        network_ms.append((time.perf_counter() - started) * 1000)
        local_map = _mapping_view(select_mappings(phrases, local_records))
        network_map = _mapping_view(select_mappings(phrases, network_records))
        analysis = await network.analyze_query(item["topic"])
        proposals = _atm_proposals(analysis.get("translation_set") if isinstance(analysis, dict) else None)
        atm_by_key: dict[str, set[str]] = {}
        for source, names in proposals:
            atm_by_key.setdefault(term_key(source), set()).update(name.casefold() for name in names)
        atm_rows = {}
        for key, preferred in local_map.items():
            proposed = atm_by_key.get(key, set())
            outcome = "agrees" if preferred.casefold() in proposed else "differs" if proposed else "not_mapped"
            atm_counts[outcome] += 1
            if outcome == "differs":
                atm_rows[key] = {"local": preferred, "atm": sorted(proposed)}
        differences = {
            key: {"local": local_map.get(key), "ncbi": network_map.get(key)}
            for key in sorted(set(local_map) | set(network_map))
            if local_map.get(key) != network_map.get(key)
        }
        phrase_differences = {
            key: {
                "local": sorted(record.preferred for record in local_records.get(key, ())),
                "ncbi": sorted(record.preferred for record in network_records.get(key, ())),
            }
            for key in sorted(set(local_records) | set(network_records))
            if {record.preferred for record in local_records.get(key, ())}
            != {record.preferred for record in network_records.get(key, ())}
        }
        rows.append(
            {
                "id": item["id"],
                "topic": item["topic"],
                "local_mappings": local_map,
                "parity": not differences,
                "mapping_differences": differences,
                "record_differences": phrase_differences,
                "atm_differs": atm_rows,
            }
        )
    mapped = sum(atm_counts.values())
    return {
        "schema_version": 1,
        "corpus": str(corpus),
        "local_vocabulary": {"production_year": version.production_year, "built_at": version.built_at},
        "topics": len(rows),
        "parity_topics": sum(row["parity"] for row in rows),
        "topics_with_record_differences": sum(bool(row["record_differences"]) for row in rows),
        "local_mappings": mapped,
        "atm": {**atm_counts, "agreement_rate": round(atm_counts["agrees"] / mapped, 3) if mapped else None},
        "latency_ms": {
            "local_median": round(statistics.median(local_ms), 2),
            "local_p95": round(sorted(local_ms)[int(len(local_ms) * 0.95) - 1], 2),
            "ncbi_median": round(statistics.median(network_ms), 1),
            "ncbi_p95": round(sorted(network_ms)[int(len(network_ms) * 0.95) - 1], 1),
        },
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    corpus = commands.add_parser("corpus", help="build a topic corpus from Cochrane review titles")
    corpus.add_argument("--output", type=Path, required=True)
    corpus.add_argument("--size", type=int, default=100)
    run = commands.add_parser("run", help="evaluate local vs NCBI on a corpus")
    run.add_argument("--corpus", type=Path, required=True)
    run.add_argument("--mesh-dir", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    email = os.environ.get("NCBI_EMAIL", "").strip() or "pubmed-search-evaluation@example.invalid"
    if args.command == "corpus":
        build_corpus(args.output, args.size, email)
        return
    report = asyncio.run(evaluate(args.corpus, args.mesh_dir, email, os.environ.get("NCBI_API_KEY") or None))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    summary = {key: value for key, value in report.items() if key != "rows"}
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
