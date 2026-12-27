"""Recall completion: rounds of records tied to a ledger's includes."""

from __future__ import annotations

import io
import json
import re
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.application.evidence_ledger import EvidenceLedgerError, EvidenceLedgerService, expand_ledger
from pubmed_search.application.evidence_ledger.expansion import SeedNeighbours, rank_candidates
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from pubmed_search.infrastructure.ncbi.base import NCBIInfrastructureError
from pubmed_search.infrastructure.ncbi.citation import CitationMixin, _read_entrez_handle

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class Neighbours:
    """A small literature: who cites whom, what PubMed calls similar, and years."""

    def __init__(self, cited: dict[str, list[int]], similar: dict[str, dict[str, int]], years: dict[str, int]) -> None:
        self.cited, self.similar, self.years = cited, similar, years
        self.on_scores: Any = None

    async def get_citation_metrics(self, pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
        return {
            pmid: {
                "pmid": int(pmid),
                "references": self.cited.get(pmid, []),
                "cited_by": [],
                "year": self.years.get(pmid),
            }
            for pmid in pmids
        }

    async def esearch_snapshot(self, query: str, *, retmax: int, **options: Any) -> dict[str, Any]:
        low, high = options["min_year"] or 0, options["max_year"] or 9999
        hits = [pmid for pmid in re.findall(r"(\d+)\[pmid\]", query) if low <= self.years.get(pmid, -1) <= high]
        return {"count": len(hits), "pmids": hits[:retmax]}

    async def get_pubmed_links(self, pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        return {pmid: {} for pmid in pmids}

    async def get_similar_article_scores(self, pmids: Sequence[str], *, per_article: int = 100) -> dict[str, Any]:
        if self.on_scores:
            await self.on_scores()
        return {pmid: self.similar.get(pmid, {}) for pmid in pmids}


@pytest.fixture
def service(tmp_path: Path) -> EvidenceLedgerService:
    return EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), None)


async def _screen(service: EvidenceLedgerService, decisions: dict[str, str], agent: str = "a") -> None:
    await service.record(
        "q", agent=agent, dispositions=[{"pmid": pmid, "decision": decision} for pmid, decision in decisions.items()]
    )


def _ledger(service: EvidenceLedgerService, pmids: list[str], **kwargs: Any) -> None:
    service.create("q", "Does it work?", **kwargs)
    service.seed_pmids("q", pmids, agent="a")


def test_a_record_tied_to_several_includes_outranks_the_bulk_of_one_heavily_cited_include() -> None:
    hub = frozenset(str(n) for n in range(1000, 1400))
    ranked = rank_candidates(
        {
            "1": SeedNeighbours(hub, frozenset({"7"}), {}),
            "2": SeedNeighbours(frozenset({"7", "8"}), frozenset(), {"8": 50}),
            "3": SeedNeighbours(frozenset(), frozenset(), {"9": 10}),
        },
        known={"1", "2", "3"},
    )

    assert [item.pmid for item in ranked[:2]] == ["8", "7"]
    assert [item.relation for item in ranked[:2]] == ["cited by 1, similar to 1", "cites 1, cited by 1"]
    assert not {"1", "2", "3"} & {item.pmid for item in ranked}


async def test_rounds_follow_new_includes_and_stop_after_two_without_any(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10, 11], "10": [20, 21], "20": [30], "21": []}, {"1": {"12": 5}, "11": {"99": 9}}, {})
    _ledger(service, ["1", "2"])
    await _screen(service, {"1": "include", "2": "exclude"})

    first = await expand_ledger(service, source, "q", agent="a")
    assert (first["round"], first["added"], first["seeds"]) == (1, 3, 1)
    await _screen(service, {"10": "include", "11": "exclude", "12": "exclude"})

    second = await expand_ledger(service, source, "q", agent="a")
    # 10 is a seed now; the excluded 11 is not, so its neighbour 99 is not proposed.
    assert {row["pmid"] for row in service._snapshot("q").records} == {"1", "2", "10", "11", "12", "20", "21"}
    assert second["recall"]["recovered"] == 1
    await _screen(service, {"20": "exclude", "21": "exclude"})
    assert service.expansion_plan("q").empty_rounds == 1

    third = await expand_ledger(service, source, "q", agent="a")
    assert third["added"] == 0
    assert third["recall"]["finished"] is True
    searches = [row for row in service.read("q")["searches"] if row["purpose"] == "expand"]
    assert [(row["total"], row["added"]) for row in searches] == [(3, 3), (2, 2), (0, 0)]


