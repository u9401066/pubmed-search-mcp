"""Research-gap candidates, seed-paper expansion and gap claims.

Unit tests pin how each candidate kind is computed from a hand-built citation
graph, how stated gaps are quoted verbatim with offsets, and how seeds are
ranked by co-citation, coupling and direct links. Service and tool tests check
seed mode end to end, the two gap claim kinds of ``check``, and the input
contract of the new build parameters.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from pubmed_search.application.chronicle import ChronicleService, ChronicleStore
from pubmed_search.application.chronicle.citation_source import CitationLinks
from pubmed_search.application.chronicle.claims import DESIGN_FILTERS, HistoricalClaim, verify_claims
from pubmed_search.application.chronicle.gaps import (
    MIN_LINE_SIMILARITY,
    gap_section,
    is_stalled,
    line_activity,
    line_pairs,
    stated_gap_sentences,
    stated_gaps,
    title_terms,
    unbridged_lines,
)
from pubmed_search.application.chronicle.knowledge_flow import CitationRecord, build_citation_graph
from pubmed_search.application.chronicle.seeds import MAX_REFERENCE_CITATIONS, expand_seeds, rank_neighbourhood
from tests.test_chronicle import BASE_EVENTS, FakeEvidenceProvider, _chronicle_read_request
from tests.test_chronicle_knowledge_flow import (
    FakeCitationSource,
    citation_world,
    structure_tools,  # noqa: F401 - pytest fixture
)


def paper(pmid: str, year: int, title: str, *references: str) -> CitationRecord:
    return CitationRecord(pmid=pmid, year=year, references=tuple(references), title=title, is_research_article=True)


# ── Unbridged lines ─────────────────────────────────────────────────────────


def five_lines() -> tuple[dict[str, CitationRecord], dict[str, list[str]]]:
    """Five three-paper lines; A and B share "dialysis" and never cite each other, C cites A once."""
    titles = {
        "A": ["dialysis catheter infection", "dialysis catheter lock", "catheter dressing"],
        "B": ["dialysis fistula maturation", "dialysis fistula stenosis", "fistula surveillance"],
        "C": ["asthma inhaler adherence", "asthma inhaler technique", "inhaler education"],
        "D": ["migraine triptan response", "migraine triptan overuse", "triptan cardiology"],
        "E": ["glaucoma drops tolerance", "glaucoma drops pressure", "drops instillation"],
    }
    records: dict[str, CitationRecord] = {}
    members: dict[str, list[str]] = {}
    for offset, (line, line_titles) in enumerate(titles.items()):
        first, second, third = (str(100 * (offset + 1) + index) for index in range(3))
        extra = ("101",) if line == "C" else ()
        records[first] = paper(first, 2010, line_titles[0])
        records[second] = paper(second, 2012, line_titles[1], first)
        records[third] = paper(third, 2014, line_titles[2], first, second, *extra)
        members[line] = [first, second, third]
    return records, members


class TestUnbridgedLines:
    def test_title_terms_drop_function_and_study_form_words(self):
        assert title_terms("A randomized trial of remimazolam versus propofol in patients undergoing surgery") == {
            "remimazolam",
            "propofol",
            "surgery",
        }

    def test_lines_with_shared_words_and_no_citations_are_a_candidate(self):
        records, members = five_lines()
        branch_of = {pmid: line for line, pmids in members.items() for pmid in pmids}
        pairs = {
            tuple(pair["lines"]): pair
            for pair in line_pairs(
                build_citation_graph(records), members, branch_of, {pmid: item.title for pmid, item in records.items()}
            )
        }

        assert pairs[("A", "B")]["similarity"] >= MIN_LINE_SIMILARITY
        assert pairs[("A", "B")]["cross_citations"] == 0
        assert "dialysis" in pairs[("A", "B")]["shared_terms"]
        assert pairs[("A", "C")] | {"lines": None} == pairs[("A", "C")] | {
            "lines": None,
            "similarity": 0.0,
            "cross_citations": 1,
            "shared_terms": [],
        }
        [candidate] = unbridged_lines(pairs.values())
        assert candidate["id"] == "gap-unbridged-A-B"
        assert candidate["cross_lift"] == 0.0

    def test_candidates_need_similar_words_and_a_low_citation_lift(self):
        pairs = [
            {"lines": ["A", "B"], "similarity": 0.5, "cross_lift": 0.3, "shared_terms": []},
            {"lines": ["A", "C"], "similarity": 0.1, "cross_lift": 0.0, "shared_terms": []},
            {"lines": ["B", "C"], "similarity": 0.3, "cross_lift": None, "shared_terms": []},
            {"lines": ["C", "D"], "similarity": 0.4, "cross_lift": 0.1, "shared_terms": []},
            {"lines": ["D", "E"], "similarity": 0.25, "cross_lift": 0.0, "shared_terms": []},
        ]

        assert [item["lines"] for item in unbridged_lines(pairs)] == [["C", "D"], ["D", "E"]]


# ── Stalled lines ───────────────────────────────────────────────────────────


def stalled_world(citers: int) -> tuple[dict[str, CitationRecord], dict[str, list[str]]]:
    """A line with six primary studies in 2014-2019, none in 2020-2022, and *citers* recent citing papers."""
    records = {str(pmid): paper(str(pmid), 2014 + index, "line study") for index, pmid in enumerate(range(1, 7))}
    for index in range(citers):
        pmid = str(50 + index)
        records[pmid] = paper(pmid, 2021, "other work", "1")
    records["90"] = paper("90", 2022, "unrelated", "50") if citers else paper("90", 2022, "unrelated")
    return records, {"S": [str(pmid) for pmid in range(1, 7)]}


class TestStalledLines:
    @pytest.mark.parametrize(("citers", "stalled"), [(3, True), (2, False)])
    def test_a_line_whose_primary_output_stopped_is_stalled_only_while_it_is_still_cited(self, citers, stalled):
        records, members = stalled_world(citers)
        [line] = line_activity(members, records, build_citation_graph(records), set(records), 2022)

        assert line["window"] == [2020, 2022]
        assert line["prior_window"] == [2014, 2019]
        assert line["primary_in_prior_window"] == 6
        assert line["expected_primary_in_window"] == 3.0
        assert line["primary_in_window"] == 0
        assert line["recent_citers"] == citers
        assert is_stalled(line) is stalled

    def test_a_single_line_can_stall_without_a_second_line_to_compare(self):
        # Only unbridged pairs need two lines; one line still gets stalled-line detection.
        records, members = stalled_world(3)
        branch_of = dict.fromkeys(members["S"], "S")

        section = gap_section(
            build_citation_graph(records),
            records=records,
            branch_of=branch_of,
            primary=set(members["S"]),
            primary_basis="pubmed_publication_types",
        )

        assert section["status"] == "ok"
        assert [line["line"] for line in section["stalled_lines"]] == ["S"]
        assert section["unbridged_lines"] == []
        assert "unbridged_lines" in section["not_computed"]

    def test_a_line_still_producing_a_third_of_its_rate_is_not_stalled(self):
        records, members = stalled_world(3)
        records["7"] = paper("7", 2021, "line study", "1")
        members["S"].append("7")
        [line] = line_activity(members, records, build_citation_graph(records), set(records), 2022)

        assert (line["primary_in_window"], line["recent_citers"]) == (1, 3)
        assert not is_stalled(line)  # one of three expected studies is more than a quarter


# ── Stated gaps ─────────────────────────────────────────────────────────────


ABSTRACT = (
    "Remimazolam is an ultra-short-acting benzodiazepine. It was safe in adults. "
    "However, further randomized trials are needed to confirm its efficacy in children. "
    "The mechanism of its hypotension remains unclear. Data on lactation are scarce."
)


class TestStatedGaps:
    def test_gap_sentences_are_quoted_verbatim_with_offsets(self):
        found = stated_gap_sentences(ABSTRACT)

        assert [item["cue"] for item in found] == ["further randomized trials", "remains unclear"]
        for item in found:
            assert ABSTRACT[item["start"] : item["end"]] == item["sentence"]

    def test_abstracts_without_gap_wording_give_nothing(self):
        assert stated_gap_sentences("Remimazolam was effective. Hypotension was rare.") == []

    def test_negated_calls_and_method_details_are_not_gaps(self) -> None:
        # Sentences R4's sample matched before the cues were tightened.
        assert stated_gap_sentences("Compared to the last update, no further sham comparison trials are needed.") == []
        assert stated_gap_sentences("One RCT was excluded because of a lack of standard deviation data.") == []
        assert [s["cue"] for s in stated_gap_sentences("There is a lack of published data in children.")] == [
            "lack of published data"
        ]

    def test_candidates_carry_the_paper(self):
        [first, second] = stated_gaps([{"pmid": "9", "year": 2024, "title": "Review", "abstract": ABSTRACT}])

        assert first["id"] == "gap-stated-9-1"
        assert (first["kind"], first["pmid"], first["year"]) == ("stated_gap", "9", 2024)
        assert second["id"] == "gap-stated-9-2"


# ── Seed expansion ──────────────────────────────────────────────────────────


def links(pmid: str, references: tuple[str, ...] = (), cited_by: tuple[str, ...] = (), count: int = 0) -> CitationLinks:
    return CitationLinks(pmid=pmid, year=2020, references=references, cited_by=cited_by, citation_count=count)


class TestSeedRanking:
    def test_co_citation_coupling_and_direct_links_add_up(self):
        seeds = {"10": links("10", references=("1", "2"), cited_by=("20", "21"))}
        citers = {"20": links("20", references=("10", "77", "88")), "21": links("21", references=("10", "77"))}
        references = {"1": links("1", cited_by=("10", "77", "99")), "2": links("2", cited_by=("10", "99"))}

        kept, scores, qualifying = rank_neighbourhood(["10"], seeds, citers, references, limit=5)

        assert kept == ["77", "99"]  # 88 is co-cited once; each direct neighbour scores one
        assert scores["77"] == {"co_citation": 2, "coupling": 1, "direct": 0}
        assert scores["99"] == {"co_citation": 0, "coupling": 2, "direct": 0}
        assert qualifying == 2
        assert rank_neighbourhood(["10"], seeds, citers, references, limit=1)[0] == ["77"]

    def test_a_seed_citing_another_seed_counts_as_a_citer_and_a_reference(self):
        # Seed 20 cites seed 10 and paper 77. Seeds are fetched with the seeds, not as
        # citers or references, so their own links must stand in for those reads.
        seeds = {
            "10": links("10", references=("5",), cited_by=("20",)),
            "20": links("20", references=("10", "77"), cited_by=()),
        }
        references = {"5": links("5", cited_by=("10", "66"))}

        kept, scores, _ = rank_neighbourhood(["10", "20"], seeds, {}, references, limit=5)

        assert scores["77"] == {"co_citation": 1, "coupling": 0, "direct": 1}
        assert "10" not in kept and "20" not in kept

    async def test_expansion_skips_generic_references_and_records_what_it_read(self):
        source = FakeCitationSource(citation_world())
        source.citation_counts["1"] = MAX_REFERENCE_CITATIONS + 1

        expansion = await expand_seeds(source, ["3", "404"], limit=10)

        assert expansion.seeds == ["3"]
        assert expansion.related == ["4"]  # "2" loses its coupling through the generic "1"
        assert expansion.population == ["3", "4"]
        assert expansion.provenance["seeds_without_icite"] == ["404"]
        assert expansion.provenance["generic_references_skipped"] == 1
        assert expansion.provenance["truncated"] is False

    async def test_the_citing_papers_and_the_seed_references_are_read_concurrently(self):
        class Rendezvous(FakeCitationSource):
            """Each independent read waits until the other one has started."""

            def __init__(self) -> None:
                super().__init__(citation_world())
                self.started: dict[bool, asyncio.Event] = {}

            async def citation_links(self, pmids: list[str], *, with_cited_by: bool) -> dict[str, CitationLinks]:
                if not with_cited_by:
                    role = "4" in pmids  # the citers read holds "4"; the references read does not
                    self.started.setdefault(role, asyncio.Event()).set()
                    await asyncio.wait_for(self.started.setdefault(not role, asyncio.Event()).wait(), 2.0)
                return await super().citation_links(pmids, with_cited_by=with_cited_by)

        expansion = await expand_seeds(Rendezvous(), ["3"], limit=10)

        assert expansion.related == ["4", "2"]


# ── Service: seed mode and gap claims ───────────────────────────────────────


class TestSeedChronicle:
    async def test_seed_build_expands_the_seeds_and_rebuilds_from_them(self, tmp_path):
        source = FakeCitationSource(citation_world())
        provider = FakeEvidenceProvider(BASE_EVENTS)
        service = ChronicleService(provider, ChronicleStore(tmp_path), source)

        snapshot = await service.build(seed_pmids=["3"], topic="Drug X map")
        again = await service.build(chronicle_id=snapshot.chronicle_id)

        assert snapshot.input_scope.mode == "seeds"
        assert snapshot.input_scope.pmids == ["3"]
        assert snapshot.input_scope.filters["seed_limit"] == 300
        assert provider.pmid_calls[0] == ["3", "4", "2"]
        assert [item["pmid"] for item in snapshot.metadata["seed_expansion"]["top_related"]] == ["4", "2"]
        assert snapshot.metadata["knowledge_flow"]["population"]["mode"] == "seeds"
        assert (again.chronicle_id, again.revision, again.input_scope.mode) == (snapshot.chronicle_id, 2, "seeds")

    async def test_seed_mode_rejects_conflicting_scopes(self, tmp_path):
        service = ChronicleService(
            FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), FakeCitationSource(citation_world())
        )

        with pytest.raises(ValueError, match="either pmids or seed_pmids"):
            await service.build(seed_pmids=["3"], pmids=["1"])
        with pytest.raises(ValueError, match="as_of_year"):
            await service.build(seed_pmids=["3"], as_of_year=2020)


class TestGapClaims:
    def test_never_cocited_verdicts(self):
        cited = {
            "1": links("1", cited_by=("3", "8")),
            "2": links("2", cited_by=("3",)),
            "4": links("4", cited_by=("5",)),
        }
        claims = [
            HistoricalClaim("never_cocited", "1", other="2"),
            HistoricalClaim("never_cocited", "1", other="2", year=2019),
            HistoricalClaim("never_cocited", "2", other="4"),
            HistoricalClaim("never_cocited", "2", other="404"),
        ]

        report = verify_claims(claims, structure=None, records={}, links=cited, citer_years={"3": 2020})

        assert [item["verdict"] for item in report["claims"]] == [
            "contradicted",
            "supported",
            "supported",
            "unverifiable",
        ]
        assert report["claims"][0]["evidence"]["earliest"] == [{"pmid": "3", "year": 2020}]

    def test_co_citing_papers_without_a_read_year_never_make_the_claim_supported(self):
        # "8" cites both but its year was not read (the lookups are capped).
        cited = {"1": links("1", cited_by=("3", "8")), "2": links("2", cited_by=("3", "8"))}
        claims = [
            HistoricalClaim("never_cocited", "1", other="2"),
            HistoricalClaim("never_cocited", "1", other="2", year=2019),
        ]

        report = verify_claims(claims, structure=None, records={}, links=cited, citer_years={"3": 2020})

        no_limit, by_2019 = report["claims"]
        assert no_limit["verdict"] == "contradicted"  # any common citer disproves it without a year limit
        assert no_limit["evidence"]["co_citing"] == 2
        assert by_2019["verdict"] == "not_supported"  # "8" may predate 2019
        assert by_2019["evidence"]["undated_co_citing"] == ["8"]

    def test_no_study_before_names_terms_not_pmids(self):
        claim = HistoricalClaim("no_study_before", None, terms="child[mh]", year=2020, design="rct")

        assert claim.pubmed_query("drug x") == f"(drug x) AND (child[mh]) AND {DESIGN_FILTERS['rct']}"
        assert (
            HistoricalClaim("no_study_before", None, terms="x", year=2020, design="primary")
            .pubmed_query("y")
            .startswith("(y) AND (x) NOT (")
        )
        with pytest.raises(ValueError, match="terms and a year"):
            HistoricalClaim("no_study_before", None, year=2020)
        with pytest.raises(ValueError, match="not PMIDs"):
            HistoricalClaim("no_study_before", "1", terms="x", year=2020)
        with pytest.raises(ValueError, match="design"):
            HistoricalClaim("no_study_before", None, terms="x", year=2020, design="cohort")

    async def test_check_counts_pubmed_within_the_topic_and_reads_co_citations(self, tmp_path):
        source = FakeCitationSource(citation_world())
        source.match_counts["(drug X) AND (child[mh])"] = 3
        service = ChronicleService(FakeEvidenceProvider(BASE_EVENTS), ChronicleStore(tmp_path), source)
        topic = await service.build(topic="drug X")
        seeded = await service.build(seed_pmids=["3"])
        claims = [
            HistoricalClaim("no_study_before", None, terms="child[mh]", year=2019),
            HistoricalClaim("no_study_before", None, terms="adolescent[mh]", year=2019),
            HistoricalClaim("never_cocited", "1", other="2"),
            HistoricalClaim("never_cocited", "2", other="4"),
        ]

        report = await service.check(topic, claims)
        seeded_report = await service.check(seeded, claims[:1])

        assert [item["verdict"] for item in report["claims"]] == [
            "contradicted",
            "supported",
            "contradicted",
            "supported",
        ]
        assert ("(drug X) AND (child[mh])", 2019) in source.count_calls
        assert report["claims"][0]["evidence"]["query"] == "(drug X) AND (child[mh])"
        assert report["claims"][2]["evidence"]["earliest"] == [{"pmid": "3", "year": 2020}]
        assert seeded_report["claims"][0]["verdict"] == "unverifiable"
        assert "seeds" in seeded_report["claims"][0]["reason"]


# ── MCP tool surface ────────────────────────────────────────────────────────


class TestToolSurface:
    async def test_build_with_seeds_returns_a_seed_structure_with_gaps(
        self,
        structure_tools,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ):
        from pubmed_search.domain.entities.timeline import ResearchTimeline
        from pubmed_search.presentation.mcp_server.tools import chronicle as chronicle_tools

        async def from_pmids(_self: Any, pmids: list[str], topic: str = "", **_: Any) -> ResearchTimeline:
            return ResearchTimeline(topic=topic, events=[event for event in BASE_EVENTS if event.pmid in set(pmids)])

        monkeypatch.setattr(chronicle_tools.TimelineBuilder, "build_timeline_from_pmids", from_pmids)
        body = json.loads(
            await structure_tools["build_research_chronicle"](seed_pmids="3", topic="Drug X map", output="structure")
        )

        assert body["population"]["mode"] == "seeds"
        assert body["population"]["seeds"] == ["3"]
        assert body["gaps"]["schema"] == "research-gaps/v1"
        # Each candidate kind carries its measured R4 outcome, so an agent weighs it accordingly.
        evaluation = body["gaps"]["evaluation"]
        assert evaluation["unbridged_lines"].startswith("Validated")
        assert evaluation["stalled_lines"].startswith("Not validated")
        assert evaluation["report"].endswith("research_gaps_r4_2026-12-09.md")

    async def test_a_population_without_two_lines_still_reads_stated_gaps(self, structure_tools):  # noqa: F811
        body = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="structure"))

        gaps = body["gaps"]
        assert gaps["status"] == "ok"
        assert "unbridged_lines" in gaps["not_computed"]
        assert gaps["stated"] is not None  # attempted; here no abstract reader is configured

    async def test_a_stored_seed_chronicle_can_be_rebuilt_with_another_seed_limit(
        self,
        structure_tools,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ):
        from pubmed_search.domain.entities.timeline import ResearchTimeline
        from pubmed_search.presentation.mcp_server.tools import chronicle as chronicle_tools

        async def from_pmids(_self: Any, pmids: list[str], topic: str = "", **_: Any) -> ResearchTimeline:
            return ResearchTimeline(topic=topic, events=[event for event in BASE_EVENTS if event.pmid in set(pmids)])

        monkeypatch.setattr(chronicle_tools.TimelineBuilder, "build_timeline_from_pmids", from_pmids)
        build = structure_tools["build_research_chronicle"]
        seeded = json.loads(await build(seed_pmids="3", topic="Drug X map", output="json"))
        topical = json.loads(await build(topic="drug X", output="json"))

        # The structure's advice after truncation: raise seed_limit on the same chronicle.
        rebuilt = json.loads(await build(chronicle_id=seeded["chronicle_id"], seed_limit=7, output="structure"))
        refused = await build(chronicle_id=topical["chronicle_id"], seed_limit=7)

        assert rebuilt["population"]["mode"] == "seeds"
        assert rebuilt["population"]["seeds"] == ["3"]
        assert rebuilt["population"]["limit"] == 7
        assert "only to seed chronicles" in refused.replace("\\", "")

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"seed_pmids": "3", "pmids": "1"}, "either pmids or seed_pmids"),
            ({"topic": "drug X", "seed_limit": 10}, "only to seed chronicles"),
            ({"seed_pmids": ",".join(str(n) for n in range(1, 22))}, "At most 20 seed"),
            ({"seed_pmids": "3", "as_of_year": 2020}, "as_of_year applies to topic chronicles"),
        ],
    )
    async def test_seed_inputs_are_validated_before_retrieval(
        self,
        structure_tools,  # noqa: F811
        kwargs: dict[str, Any],
        message: str,
    ):
        body = await structure_tools["build_research_chronicle"](**kwargs)

        assert message in body.replace("\\", "")

    async def test_gap_claims_round_trip_through_check(self, structure_tools):  # noqa: F811
        built = json.loads(await structure_tools["build_research_chronicle"](topic="drug X", output="json"))

        body = json.loads(
            await structure_tools["read_research_chronicle"](
                request=_chronicle_read_request(
                    "check",
                    chronicle_id=built["chronicle_id"],
                    claims=[
                        {"kind": "never_cocited", "pmid": "2", "other": "4"},
                        {"kind": "no_study_before", "terms": "child[mh]", "year": 2019, "design": "rct"},
                    ],
                )
            )
        )

        assert [item["verdict"] for item in body["claims"]] == ["supported", "supported"]
        assert body["claims"][1]["claim"] == {
            "kind": "no_study_before",
            "terms": "child[mh]",
            "design": "rct",
            "year": 2019,
        }

    @pytest.mark.parametrize(
        "claim",
        [
            {"kind": "no_study_before", "terms": "x"},
            {"kind": "no_study_before", "terms": "x", "year": 2020, "design": "cohort"},
            {"kind": "no_study_before", "terms": " ", "year": 2020},
            {"kind": "never_cocited", "pmid": "1"},
        ],
    )
    def test_the_gap_claim_schema_is_strict(self, claim):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            _chronicle_read_request("check", chronicle_id="drug-x", claims=[claim])
