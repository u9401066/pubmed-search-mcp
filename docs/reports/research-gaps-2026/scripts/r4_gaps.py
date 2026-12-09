"""R4: were the research-gap candidates of a past cut filled later?

Usage::

    uv run python docs/reports/research-gaps-2026/scripts/r4_gaps.py \\
        --output docs/reports/research-gaps-2026/r4

For each topic the script reads the whole PubMed population once (PMIDs,
iCite records, publication types), cuts it at each year of ``--cuts`` exactly
as ``as_of_year`` does, and computes the research lines and gap candidates
with the server's own functions. The papers published in the follow-up
window after the cut then decide the outcome:

- a pair of lines is *bridged* by a later paper citing members of both; the
  bridge rate is papers citing both / papers citing either;
- a line is *rebuilt* by later primary studies citing at least two members;
  the rebuild ratio divides their number by the line's primary studies in
  the six years before the stall window.

Writes ``structures.jsonl`` (one cut per line: every pair and line with its
features and outcome), ``stated.json`` (stated-gap sentences at the last
cut) and ``summary.json`` (the comparisons of the pre-registered protocol in
``docs/design/RESEARCH_GAPS.md``). No model and no agent is involved.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from pubmed_search.application.chronicle.citation_source import SearcherCitationSource
from pubmed_search.application.chronicle.flow_branches import describe_branches
from pubmed_search.application.chronicle.gaps import (
    MAX_CROSS_LIFT,
    MIN_EXPECTED_PRIMARY,
    MIN_LINE_SIMILARITY,
    MIN_RECENT_CITERS,
    STALL_YEARS,
    is_stalled,
    is_unbridged,
    line_activity,
    line_pairs,
    stated_gaps,
)
from pubmed_search.application.chronicle.knowledge_flow import build_citation_graph
from pubmed_search.infrastructure.ncbi import LiteratureSearcher

TOPICS = (
    "sugammadex",
    "transversus abdominis plane block",
    "videolaryngoscopy",
    "high-flow nasal cannula",
    "ketamine depression",
    "tranexamic acid trauma",
    "dexmedetomidine delirium",
)
CUTS = (2015, 2018)
FOLLOW_UP_YEARS = 7
STATED_REVIEWS = 20


def _rank(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        for index in order[position : end + 1]:
            ranks[index] = (position + end) / 2 + 1
        position = end + 1
    return ranks


def spearman(left: list[float], right: list[float]) -> float | None:
    """Spearman rank correlation (average ranks for ties)."""
    if len(left) < 3:
        return None
    x, y = _rank(left), _rank(right)
    mean_x, mean_y = statistics.fmean(x), statistics.fmean(y)
    cov = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y, strict=True))
    var = (sum((a - mean_x) ** 2 for a in x) * sum((b - mean_y) ** 2 for b in y)) ** 0.5
    return round(cov / var, 3) if var else None


async def cut_structure(
    topic: str,
    cut: int,
    records: dict[str, Any],
    secondary: frozenset[str],
    notices: frozenset[str],
) -> dict[str, Any]:
    """Compute lines and candidates at *cut* and score them on the follow-up window."""
    kept = {pmid: item for pmid, item in records.items() if pmid not in notices}
    past = {pmid: item for pmid, item in kept.items() if item.year is not None and item.year <= cut}
    primary_past = frozenset(pmid for pmid in past if pmid not in secondary)
    graph = build_citation_graph(past)
    _section, branch_of = describe_branches(
        graph,
        year_of=lambda pmid: past[pmid].year,
        chronology=lambda pmid: (past[pmid].year or 0, int(pmid)),
        main_paths={},
        primary=primary_past,
        recent_from_year=cut - 1,
    )
    members: dict[str, list[str]] = {}
    for pmid, line in branch_of.items():
        members.setdefault(line, []).append(pmid)
    titles = {pmid: past[pmid].title for pmid in branch_of}
    pairs = line_pairs(graph, members, branch_of, titles) if len(members) > 1 else []
    activity = line_activity(members, past, graph, primary_past, cut)

    window = range(cut + 1, cut + FOLLOW_UP_YEARS + 1)
    later = [item for item in kept.values() if item.year in window]
    lines_cited: list[tuple[int, set[str], bool, Counter[str]]] = []
    for item in later:
        per_line: Counter[str] = Counter(branch_of[ref] for ref in item.references if ref in branch_of)
        if per_line:
            lines_cited.append((item.year, set(per_line), item.pmid not in secondary, per_line))

    for pair in pairs:
        left, right = pair["lines"]
        either = [year for year, cited, _primary, _counts in lines_cited if left in cited or right in cited]
        both = sorted(year for year, cited, _primary, _counts in lines_cited if left in cited and right in cited)
        pair["candidate"] = is_unbridged(pair)
        pair["low_link"] = pair["cross_lift"] is not None and pair["cross_lift"] <= MAX_CROSS_LIFT
        pair["later_citing_either"] = len(either)
        pair["later_citing_both"] = len(both)
        pair["bridge_rate"] = round(len(both) / len(either), 4) if either else None
        pair["first_bridge_lead_years"] = both[0] - cut if both else None
        # Post hoc (not in the protocol): bridges by primary studies only, without reviews and comments.
        primary_either = [
            year for year, cited, primary, _c in lines_cited if primary and (left in cited or right in cited)
        ]
        primary_both = [
            year for year, cited, primary, _c in lines_cited if primary and left in cited and right in cited
        ]
        pair["later_primary_citing_both"] = len(primary_both)
        pair["primary_bridge_rate"] = round(len(primary_both) / len(primary_either), 4) if primary_either else None
        pair["sizes"] = [len(members[left]), len(members[right])]
    for line in activity:
        builders = sorted(
            year for year, _cited, primary, counts in lines_cited if primary and counts.get(line["line"], 0) >= 2
        )
        prior = line["primary_in_prior_window"]
        expected = line["expected_primary_in_window"]
        slowed = expected >= MIN_EXPECTED_PRIMARY and line["primary_in_window"] <= 0.25 * expected
        line["group"] = (
            "stalled"
            if is_stalled(line)
            else "dormant"
            if slowed
            else "active"
            if expected >= MIN_EXPECTED_PRIMARY
            else "small"
        )
        line["later_primary_builders"] = len(builders)
        line["rebuild_ratio"] = round(len(builders) / prior, 4) if prior else None
        line["first_builder_lead_years"] = builders[0] - cut if builders else None
        line.pop("recent_citer_examples", None)
    return {
        "topic": topic,
        "cut": cut,
        "follow_up": [window.start, window.stop - 1],
        "papers_at_cut": len(past),
        "linked_at_cut": len(graph.order),
        "lines": len(members),
        "later_papers": len(later),
        "pairs": pairs,
        "line_activity": activity,
    }


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def summarize(structures: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply the pre-registered comparisons."""
    pairs = [pair for item in structures for pair in item["pairs"] if pair["bridge_rate"] is not None]
    candidates = [pair for pair in pairs if pair["candidate"]]
    low_dissimilar = [pair for pair in pairs if pair["low_link"] and not pair["candidate"]]
    per_structure = []
    for item in structures:
        rated = [pair for pair in item["pairs"] if pair["bridge_rate"] is not None]
        cand = [pair["bridge_rate"] for pair in rated if pair["candidate"]]
        comp = [pair["bridge_rate"] for pair in rated if pair["low_link"] and not pair["candidate"]]
        if cand and comp:
            per_structure.append(
                {
                    "topic": item["topic"],
                    "cut": item["cut"],
                    "candidate_mean": _mean(cand),
                    "comparison_mean": _mean(comp),
                    "candidate_higher": statistics.fmean(cand) > statistics.fmean(comp),
                }
            )
    low = [pair for pair in pairs if pair["low_link"]]
    lines = [line for item in structures for line in item["line_activity"]]
    groups: dict[str, Any] = {}
    for group in ("stalled", "dormant", "active"):
        chosen = [line for line in lines if line["group"] == group]
        ratios = [line["rebuild_ratio"] for line in chosen if line["rebuild_ratio"] is not None]
        leads = [line["first_builder_lead_years"] for line in chosen if line["first_builder_lead_years"] is not None]
        groups[group] = {
            "lines": len(chosen),
            "rebuilt_share": _mean([1.0 if line["later_primary_builders"] else 0.0 for line in chosen]),
            "mean_rebuild_ratio": _mean(ratios),
            "median_rebuild_ratio": round(statistics.median(ratios), 4) if ratios else None,
            "median_lead_years": statistics.median(leads) if leads else None,
            "examples": [
                {
                    "topic": next(item["topic"] for item in structures if line in item["line_activity"]),
                    "cut": next(item["cut"] for item in structures if line in item["line_activity"]),
                    "line": line["line"],
                    "expected": line["expected_primary_in_window"],
                    "in_window": line["primary_in_window"],
                    "recent_citers": line["recent_citers"],
                    "later_primary_builders": line["later_primary_builders"],
                    "rebuild_ratio": line["rebuild_ratio"],
                }
                for line in chosen[:12]
            ]
            if group != "active"
            else [],
        }
    return {
        "protocol": "docs/design/RESEARCH_GAPS.md section 6",
        "thresholds": {
            "min_line_similarity": MIN_LINE_SIMILARITY,
            "max_cross_lift": MAX_CROSS_LIFT,
            "stall_years": STALL_YEARS,
            "min_expected_primary": MIN_EXPECTED_PRIMARY,
            "min_recent_citers": MIN_RECENT_CITERS,
            "follow_up_years": FOLLOW_UP_YEARS,
        },
        "structures": len(structures),
        "pairs": {
            "rated": len(pairs),
            "candidates": len(candidates),
            "low_link_dissimilar_pairs": len(low_dissimilar),
            "candidate": {
                "mean_bridge_rate": _mean([pair["bridge_rate"] for pair in candidates]),
                "bridged_share": _mean([1.0 if pair["later_citing_both"] else 0.0 for pair in candidates]),
                "median_lead_years": statistics.median(
                    [pair["first_bridge_lead_years"] for pair in candidates if pair["first_bridge_lead_years"]]
                )
                if any(pair["first_bridge_lead_years"] for pair in candidates)
                else None,
            },
            "low_link_dissimilar": {
                "mean_bridge_rate": _mean([pair["bridge_rate"] for pair in low_dissimilar]),
                "bridged_share": _mean([1.0 if pair["later_citing_both"] else 0.0 for pair in low_dissimilar]),
            },
            "all_pairs": {"mean_bridge_rate": _mean([pair["bridge_rate"] for pair in pairs])},
            "spearman_all_pairs": {
                "similarity_vs_bridge_rate": spearman(
                    [pair["similarity"] for pair in pairs], [pair["bridge_rate"] for pair in pairs]
                ),
                "cross_lift_vs_bridge_rate": spearman(
                    [pair["cross_lift"] or 0.0 for pair in pairs], [pair["bridge_rate"] for pair in pairs]
                ),
            },
            "spearman_low_link_pairs": {
                "similarity_vs_bridge_rate": spearman(
                    [pair["similarity"] for pair in low], [pair["bridge_rate"] for pair in low]
                ),
            },
            "post_hoc_primary_bridges": {
                "candidate_mean_rate": _mean(
                    [pair["primary_bridge_rate"] for pair in candidates if pair.get("primary_bridge_rate") is not None]
                ),
                "low_link_dissimilar_mean_rate": _mean(
                    [
                        pair["primary_bridge_rate"]
                        for pair in low_dissimilar
                        if pair.get("primary_bridge_rate") is not None
                    ]
                ),
                "candidate_bridged_share": _mean(
                    [1.0 if pair.get("later_primary_citing_both") else 0.0 for pair in candidates]
                ),
                "low_link_dissimilar_bridged_share": _mean(
                    [1.0 if pair.get("later_primary_citing_both") else 0.0 for pair in low_dissimilar]
                ),
            },
            "per_structure": per_structure,
            "structures_where_candidates_bridge_more": sum(item["candidate_higher"] for item in per_structure),
            "structures_compared": len(per_structure),
            "candidate_examples": [
                {
                    "topic": next(item["topic"] for item in structures if pair in item["pairs"]),
                    "cut": next(item["cut"] for item in structures if pair in item["pairs"]),
                    "similarity": pair["similarity"],
                    "cross_lift": pair["cross_lift"],
                    "shared_terms": pair["shared_terms"][:4],
                    "sizes": pair["sizes"],
                    "later_citing_both": pair["later_citing_both"],
                    "bridge_rate": pair["bridge_rate"],
                    "first_bridge_lead_years": pair["first_bridge_lead_years"],
                }
                for pair in candidates
            ],
        },
        "lines": groups,
    }