async def test_an_include_without_references_in_icite_is_followed_through_pubmed(
    service: EvidenceLedgerService,
) -> None:
    """iCite may already have a row for a new paper, and who cites it, before it lists its references."""

    class NewPaper(Neighbours):
        async def get_citation_metrics(self, pmids: list[str], fields: list[str] | None = None) -> dict[str, Any]:
            return {pmid: {"pmid": int(pmid), "references": [], "cited_by": [50]} for pmid in pmids}

        async def get_pubmed_links(self, pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
            linked = ("10", "11") if relation == "references" else ("51",)
            return {pmid: dict.fromkeys(linked, "pubmed") for pmid in pmids}

    _ledger(service, ["1"])
    await _screen(service, {"1": "include"})
    reply = await expand_ledger(service, NewPaper({}, {}, {}), "q", agent="a")
    assert {line.split(" | ")[0] for line in reply["records"]} == {"10", "11", "50", "51"}
    assert reply["seeds_without_icite_references"] == ["1"]


async def test_an_open_round_is_screened_before_the_next_one(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10, 11]}, {}, {})
    _ledger(service, ["1", "2", "3"])
    await _screen(service, {"1": "include"})
    await expand_ledger(service, source, "q", agent="a")

    blocked = await expand_ledger(service, source, "q", agent="b")
    assert blocked["expanded"] is False
    assert "2 records of round 1" in blocked["note"]
    batch = await service.next_batch("q", agent="a", limit=3)
    assert {item["pmid"] for item in batch["items"][:2]} == {"10", "11"}
    assert "stopping" not in batch
    assert batch["recall"]["rounds"] == [{"round": 1, "added": 2, "included": 0, "open": 2}]


async def test_two_agents_expanding_at_once_add_one_round(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10]}, {}, {})
    _ledger(service, ["1"])
    await _screen(service, {"1": "include"})

    async def other_agent_first() -> None:
        source.on_scores = None
        await expand_ledger(service, source, "q", agent="b")

    source.on_scores = other_agent_first
    late = await expand_ledger(service, source, "q", agent="a")

    assert late["expanded"] is False
    assert "Another agent added round 1" in late["note"]
    assert len(service.expansion_plan("q").rounds) == 1


async def test_a_disputed_record_keeps_its_round_open(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10]}, {}, {})
    _ledger(service, ["1"], reviews_per_record=2)
    for agent in ("a", "b"):
        await _screen(service, {"1": "include"}, agent)
    await expand_ledger(service, source, "q", agent="a")
    await _screen(service, {"10": "include"}, "a")
    await _screen(service, {"10": "exclude"}, "b")

    plan = service.expansion_plan("q")
    assert (plan.open_records, plan.empty_rounds) == (["10"], 0)


async def test_last_year_drops_later_and_undated_records(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10, 11, 12]}, {}, {"10": 2010, "11": 2020})
    _ledger(service, ["1"])
    await _screen(service, {"1": "include"})

    await expand_ledger(service, source, "q", agent="a", max_year=2015)

    assert {row["pmid"] for row in service._snapshot("q").records} == {"1", "10"}


class Records:
    """PubMed's own records: titles and the publication years it reports."""

    def __init__(self, years: dict[str, int]) -> None:
        self.years = years

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        return [
            {"pmid": pmid, "title": f"Trial {pmid} | a\nb", "year": str(self.years[pmid])}
            for pmid in id_list
            if pmid in self.years
        ]


