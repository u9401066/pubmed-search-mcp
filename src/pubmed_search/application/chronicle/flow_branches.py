"""Knowledge-flow branches: citation communities of a population.

A research line is a group of papers that build on each other more than on the
rest of the topic. Vocabulary says what a paper is about, not whom it builds
on, so a comparator drug or an outcome scale can look like a line without
being one. Branches are therefore found in the citation graph and only named
afterwards (by the agent, from the hub papers the server lists).

Method. Louvain modularity optimisation (Blondel et al. 2008) on the
undirected direct-citation graph, with every tie broken by chronology (year,
then PMID) so the same population always yields the same branches. Louvain can
leave a community internally disconnected; Leiden (Traag et al. 2019)
guarantees connected communities by refining them. This module gets the same
guarantee more cheaply by splitting every community into its connected
components. Communities below :data:`MIN_BRANCH_PAPERS` papers, or below
:data:`MIN_BRANCH_SHARE` of the linked papers, are reported only as a count.

Each branch carries the evidence for treating it as a line:

- ``cohesion_lift``: internal citations divided by the number a random graph
  with the same citation counts would place inside it (configuration model).
  The knowledge-flow spike found 6.6 for a real line (emergence delirium)
  and 1.3 for a comparator grouping (propofol).
- ``attachment``: the main-path paper outside the branch that most branch
  members cite, with that count. It replaces "attach at the earliest year".
- ``hubs``: the papers the branch's members cite most, for naming.

Time stance: contemporaneous. Edges come from reference lists fixed at
publication, so a valid-time cut recomputes the branches that existed then.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from .knowledge_flow import CitationGraph

#: Modularity resolution; 1.0 is the classic Newman-Girvan modularity.
DEFAULT_RESOLUTION = 1.0

#: Branches reported individually; smaller ones are summarized.
MAX_BRANCHES = 12

#: A branch must hold at least this many papers ...
MIN_BRANCH_PAPERS = 5

#: ... and at least this share of the linked papers.
MIN_BRANCH_SHARE = 0.01

#: Hub papers listed per branch (their titles are what the agent names a line from).
HUBS_PER_BRANCH = 2

#: A lexical branch is aligned when this share of its papers sits in one flow branch.
ALIGNED_SHARE = 0.6

#: A lexical branch needs this many linked papers before alignment is judged.
MIN_ALIGNMENT_PAPERS = 4

#: Local-moving passes per level and aggregation levels; both bound the run time.
_MAX_PASSES = 50
_MAX_LEVELS = 20

#: Gain differences below this are ties (float noise), resolved by order.
_EPSILON = 1e-12


def _undirected(graph: CitationGraph) -> dict[str, dict[str, float]]:
    """Return the symmetric adjacency of the graph, nodes in topological order."""
    adjacency: dict[str, dict[str, float]] = {node: {} for node in graph.order}
    for node in graph.order:
        for citing in graph.successors.get(node, ()):
            adjacency[node][citing] = adjacency[node].get(citing, 0.0) + 1.0
            adjacency[citing][node] = adjacency[citing].get(node, 0.0) + 1.0
    return adjacency


def _louvain(order: Sequence[str], adjacency: Mapping[str, Mapping[str, float]], resolution: float) -> list[list[str]]:
    """Return Louvain communities, deterministic for a given node order."""
    nodes = list(order)
    members: dict[str, list[str]] = {node: [node] for node in nodes}
    current: dict[str, dict[str, float]] = {node: dict(adjacency[node]) for node in nodes}
    for _ in range(_MAX_LEVELS):
        degree = {node: sum(current[node].values()) for node in nodes}
        double_weight = sum(degree.values())
        if not double_weight:
            break
        community = {node: index for index, node in enumerate(nodes)}
        total = {index: degree[node] for index, node in enumerate(nodes)}
        improved = False
        for _ in range(_MAX_PASSES):
            moved = False
            for node in nodes:
                home = community[node]
                links: dict[int, float] = {}
                for neighbour, weight in current[node].items():
                    if neighbour != node:
                        target = community[neighbour]
                        links[target] = links.get(target, 0.0) + weight
                total[home] -= degree[node]
                scale = resolution * degree[node] / double_weight
                best, best_gain = home, links.get(home, 0.0) - total[home] * scale
                for target, weight in links.items():
                    gain = weight - total[target] * scale
                    if gain > best_gain + _EPSILON:
                        best, best_gain = target, gain
                total[best] += degree[node]
                if best != home:
                    community[node] = best
                    moved = improved = True
            if not moved:
                break
        if not improved:
            break
        groups: dict[int, list[str]] = {}
        for node in nodes:
            groups.setdefault(community[node], []).append(node)
        label = {index: group[0] for index, group in groups.items()}
        aggregated: dict[str, dict[str, float]] = {label[index]: {} for index in groups}
        for node in nodes:
            source = label[community[node]]
            for neighbour, weight in current[node].items():
                destination = label[community[neighbour]]
                aggregated[source][destination] = aggregated[source].get(destination, 0.0) + weight
        members = {
            label[index]: [paper for node in group for paper in members[node]] for index, group in groups.items()
        }
        nodes = [label[index] for index in groups]
        current = aggregated
    return [members[node] for node in nodes]


def _connected_parts(
    community: Sequence[str], adjacency: Mapping[str, Mapping[str, float]], position: Mapping[str, int]
) -> list[list[str]]:
    """Split a community into connected components, each in topological order."""
    inside = set(community)
    seen: set[str] = set()
    parts: list[list[str]] = []
    for start in sorted(community, key=position.__getitem__):
        if start in seen:
            continue
        seen.add(start)
        stack, part = [start], []
        while stack:
            node = stack.pop()
            part.append(node)
            for neighbour in adjacency[node]:
                if neighbour in inside and neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        parts.append(sorted(part, key=position.__getitem__))
    return parts


def detect_flow_communities(graph: CitationGraph, *, resolution: float = DEFAULT_RESOLUTION) -> list[list[str]]:
    """Return connected citation communities, largest first, then earliest first.

    Every node of *graph* lands in exactly one community. Each community is
    connected in the undirected citation graph and lists its papers in the
    graph's topological order.
    """
    if not graph.order:
        return []
    adjacency = _undirected(graph)
    position = {node: index for index, node in enumerate(graph.order)}
    parts = [
        part
        for community in _louvain(graph.order, adjacency, resolution)
        for part in _connected_parts(community, adjacency, position)
    ]
    return sorted(parts, key=lambda part: (-len(part), position[part[0]]))


def _cohesion_lift(part: Collection[str], adjacency: Mapping[str, Mapping[str, float]], edges: int) -> float | None:
    """Return internal edges over their configuration-model expectation."""
    inside = set(part)
    internal = sum(weight for node in part for neighbour, weight in adjacency[node].items() if neighbour in inside) / 2
    degree = sum(sum(adjacency[node].values()) for node in part)
    if not edges or not degree:
        return None
    expected = degree * degree / (4 * edges)
    return round(internal / expected, 2) if expected else None


def _runs(path: Sequence[str], branch_of: Mapping[str, str]) -> list[dict[str, Any]]:
    """Collapse a path into consecutive runs of the branch each paper belongs to."""
    runs: list[dict[str, Any]] = []
    for pmid in path:
        branch = branch_of.get(pmid)
        if runs and runs[-1]["branch"] == branch:
            runs[-1]["papers"] += 1
        else:
            runs.append({"branch": branch, "papers": 1})
    return runs


def describe_branches(
    graph: CitationGraph,
    *,
    year_of: Callable[[str], int | None],
    chronology: Callable[[str], tuple[int, int]],
    main_paths: Mapping[str, Sequence[str]],
    primary: Collection[str],
    recent_from_year: int | None,
    entry_pmids: Collection[str] = (),
    resolution: float = DEFAULT_RESOLUTION,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the JSON-ready branch section and each reported paper's branch ID.

    Args:
        graph: The population's citation DAG.
        year_of: Publication year of a PMID.
        chronology: Sort key (year, PMID) of a PMID.
        main_paths: Named main paths (``all_literature``, ``primary_studies``).
        primary: PMIDs counted as primary studies.
        recent_from_year: First year of the open citation window, if any.
        entry_pmids: PMIDs the chronicle shows as entries; their branches are
            listed so entries and lexical branches can be placed on the lines.
        resolution: Modularity resolution.

    Returns:
        The branch section and a map from every paper in a reported branch
        to that branch's ID.
    """
    communities = detect_flow_communities(graph, resolution=resolution)
    adjacency = _undirected(graph)
    edges = graph.edge_count
    linked = len(graph.order)
    min_size = max(MIN_BRANCH_PAPERS, math.ceil(MIN_BRANCH_SHARE * linked))
    eligible = [part for part in communities if len(part) >= min_size]
    reported, folded = eligible[:MAX_BRANCHES], eligible[MAX_BRANCHES:]
    small = [part for part in communities if len(part) < min_size]
    path_nodes = {pmid for path in main_paths.values() for pmid in path}

    branch_of: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for part in reported:
        inside = set(part)
        cited_by_members: Counter[str] = Counter()
        attachments: Counter[str] = Counter()
        for node in part:
            for cited in graph.predecessors.get(node, ()):
                if cited in inside:
                    cited_by_members[cited] += 1
                elif cited in path_nodes:
                    attachments[cited] += 1
        hubs = sorted(cited_by_members, key=lambda pmid: (-cited_by_members[pmid], chronology(pmid)))[:HUBS_PER_BRANCH]
        branch_id = f"flow-{hubs[0] if hubs else part[0]}"
        for node in part:
            branch_of[node] = branch_id
        years = sorted(year for node in part if (year := year_of(node)) is not None)
        attachment: dict[str, Any] | None = None
        if attachments:
            anchor = min(attachments, key=lambda pmid: (-attachments[pmid], chronology(pmid)))
            attachment = {
                "pmid": anchor,
                "citing_members": attachments[anchor],
                "share": round(attachments[anchor] / len(part), 3),
            }
        items.append(
            {
                "id": branch_id,
                "papers": len(part),
                "years": [years[0], years[-1]] if years else None,
                "median_year": years[len(years) // 2] if years else None,
                "cohesion_lift": _cohesion_lift(part, adjacency, edges),
                "primary_share": round(sum(1 for node in part if node in primary) / len(part), 3),
                "recent_papers": (
                    sum(1 for year in years if year >= recent_from_year) if recent_from_year is not None else None
                ),
                "hubs": [{"pmid": pmid, "cited_by_members": cited_by_members[pmid]} for pmid in hubs],
                "attachment": attachment,
                "main_path_papers": {
                    name: sum(1 for pmid in path if pmid in inside) for name, path in main_paths.items()
                },
            }
        )

    entries_by_branch: dict[str, list[str]] = {}
    unplaced = 0
    for pmid in sorted(set(entry_pmids), key=lambda value: (value not in branch_of, int(value))):
        branch = branch_of.get(pmid)
        if branch is None:
            unplaced += 1
        else:
            entries_by_branch.setdefault(branch, []).append(pmid)

    section = {
        "method": "louvain_modularity_connected_components",
        "resolution": resolution,
        "min_papers": min_size,
        "linked_papers": linked,
        "assigned_papers": sum(len(part) for part in reported),
        "items": items,
        "other": {
            "communities": len(folded) + len(small),
            "papers": sum(len(part) for part in folded) + sum(len(part) for part in small),
        },
        "main_path_thread": {name: _runs(path, branch_of) for name, path in main_paths.items()},
        "entry_papers": {
            "by_branch": entries_by_branch,
            "outside_reported_branches": unplaced,
        },
        "naming": (
            "Branches are unnamed: read the hub papers' titles and name each line, or merge lines that answer one "
            "question. Vocabulary (MeSH) names a line; it does not define one."
        ),
    }
    return section, branch_of


def align_lexical_branches(
    lexical: Sequence[tuple[str, str, Sequence[str]]],
    entry_papers: Mapping[str, Sequence[str]],
) -> list[dict[str, Any]]:
    """Place each vocabulary-derived chronicle branch on the flow branches.

    A lexical branch whose papers fall mostly in one flow branch names a real
    line. One whose papers spread over several lines is a vocabulary grouping
    without knowledge flow (``spread``), such as a comparator drug that every
    clinical line uses. Papers outside every reported flow branch are counted
    but do not decide the status.

    Args:
        lexical: ``(branch_id, name, pmids)`` per chronicle branch.
        entry_papers: Flow branch ID to the entry PMIDs it holds.

    Returns:
        One record per lexical branch, in input order.
    """
    flow_of = {pmid: branch for branch, pmids in entry_papers.items() for pmid in pmids}
    aligned: list[dict[str, Any]] = []
    for branch_id, name, pmids in lexical:
        unique = list(dict.fromkeys(pmids))
        placed = Counter(flow_of[pmid] for pmid in unique if pmid in flow_of)
        linked = sum(placed.values())
        dominant, count = min(placed.items(), key=lambda item: (-item[1], item[0])) if placed else (None, 0)
        share = round(count / linked, 3) if linked else None
        if linked < MIN_ALIGNMENT_PAPERS:
            status = "too_few_linked_papers"
        elif share is not None and share >= ALIGNED_SHARE:
            status = "aligned"
        else:
            status = "spread"
        aligned.append(
            {
                "branch_id": branch_id,
                "name": name,
                "papers": len(unique),
                "linked_papers": linked,
                "flow_branches": len(placed),
                "dominant_flow_branch": dominant,
                "dominant_share": share,
                "status": status,
            }
        )
    return aligned


__all__ = [
    "ALIGNED_SHARE",
    "DEFAULT_RESOLUTION",
    "MAX_BRANCHES",
    "MIN_ALIGNMENT_PAPERS",
    "MIN_BRANCH_PAPERS",
    "MIN_BRANCH_SHARE",
    "align_lexical_branches",
    "describe_branches",
    "detect_flow_communities",
]
