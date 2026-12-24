"""Replay recall completion through the shipped evidence-ledger service.

Usage: uv run python replay_shipped.py <topic data dir> <out.json>

The topic data (``fetch.py``) holds each review's query results, the includes,
and the recorded citation and similarity neighbours of every include. The
screener is the review itself: a record is included when the review's authors
included it. No network and no model calls.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from pubmed_search.application.evidence_ledger import EvidenceLedgerService, expand_ledger
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore


class Recorded:
    """The searcher's iCite and similarity answers, replayed from the topic file."""

    def __init__(self, topic: dict[str, Any]) -> None:
        self.topic = topic

    async def get_citation_metrics(self, pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        rows = {}
        for pmid in pmids:
            links = self.topic["links"].get(pmid) or {"refs": [], "cited": []}
            year = self.topic["year"].get(pmid)
            rows[pmid] = {"pmid": pmid, "year": year, "references": links["refs"], "cited_by": links["cited"]}
        return rows

    async def get_similar_article_scores(self, pmids: Any, *, per_article: int = 100) -> dict[str, dict[str, int]]:
        return {pmid: dict((self.topic["sim"].get(pmid) or [])[:per_article]) for pmid in pmids}


async def replay(path: str) -> dict[str, Any]:
    topic = json.loads(Path(path).read_text(encoding="utf-8"))
    final, results = set(topic["final"]), topic["results"]
    source = Recorded(topic)
    with tempfile.TemporaryDirectory() as root:
        service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(root), None)
        service.create("replay", topic["topic"])
        # The versions of the review itself are known and excluded.
        for start in range(0, len(results), 5000):
            service.seed_pmids("replay", results[start : start + 5000], agent="reader")
        service.seed_pmids("replay", topic["rev"], agent="reader")

        async def decide(pmids: list[str]) -> None:
            for start in range(0, len(pmids), 200):
                rows = [{"pmid": p, "decision": "include" if p in final else "exclude"} for p in pmids[start : start + 200]]
                await service.record("replay", agent="reader", dispositions=rows)

        await decide([*results, *(p for p in topic["rev"] if p not in results)])
        found = len(final & set(results))
        while found:
            answer = await expand_ledger(service, source, "replay", agent="reader", max_year=int(topic["mx"][:4]))
            if not answer["added"]:
                break
            batch: list[str] = []
            while len(batch) < answer["added"]:
                part = await service.next_batch("replay", agent="reader", kind="screen", limit=50)
                items = [item["pmid"] for item in part["items"]]
                await decide(items)
                batch += items
            if service.expansion_plan("replay").finished:
                break
        plan = service.expansion_plan("replay").describe()
    screened = sum(item["added"] for item in plan["rounds"])
    known = set(results) | set(topic["rev"])
    broader = [pmid for pmid in topic["broad"] if pmid not in known][:screened]
    return {
        "topic": topic["topic"],
        "set": topic["set"],
        "query_results": len(results),
        "includes": len(final),
        "found_by_query": found,
        "recovered": plan["recovered"],
        "rounds": len(plan["rounds"]),
        "screened": screened,
        "recovered_by_broader_query": len(final & set(broader)),
    }


def run(path: str) -> dict[str, Any]:
    return asyncio.run(replay(path))


def main() -> None:
    paths = sorted(str(path) for path in Path(sys.argv[1]).glob("*.json"))
    with ProcessPoolExecutor(8) as pool:
        rows = list(pool.map(run, paths))
    summary = {}
    for name in ("clef", "synergy"):
        part = [row for row in rows if row["set"] == name]
        mean = lambda pick: round(sum(pick(row) for row in part) / len(part), 3)  # noqa: E731, B023
        summary[name] = {
            "reviews": len(part),
            "recall_query": mean(lambda r: r["found_by_query"] / r["includes"]),
            "recall_completed": mean(lambda r: (r["found_by_query"] + r["recovered"]) / r["includes"]),
            "recall_broader_query_same_reading": mean(
                lambda r: (r["found_by_query"] + r["recovered_by_broader_query"]) / r["includes"]
            ),
            "missed": sum(r["includes"] - r["found_by_query"] for r in part),
            "recovered": sum(r["recovered"] for r in part),
            "recovered_by_broader_query": sum(r["recovered_by_broader_query"] for r in part),
            "mean_records_screened": mean(lambda r: r["screened"]),
            "worse_than_broader_query": sum(r["recovered"] < r["recovered_by_broader_query"] for r in part),
        }
    Path(sys.argv[2]).write_text(json.dumps({"summary": summary, "topics": rows}, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
