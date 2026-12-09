"""Knowledge-flow structure of a literature population.

Pure, deterministic functions over citation records (PMID, publication year,
reference list and translation scores) plus PubMed publication-type sets.
They turn a topic's whole population into:

- a citation DAG whose edges run from the cited paper to the citing paper,
  the direction in which knowledge flows;
- the SPC (search path count) main path, once over all literature and once
  over primary studies only (PubMed publication types), so reviews, letters
  and editorials cannot carry the evidence spine; errata and other notices
  never enter the graph;
- key-route paths that keep parallel main lines visible;
- roots: references outside the population that much of it builds on, which
  double as an audit of the query boundary;
- the research front, attached to the main path by bibliographic coupling
  (nearest neighbour in a reference-set space);
- the translational trajectory in iCite's triangle of biomedicine;
- retracted papers, whether a main path runs through them, and the share of
  all citation paths that pass through them;
- branches: citation communities, each with its cohesion, hub papers and the
  main-path paper it attaches to (:mod:`.flow_branches`).

Time model. A citation's valid time is the citing paper's publication date and
never changes afterwards, so the graph restricted to papers published by a
cut-off year is the graph that existed then. Signals asserted later carry
their own stance: translation scores and publication types come from
indexing, which can postdate publication, and retraction status is known only
in hindsight. :func:`cut_population` performs the valid-time cut; the
revision's ``created_at`` is the transaction time, recorded by the caller.

Determinism. Every ordering ties on PubMed's own record order (the PMID), and
SPC weights are exact integers, so the same records always give byte-identical
output. Within a same-year citation cycle the PMID order is a documented
convention, not a claim about which paper came first; removed edges are
reported.

References: Hummon & Doreian 1989 (main path analysis); Batagelj 2003 (SPC);
Liu & Lu 2012 (key-route main path); Kessler 1963 (bibliographic coupling).
"""

from __future__ import annotations

import heapq
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from .flow_branches import describe_branches
from .gaps import gap_section
from .ordering import definitely_precedes

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from collections.abc import Set as AbstractSet

#: Serialization contract for the stored structure.
KNOWLEDGE_FLOW_SCHEMA = "chronicle-knowledge-flow/v2"

#: Default number of highest-SPC edges seeding key-route paths.
DEFAULT_KEY_ROUTES = 10

#: Default number of root candidates reported.
DEFAULT_ROOT_LIMIT = 10

#: A root must be cited by at least this many population papers.
MIN_ROOT_CITERS = 2

#: The research front covers the last this-many publication years.
FRONT_YEARS = 2

#: Examples kept per front attachment.
_FRONT_EXAMPLES = 3

#: Front anchors listed individually; the rest are summarized.
_FRONT_ANCHORS_SHOWN = 8

#: Extra root candidates looked up so a valid-time cut can drop later ones.
ROOT_LOOKAHEAD = 5

#: Title characters kept in the compact structure.
_TITLE_CHARS = 110

#: Undated papers sort after every dated one.
_UNDATED_YEAR = 10_000

#: iCite triangle of biomedicine corners: human top, animal bottom right,
#: molecular/cellular bottom left (x = sqrt(3)/2 * (animal - molecular), y = human - (animal + molecular) / 2).
_TRIANGLE_HALF_WIDTH = 0.8660254037844386