async def test_a_round_lists_what_it_added_and_keeps_to_the_years_pubmed_reports(tmp_path: Path) -> None:
    # PubMed's date filter knows no year for 15.
    source = Neighbours(
        {"1": [10, 11, 13, 14, 15]},
        {"1": {"11": 9, "12": 5}},
        {"10": 2012, "11": 2022, "12": 2023, "13": 2026, "14": 2025},
    )
    records = Records({"1": 2020, "10": 2012, "11": 2022, "12": 2023, "13": 2026, "14": 2025})
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(tmp_path), records)
    _ledger(service, ["1"])
    await _screen(service, {"1": "include"})

    added = await expand_ledger(service, source, "q", agent="a", min_year=2022, max_year=2025)

    lines = [line.split(" | ", 4) for line in added["records"]]
    assert [(pmid, year, tie) for pmid, year, _, tie, _ in lines] == [
        ("11", "2022", "cited by 1, similar to 1"),
        ("14", "2025", "cited by 1"),
        ("12", "2023", "similar to 1"),
    ]
    assert [float(score) for _, _, score, _, _ in lines] == sorted((float(line[2]) for line in lines), reverse=True)
    assert lines[0][4] == "Trial 11 | a b"
    assert added["outside_years"] == 3
    assert "published from 2022, published by 2025" in service.read("q")["searches"][-1]["query"]

    # Only the title was listed, so a decision taken from the list says so.
    recorded = await service.record("q", agent="a", dispositions=[{"pmid": "14", "decision": "exclude"}])
    assert recorded["on_title_only"] == 1
    with pytest.raises(EvidenceLedgerError, match="min_year is later"):
        await expand_ledger(service, source, "q", agent="a", min_year=2025, max_year=2022)


async def test_expansion_needs_an_include_and_an_open_ledger(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10]}, {}, {})
    _ledger(service, ["1"])
    await _screen(service, {"1": "exclude"})
    with pytest.raises(EvidenceLedgerError, match="at least one included record"):
        await expand_ledger(service, source, "q", agent="a")

    await _screen(service, {"1": "include"})
    service.close("q", agent="a")
    with pytest.raises(EvidenceLedgerError, match="closed"):
        await expand_ledger(service, source, "q", agent="a")


async def test_a_screened_ledger_says_how_to_look_for_missed_studies(service: EvidenceLedgerService) -> None:
    _ledger(service, ["1", "2"])
    await _screen(service, {"1": "include", "2": "exclude"})

    batch = await service.next_batch("q", agent="a")
    assert '"action":"expand"' in batch["recall"]["next"]
    assert service.close("q", agent="a")["recall"]["rounds"] == []


async def test_round_records_do_not_move_the_stopping_rules_of_the_main_queue(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [10, 11]}, {}, {})
    _ledger(service, ["1", "2", "3"])
    await _screen(service, {"1": "include", "2": "exclude"})
    before = service._snapshot("q")
    await expand_ledger(service, source, "q", agent="a")
    await _screen(service, {"10": "exclude", "11": "exclude"})
    after = service._snapshot("q")

    assert after.screening_sequence() == before.screening_sequence() == [1, 0]
    assert after.queue_size() == 3


def _elink(*groups: tuple[str, list[tuple[str, str]]]) -> io.BytesIO:
    body = "".join(
        f"<LinkSet><DbFrom>pubmed</DbFrom><IdList><Id>{pmid}</Id></IdList><LinkSetDb><DbTo>pubmed</DbTo>"
        "<LinkName>pubmed_pubmed</LinkName>"
        + "".join(f"<Link><Id>{other}</Id><Score>{score}</Score></Link>" for other, score in links)
        + "</LinkSetDb></LinkSet>"
        for pmid, links in groups
    )
    doctype = (
        '<!DOCTYPE eLinkResult PUBLIC "-//NLM//DTD elink 20101123//EN" '
        '"https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20101123/elink.dtd">'
    )
    return io.BytesIO(f'<?xml version="1.0"?>{doctype}<eLinkResult>{body}</eLinkResult>'.encode())


