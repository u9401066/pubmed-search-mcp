"""Knowledge-flow structure of a Chronicle population.

Unit tests pin the algorithm contracts on hand-built graphs. Fixture tests run
the whole structure on two frozen PubMed populations with iCite reference
lists (``tests/fixtures/chronicle_knowledge_flow``); each fixture's ``_meta``
records the query, retrieval dates and trimming rule. Service and tool tests
check the time model: the valid-time cut is its own chronicle, the revision's
``updated_at`` is its transaction time (``recorded_on`` reads it back), and
provider failures never fail a build.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import random
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from pubmed_search.application.chronicle import ChronicleService, ChronicleStore, SearcherCitationSource
from pubmed_search.application.chronicle.citation_source import (
    CitationLinks,
    MatchCount,
    Population,
    PublicationTypeLookupError,
    citation_record_from_icite,
)
from pubmed_search.application.chronicle.knowledge_flow import (
    KNOWLEDGE_FLOW_SCHEMA,
    CitationRecord,
    PublicationFlags,
    attach_front,
    build_citation_graph,
    build_knowledge_flow_structure,
    cut_population,
    global_main_path,
    key_route_paths,
    node_flow_shares,
    rank_roots,
    search_path_counts,
    translation_trajectory,
)
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.application.timeline.timeline_builder import SelectionBasis, TimelineBuilder
from pubmed_search.domain.entities.timeline import ResearchTimeline
from pubmed_search.shared.exceptions import ServiceUnavailableError
from tests.test_chronicle import BASE_EVENTS, FakeEvidenceProvider, _chronicle_read_request

FIXTURES = Path(__file__).parent / "fixtures" / "chronicle_knowledge_flow"


def record(pmid: str, year: int | None, *references: str, research: bool | None = True) -> CitationRecord:
    return CitationRecord(pmid=pmid, year=year, references=tuple(references), is_research_article=research)


def population(*records: CitationRecord) -> dict[str, CitationRecord]:
    return {item.pmid: item for item in records}


class Fixture:
    """A frozen PubMed population: iCite records, PubMed type flags and root details."""

    def __init__(self, name: str) -> None:
        payload = json.loads(gzip.decompress((FIXTURES / name).read_bytes()))
        self.meta: dict[str, Any] = payload["_meta"]
        self.records = {item.pmid: item for item in map(citation_record_from_icite, payload["records"]) if item}
        self.roots = {
            item.pmid: item for item in map(citation_record_from_icite, payload.get("root_details", [])) if item
        }
        raw_flags = payload["pubmed_flags"]
        self.flags = PublicationFlags(
            retracted=frozenset(str(pmid) for pmid in raw_flags["retracted"]),
            secondary=frozenset(str(pmid) for pmid in raw_flags["secondary"]),
            notices=frozenset(str(pmid) for pmid in raw_flags["notices"]),
        )

    def structure(self, *, as_of_year: int | None = None, flags: bool = True) -> dict[str, Any]:
        records, dropped = cut_population(self.records, as_of_year)
        return build_knowledge_flow_structure(
            records,
            population={"query": self.meta["pubmed_query"]},
            as_of_year=as_of_year,
            flags=self.flags if flags else None,
            root_details=self.roots,
            cut_dropped=dropped,
        )


REMIMAZOLAM = Fixture("remimazolam_icite.json.gz")
KETAMINE = Fixture("ketamine_depression_icite.json.gz")


# ── Graph construction ──────────────────────────────────────────────────────


class TestCitationGraph:
    def test_edges_run_from_cited_to_citing_and_skip_outside_references(self):
        graph = build_citation_graph(population(record("1", 2000), record("2", 2001, "1", "999")))

        assert graph.successors == {"1": ("2",)}
        assert graph.order == ("1", "2")
        assert graph.population == 2

    def test_a_citation_of_a_later_year_is_dropped_but_same_year_is_kept(self):
        graph = build_citation_graph(
            population(record("10", 2019, "20"), record("20", 2020), record("30", 2020, "20")),
        )

        assert graph.backward_edges == (("20", "10"),)
        assert graph.successors == {"20": ("30",)}

    def test_same_year_cycles_break_on_pubmed_record_order_and_are_reported(self):
        graph = build_citation_graph(population(record("5", 2020, "7"), record("7", 2020, "5")))

        assert graph.successors == {"5": ("7",)}
        assert graph.cycle_edges == (("7", "5"),)

    def test_undated_papers_still_link_but_sort_last(self):
        graph = build_citation_graph(population(record("1", None), record("2", 2000, "1")))

        assert graph.successors == {"1": ("2",)}
        assert graph.backward_edges == ()

    def test_isolated_papers_are_counted_but_are_not_nodes(self):
        graph = build_citation_graph(population(record("1", 2000), record("2", 2001, "1"), record("3", 2002)))

        assert graph.order == ("1", "2")
        assert graph.population == 3


# ── SPC, main path and key routes ───────────────────────────────────────────


def diamond() -> dict[str, CitationRecord]:
    """1 -> {2, 3} -> 4 -> 5, plus a side branch 3 -> 6."""
    return population(
        record("1", 2000),
        record("2", 2001, "1"),
        record("3", 2001, "1"),
        record("4", 2002, "2", "3"),
        record("5", 2003, "4"),
        record("6", 2003, "3"),
    )


class TestSearchPathCount:
    def test_spc_counts_every_source_to_sink_path_through_an_edge(self):
        weights, total = search_path_counts(build_citation_graph(diamond()))

        # Paths: 1-2-4-5, 1-3-4-5, 1-3-6.
        assert total == 3
        assert weights == {
            ("1", "2"): 1,
            ("1", "3"): 2,
            ("2", "4"): 1,
            ("3", "4"): 1,
            ("3", "6"): 1,
            ("4", "5"): 2,
        }

    def test_global_main_path_maximizes_total_flow(self):
        graph = build_citation_graph(diamond())
        weights, _ = search_path_counts(graph)

        assert global_main_path(graph, weights) == ["1", "3", "4", "5"]

    def test_main_path_ties_resolve_to_the_earlier_paper(self):
        graph = build_citation_graph(population(record("1", 2000), record("3", 2001, "1"), record("2", 2001, "1")))
        weights, _ = search_path_counts(graph)

        assert global_main_path(graph, weights) == ["1", "2"]

    def test_key_routes_keep_the_parallel_line_visible(self):
        graph = build_citation_graph(diamond())
        weights, _ = search_path_counts(graph)

        routes = key_route_paths(graph, weights, routes=6)

        assert ["1", "3", "4", "5"] in routes
        assert ["1", "3", "6"] in routes
        assert ["1", "2", "4", "5"] in routes
        assert len(routes) == len({tuple(route) for route in routes})

    def test_empty_graph_has_no_main_path(self):
        graph = build_citation_graph(population(record("1", 2000)))

        assert global_main_path(graph, {}) == []


# ── Roots, front, translation, integrity ────────────────────────────────────


class TestPopulationSignals:
    def test_roots_rank_outside_references_by_share_of_papers_with_reference_data(self):
        roots = rank_roots(
            population(
                record("1", 2010, "900", "901"),
                record("2", 2011, "900", "901"),
                record("3", 2012, "900"),
                record("4", 2013),
            ),
        )

        assert [(root.pmid, root.citing_papers, root.share) for root in roots] == [
            ("900", 3, 1.0),
            ("901", 2, 0.6667),
        ]

    def test_roots_need_at_least_two_citing_papers(self):
        assert rank_roots(population(record("1", 2010, "900"))) == []

    def test_a_paper_the_query_returned_is_never_a_root_outside_it(self):
        # 900 was retrieved by the query but has no iCite row.
        records = population(record("1", 2010, "900", "901"), record("2", 2011, "900", "901"))

        roots = rank_roots(records, within={"1", "2", "900"})

        assert [root.pmid for root in roots] == ["901"]

    def test_structure_roots_exclude_notices_and_papers_without_citation_data(self):
        records = population(
            record("1", 2010, "800", "900", "901"),
            record("2", 2011, "800", "900", "901"),
            record("800", 2009),  # an erratum inside the population
        )

        structure = build_knowledge_flow_structure(
            records,
            population={},
            flags=PublicationFlags(notices=frozenset({"800"})),
            population_pmids={"1", "2", "800", "900"},  # 900 has no iCite row
        )

        assert [root["pmid"] for root in structure["roots"]] == ["901"]

    def test_front_attaches_by_shared_references_and_a_citation_counts_as_shared(self):
        records = population(
            record("1", 2000, "800"),
            record("2", 2010, "900", "901"),
            record("3", 2024, "1"),
            record("4", 2024, "900", "901", "902"),
            record("5", 2025, "777"),
            record("6", 2025),
        )

        front = attach_front(records, ["1", "2"], from_year=2024)

        assert front["papers"] == 4
        assert front["without_reference_data"] == 1
        assert front["unattached"] == 1
        assert front["unattached_examples"] == ["5"]
        assert front["attachments"] == [
            {"anchor": "1", "papers": 1, "examples": ["3"]},
            {"anchor": "2", "papers": 1, "examples": ["4"]},
        ]

    def test_translation_trajectory_places_papers_in_the_triangle(self):
        trajectory = translation_trajectory(
            [
                CitationRecord("1", 2000, human=1.0, animal=0.0, molecular_cellular=0.0),
                CitationRecord("2", 2001, human=0.0, animal=1.0, molecular_cellular=0.0),
                CitationRecord("3", 2002, human=0.0, animal=0.0, molecular_cellular=1.0),
                CitationRecord("4", 2002, human=None, animal=1.0, molecular_cellular=0.0),
            ]
        )

        assert [(point["year"], point["x"], point["y"], point["papers"]) for point in trajectory] == [
            (2000, 0.0, 1.0, 1),
            (2001, 0.866, -0.5, 1),
            (2002, -0.866, -0.5, 1),  # the paper without a human score is left out
        ]

    def test_node_flow_share_counts_paths_through_a_paper_not_its_descendants(self):
        shares = node_flow_shares(build_citation_graph(diamond()))

        # 3 lies on 1-3-4-5 and 1-3-6 (2 of 3 paths) although 4, 5 and 6 all descend from it.
        assert shares["1"] == 1.0
        assert shares["3"] == pytest.approx(2 / 3)
        assert shares["2"] == pytest.approx(1 / 3)
        assert shares["6"] == pytest.approx(1 / 3)

    def test_cut_population_keeps_papers_published_by_the_cut(self):
        kept, dropped = cut_population(population(record("1", 2000), record("2", 2005), record("3", None)), 2003)

        assert set(kept) == {"1"}
        assert dropped == {"undated": 1, "later": 1}
        assert cut_population(population(record("1", 2000)), None) == (
            {"1": record("1", 2000)},
            {"undated": 0, "later": 0},
        )

    def test_provisional_tail_is_the_part_of_each_path_inside_the_open_citation_window(self):
        records = population(
            record("1", 2018),
            record("2", 2020, "1"),
            record("3", 2023, "2"),
            record("4", 2024, "3"),
            record("5", 2024, "4"),
        )

        structure = build_knowledge_flow_structure(records, population={}, flags=PublicationFlags())

        assert structure["main_path"]["all_literature"] == ["1", "2", "3", "4", "5"]
        assert structure["main_path"]["provisional_tail"] == {
            "from_year": 2023,
            "all_literature": ["3", "4", "5"],
            "primary_studies": ["3", "4", "5"],
        }


# ── Whole structure on frozen PubMed populations ────────────────────────────


class TestFrozenPopulations:
    def test_remimazolam_main_path_reconstructs_the_development_line(self):
        structure = REMIMAZOLAM.structure()
        main_path = structure["main_path"]["all_literature"]

        assert structure["schema"] == KNOWLEDGE_FLOW_SCHEMA
        assert structure["status"] == "ok"
        assert main_path[0] == "17585216"  # CNS 7056, the discovery paper (2007)
        for pmid in ("22190555", "22253270", "26363333", "29723512"):  # Phase I x2, Phase IIb, titled Phase III
            assert pmid in main_path
        assert structure["graph"]["linked_share"] > 0.9
        for pmid in main_path:
            assert pmid in structure["papers"]

    def test_primary_path_follows_pubmed_publication_types(self):
        structure = REMIMAZOLAM.structure()
        paths = structure["main_path"]

        assert paths["primary_basis"] == "pubmed_publication_types"
        assert "34354587" in paths["all_literature"]  # a 2021 review carries flow on the all-literature path
        assert not set(paths["primary_studies"]) & REMIMAZOLAM.flags.secondary
        for pmid in ("26363333", "30292760", "32417976"):  # Phase IIb, then Phase III trials
            assert pmid in paths["primary_studies"]
        assert all(structure["papers"][pmid]["primary"] for pmid in paths["primary_studies"])
        assert structure["graph"]["primary_nodes"] < structure["graph"]["nodes"]

    def test_without_publication_types_primary_falls_back_to_icite_and_says_so(self):
        structure = REMIMAZOLAM.structure(flags=False)

        assert structure["main_path"]["primary_basis"] == "icite_research_article_flag"
        assert structure["integrity"] == {"checked": False, "retracted": []}
        assert structure["population"]["notices_excluded"] == 0
        assert any("iCite's research-article flag" in limit for limit in structure["limits"])

    def test_notices_are_excluded_from_the_graph(self):
        structure = KETAMINE.structure()
        erratum = "38004498"

        assert erratum in KETAMINE.records
        assert erratum in KETAMINE.flags.notices
        assert structure["population"]["notices_excluded"] == len(KETAMINE.flags.notices & set(KETAMINE.records))
        assert structure["population"]["papers"] == len(KETAMINE.records) - structure["population"]["notices_excluded"]
        assert erratum not in structure["papers"]
        assert all(erratum not in route for route in structure["key_routes"])

    def test_remimazolam_as_of_2019_ends_at_procedural_sedation(self):
        structure = REMIMAZOLAM.structure(as_of_year=2019)

        assert structure["time_model"]["valid_time"]["cut_year"] == 2019
        assert structure["main_path"]["all_literature"][-1] == "31503035"  # procedural sedation in ambulatory care
        assert structure["main_path"]["primary_studies"][-1] == "29723512"  # the colonoscopy trial
        assert structure["main_path"]["provisional_tail"]["from_year"] == 2018
        assert all(paper["year"] <= 2019 for paper in structure["papers"].values())
        assert structure["population"]["years"][1] == 2019

    def test_ketamine_roots_recover_the_founding_trials_the_query_missed(self):
        structure = KETAMINE.structure()

        top = structure["roots"][:2]
        assert [root["pmid"] for root in top] == ["16894061", "10686270"]  # Zarate 2006, Berman 2000
        assert all(root["share"] > 0.3 for root in top)
        assert top[0]["year"] == 2006
        assert top[0]["research_article"] is True

    def test_ketamine_retracted_paper_on_both_paths_is_flagged_with_its_flow_share(self):
        structure = KETAMINE.structure()

        [finding] = [item for item in structure["integrity"]["retracted"] if item["on_main_path"]]
        assert finding["pmid"] == "21557878"
        assert finding["on_primary_path"] is True
        assert finding["directly_cited_by"] > 0
        assert 0 < finding["flow_share"] < 1  # a share of paths, not the whole later literature
        assert (
            finding["main_path_after_it"]
            == structure["main_path"]["all_literature"][
                structure["main_path"]["all_literature"].index("21557878") + 1 :
            ]
        )
        assert structure["papers"]["21557878"]["retracted"] is True
        assert "retracted" in structure["time_model"]["stance"]["hindsight"]

    def test_main_path_edges_carry_their_flow_share(self):
        structure = KETAMINE.structure()
        path = structure["main_path"]["all_literature"]
        edges = structure["main_path"]["edges"]

        assert [(edge["from"], edge["to"]) for edge in edges] == list(pairwise(path))
        assert all(0 < edge["flow_share"] <= 1 for edge in edges)

    def test_structure_is_byte_identical_whatever_the_input_order(self):
        shuffled_items = list(REMIMAZOLAM.records.items())
        random.Random(7).shuffle(shuffled_items)

        first = build_knowledge_flow_structure(REMIMAZOLAM.records, population={}, flags=REMIMAZOLAM.flags)
        second = build_knowledge_flow_structure(dict(shuffled_items), population={}, flags=REMIMAZOLAM.flags)

        assert json.dumps(first, sort_keys=False) == json.dumps(second, sort_keys=False)

    def test_structure_stays_compact(self):
        structure = KETAMINE.structure()

        assert len(json.dumps(structure)) < 40_000
        assert len(structure["front"]["attachments"]) <= 8


# ── iCite row validation and the searcher-backed source ─────────────────────


class FakeSearcher:
    def __init__(
        self,
        rows: dict[str, dict[str, Any]],
        pmids: list[str],
        *,
        count: int | None = None,
        warnings: dict[str, list[str]] | None = None,
    ) -> None:
        self.rows = rows
        self.pmids = pmids
        self.count = count
        self.warnings = warnings or {}
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.metric_calls: list[tuple[list[str], list[str] | None]] = []

    async def esearch_snapshot(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.queries.append((query, kwargs))
        diagnostics = {"provider_warnings": dict(self.warnings)}
        if '"retracted publication"[pt]' in query:
            return {"count": 1, "pmids": ["2"], **diagnostics}
        if '"published erratum"[pt]' in query:
            return {"count": 1, "pmids": ["9"], **diagnostics}
        if '"review"[pt]' in query:
            return {"count": 2, "pmids": ["3", "x"], **diagnostics}
        return {"count": self.count if self.count is not None else len(self.pmids), "pmids": list(self.pmids)}

    async def get_citation_metrics(self, pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        self.metric_calls.append((list(pmids), fields))
        return {pmid: self.rows[pmid] for pmid in pmids if pmid in self.rows}


class TestCitationSource:
    def test_icite_rows_are_validated(self):
        parsed = citation_record_from_icite(
            {
                "pmid": 12,
                "year": 2020,
                "references": [5, "5", "0007", 12, "abc", True, None],
                "is_research_article": "yes",
                "human": 1.5,
                "animal": 0.25,
                "title": "  A   title ",
                "last_modified": "2026-11-28T21:30:38Z",
            }
        )

        assert parsed == CitationRecord(
            pmid="12",
            year=2020,
            references=("5", "7"),
            title="A title",
            is_research_article=None,
            human=None,
            animal=0.25,
            observed_at="2026-11-28T21:30:38Z",
        )
        assert citation_record_from_icite({"pmid": True}) is None
        assert citation_record_from_icite({"pmid": "12", "year": True}).year is None
        assert citation_record_from_icite("row") is None

    def test_from_searcher_requires_esearch_and_icite(self):
        assert SearcherCitationSource.from_searcher(object()) is None
        assert SearcherCitationSource.from_searcher(FakeSearcher({}, [])) is not None

    async def test_population_reads_the_whole_set_and_reports_truncation(self):
        source = SearcherCitationSource(FakeSearcher({}, ["3", "1", "x", "2"], count=12_000))

        result = await source.population("remimazolam", min_year=2000, max_year=2019)

        assert result.pmids == ["1", "2", "3"]
        assert result.provenance["truncated"] is True
        assert result.provenance["available"] == 12_000
        assert result.provenance["max_year"] == 2019

    async def test_citation_records_request_reference_lists(self):
        searcher = FakeSearcher({"1": {"pmid": 1, "year": 2000, "references": []}}, [])
        source = SearcherCitationSource(searcher)

        records = await source.citation_records(["1", "2"])

        assert set(records) == {"1"}
        assert "references" in (searcher.metric_calls[0][1] or [])

    async def test_publication_flags_use_one_esearch_per_type_set(self):
        searcher = FakeSearcher({}, [])
        source = SearcherCitationSource(searcher)

        flags = await source.publication_flags("remimazolam", max_year=2019)

        assert flags == PublicationFlags(
            retracted=frozenset({"2"}), secondary=frozenset({"3"}), notices=frozenset({"9"})
        )
        assert [query for query, _ in searcher.queries][0] == '(remimazolam) AND ("retracted publication"[pt])'
        assert all(kwargs["max_year"] == 2019 for _, kwargs in searcher.queries)
        assert len(searcher.queries) == 3

    async def test_publication_flags_among_an_explicit_set_keep_only_its_members(self):
        searcher = FakeSearcher({}, [])
        source = SearcherCitationSource(searcher)

        flags = await source.publication_flags_among(["2", "3"])

        assert flags == PublicationFlags(retracted=frozenset({"2"}), secondary=frozenset({"3"}))
        assert searcher.queries[0][0] == '(2[pmid] OR 3[pmid]) AND ("retracted publication"[pt])'

    async def test_a_type_filter_pubmed_did_not_run_as_written_is_rejected(self):
        # PubMed reports unrecognized phrases as data; an ignored filter term can
        # broaden "(topic) AND (filter)" or leave a type unflagged.
        stale = SearcherCitationSource(FakeSearcher({}, [], warnings={"quoted_phrases_not_found": ['"review"[pt]']}))
        topic_typo = SearcherCitationSource(FakeSearcher({}, [], warnings={"phrases_ignored": ["remimazolamm"]}))

        with pytest.raises(PublicationTypeLookupError, match="secondary"):
            await stale.publication_flags("remimazolam")
        with pytest.raises(PublicationTypeLookupError):
            await stale.publication_flags_among(["2", "3"])
        # The topic's own words carry the same diagnostics in the population query.
        assert (await topic_typo.publication_flags("remimazolamm")).retracted == frozenset({"2"})


# ── Service: bitemporal storage and failure handling ────────────────────────


class FakeCitationSource:
    """In-memory citation source over a hand-built population."""

    def __init__(self, records: dict[str, CitationRecord], *, fail: bool = False, flags_fail: bool = False) -> None:
        self.records = records
        self.fail = fail
        self.flags_fail = flags_fail
        self.population_calls: list[dict[str, Any]] = []
        self.flags_among_calls: list[list[str]] = []
        self.link_calls: list[tuple[list[str], bool]] = []
        self.count_calls: list[tuple[str, int | None]] = []
        self.citation_counts: dict[str, int] = {}
        self.match_counts: dict[str, int] = {}

    async def population(self, query: str, *, min_year: int | None = None, max_year: int | None = None) -> Population:
        if self.fail:
            raise ServiceUnavailableError("down", service="NIH iCite")
        self.population_calls.append({"query": query, "min_year": min_year, "max_year": max_year})
        pmids = sorted(
            (pmid for pmid, item in self.records.items() if max_year is None or (item.year or 0) <= max_year),
            key=int,
        )
        return Population(pmids=pmids, provenance={"mode": "topic", "query": query, "retrieved": len(pmids)})

    async def citation_records(self, pmids: list[str]) -> dict[str, CitationRecord]:
        return {pmid: self.records[pmid] for pmid in pmids if pmid in self.records}

    async def publication_flags(
        self, query: str, *, min_year: int | None = None, max_year: int | None = None
    ) -> PublicationFlags:
        del query, min_year, max_year
        if self.flags_fail:
            raise ServiceUnavailableError("down", service="NCBI E-utilities")
        return PublicationFlags(retracted=frozenset({"3"}))

    async def publication_flags_among(self, pmids: list[str]) -> PublicationFlags:
        self.flags_among_calls.append(list(pmids))
        return PublicationFlags()

    async def citation_links(self, pmids: list[str], *, with_cited_by: bool) -> dict[str, CitationLinks]:
        """Return references and, inverted from them, citing papers of the hand-built records."""
        self.link_calls.append((list(pmids), with_cited_by))
        cited_by: dict[str, list[str]] = {}
        for citing, item in self.records.items():
            for cited in item.references:
                cited_by.setdefault(cited, []).append(citing)
        known = {*self.records, *cited_by}
        return {
            pmid: CitationLinks(
                pmid=pmid,
                year=self.records[pmid].year if pmid in self.records else None,
                references=self.records[pmid].references if pmid in self.records else (),
                cited_by=tuple(sorted(cited_by.get(pmid, []), key=int)) if with_cited_by else (),
                citation_count=self.citation_counts.get(pmid, len(cited_by.get(pmid, []))),
            )
            for pmid in pmids
            if pmid in known
        }

    async def count_matching(self, query: str, *, max_year: int | None, retmax: int = 5) -> MatchCount:
        self.count_calls.append((query, max_year))
        count = self.match_counts.get(query, 0)
        return MatchCount(count=count, pmids=[str(index) for index in range(1, min(count, retmax) + 1)], query=query)


def citation_world() -> dict[str, CitationRecord]:
    return population(
        record("1", 2015, "900"),
        record("2", 2018, "1", "900"),
        record("3", 2020, "1", "2"),
        record("4", 2023, "3", "900"),
        record("5", 2024, "3", "4"),
    )


class TestServiceKnowledgeFlow:
    async def test_build_records_the_structure_with_both_time_axes(self, tmp_path):
        source = FakeCitationSource(citation_world())
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), source)

        snapshot = await service.build(topic="drug X")
        structure = ChronicleService.render(snapshot, "structure")

        assert isinstance(structure, dict)
        assert structure["status"] == "ok"
        assert structure["main_path"]["all_literature"] == ["1", "2", "3", "4", "5"]
        assert structure["roots"][0]["pmid"] == "900"
        assert structure["time_model"]["valid_time"]["cut_year"] is None
        assert structure["time_model"]["transaction_time"] == {
            "recorded_at": snapshot.updated_at,
            "revision": snapshot.revision,
        }
        assert any(finding.check == "knowledge_flow" for finding in snapshot.audit.findings)
        assert "knowledge_flow.json" in ChronicleService.build_artifact_files(snapshot)

    async def test_publication_types_are_read_while_the_citation_records_are(self, tmp_path):
        class Rendezvous(FakeCitationSource):
            def __init__(self) -> None:
                super().__init__(citation_world())
                self.flags_started = asyncio.Event()

            async def citation_records(self, pmids: list[str]) -> dict[str, CitationRecord]:
                await asyncio.wait_for(self.flags_started.wait(), 2.0)
                return await super().citation_records(pmids)

            async def publication_flags(
                self, query: str, *, min_year: int | None = None, max_year: int | None = None
            ) -> PublicationFlags:
                self.flags_started.set()
                return await super().publication_flags(query, min_year=min_year, max_year=max_year)

        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), Rendezvous())

        snapshot = await service.build(topic="drug X")

        assert snapshot.metadata["knowledge_flow"]["status"] == "ok"

    async def test_failed_citation_reads_still_record_an_unavailable_structure(self, tmp_path):
        class Failing(FakeCitationSource):
            async def citation_records(self, pmids: list[str]) -> dict[str, CitationRecord]:
                raise ServiceUnavailableError("down", service="NIH iCite")

        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), Failing(citation_world())
        )

        snapshot = await service.build(topic="drug X")

        assert snapshot.metadata["knowledge_flow"]["status"] == "unavailable"

    async def test_a_retracted_paper_on_the_main_path_raises_an_audit_warning(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )

        snapshot = await service.build(topic="drug X")

        [finding] = [item for item in snapshot.audit.findings if item.check == "knowledge_flow"]
        assert finding.status == "warn"
        assert finding.details["retracted_on_main_path"] == ["3"]

    async def test_as_of_build_is_a_separate_chronicle_cut_at_that_year(self, tmp_path):
        store = ChronicleStore(tmp_path)
        source = FakeCitationSource(citation_world())
        provider = FakeEvidenceProvider(BASE_EVENTS)
        service = ChronicleService(provider, store, source)

        live = await service.build(topic="drug X")
        past = await service.build(topic="drug X", as_of_year=2019)
        live_again = await service.build(topic="drug X")
        past_again = await service.build(chronicle_id=past.chronicle_id)

        assert past.chronicle_id != live.chronicle_id
        assert live_again.chronicle_id == live.chronicle_id
        assert live_again.revision == 2
        assert past_again.chronicle_id == past.chronicle_id
        assert past_again.input_scope.filters["as_of_year"] == 2019
        assert provider.topic_call_kwargs[1]["max_year"] == 2019
        assert source.population_calls[1]["max_year"] == 2019
        past_structure = past.metadata["knowledge_flow"]
        assert past_structure["time_model"]["valid_time"]["cut_year"] == 2019
        assert set(past_structure["main_path"]["all_literature"]) == {"1", "2"}
        records = {record["chronicle_id"]: record for record in store.list_chronicles()}
        assert records[past.chronicle_id]["as_of_year"] == 2019
        assert "as_of_year" not in records[live.chronicle_id]

    async def test_as_of_year_cannot_continue_a_live_chronicle_or_cut_explicit_pmids(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )
        live = await service.build(topic="drug X")

        with pytest.raises(ValueError, match="separate chronicle"):
            await service.build(chronicle_id=live.chronicle_id, as_of_year=2019)
        with pytest.raises(ValueError, match="explicit PMID set"):
            await service.build(pmids=["1", "2"], as_of_year=2019)
        with pytest.raises(ValueError, match="max_year cannot be later than as_of_year"):
            await service.build(topic="drug Y", max_year=2021, as_of_year=2019)

    async def test_pmid_mode_uses_the_explicit_set_as_population(self, tmp_path):
        source = FakeCitationSource(citation_world())
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), source)

        snapshot = await service.build(pmids=["1", "2", "3"], topic="my set")

        structure = snapshot.metadata["knowledge_flow"]
        assert structure["population"]["mode"] == "pmids"
        assert structure["population"]["papers"] == 3
        assert source.population_calls == []
        assert source.flags_among_calls == [["1", "2", "3"]]

    async def test_provider_failure_records_an_unavailable_structure(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource({}, fail=True)
        )

        snapshot = await service.build(topic="drug X")

        assert snapshot.metadata["knowledge_flow"]["status"] == "unavailable"
        [finding] = [item for item in snapshot.audit.findings if item.check == "knowledge_flow"]
        assert finding.status == "warn"

    async def test_publication_type_failure_keeps_the_structure_and_marks_it_unchecked(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS),
            ChronicleStore(tmp_path),
            FakeCitationSource(citation_world(), flags_fail=True),
        )

        snapshot = await service.build(topic="drug X")

        structure = snapshot.metadata["knowledge_flow"]
        assert structure["status"] == "ok"
        assert structure["integrity"]["checked"] is False
        assert structure["main_path"]["primary_basis"] == "icite_research_article_flag"
        [finding] = [item for item in snapshot.audit.findings if item.check == "knowledge_flow"]
        assert finding.status == "warn"
        assert "retractions were not checked" in finding.message
        assert finding.details["integrity_checked"] is False

    async def test_as_of_build_does_not_rank_entries_by_later_citations(self, tmp_path):
        provider = FakeEvidenceProvider(BASE_EVENTS)
        service = ChronicleService(provider, ChronicleStore(tmp_path), FakeCitationSource(citation_world()))

        live = await service.build(topic="drug X")
        past = await service.build(topic="drug X", as_of_year=2019)

        assert provider.topic_call_kwargs[0]["sort_by_citations"] is True
        assert provider.topic_call_kwargs[1]["sort_by_citations"] is False
        assert "valid_time" not in live.metadata
        assert past.metadata["valid_time"]["cut_year"] == 2019
        assert past.metadata["valid_time"]["observed_now_on_entries"] == ["citation_count", "rcr"]

    async def test_recorded_on_reads_the_revision_current_at_that_moment(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )
        first = await service.build(topic="drug X")
        second = await service.build(topic="drug X")
        first_recorded = datetime.fromisoformat(first.updated_at)
        assert datetime.fromisoformat(second.updated_at) > first_recorded

        at_first = service.load_recorded_on(first.chronicle_id, first_recorded)
        later = service.load_recorded_on(first.chronicle_id, first_recorded + timedelta(days=1))

        assert at_first is not None and at_first.revision == 1
        assert later is not None and later.revision == 2
        assert service.load_recorded_on(first.chronicle_id, first_recorded - timedelta(seconds=1)) is None
        assert service.load_recorded_on(first.chronicle_id, first_recorded.replace(tzinfo=None)) is not None

    async def test_structure_links_path_papers_to_chronicle_entries(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )

        snapshot = await service.build(topic="drug X")
        structure = ChronicleService.render(snapshot, "structure")

        assert isinstance(structure, dict)
        entry_ids = {entry.entry_id for entry in snapshot.entries}
        assert {structure["papers"][pmid]["entry_id"] for pmid in ("1", "2", "3")} <= entry_ids
        assert "entry_id" not in structure["papers"]["4"]
        assert structure["entry_coverage"]["all_literature"] == {"papers": 5, "chronicle_entries": 3}

    async def test_compare_sets_a_live_main_path_beside_its_as_of_cut(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )
        live = await service.build(topic="drug X")
        past = await service.build(topic="drug X", as_of_year=2019)

        report = service.compare([live.chronicle_id, past.chronicle_id])

        rows = report["main_paths"]["chronicles"]
        assert [row["cut_year"] for row in rows] == [None, 2019]
        assert rows[0]["all_literature"] == ["1", "2", "3", "4", "5"]
        assert report["main_paths"]["shared"]["all_literature"] == ["1", "2"]

    async def test_without_a_source_the_structure_is_reported_as_not_computed(self, tmp_path):
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path))

        snapshot = await service.build(topic="drug X")
        structure = ChronicleService.render(snapshot, "structure")

        assert "knowledge_flow" not in snapshot.metadata
        assert isinstance(structure, dict)
        assert structure["status"] == "not_computed"
        assert all(finding.check != "knowledge_flow" for finding in snapshot.audit.findings)

    async def test_diff_reports_how_the_main_path_was_rewritten(self, tmp_path):
        store = ChronicleStore(tmp_path)
        first_world = population(record("1", 2015), record("2", 2018, "1"))
        await ChronicleService(FakeEvidenceProvider(BASE_EVENTS), store, FakeCitationSource(first_world)).build(
            topic="drug X"
        )
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), store, FakeCitationSource(citation_world()))
        second = await service.build(topic="drug X")

        diff = service.diff(second.chronicle_id, 1, 2)

        assert diff["structure"]["comparable"] is True
        assert diff["structure"]["all_literature"]["joined"] == ["3", "4", "5"]
        assert diff["structure"]["all_literature"]["kept"] == 2

    async def test_diff_without_structures_keeps_its_shape(self, tmp_path):
        store = ChronicleStore(tmp_path)
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), store)
        first = await service.build(topic="drug X")
        await service.build(topic="drug X")

        assert "structure" not in service.diff(first.chronicle_id, 1, 2)


# ── Historical selection must not depend on later citations ─────────────────


class RelevanceOrderedSearcher:
    """Twelve papers in PubMed relevance order; iCite favors the *cited* ones today."""

    def __init__(self, cited: set[str]) -> None:
        self.cited = cited

    async def search_page(self, topic: str, **kwargs: Any) -> SourceSearchPage[dict[str, Any]]:
        del kwargs
        items = [{"pmid": str(index), "year": 2000 + index, "title": f"Study {index}"} for index in range(1, 13)]
        return SourceSearchPage(source="pubmed", items=items, total=len(items), query=topic)

    async def get_citation_metrics(self, pmids: list[str]) -> dict[str, Any]:
        return {
            pmid: {
                "pmid": int(pmid),
                "citation_count": 900 if pmid in self.cited else 1,
                "relative_citation_ratio": 40.0 if pmid in self.cited else 0.1,
                "nih_percentile": 99.0 if pmid in self.cited else 5.0,
            }
            for pmid in pmids
        }


class TestHistoricalSelection:
    async def select(self, cited: set[str], basis: SelectionBasis) -> list[str]:
        searcher: Any = RelevanceOrderedSearcher(cited)
        timeline = await TimelineBuilder(searcher).build_timeline(
            "topic", max_events=4, include_all=True, selection_basis=basis
        )
        return [event.pmid for event in timeline.events]

    async def test_relevance_selection_ignores_citations_accrued_today(self):
        favoring_late = await self.select({"9", "10", "11"}, "relevance")
        favoring_early = await self.select({"4", "5", "6"}, "relevance")

        assert favoring_late == favoring_early == ["1", "2", "3", "12"]

    async def test_landmark_selection_is_the_citation_sensitive_default(self):
        # The control: the same worlds select differently when citations may decide.
        assert await self.select({"9", "10", "11"}, "landmark") != await self.select({"4", "5", "6"}, "landmark")

    async def test_relevance_selection_is_recorded(self):
        searcher: Any = RelevanceOrderedSearcher(set())

        timeline = await TimelineBuilder(searcher).build_timeline(
            "topic", max_events=4, include_all=True, selection_basis="relevance"
        )

        assert timeline.metadata["retrieval"]["selection_basis"] == "relevance"
        assert timeline.metadata["retrieval"]["ranking_requested"] == "pubmed_relevance"
        assert timeline.metadata["diagnostics"]["search"]["event_selection"] == (
            "chronological_boundaries_relevance_and_temporal_spread"
        )

    async def test_as_of_build_asks_for_relevance_selection(self, tmp_path):
        provider = FakeEvidenceProvider(BASE_EVENTS)
        service = ChronicleService(provider, ChronicleStore(tmp_path), FakeCitationSource(citation_world()))

        await service.build(topic="drug X")
        await service.build(topic="drug X", as_of_year=2019)

        assert [call["selection_basis"] for call in provider.topic_call_kwargs] == ["landmark", "relevance"]


# ── MCP tool surface ────────────────────────────────────────────────────────


@pytest.fixture
def structure_tools(monkeypatch, tmp_path):
    """Register real Chronicle tools with a fake evidence provider and citation source."""
    from pubmed_search.application.session import SessionManager
    from pubmed_search.presentation.mcp_server.tool_contracts import PubMedMCPServer
    from pubmed_search.presentation.mcp_server.tools import chronicle as chronicle_tools
    from pubmed_search.presentation.mcp_server.tools.tool_session import ToolSessionRuntime, bind_tool_session_runtime

    async def retrieve_evidence(*_args: Any, **kwargs: Any) -> ResearchTimeline:
        return ResearchTimeline(topic=kwargs["topic"], events=list(BASE_EVENTS))

    monkeypatch.setattr(chronicle_tools.TimelineBuilder, "build_timeline", retrieve_evidence)
    monkeypatch.setattr(
        chronicle_tools.SearcherCitationSource,
        "from_searcher",
        classmethod(lambda _cls, _searcher: FakeCitationSource(citation_world())),
    )
    with bind_tool_session_runtime(ToolSessionRuntime(session_manager=SessionManager(data_dir=str(tmp_path)))):
        mcp = PubMedMCPServer(name="chronicle-structure-test")
        chronicle_tools.register_chronicle_tools(mcp, object())
        yield {name: getattr(tool.fn, "__wrapped__", tool.fn) for name, tool in mcp._tool_manager._tools.items()}


class TestToolSurface:
    async def test_build_returns_the_structure_as_json(self, structure_tools):
        body = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="structure"))

        assert body["status"] == "ok"
        assert body["main_path"]["all_literature"] == ["1", "2", "3", "4", "5"]
        assert body["time_model"]["transaction_time"]["revision"] == 1

    async def test_summary_points_to_the_structure(self, structure_tools):
        body = await structure_tools["build_research_chronicle"](topic="drug X")

        assert "Knowledge flow" in body
        assert "primary-study path" in body
        assert 'output="structure"' in body
        assert "historical reconstruction" not in body

    async def test_as_of_summary_says_what_is_still_observed_today(self, structure_tools):
        body = await structure_tools["build_research_chronicle"](topic="drug X", as_of_year=2019)

        assert "As of 2019" in body
        assert "historical reconstruction" in body
        assert "observed at build time" in body

    async def test_read_tool_loads_by_recorded_on(self, structure_tools):
        built = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="structure"))
        read = structure_tools["read_research_chronicle"]

        loaded = json.loads(
            await read(
                request=_chronicle_read_request(
                    "load", chronicle_id=built["chronicle_id"], recorded_on="2999-01-01", output="structure"
                )
            )
        )
        too_early = await read(
            request=_chronicle_read_request("load", chronicle_id=built["chronicle_id"], recorded_on="2000-01-01")
        )
        both = await read(
            request=_chronicle_read_request(
                "load", chronicle_id=built["chronicle_id"], revision=1, recorded_on="2999-01-01"
            )
        )

        assert loaded["time_model"]["transaction_time"]["revision"] == 1
        assert "had been recorded by 2000-01-01" in too_early
        assert "not both" in both

    async def test_as_of_build_and_load_by_read_tool(self, structure_tools):
        built = json.loads(
            await structure_tools["build_research_chronicle"](topic="drug X", as_of_year=2019, output="structure")
        )
        loaded = json.loads(
            await structure_tools["read_research_chronicle"](
                request=_chronicle_read_request("load", chronicle_id=built["chronicle_id"], output="structure")
            )
        )

        assert loaded["time_model"]["valid_time"]["cut_year"] == 2019
        assert loaded["main_path"] == built["main_path"]

    async def test_as_of_year_is_rejected_for_explicit_pmids(self, structure_tools):
        body = await structure_tools["build_research_chronicle"](pmids="1,2", as_of_year=2019)

        assert "cannot cut an explicit PMID set" in body
