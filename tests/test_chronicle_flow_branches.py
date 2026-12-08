"""Knowledge-flow branches: citation communities of a Chronicle population.

Unit tests pin the contracts on hand-built graphs: two lines joined by one
citation become two connected branches, the later line attaches to the
main-path paper it builds on, and small groups are only counted. Fixture tests
run the branches on two frozen PubMed populations
(``tests/fixtures/chronicle_knowledge_flow``). Service tests check that entries
and vocabulary branches are placed on the lines and that a diff reports lines
that appeared.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from pubmed_search.application.chronicle import ChronicleService, ChronicleStore
from pubmed_search.application.chronicle.flow_branches import (
    align_lexical_branches,
    describe_branches,
    detect_flow_communities,
)
from pubmed_search.application.chronicle.knowledge_flow import (
    CitationRecord,
    build_citation_graph,
    build_knowledge_flow_structure,
    cut_population,
    global_main_path,
    search_path_counts,
)
from pubmed_search.domain.entities.timeline import MilestoneType
from tests.test_chronicle import FakeEvidenceProvider, make_event
from tests.test_chronicle_knowledge_flow import KETAMINE, REMIMAZOLAM, FakeCitationSource


def record(pmid: str, year: int, *references: str) -> CitationRecord:
    return CitationRecord(pmid=pmid, year=year, references=tuple(references), is_research_article=True)


def two_lines(*, bridge: bool = True) -> dict[str, CitationRecord]:
    """Line A (1-6, 2010-2015) and line B (11-16, 2016-2021); each paper cites its line's earlier papers.

    With *bridge*, the first paper of B also cites the last paper of A.
    """
    records: dict[str, CitationRecord] = {}
    for start, first_year in ((1, 2010), (11, 2016)):
        line = [str(start + offset) for offset in range(6)]
        for index, pmid in enumerate(line):
            references = line[:index]
            if bridge and pmid == "11":
                references = ["6"]
            records[pmid] = record(pmid, first_year + index, *references)
    return records


def structure_of(records: dict[str, CitationRecord], **kwargs: Any) -> dict[str, Any]:
    return build_knowledge_flow_structure(records, population={"query": "test"}, **kwargs)


def connected(members: set[str], records: dict[str, CitationRecord]) -> bool:
    """Return whether *members* form one component of the undirected citation graph."""
    neighbours: dict[str, set[str]] = {pmid: set() for pmid in members}
    for pmid in members:
        for cited in records[pmid].references:
            if cited in members:
                neighbours[pmid].add(cited)
                neighbours[cited].add(pmid)
    start = next(iter(members))
    seen, queue = {start}, deque([start])
    while queue:
        for other in neighbours[queue.popleft()] - seen:
            seen.add(other)
            queue.append(other)
    return seen == members


def branch_members(records: dict[str, CitationRecord]) -> dict[str, set[str]]:
    """Recompute the full membership of each reported branch (the structure stores only samples)."""
    graph = build_citation_graph(records)
    weights, _ = search_path_counts(graph)
    path = global_main_path(graph, weights)
    _, branch_of = describe_branches(
        graph,
        year_of=lambda pmid: records[pmid].year,
        chronology=lambda pmid: (records[pmid].year or 10_000, int(pmid)),
        main_paths={"all_literature": path},
        primary=set(records),
        recent_from_year=None,
    )
    members: dict[str, set[str]] = {}
    for pmid, branch in branch_of.items():
        members.setdefault(branch, set()).add(pmid)
    return members


# ── Communities on hand-built graphs ────────────────────────────────────────


class TestFlowCommunities:
    def test_two_lines_joined_by_one_citation_are_two_communities(self):
        graph = build_citation_graph(two_lines())

        communities = detect_flow_communities(graph)

        assert [set(part) for part in communities] == [
            {"1", "2", "3", "4", "5", "6"},
            {"11", "12", "13", "14", "15", "16"},
        ]

    def test_every_community_is_connected_and_every_node_is_assigned_once(self):
        records = two_lines(bridge=False)
        graph = build_citation_graph(records)

        communities = detect_flow_communities(graph)

        assert sorted(pmid for part in communities for pmid in part) == sorted(graph.order)
        assert all(connected(set(part), records) for part in communities)

    def test_an_empty_graph_has_no_communities(self):
        assert detect_flow_communities(build_citation_graph({"1": record("1", 2000)})) == []


class TestBranchDescription:
    def test_the_later_line_attaches_to_the_main_path_paper_it_builds_on(self):
        structure = structure_of(two_lines())

        first, second = structure["branches"]["items"]
        assert (first["id"], second["id"]) == ("flow-1", "flow-11")
        assert first["attachment"] is None
        assert second["attachment"] == {"pmid": "6", "citing_members": 1, "share": 0.167}
        assert first["years"] == [2010, 2015] and second["years"] == [2016, 2021]
        assert second["hubs"][0] == {"pmid": "11", "cited_by_members": 5}

    def test_lines_that_cite_inside_more_than_chance_have_a_lift_above_one(self):
        structure = structure_of(two_lines())

        assert all(item["cohesion_lift"] > 1.5 for item in structure["branches"]["items"])

    def test_the_main_path_thread_shows_the_spine_moving_between_lines(self):
        structure = structure_of(two_lines())

        thread = structure["branches"]["main_path_thread"]["all_literature"]
        assert thread == [{"branch": "flow-1", "papers": 6}, {"branch": "flow-11", "papers": 6}]

    def test_groups_below_the_minimum_size_are_only_counted(self):
        records = {
            **two_lines(),
            "21": record("21", 2020),
            "22": record("22", 2021, "21"),
        }

        branches = structure_of(records)["branches"]

        assert [item["id"] for item in branches["items"]] == ["flow-1", "flow-11"]
        assert branches["other"] == {"communities": 1, "papers": 2}
        assert branches["assigned_papers"] == 12

    def test_entry_papers_are_placed_on_their_lines(self):
        records = {**two_lines(), "99": record("99", 2022)}

        entry_papers = structure_of(records, entry_pmids=["2", "13", "99", "404"])["branches"]["entry_papers"]

        assert entry_papers == {"by_branch": {"flow-1": ["2"], "flow-11": ["13"]}, "outside_reported_branches": 1}

    def test_hub_and_attachment_papers_carry_their_branch(self):
        papers = structure_of(two_lines())["papers"]

        assert papers["11"]["branch"] == "flow-11"
        assert papers["6"]["branch"] == "flow-1"


class TestLexicalAlignment:
    def test_a_vocabulary_branch_inside_one_line_is_aligned_and_one_spread_over_lines_is_not(self):
        entry_papers = {"flow-1": ["1", "2", "3", "4"], "flow-11": ["11", "12", "13", "14"]}

        aligned, spread, sparse = align_lexical_branches(
            [
                ("b-delirium", "Emergence delirium", ["1", "2", "3", "11"]),
                ("b-propofol", "Propofol comparison", ["1", "2", "12", "13"]),
                ("b-rare", "Rare topic", ["4", "404"]),
            ],
            entry_papers,
        )

        assert aligned["status"] == "aligned"
        assert aligned["dominant_flow_branch"] == "flow-1"
        assert aligned["dominant_share"] == 0.75
        assert spread["status"] == "spread"
        assert spread["flow_branches"] == 2
        assert sparse == {
            "branch_id": "b-rare",
            "name": "Rare topic",
            "papers": 2,
            "linked_papers": 1,
            "flow_branches": 1,
            "dominant_flow_branch": "flow-1",
            "dominant_share": 1.0,
            "status": "too_few_linked_papers",
        }


# ── Frozen PubMed populations ───────────────────────────────────────────────


class TestFixtureBranches:
    def test_remimazolam_lines_are_cohesive_connected_and_attach_to_the_main_paths(self):
        structure = REMIMAZOLAM.structure()
        branches = structure["branches"]
        members = branch_members(
            {pmid: rec for pmid, rec in REMIMAZOLAM.records.items() if pmid not in REMIMAZOLAM.flags.notices}
        )
        path_papers = set(structure["main_path"]["all_literature"]) | set(structure["main_path"]["primary_studies"])

        assert len(branches["items"]) >= 6
        assert all(item["cohesion_lift"] > 2 for item in branches["items"])
        assert branches["assigned_papers"] / branches["linked_papers"] > 0.95
        for item in branches["items"]:
            attachment = item["attachment"]
            assert attachment is not None
            assert attachment["pmid"] in path_papers
            assert attachment["pmid"] not in members[item["id"]]

        assert all(connected(group, REMIMAZOLAM.records) for group in members.values())

    def test_remimazolam_largest_line_attaches_to_the_titled_phase_iii_trial(self):
        largest = REMIMAZOLAM.structure()["branches"]["items"][0]

        # The 2018/2019 colonoscopy trial titled Phase III (PubMed types it Phase II):
        # the endoscopy-sedation line builds on it more than on any other spine paper.
        assert largest["attachment"]["pmid"] == "30292760"
        assert largest["attachment"]["citing_members"] >= 60

    def test_remimazolam_main_path_starts_in_the_development_line(self):
        structure = REMIMAZOLAM.structure()
        thread = structure["branches"]["main_path_thread"]["primary_studies"]
        [development] = [item for item in structure["branches"]["items"] if item["id"] == thread[0]["branch"]]

        assert thread[0]["papers"] >= 5
        assert development["years"][0] == 2007
        assert structure["papers"][structure["main_path"]["primary_studies"][0]]["branch"] == development["id"]
        assert development["main_path_papers"]["primary_studies"] >= 5

    def test_ketamine_lines_are_cohesive_and_the_spine_crosses_several_of_them(self):
        branches = KETAMINE.structure()["branches"]

        assert len(branches["items"]) >= 6
        assert all(item["cohesion_lift"] > 2 for item in branches["items"])
        assert len({run["branch"] for run in branches["main_path_thread"]["all_literature"]}) >= 4

    def test_an_as_of_cut_recomputes_the_lines_that_existed_then(self):
        structure = REMIMAZOLAM.structure(as_of_year=2019)

        items = structure["branches"]["items"]
        assert items
        assert all(item["years"][1] <= 2019 for item in items)
        assert all(item["recent_papers"] is not None for item in items)

    def test_branches_are_identical_for_shuffled_input(self):
        records, _ = cut_population(KETAMINE.records, None)
        reversed_records = dict(reversed(list(records.items())))

        first = build_knowledge_flow_structure(records, population={}, flags=KETAMINE.flags)["branches"]
        second = build_knowledge_flow_structure(reversed_records, population={}, flags=KETAMINE.flags)["branches"]

        assert first == second


# ── Service: entries, vocabulary branches and diff ──────────────────────────


LINE_EVENTS = [
    make_event("2", 2011, MilestoneType.FIRST_REPORT, "First report", mesh_terms=["Sedation"]),
    make_event("3", 2012, MilestoneType.PHASE_2, "Phase 2", mesh_terms=["Sedation"]),
    make_event("13", 2018, MilestoneType.PHASE_3, "Phase 3", mesh_terms=["Delirium"]),
    make_event("14", 2019, MilestoneType.META_ANALYSIS, "Meta-analysis", mesh_terms=["Delirium"]),
]


class TestServiceBranches:
    async def test_entries_and_vocabulary_branches_are_placed_on_the_lines(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(LINE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(two_lines())
        )

        snapshot = await service.build(topic="drug X")
        structure = ChronicleService.render(snapshot, "structure")

        assert isinstance(structure, dict)
        branches = structure["branches"]
        assert branches["entry_papers"]["by_branch"] == {"flow-1": ["2", "3"], "flow-11": ["13", "14"]}
        assert [item["branch_id"] for item in branches["lexical_alignment"]] == [
            branch.branch_id for branch in snapshot.branches
        ]

    async def test_a_diff_reports_lines_that_appeared(self, tmp_path):
        source = FakeCitationSource({pmid: item for pmid, item in two_lines().items() if int(pmid) < 10})
        service = ChronicleService(FakeEvidenceProvider(LINE_EVENTS), ChronicleStore(tmp_path), source)
        first = await service.build(topic="drug X")
        source.records = two_lines()
        await service.build(topic="drug X")

        delta = service.diff(first.chronicle_id, 1, 2)

        assert delta["structure"]["branches"]["appeared"] == [{"id": "flow-11", "papers": 6}]
        assert delta["structure"]["branches"]["dissolved"] == []