async def stated_sample(
    searcher: LiteratureSearcher, topic: str, cut: int, records: dict[str, Any], secondary: frozenset[str]
) -> dict[str, Any]:
    """Gap sentences of the topic's newest reviews up to *cut* (as the build does)."""
    since = cut - STALL_YEARS + 1
    recent = sorted(
        (pmid for pmid in secondary if pmid in records and since <= (records[pmid].year or 0) <= cut),
        key=lambda pmid: (-(records[pmid].year or 0), -int(pmid)),
    )[:STATED_REVIEWS]
    rows = await searcher.fetch_details(recent) if recent else []
    by_pmid = {str(row.get("pmid")): row for row in rows or [] if isinstance(row, dict)}
    papers = [
        {
            "pmid": pmid,
            "year": records[pmid].year,
            "title": by_pmid[pmid].get("title"),
            "abstract": by_pmid[pmid].get("abstract"),
        }
        for pmid in recent
        if pmid in by_pmid
    ]
    return {"topic": topic, "cut": cut, "reviews_read": len(papers), "items": stated_gaps(papers)}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--topics", default=",".join(TOPICS))
    parser.add_argument("--cuts", default=",".join(str(cut) for cut in CUTS))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    searcher = LiteratureSearcher(email="benchmark@example.invalid")
    source = SearcherCitationSource(searcher)
    structures: list[dict[str, Any]] = []
    stated: list[dict[str, Any]] = []
    for topic in args.topics.split(","):
        population = await source.population(topic)
        records = await source.citation_records(population.pmids)
        flags = await source.publication_flags(topic)
        print(f"{topic}: {len(population.pmids)} PMIDs, {len(records)} iCite records", flush=True)
        cuts = [int(cut) for cut in args.cuts.split(",")]
        for cut in cuts:
            item = await cut_structure(topic, cut, records, flags.secondary, flags.notices)
            item["population"] = {"retrieved": len(population.pmids), "truncated": population.provenance["truncated"]}
            structures.append(item)
            print(
                f"  cut {cut}: {item['papers_at_cut']} papers, {item['lines']} lines, "
                f"{sum(pair['candidate'] for pair in item['pairs'])} unbridged, "
                f"{sum(line['group'] == 'stalled' for line in item['line_activity'])} stalled",
                flush=True,
            )
        stated.append(await stated_sample(searcher, topic, cuts[-1], records, flags.secondary))
    with (args.output / "structures.jsonl").open("w", encoding="utf-8") as handle:
        for item in structures:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    (args.output / "stated.json").write_text(json.dumps(stated, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    summary = summarize(structures)
    (args.output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(json.dumps({key: summary[key] for key in ("pairs", "lines")}, indent=1)[:6000])


if __name__ == "__main__":
    asyncio.run(main())