async def test_similarity_scores_are_read_per_article_in_batches() -> None:
    requests: list[dict[str, Any]] = []

    class Searcher(CitationMixin):
        async def _rate_limited_call(self, func: Any, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            requests.append(kwargs)
            return _read_entrez_handle(
                _elink(*((pmid, [(pmid, "99"), ("7", "5"), ("8", "50")]) for pmid in kwargs["id"]))
            )

    scores = await Searcher().get_similar_article_scores([str(n) for n in range(100, 125)], per_article=1)

    assert [len(call["id"]) for call in requests] == [20, 5]
    assert all(call["cmd"] == "neighbor_score" for call in requests)
    assert scores["124"] == {"8": 50}


async def test_pubmed_links_are_read_per_article_in_batches() -> None:
    """The answer for every article is told apart, and one PubMed left out is an error, not an empty list."""
    dropped: set[str] = set()

    class Searcher(CitationMixin):
        async def _reference_lists(self, batch: list[str], operation: str) -> dict[str, tuple[str, ...]]:
            return {pmid: (pmid[1:],) for pmid in batch}

        async def _parallel_entrez_call(self, func: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            text = _elink(*((pmid, [(f"9{pmid}", "0")]) for pmid in kwargs["id"] if pmid not in dropped)).getvalue()
            named = f"<LinkName>{kwargs['linkname']}<".encode()
            return _read_entrez_handle(io.BytesIO(text.replace(b"<LinkName>pubmed_pubmed<", named)))

    pmids = [str(number) for number in range(100, 145)]
    assert await Searcher().get_pubmed_links(pmids, "citing") == {pmid: {f"9{pmid}": "pubmed"} for pmid in pmids}

    dropped = {"144"}
    with pytest.raises(NCBIInfrastructureError):
        await Searcher().get_pubmed_links(pmids, "citing")


async def test_a_merged_similarity_response_is_rejected() -> None:
    """ELink answers for the union of the ids when they are sent joined; that must not pass as one article."""

    class Searcher(CitationMixin):
        async def _rate_limited_call(self, func: Any, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            text = _elink(("1", [("7", "5")])).getvalue().replace(b"<Id>1</Id>", b"<Id>1</Id><Id>2</Id>", 1)
            return _read_entrez_handle(io.BytesIO(text))

    with pytest.raises(NCBIInfrastructureError):
        await Searcher().get_similar_article_scores(["1", "2"])


def test_replay_results_match_the_numbers_in_the_module() -> None:
    from pathlib import Path

    from pubmed_search.application.evidence_ledger import expansion

    path = Path(__file__).parents[1] / "docs/reports/recall-completion-2026/results.json"
    summary = json.loads(path.read_text(encoding="utf-8"))["summary"]
    doc = expansion.__doc__ or ""
    for name in ("clef", "synergy"):
        row = summary[name]
        assert f"{row['recall_query']} -> {row['recall_completed']}" in doc
    assert str(summary["synergy"]["recall_broader_query_same_reading"]) in doc


async def test_a_finished_screening_can_be_imported_and_completed(service: EvidenceLedgerService) -> None:
    source = Neighbours({"1": [2, 10]}, {}, {})
    service.create("q", "Does it work?")
    service.seed_pmids("q", ["1"], agent="a", decision="include")
    imported = service.seed_pmids("q", ["1", "2", "3"], agent="a", decision="exclude")

    # The include imported first is kept.
    assert imported["decisions_imported"] == 2
    round_one = await expand_ledger(service, source, "q", agent="a")
    assert (round_one["seeds"], round_one["added"]) == (1, 1)
    state = service._snapshot("q")
    assert (state.queue_size(), state.screening_sequence()) == (0, [])
    assert state.progress()["awaiting_screening"] == 1


def test_an_import_does_not_override_a_reviewer(service: EvidenceLedgerService) -> None:
    import asyncio

    _ledger(service, ["1"])
    asyncio.run(_screen(service, {"1": "include"}))
    assert service.seed_pmids("q", ["1"], agent="b", decision="exclude")["decisions_imported"] == 0
    assert service.expansion_plan("q").seeds == ["1"]