@dataclass(frozen=True)
class CitationRecord:
    """One paper's citation-level facts, as observed from iCite.

    Attributes:
        pmid: PubMed identifier (ASCII digits, no leading zeros).
        year: Publication year, or ``None`` when unknown.
        references: PMIDs this paper cites, deduplicated, in source order.
        title: Article title.
        is_research_article: iCite's primary-research flag; ``None`` if unknown.
        human: iCite human score (0-1), derived from MeSH indexing.
        animal: iCite animal score (0-1).
        molecular_cellular: iCite molecular/cellular score (0-1).
        observed_at: Source assertion time (iCite ``last_modified``).
    """

    pmid: str
    year: int | None
    references: tuple[str, ...] = ()
    title: str = ""
    is_research_article: bool | None = None
    human: float | None = None
    animal: float | None = None
    molecular_cellular: float | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class CitationGraph:
    """An acyclic, time-consistent citation graph over one population.

    Edges run from the cited paper to the citing paper. Only papers touching at
    least one kept edge are nodes; ``order`` is a deterministic topological
    order.
    """

    order: tuple[str, ...]
    successors: Mapping[str, tuple[str, ...]]
    predecessors: Mapping[str, tuple[str, ...]]
    population: int
    backward_edges: tuple[tuple[str, str], ...]
    cycle_edges: tuple[tuple[str, str], ...]

    @property
    def edge_count(self) -> int:
        """Return the number of kept edges."""
        return sum(len(targets) for targets in self.successors.values())

    @property
    def sources(self) -> tuple[str, ...]:
        """Return nodes nothing in the population is cited before (no incoming edge)."""
        return tuple(node for node in self.order if not self.predecessors.get(node))


@dataclass(frozen=True)
class PublicationFlags:
    """PubMed publication-type sets for one population.

    Attributes:
        retracted: Articles typed ``Retracted Publication`` (hindsight).
        secondary: Reviews, syntheses, letters, comments, editorials, news,
            guidelines, consensus statements, trial protocols and
            bibliographies: literature about evidence rather than new results.
        notices: Errata, retraction notices and expressions of concern. They
            are records about other articles and never enter the graph.
    """

    retracted: frozenset[str] = frozenset()
    secondary: frozenset[str] = frozenset()
    notices: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RootCandidate:
    """A reference outside the population, ranked by how much of it builds on it."""

    pmid: str
    citing_papers: int
    share: float


def _year_key(record: CitationRecord) -> tuple[int, int]:
    """Return the chronology key: year (undated last), then PubMed record order."""
    return (record.year if record.year is not None else _UNDATED_YEAR, int(record.pmid))


def cut_population(
    records: Mapping[str, CitationRecord],
    as_of_year: int | None,
) -> tuple[dict[str, CitationRecord], dict[str, int]]:
    """Return the valid-time cut of *records* and what the cut dropped.

    With ``as_of_year`` set, only papers published in or before that year
    remain; undated papers cannot be placed before the cut and are dropped.
    ``later`` counts papers the search kept (PubMed publication date) but
    iCite dates after the cut, usually print issues of earlier e-publications.
    """
    if as_of_year is None:
        return dict(records), {"undated": 0, "later": 0}
    kept = {pmid: record for pmid, record in records.items() if record.year is not None and record.year <= as_of_year}
    undated = sum(1 for record in records.values() if record.year is None)
    return kept, {"undated": undated, "later": len(records) - len(kept) - undated}


def _strongly_connected_components(
    nodes: Sequence[str],
    successors: Mapping[str, list[str]],
) -> list[list[str]]:
    """Return strongly connected components (iterative Tarjan, deterministic)."""
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    counter = 0
    for root in nodes:
        if root in index_of:
            continue
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            node, child_index = work.pop()
            if child_index == 0:
                index_of[node] = lowlink[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            children = successors.get(node, [])
            recursed = False
            for position in range(child_index, len(children)):
                child = children[position]
                if child not in index_of:
                    work.append((node, position + 1))
                    work.append((child, 0))
                    recursed = True
                    break
                if child in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[child])
            if recursed:
                continue
            if lowlink[node] == index_of[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(component)
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
    return components


def build_citation_graph(records: Mapping[str, CitationRecord]) -> CitationGraph:
    """Build the acyclic knowledge-flow graph of a population.

    1. Keep references whose target is in the population (self-citations of
       the same PMID are ignored).
    2. Drop an edge when reported years prove the citing paper was published
       before the cited one (interval semantics: a 2019 paper citing a 2020
       paper). Same-year citations are kept; the citation itself is evidence of
       order.
    3. Break residual cycles inside each strongly connected component by
       dropping edges that run against chronology (year, then PMID).
    """
    candidate: dict[str, list[str]] = defaultdict(list)
    backward: list[tuple[str, str]] = []
    for citing in sorted(records, key=int):
        record = records[citing]
        for cited in record.references:
            if cited == citing or cited not in records:
                continue
            cited_year = records[cited].year
            if (
                record.year is not None
                and cited_year is not None
                and definitely_precedes(str(record.year), str(cited_year))
            ):
                backward.append((cited, citing))
                continue
            candidate[cited].append(citing)

    nodes = sorted(
        {node for cited, citing in candidate.items() for node in (cited, *citing)},
        key=lambda pmid: _year_key(records[pmid]),
    )
    for cited, citing_list in candidate.items():
        candidate[cited] = sorted(set(citing_list), key=lambda pmid: _year_key(records[pmid]))

    cycle_edges: list[tuple[str, str]] = []
    for component in _strongly_connected_components(nodes, candidate):
        if len(component) < 2:
            continue
        members = set(component)
        for cited in component:
            kept: list[str] = []
            for citing in candidate[cited]:
                if citing in members and _year_key(records[citing]) < _year_key(records[cited]):
                    cycle_edges.append((cited, citing))
                else:
                    kept.append(citing)
            candidate[cited] = kept

    successors: dict[str, tuple[str, ...]] = {}
    predecessors: dict[str, list[str]] = defaultdict(list)
    for cited, citing_list in candidate.items():
        if citing_list:
            successors[cited] = tuple(citing_list)
            for citing in citing_list:
                predecessors[citing].append(cited)
    linked = {node for cited, targets in successors.items() for node in (cited, *targets)}

    indegree = {node: len(predecessors.get(node, ())) for node in linked}
    heap = [(_year_key(records[node]), node) for node in linked if indegree[node] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        _, node = heapq.heappop(heap)
        order.append(node)
        for citing in successors.get(node, ()):
            indegree[citing] -= 1
            if indegree[citing] == 0:
                heapq.heappush(heap, (_year_key(records[citing]), citing))

    return CitationGraph(
        order=tuple(order),
        successors=successors,
        predecessors={
            node: tuple(sorted(sources, key=lambda pmid: _year_key(records[pmid])))
            for node, sources in predecessors.items()
        },
        population=len(records),
        backward_edges=tuple(sorted(backward, key=lambda edge: (int(edge[1]), int(edge[0])))),
        cycle_edges=tuple(sorted(cycle_edges, key=lambda edge: (int(edge[1]), int(edge[0])))),
    )


def search_path_counts(graph: CitationGraph) -> tuple[dict[tuple[str, str], int], int]:
    """Return exact SPC weights per edge and the total number of source-sink paths.

    SPC(u, v) = N-(u) x N+(v): paths from any source into ``u`` times paths
    from ``v`` to any sink (Batagelj 2003).
    """
    paths_in, paths_out = _path_counts(graph)
    weights = {
        (cited, citing): paths_in[cited] * paths_out[citing]
        for cited, targets in graph.successors.items()
        for citing in targets
    }
    total = sum(paths_out[node] for node in graph.order if not graph.predecessors.get(node))
    return weights, total


def node_flow_shares(graph: CitationGraph) -> dict[str, float]:
    """Return, per node, the share of all source-sink paths that pass through it.

    This is the dependency a paper carries in the knowledge flow: a retracted
    paper with share 0.4 lies on 40% of all citation paths, whereas counting
    every descendant would credit it with nearly the whole later literature.
    """
    paths_in, paths_out = _path_counts(graph)
    total = sum(paths_out[node] for node in graph.order if not graph.predecessors.get(node))
    if not total:
        return {}
    return {node: paths_in[node] * paths_out[node] / total for node in graph.order}


def _path_counts(graph: CitationGraph) -> tuple[dict[str, int], dict[str, int]]:
    """Return paths from any source into each node and from each node to any sink."""
    paths_in: dict[str, int] = {}
    for node in graph.order:
        sources = graph.predecessors.get(node, ())
        paths_in[node] = sum(paths_in[source] for source in sources) if sources else 1
    paths_out: dict[str, int] = {}
    for node in reversed(graph.order):
        targets = graph.successors.get(node, ())
        paths_out[node] = sum(paths_out[target] for target in targets) if targets else 1
    return paths_in, paths_out


def global_main_path(graph: CitationGraph, weights: Mapping[tuple[str, str], int]) -> list[str]:
    """Return the source-to-sink path with the largest total SPC weight.

    Ties go to the earlier node in chronology (year, then PMID), so the result
    is unique for a given graph.
    """
    if not graph.order:
        return []
    position = {node: index for index, node in enumerate(graph.order)}
    best: dict[str, tuple[int, str | None]] = {}
    for node in reversed(graph.order):
        choice: tuple[int, str | None] = (0, None)
        for citing in graph.successors.get(node, ()):
            score = weights[(node, citing)] + best[citing][0]
            if choice[1] is None or score > choice[0]:
                choice = (score, citing)
        best[node] = choice
    start = min(graph.sources, key=lambda node: (-best[node][0], position[node]))
    path = [start]
    while (following := best[path[-1]][1]) is not None:
        path.append(following)
    return path


def key_route_paths(
    graph: CitationGraph,
    weights: Mapping[tuple[str, str], int],
    *,
    routes: int = DEFAULT_KEY_ROUTES,
) -> list[list[str]]:
    """Return distinct key-route paths seeded by the highest-SPC edges.

    Each seed edge is extended backward to a source and forward to a sink,
    always along the heaviest edge (Liu & Lu 2012).
    """
    position = {node: index for index, node in enumerate(graph.order)}
    ranked = sorted(weights, key=lambda edge: (-weights[edge], position[edge[0]], position[edge[1]]))
    paths: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def heaviest_source(target: str) -> str:
        return min(graph.predecessors[target], key=lambda source: (-weights[(source, target)], position[source]))

    def heaviest_target(source: str) -> str:
        return min(graph.successors[source], key=lambda target: (-weights[(source, target)], position[target]))

    for cited, citing in ranked[: max(routes, 0)]:
        backward: list[str] = []
        node = cited
        while graph.predecessors.get(node):
            node = heaviest_source(node)
            backward.append(node)
        forward: list[str] = []
        node = citing
        while graph.successors.get(node):
            node = heaviest_target(node)
            forward.append(node)
        path = [*reversed(backward), cited, citing, *forward]
        signature = tuple(path)
        if signature not in seen:
            seen.add(signature)
            paths.append(path)
    return paths


def rank_roots(
    records: Mapping[str, CitationRecord],
    *,
    within: AbstractSet[str] | None = None,
    limit: int = DEFAULT_ROOT_LIMIT,
    min_citers: int = MIN_ROOT_CITERS,
) -> list[RootCandidate]:
    """Rank references outside the population by the share of papers citing them.

    *within* is the authoritative population: every PMID the query returned,
    including papers without iCite data, notices and papers outside a
    valid-time cut. None of them is "outside the query", whatever the records
    hold; it defaults to the records' PMIDs. The share's denominator is the
    number of records that have any reference data, so missing reference lists
    do not dilute it.
    """
    inside = within if within is not None else records.keys()
    citers: Counter[str] = Counter()
    with_references = 0
    for record in records.values():
        if record.references:
            with_references += 1
        for reference in set(record.references):
            if reference not in inside and reference not in records:
                citers[reference] += 1
    ranked = sorted(
        ((pmid, count) for pmid, count in citers.items() if count >= min_citers),
        key=lambda item: (-item[1], int(item[0])),
    )
    return [
        RootCandidate(pmid=pmid, citing_papers=count, share=round(count / with_references, 4))
        for pmid, count in ranked[: max(limit, 0)]
    ]


def _coupling_similarity(references: frozenset[str], anchor: str, anchor_references: frozenset[str]) -> float:
    """Jaccard similarity of reference sets, counting a citation of the anchor as shared."""
    anchor_set = anchor_references | {anchor}
    shared = len(references & anchor_set)
    if not shared:
        return 0.0
    return shared / len(references | anchor_set)


def attach_front(
    records: Mapping[str, CitationRecord],
    anchors: Sequence[str],
    *,
    from_year: int,
) -> dict[str, Any]:
    """Attach recent papers to their nearest anchor in reference-set space.

    The distance is ``1 - Jaccard`` over reference lists, with the anchor itself
    added to its own set so that citing an anchor counts as sharing with it.
    Only references the paper had when published are used, so MeSH indexing
    lag does not matter. Ties go to the later anchor, then the lower PMID.
    """
    anchor_refs = {anchor: frozenset(records[anchor].references) for anchor in anchors if anchor in records}
    anchor_order = sorted(anchor_refs, key=lambda pmid: _year_key(records[pmid]), reverse=True)
    front = sorted(
        (record for record in records.values() if record.year is not None and record.year >= from_year),
        key=_year_key,
    )
    attached: dict[str, list[tuple[float, str]]] = defaultdict(list)
    unattached: list[str] = []
    without_references = 0
    for record in front:
        if record.pmid in anchor_refs:
            continue
        references = frozenset(record.references)
        if not references:
            without_references += 1
            continue
        best_anchor: str | None = None
        best_similarity = 0.0
        for anchor in anchor_order:
            similarity = _coupling_similarity(references, anchor, anchor_refs[anchor])
            if similarity > best_similarity:
                best_anchor, best_similarity = anchor, similarity
        if best_anchor is None:
            unattached.append(record.pmid)
        else:
            attached[best_anchor].append((best_similarity, record.pmid))
    attachments: list[dict[str, Any]] = [
        {
            "anchor": anchor,
            "papers": len(members),
            "examples": [
                pmid for _, pmid in sorted(members, key=lambda item: (-item[0], int(item[1])))[:_FRONT_EXAMPLES]
            ],
        }
        for anchor, members in sorted(attached.items(), key=lambda item: (-len(item[1]), int(item[0])))
    ]
    considered = sum(1 for record in front if record.pmid not in anchor_refs)
    return {
        "from_year": from_year,
        "papers": considered,
        "without_reference_data": without_references,
        "attached": sum(len(members) for members in attached.values()),
        "unattached": len(unattached),
        "unattached_examples": sorted(unattached, key=int)[:_FRONT_EXAMPLES],
        "attachments": attachments,
    }


def translation_trajectory(records: Iterable[CitationRecord]) -> list[dict[str, Any]]:
    """Return the yearly centroid of a population in iCite's triangle of biomedicine.

    The triangle's corners are human (0, 1), animal (+0.866, -0.5) and
    molecular/cellular (-0.866, -0.5); a paper's position is its scores'
    barycentre, so the yearly centroid is the barycentre of the mean scores.
    """
    sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
    for record in records:
        if record.year is None or None in (record.human, record.animal, record.molecular_cellular):
            continue
        bucket = sums[record.year]
        bucket[0] += 1
        bucket[1] += float(record.human or 0.0)
        bucket[2] += float(record.animal or 0.0)
        bucket[3] += float(record.molecular_cellular or 0.0)
    trajectory: list[dict[str, Any]] = []
    for year in sorted(sums):
        count, human, animal, molecular = sums[year]
        human, animal, molecular = human / count, animal / count, molecular / count
        trajectory.append(
            {
                "year": year,
                "papers": int(count),
                "human": round(human, 3),
                "animal": round(animal, 3),
                "molecular_cellular": round(molecular, 3),
                "x": round(_TRIANGLE_HALF_WIDTH * (animal - molecular), 3),
                "y": round(human - (animal + molecular) / 2, 3),
            }
        )
    return trajectory


def _paper_summary(
    record: CitationRecord,
    *,
    graph: CitationGraph,
    primary: bool,
    retracted: frozenset[str],
    branch: str | None = None,
) -> dict[str, Any]:
    """Return the compact description of one paper used in the structure."""
    summary: dict[str, Any] = {
        "year": record.year,
        "title": record.title[:_TITLE_CHARS],
        "primary": primary,
        "cited_in_population": len(graph.successors.get(record.pmid, ())),
    }
    if branch is not None:
        summary["branch"] = branch
    if record.pmid in retracted:
        summary["retracted"] = True
    return summary


def _provisional_tail(path: Sequence[str], records: Mapping[str, CitationRecord], from_year: int | None) -> list[str]:
    """Return the trailing path papers published inside the open citation window.

    Citations take years to accrue and a main path must end at a sink, so its
    newest papers sit there partly because nothing has yet had time to cite
    them or their rivals. Papers from the last :data:`FRONT_YEARS` years (the
    research-front window) show where the flow currently points, not settled
    history, and are the part the next revision is most likely to move.
    """
    if from_year is None:
        return []
    tail: list[str] = []
    for pmid in reversed(path):
        year = records[pmid].year
        if year is not None and year < from_year:
            break
        tail.append(pmid)
    return list(reversed(tail))


def build_knowledge_flow_structure(
    records: Mapping[str, CitationRecord],
    *,
    population: Mapping[str, Any],
    as_of_year: int | None = None,
    flags: PublicationFlags | None = None,
    root_details: Mapping[str, CitationRecord] | None = None,
    cut_dropped: Mapping[str, int] | None = None,
    population_pmids: Collection[str] | None = None,
    entry_pmids: Collection[str] | None = None,
    key_routes: int = DEFAULT_KEY_ROUTES,
    root_limit: int = DEFAULT_ROOT_LIMIT,
) -> dict[str, Any]:
    """Compute the JSON-ready knowledge-flow structure of a (cut) population.

    Args:
        records: Citation records of the population, already cut to ``as_of_year``.
        population: Provenance of the population (query, counts, truncation).
        as_of_year: Valid-time cut applied to *records*, if any.
        flags: PubMed publication-type sets. ``None`` when the lookup failed:
            retraction status is then unchecked, notices stay in the graph and
            primary studies fall back to iCite's research-article flag.
        root_details: Records for root candidates outside the population.
        cut_dropped: What :func:`cut_population` dropped (``undated``, ``later``).
        population_pmids: Every PMID the population query returned, before the
            cut and including papers iCite lacks. Roots must lie outside it.
        entry_pmids: PMIDs shown as chronicle entries; the branch section
            lists which branch each of them belongs to.
        key_routes: Number of highest-SPC edges seeding key-route paths.
        root_limit: Number of root candidates to report.

    Returns:
        A dict following :data:`KNOWLEDGE_FLOW_SCHEMA`.
    """
    record_pmids = frozenset(records)
    inside = record_pmids | frozenset(population_pmids or ())
    notices = flags.notices if flags else frozenset()
    records = {pmid: record for pmid, record in records.items() if pmid not in notices}
    retracted_set = frozenset(pmid for pmid in (flags.retracted if flags else ()) if pmid in records)
    if flags is not None:
        primary_basis = "pubmed_publication_types"
        primary = frozenset(pmid for pmid in records if pmid not in flags.secondary)
    else:
        primary_basis = "icite_research_article_flag"
        primary = frozenset(pmid for pmid, record in records.items() if record.is_research_article)

    graph = build_citation_graph(records)
    weights, total_paths = search_path_counts(graph)
    main_path = global_main_path(graph, weights)
    routes = key_route_paths(graph, weights, routes=key_routes)

    primary_graph = build_citation_graph({pmid: records[pmid] for pmid in primary})
    primary_weights, _ = search_path_counts(primary_graph)
    primary_path = global_main_path(primary_graph, primary_weights)

    years = [record.year for record in records.values() if record.year is not None]
    first_year = min(years) if years else None
    last_year = as_of_year if as_of_year is not None else (max(years) if years else None)

    root_details = root_details or {}
    roots: list[dict[str, Any]] = []
    later_roots = 0
    for candidate in rank_roots(records, within=inside, limit=root_limit + ROOT_LOOKAHEAD):
        detail = root_details.get(candidate.pmid)
        root_year = detail.year if detail else None
        if as_of_year is not None and root_year is not None and root_year > as_of_year:
            later_roots += 1
            continue
        if len(roots) >= root_limit:
            continue
        roots.append(
            {
                "pmid": candidate.pmid,
                "citing_papers": candidate.citing_papers,
                "share": candidate.share,
                "year": root_year,
                "title": (detail.title if detail else "")[:_TITLE_CHARS],
                "research_article": detail.is_research_article if detail else None,
                "predates_population": bool(
                    root_year is not None and first_year is not None and root_year < first_year
                ),
            }
        )

    window_start = last_year - FRONT_YEARS + 1 if last_year is not None else None
    anchors = list(dict.fromkeys([*main_path, *primary_path]))
    front = attach_front(records, anchors, from_year=window_start) if window_start is not None and anchors else None
    if front is not None:
        hidden = front["attachments"][_FRONT_ANCHORS_SHOWN:]
        front["attachments"] = front["attachments"][:_FRONT_ANCHORS_SHOWN]
        front["other_anchors"] = {"anchors": len(hidden), "papers": sum(int(item["papers"]) for item in hidden)}

    branches, branch_of = describe_branches(
        graph,
        year_of=lambda pmid: records[pmid].year,
        chronology=lambda pmid: _year_key(records[pmid]),
        main_paths={"all_literature": main_path, "primary_studies": primary_path},
        primary=primary,
        recent_from_year=window_start,
        entry_pmids=[pmid for pmid in entry_pmids or () if pmid in records],
    )

    gaps = gap_section(graph, records=records, branch_of=branch_of, primary=primary, primary_basis=primary_basis)
    line_summaries = {
        item["id"]: {
            "id": item["id"],
            "papers": item["papers"],
            "years": item["years"],
            "hubs": [
                {"pmid": hub["pmid"], "title": records[hub["pmid"]].title[:_TITLE_CHARS]} for hub in item["hubs"][:2]
            ],
        }
        for item in branches["items"]
    }
    for candidate in gaps["unbridged_lines"]:
        candidate["lines"] = [line_summaries.get(line, {"id": line}) for line in candidate["lines"]]
    for candidate in gaps["stalled_lines"]:
        candidate["line"] = line_summaries.get(candidate["line"], {"id": candidate["line"]})

    flow_share = node_flow_shares(graph)
    integrity: list[dict[str, Any]] = []
    for pmid in sorted(retracted_set, key=int):
        integrity.append(
            {
                "pmid": pmid,
                "on_main_path": pmid in main_path,
                "on_primary_path": pmid in primary_path,
                "directly_cited_by": len(graph.successors.get(pmid, ())),
                "flow_share": round(flow_share.get(pmid, 0.0), 4),
                "main_path_after_it": main_path[main_path.index(pmid) + 1 :] if pmid in main_path else [],
            }
        )

    weight_share = {edge: weight / total_paths for edge, weight in weights.items()} if total_paths else {}
    main_path_edges = [
        {"from": cited, "to": citing, "flow_share": round(weight_share[(cited, citing)], 4)}
        for cited, citing in pairwise(main_path)
    ]

    referenced: dict[str, CitationRecord] = {}
    for pmid in [*main_path, *primary_path, *(node for path in routes for node in path), *retracted_set]:
        if pmid in records:
            referenced.setdefault(pmid, records[pmid])
    for item in branches["items"]:
        for pmid in [
            *(hub["pmid"] for hub in item["hubs"]),
            *([item["attachment"]["pmid"]] if item["attachment"] else []),
        ]:
            referenced.setdefault(pmid, records[pmid])
    if front:
        for item in front["attachments"]:
            for pmid in [item["anchor"], *item["examples"]]:
                referenced.setdefault(pmid, records[pmid])
        for pmid in front["unattached_examples"]:
            referenced.setdefault(pmid, records[pmid])
    papers = {
        pmid: _paper_summary(
            record, graph=graph, primary=pmid in primary, retracted=retracted_set, branch=branch_of.get(pmid)
        )
        for pmid, record in sorted(referenced.items(), key=lambda item: _year_key(item[1]))
    }

    with_references = sum(1 for record in records.values() if record.references)
    linked_share = round(len(graph.order) / len(records), 4) if records else 0.0
    observed = sorted(record.observed_at for record in records.values() if record.observed_at)
    limits: list[str] = []
    if not graph.order:
        limits.append("No citation links inside the population; no main path can be computed.")
    if population.get("truncated") and population.get("mode") == "seeds":
        limits.append("The seed neighbourhood was cut at seed_limit; raise it (up to 500) for a fuller structure.")
    elif population.get("truncated"):
        limits.append("The population was truncated; narrow the topic or the year range for a complete structure.")
    if records and with_references / len(records) < 0.5:
        limits.append("Fewer than half of the papers have reference data; structure is sparse.")
    if flags is None:
        limits.append(
            "PubMed publication types could not be read: retraction status is unchecked, notices were not "
            "excluded, and primary studies follow iCite's research-article flag, which also counts many letters "
            "and syntheses."
        )

    return {
        "schema": KNOWLEDGE_FLOW_SCHEMA,
        "status": "ok" if graph.order else "insufficient",
        "time_model": {
            "valid_time": {
                "cut_year": as_of_year,
                "basis": "publication year (iCite)",
                "precision": "year",
                "undated_dropped": int((cut_dropped or {}).get("undated", 0)),
                "later_dropped": int((cut_dropped or {}).get("later", 0)),
                "later_roots_dropped": later_roots,
            },
            "source_assertion_time": {
                "icite_last_modified_min": observed[0] if observed else None,
                "icite_last_modified_max": observed[-1] if observed else None,
            },
            "stance": {
                "contemporaneous": [
                    "citation edges",
                    "main paths",
                    "key routes",
                    "roots",
                    "front attachment",
                    "branches",
                ],
                "indexing_time": ["translation trajectory", "publication types (primary, notices)"],
                "hindsight": ["retracted", "flow_share of retracted papers"],
            },
        },
        "population": {
            **dict(population),
            "papers": len(records),
            "notices_excluded": len(notices & record_pmids),
            "with_reference_data": with_references,
            "years": [first_year, last_year] if first_year is not None else None,
        },
        "graph": {
            "nodes": len(graph.order),
            "edges": graph.edge_count,
            "linked_share": linked_share,
            "backward_edges_dropped": len(graph.backward_edges),
            "cycle_edges_dropped": len(graph.cycle_edges),
            "primary_nodes": len(primary_graph.order),
        },
        "main_path": {
            "all_literature": main_path,
            "primary_studies": primary_path,
            "primary_basis": primary_basis,
            "provisional_tail": {
                "from_year": window_start,
                "all_literature": _provisional_tail(main_path, records, window_start),
                "primary_studies": _provisional_tail(primary_path, records, window_start),
            },
            "edges": main_path_edges,
        },
        "key_routes": routes,
        "roots": roots,
        "front": front,
        "branches": branches,
        "gaps": gaps,
        "translation": translation_trajectory(records.values()),
        "integrity": {"checked": flags is not None, "retracted": integrity},
        "papers": papers,
        "limits": limits,
    }


def unavailable_structure(
    reason: str, *, as_of_year: int | None = None, population: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the stored marker for a revision whose structure could not be computed."""
    return {
        "schema": KNOWLEDGE_FLOW_SCHEMA,
        "status": "unavailable",
        "reason": reason,
        "time_model": {"valid_time": {"cut_year": as_of_year}},
        "population": dict(population or {}),
    }


__all__ = [
    "DEFAULT_KEY_ROUTES",
    "DEFAULT_ROOT_LIMIT",
    "FRONT_YEARS",
    "KNOWLEDGE_FLOW_SCHEMA",
    "ROOT_LOOKAHEAD",
    "CitationGraph",
    "CitationRecord",
    "PublicationFlags",
    "RootCandidate",
    "attach_front",
    "build_citation_graph",
    "build_knowledge_flow_structure",
    "cut_population",
    "global_main_path",
    "key_route_paths",
    "node_flow_shares",
    "rank_roots",
    "search_path_counts",
    "translation_trajectory",
    "unavailable_structure",
]
