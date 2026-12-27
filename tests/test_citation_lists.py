"""Citation lists: totals, filters, paging, and what a set of papers builds on."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from pubmed_search.application.pipeline.record_lineage import FINAL_STEP_METADATA_KEY
from pubmed_search.application.session.manager import SessionManager
from pubmed_search.domain.entities.article import UnifiedArticle
from pubmed_search.domain.entities.pipeline import StepResult
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids
from pubmed_search.infrastructure.ncbi.icite import ICiteMixin
from pubmed_search.presentation.mcp_server.tools.discovery import register_discovery_tools
from pubmed_search.presentation.mcp_server.tools.search_run_journal import SearchRunJournal
from pubmed_search.presentation.mcp_server.tools.tool_session import (
    ToolSessionRuntime,
    bind_tool_session_runtime,
    last_search_note,
)
from pubmed_search.shared.exceptions import ServiceUnavailableError

if TYPE_CHECKING:
    from collections.abc import Sequence

RCT = "Randomized Controlled Trial"


class Literature(ICiteMixin):
    """A small PubMed and iCite: records, publication types and who cites whom."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.references: dict[str, list[str]] = {}
        self.query_hits: list[str] = []
        self.icite_down = False
        self.icite_lacks: set[str] = set()
        #: Reference lists that are shorter in iCite than in PubMed.
        self.icite_lists: dict[str, list[str]] = {}
        self.elink_only: dict[str, tuple[str, ...]] = {}
        #: Records that only the DOI of a reference names.
        self.misnamed: dict[str, str] = {}
        #: Citations the citing record does not have, and the citing articles whose record was asked for them.
        self.wrong: set[tuple[str, str]] = set()
        self.looked_up: list[str] = []
        self.pubmed_alone: set[str] = set()
        #: Papers whose PubMed links are asked for, and those PubMed does not answer for.
        self.links_asked: list[str] = []
        self.links_down: set[str] = set()

    def add(
        self, pmid: str, title: str, year: int = 2020, *types: str, cites: tuple[str, ...] = (), **extra: Any
    ) -> None:
        self.records[pmid] = {
            "pmid": pmid,
            "title": title,
            "year": str(year),
            "journal": "Journal",
            "journal_abbrev": "J Test",
            "publication_types": ["Journal Article", *types],
            **extra,
        }
        self.references[pmid] = list(cites)

    def cited_by(self, pmid: str) -> list[str]:
        return [item for item, cited in self.references.items() if pmid in cited]

    async def get_linked_pmids(self, pmid: str, relation: str) -> LinkedPmids:
        found = self.references[pmid] if relation == "references" else self.cited_by(pmid)
        found = found if relation == "references" else sorted(found, key=int, reverse=True)
        sources = {item: ("elink",) for item in self.elink_only.get(pmid, ()) if relation == "references"}
        sources |= {item: ("pubmed",) for item in self.pubmed_alone if relation == "citing"}
        return LinkedPmids(
            tuple(found),
            pubmed=1,
            icite=None if self.icite_down else len(found),
            sources=sources,
            misnamed=self.misnamed if relation == "references" else {},
        )

    async def get_pubmed_links(self, pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        assert relation == "references"
        self.links_asked += pmids
        if self.links_down & set(pmids):
            raise ServiceUnavailableError("request failed", service="NCBI")
        return {
            pmid: {cited: "elink" if cited in self.elink_only.get(pmid, ()) else "pubmed" for cited in cites}
            for pmid, cites in self.references.items()
            if pmid in pmids
        }

    async def get_reference_links(self, pmids: Sequence[str]) -> tuple[dict[str, dict[str, str]], Any]:
        return await self.get_pubmed_links(pmids, "references"), dict.fromkeys(pmids, self.misnamed)

    async def get_recorded_citations(self, citations: dict[str, list[str]]) -> dict[str, tuple[str, ...]]:
        self.looked_up += citations
        if self.links_down & citations.keys():
            raise ServiceUnavailableError("request failed", service="NCBI")
        return {
            pmid: tuple(item for item in cited if (pmid, item) not in self.wrong) for pmid, cited in citations.items()
        }

    async def fetch_details(self, pmids: list[str]) -> list[dict[str, Any]]:
        return [self.records[pmid] for pmid in pmids if pmid in self.records]

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        if self.icite_down:
            raise ServiceUnavailableError("request failed", service="NIH iCite")
        return {
            pmid: {
                "pmid": int(pmid),
                "title": self.records[pmid]["title"],
                "year": int(self.records[pmid]["year"]),
                "journal": self.records[pmid]["journal_abbrev"],
                "authors": [{"fullName": name} for name in self.records[pmid].get("authors", ())],
                "references": [int(item) for item in self.icite_lists.get(pmid, self.references[pmid])],
                "cited_by": [int(item) for item in self.cited_by(pmid)],
                "citation_count": len(self.cited_by(pmid)),
            }
            for pmid in pmids
            if pmid in self.records and pmid not in self.icite_lacks
        }

    async def esearch_snapshot(
        self, query: str, *, retmax: int, min_year: Any = None, max_year: Any = None, use_history: bool = True
    ) -> dict[str, Any]:
        """PubMed over an explicit PMID set, or the topic's hits."""
        asked = re.findall(r"(\d+)\[pmid\]", query)
        types = [term.lower() for term in re.findall(r'"([^"]+)"\[pt\]', query)]
        known = {kind.lower() for row in self.records.values() for kind in row["publication_types"]}
        hits = [
            pmid
            for pmid in asked or self.query_hits
            if (not types or {kind.lower() for kind in self.records[pmid]["publication_types"]} & set(types))
            and (min_year or 0) <= int(self.records[pmid]["year"]) <= (max_year or 9999)
        ]
        unknown = [f'"{term}"[pt]' for term in types if term not in known]
        return {"count": len(hits), "pmids": hits[:retmax], "provider_errors": {"phrases_not_found": unknown}}


@pytest.fixture
def literature() -> Literature:
    return Literature()


@pytest.fixture
def tools(literature: Literature) -> dict[str, Any]:
    registered: dict[str, Any] = {}
    mcp = MagicMock()
    mcp.tool = lambda: lambda func: (registered.__setitem__(func.__name__, func), func)[1]
    register_discovery_tools(mcp, literature)  # type: ignore[arg-type]
    return registered


def _rows(text: str) -> list[str]:
    """PMIDs of the record lines, in order."""
    return re.findall(r"^(?:\d+/\d+ \| )?(\d+) \| ", text, re.MULTILINE)


async def test_filters_run_over_every_citing_article_not_over_the_page(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    for pmid in range(100, 130):
        literature.add(str(pmid), "A narrative overview", 2025, "Review", cites=("1",))
    literature.add("50", "Guided anesthesia and delirium", 2021, RCT, cites=("1",))
    literature.add("51", "Guided anesthesia: a randomized controlled trial", 2022, cites=("1",))
    literature.add("40", "An early trial", 2015, RCT, cites=("1",))

    text = await tools["find_citing_articles"](pmid="1", publication_type="rct", min_year=2021, limit=5)

    assert text.startswith("33 articles cite PMID 1")
    assert "1 match rct, published 2021- by print or electronic date." in text and "Showing 1-1 of 1" in text
    assert _rows(text) == ["50"]
    assert "50 | 2021 | J Test | rct | 0 | Guided anesthesia and delirium" in text
    # PubMed has not tagged this one: named, but not counted as a match.
    assert re.search(r"1 more read as rct by title .*: 51$", text, re.MULTILINE)


async def test_an_unknown_publication_type_is_an_error_not_an_empty_list(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    literature.add("2", "A citing paper", cites=("1",))

    text = await tools["find_citing_articles"](pmid="1", publication_type="nonsense")

    assert "PubMed has no publication type 'nonsense'" in text
    injected = await tools["find_citing_articles"](pmid="1", publication_type='x"[pt] OR all[sb]')
    assert "must be a short name such as rct" in injected


async def test_sorting_and_paging_name_the_next_call_with_the_same_arguments(
    literature: Literature, tools: dict
) -> None:
    literature.add("1", "The landmark trial")
    for pmid in ("2", "3", "4"):
        literature.add(pmid, f"Citing paper {pmid}", cites=("1",))
    literature.add("5", "Cites 2 and 3", cites=("2", "3"))
    literature.add("6", "Cites 3", cites=("3",))

    first = await tools["find_citing_articles"](pmid="1", sort="most_cited", limit=2)
    assert _rows(first) == ["3", "2"]
    assert first.endswith('1 more: `find_citing_articles(pmid="1", sort="most_cited", limit=2, offset=2)`')

    last = await tools["find_citing_articles"](pmid="1", sort="most_cited", limit=2, offset=2)
    assert _rows(last) == ["4"]
    assert "Showing 3-3 of 3" in last and "more:" not in last
    assert _rows(await tools["find_citing_articles"](pmid="1")) == ["4", "3", "2"]


async def test_an_unknown_count_sorts_after_zero_citations(literature: Literature, tools: dict) -> None:
    literature.add("1", "Cited paper")
    for pmid in ("20", "21", "22"):
        literature.add(pmid, "Citing paper", cites=("1", *(("21",) if pmid == "20" else ())))
    literature.icite_lacks = {"22"}
    text = await tools["find_citing_articles"](pmid="1", sort="most_cited")
    assert _rows(text) == ["21", "20", "22"]


async def test_a_record_only_the_doi_of_a_reference_names_is_told(literature: Literature, tools: dict) -> None:
    literature.add("1", "Cited paper")
    literature.add("20", "Citing paper", cites=("1",))
    literature.misnamed = {"3416162": "10.1136/bmj.297.6644.319"}
    text = await tools["get_article_references"](pmids="20")
    assert _rows(text) == ["1"]
    assert "Not counted as references: the citation has the DOI of the PubMed record, but did not match it" in text
    assert "(1): 3416162 (10.1136/bmj.297.6644.319)." in text
    payload = json.loads(await tools["get_article_references"](pmids="20", output_format="json"))
    assert payload["total"] == 1 and payload["misnamed"]["dois"] == literature.misnamed

    # Of the two papers of a set, the one whose list has the record under iCite is not said to lack it.
    literature.add("21", "Citing paper", cites=("1",))
    literature.icite_lists["21"] = ["1", "3416162"]
    note = "(1): 20 -> 3416162 (10.1136/bmj.297.6644.319)."
    assert note in await tools["get_article_references"](pmids="20,21")
    payload = json.loads(await tools["get_article_references"](pmids="20,21", output_format="json"))
    assert payload["misnamed"]["references"] == {"20": literature.misnamed}
    literature.misnamed = {}
    assert "misnamed" not in json.loads(await tools["get_article_references"](pmids="20,21", output_format="json"))
    assert "misnamed" not in json.loads(await tools["get_article_references"](pmids="20", output_format="json"))


async def test_pmids_and_json_formats_carry_the_total(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    for pmid in range(100, 350):
        literature.add(str(pmid), "Citing paper", cites=("1",))

    text = await tools["find_citing_articles"](pmid="1", output_format="pmids")
    assert text.splitlines()[1] == ",".join(str(pmid) for pmid in range(349, 99, -1))

    payload = json.loads(await tools["find_citing_articles"](pmid="1", output_format="json", limit=2))
    assert (payload["total"], payload["matched"], len(payload["records"])) == (250, 250, 2)
    assert payload["records"][0]["integrity"] == "none_found" and "offset=2" in payload["next"]


async def test_flags_and_untrusted_titles_on_a_line(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    literature.add("2", "Bad | [link](http://x.example)\n# heading", 2020, "Retracted Publication", cites=("1",))

    text = await tools["find_citing_articles"](pmid="1")

    line = next(line for line in text.splitlines() if line.startswith("2 | "))
    assert "[RETRACTED] Bad" in line
    assert r"[link]\(http" in line and not line.startswith("#")


async def test_abstracts_are_complete_and_only_on_request(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    literature.add("2", "Citing paper", cites=("1",), abstract="word " * 300 + "END")

    assert "END" not in await tools["find_citing_articles"](pmid="1")
    assert "END" in await tools["find_citing_articles"](pmid="1", output_format="abstracts")


async def test_an_icite_outage_leaves_citation_counts_unknown(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    literature.add("2", "Citing paper", cites=("1",))
    literature.icite_down = True

    text = await tools["find_citing_articles"](pmid="1")
    assert "2 | 2020 | J Test | - | - | Citing paper" in text
    assert "citation counts are unknown" in text
    # Ranking by an unknown count would invent an order.
    assert "Error" in await tools["find_citing_articles"](pmid="1", sort="most_cited")


def _field(literature: Literature) -> list[str]:
    title = "Recommendations for the nomenclature of cognitive change after {}"
    literature.add("10", title.format("anaesthesia"), 2018, authors=["Evered, L"], journal_abbrev="Br J Anaesth")
    # The other journal lists the committee first and spells the given name out.
    committee = ["WRITING COMMITTEE", "Evered, Lisbeth"]
    literature.add("11", title.format("Anesthesia."), 2018, authors=committee, journal_abbrev="Anesthesiology")
    literature.add("12", "Long-term cognitive dysfunction in the elderly", 1998)
    literature.add("13", "Postoperative delirium", 2018)
    literature.add("14", "Postoperative delirium", 2018)
    literature.references["10"] = ["12"]
    papers = {"20": ("10", "12", "13"), "21": ("11", "14"), "22": ("10", "11", "20"), "23": ()}
    for pmid, cites in papers.items():
        literature.add(pmid, f"Paper {pmid}", 2022, cites=cites)
    return list(papers)


async def test_shared_references_merge_co_published_versions(literature: Literature, tools: dict) -> None:
    papers = _field(literature)

    text = await tools["get_article_references"](pmids=papers)

    assert text.startswith(
        "4 papers cite 6 distinct references, 5 after merging co-published versions. 1 have no reference list in NIH iCite or PubMed: 23."
    )
    # 22 cites both versions and counts once, in the set and in the total; 13 and 14 share only a generic title.
    row = next(line for line in text.splitlines() if " | 10 | " in line)
    assert row.startswith("3/4 | 10 | 2018") and "| 3 | Recommendations" in row
    assert "(+ co-published 11; same title and year, authors Evered)" in row and row.endswith("| 20,21,22")
    assert _rows(text)[0] == "10" and {"13", "14"} <= set(_rows(text))
    # Every work is shown, so the span reaches its total.
    assert "Showing 1-5 of 5" in text and "More:" not in text
    assert "Citations among the first 5 (citing -> cited):\n10 -> 12\n20 -> 10, 12, 13" in text
    assert "Citations among the given papers (citing -> cited):\n22 -> 20" in text


@pytest.mark.parametrize(
    ("journal", "authors"),
    [
        ("Curr Probl Cardiol", ["Reddy, Yogesh N V", "Borlaug, Barry A"]),  # another review
        ("N Engl J Med", ["Redfield, Margaret M"]),  # a letter with the author's reply
        ("Curr Probl Cardiol", []),  # authors unknown
    ],
)
async def test_a_shared_title_and_year_alone_is_not_one_work(
    literature: Literature, tools: dict, journal: str, authors: list[str]
) -> None:
    title = "Heart Failure with Preserved Ejection Fraction."
    literature.add("10", title, 2016, authors=["Redfield, Margaret M"], journal_abbrev="N Engl J Med")
    literature.add("11", title, 2016, authors=authors, journal_abbrev=journal)
    literature.add("20", "Paper", cites=("10",))
    literature.add("21", "Paper", cites=("10",))
    literature.add("22", "Paper", cites=("11",))

    text = await tools["get_article_references"](pmids=["20", "21", "22"])

    assert "2/3 | 10 | " in text and "1/3 | 11 | " in text
    assert "(+ co-published" not in text and "Showing 1-2 of 2" in text


async def test_new_papers_count_in_a_large_set_as_in_a_small_one(literature: Literature, tools: dict) -> None:
    """iCite has no row yet for new papers, or a short list; PubMed's links count whatever the size of the set."""
    literature.add("1", "The guideline")
    papers = [str(number) for number in range(20, 31)]
    for pmid in papers:
        literature.add(pmid, f"Paper {pmid}", 2026, cites=("1",))
    literature.icite_lacks = set(papers[:5])
    literature.add("2", "Another paper")
    literature.icite_lists = {pmid: ["2"] for pmid in papers[5:]}

    for size in (10, 11):
        payload = json.loads(await tools["get_article_references"](pmids=papers[:size], output_format="json"))
        assert payload["papers_without_reference_list"] == 0
        assert [(row["pmid"], row["cited_in_set"]) for row in payload["records"]] == [("1", size), ("2", size - 5)]

    literature.icite_down = True
    assert "Error" in await tools["get_article_references"](pmids=papers)


async def test_pubmed_links_are_read_for_every_paper_only_in_small_sets(
    literature: Literature, tools: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pubmed_search.application.citation_network.listing.PUBMED_LINKS_LIMIT", 10)
    literature.add("1", "The guideline")
    papers = [str(number) for number in range(20, 31)]
    for pmid in papers:
        literature.add(pmid, f"Paper {pmid}", 2026, cites=("1",))
    literature.icite_lacks = {"20"}

    large = await tools["get_article_references"](pmids=papers)
    assert literature.links_asked == ["20"]
    assert "NIH iCite alone for 10 papers (sets over" in large and "11/11 | 1 |" in large

    # iCite already covers the others, so a failed link request leaves a stated gap, not an error.
    literature.links_down = {"25"}
    small = await tools["get_article_references"](pmids=papers[:10])
    assert "NIH iCite alone for 9 papers (PubMed did not answer)" in small and "10/10 | 1 |" in small

    # Without either source the list of a paper is unknown.
    literature.links_down = {"20"}
    assert "Error" in await tools["get_article_references"](pmids=papers)


async def test_references_only_elink_has_are_named(literature: Literature, tools: dict) -> None:
    literature.add("1", "The guideline")
    literature.add("2", "Unrelated")
    literature.add("20", "Paper", cites=("1", "2"))
    literature.add("21", "Paper", cites=("1", "2"))
    literature.elink_only = {"20": ("2",)}
    literature.icite_lists = {"20": ["1"]}

    for asked in ("20", ["20", "21"]):
        text = await tools["get_article_references"](pmids=asked)
        assert "Listed only by NCBI's ELink, not found by PMID or DOI in the PubMed record of the citing paper" in text
        payload = json.loads(await tools["get_article_references"](pmids=asked, output_format="json"))
        assert "often a wrong match" in payload["elink_only"]["note"]
    assert "(1): 20 -> 2." in text and payload["elink_only"]["references"] == {"20": ["2"]}
    assert "elink_only" not in await tools["get_article_references"](pmids="21", output_format="json")
    # What is not on the page is not named.
    assert "ELink" not in await tools["get_article_references"](pmids=["20", "21"], limit=1)


async def test_only_the_citing_articles_of_the_page_are_looked_up(literature: Literature, tools: dict) -> None:
    literature.add("1", "The guideline")
    for pmid in ("20", "21", "22"):
        literature.add(pmid, "Paper", cites=("1",))
    literature.pubmed_alone = {"20", "21"}
    literature.wrong = {("20", "1"), ("21", "1")}

    text = await tools["find_citing_articles"](pmid="1", limit=2)
    assert "often a wrong match (1): 21." in text and literature.looked_up == ["21"]
    payload = json.loads(await tools["find_citing_articles"](pmid="1", limit=2, offset=2, output_format="json"))
    assert payload["elink_only"]["pmids"] == ["20"]
    # Without a limit every PMID is on the page.
    assert "(2): 21, 20." in await tools["find_citing_articles"](pmid="1", output_format="pmids")


async def test_the_list_is_given_when_the_records_of_citing_articles_cannot_be_read(
    literature: Literature, tools: dict
) -> None:
    literature.add("1", "The guideline")
    literature.add("20", "Paper", cites=("1",))
    literature.pubmed_alone = literature.links_down = {"20"}

    text = await tools["find_citing_articles"](pmid="1")
    assert "20 | 2020 |" in text and "is unknown: 20." in text and "Listed only by" not in text
    payload = json.loads(await tools["find_citing_articles"](pmid="1", output_format="json"))
    assert payload["unchecked"]["pmids"] == ["20"] and [row["pmid"] for row in payload["records"]] == ["20"]


async def test_a_list_without_elink_says_that_links_are_missing(literature: Literature, tools: dict) -> None:
    async def linked(pmid: str, relation: str) -> LinkedPmids:
        return LinkedPmids(("2",) if pmid == "1" else (), icite=1, elink_unavailable=True)

    literature.get_linked_pmids = linked  # type: ignore[method-assign]
    literature.add("1", "Paper", cites=("2",))
    literature.add("2", "Paper")
    assert "links that only it has are missing" in await tools["get_article_references"](pmids="1")
    payload = json.loads(await tools["get_article_references"](pmids="1", output_format="json"))
    assert "ELink did not answer" in payload["warning"]
    assert "could not be read; retry later" in await tools["get_article_references"](pmids="2")


async def test_citations_of_a_chapter_are_said_to_be_partial(literature: Literature, tools: dict) -> None:
    literature.add("1", "A chapter")
    literature.records["1"] |= {"book_accession": "NBK1", "journal": "StatPearls"}
    literature.add("20", "Paper", cites=("1",))
    literature.add("21", "Paper", cites=("20",))

    assert "PMID 1 is a book or chapter, whose citations are" in await tools["find_citing_articles"](pmid="1")
    payload = json.loads(await tools["find_citing_articles"](pmid="1", output_format="json"))
    assert "recorded only in part" in payload["coverage"]
    assert "book or chapter" not in await tools["find_citing_articles"](pmid="20")


async def test_a_query_defines_the_set(literature: Literature, tools: dict) -> None:
    literature.query_hits = _field(literature)

    text = await tools["get_article_references"](query="cognitive dysfunction[tiab]", limit=1)
    assert text.startswith("4 papers (every PubMed match of the query) cite 6 distinct references, 5 after merging")
    assert "Showing 1-1 of 5" in text
    assert text.endswith('More: `get_article_references(query="cognitive dysfunction[tiab]", limit=1, offset=1)`')

    for arguments in ({}, {"pmids": "20", "query": "x"}):
        assert "Provide either pmids or query" in await tools["get_article_references"](**arguments)
    # A blank query beside pmids is no query, also in the call for the next page.
    blank = await tools["get_article_references"](query="  ", pmids="20", limit=1)
    assert 'get_article_references(pmids="20", limit=1, offset=1)' in blank


def _set_step(pmids: list[str]) -> dict[str, StepResult]:
    return {"pubmed": StepResult("pubmed", "search", pmids=pmids, metadata={FINAL_STEP_METADATA_KEY: True})}


@pytest.mark.parametrize(
    ("outcome", "note"),
    [
        ({"pubmed_total_count": 85}, ", out of 85 matches; pass PMIDs to cover others)"),
        ({"pubmed_total_count": 2}, ")"),
        ({"pubmed_total_count": None}, ", not necessarily every match; pass PMIDs to cover others)"),
        # options="all" lists a preview of the complete set it retrieved.
        ({"exhaustive": True, "step_results": _set_step([str(n) for n in range(1, 292)])}, ", out of 291 "),
        ({"exhaustive": False, "step_results": _set_step(["20", "21"])}, ", not necessarily every match"),
    ],
)
async def test_last_says_how_much_of_the_search_it_covers(
    literature: Literature, tools: dict, tmp_path: Any, outcome: dict[str, Any], note: str
) -> None:
    _field(literature)
    manager = SessionManager(data_dir=tmp_path)
    journal = await SearchRunJournal.start(query="topic", request={"query": "topic"}, manager=manager)
    found = [UnifiedArticle(title="Paper", primary_source="pubmed", pmid=pmid) for pmid in ("20", "21")]
    if "step_results" in outcome:
        await journal.complete_pipeline(SimpleNamespace(articles=found, status="completed", **outcome))
    else:
        await journal.complete(SimpleNamespace(ranked=found, **outcome), artifact=None)

    with bind_tool_session_runtime(ToolSessionRuntime(session_manager=manager)):
        references = await tools["get_article_references"](pmids="last")
        metrics = await tools["get_citation_metrics"](pmids="last")

    assert f"2 papers (the 2 records of your last search: topic{note}" in references
    assert f"2 PMIDs (the 2 records of your last search: topic{note}" in metrics


async def test_a_record_pubmed_did_not_return_has_unknown_integrity(literature: Literature, tools: dict) -> None:
    literature.add("1", "The landmark trial")
    literature.add("2", "Citing paper", cites=("1",))

    async def no_records(pmids: list[str]) -> list[dict[str, Any]]:
        return []

    literature.fetch_details = no_records  # type: ignore[method-assign]
    assert "retraction status unknown] Citing paper" in await tools["find_citing_articles"](pmid="1")
    payload = json.loads(await tools["find_citing_articles"](pmid="1", output_format="json"))
    assert payload["records"][0]["integrity"] is None


async def test_metrics_top_and_pmids_without_icite_data(literature: Literature, tools: dict) -> None:
    papers = [*_field(literature), "10", "12"]
    literature.icite_lacks = {"23"}

    text = await tools["get_citation_metrics"](pmids=papers, top=2)
    assert "No iCite data for 1: 23." in text and "Showing 1-2 of 5" in text
    assert _rows(text) == ["10", "12"]

    payload = json.loads(await tools["get_citation_metrics"](pmids=papers, top=2, output_format="json"))
    assert payload["no_icite_data"] == ["23"]
    assert (payload["requested"], payload["article_count"], len(payload["articles"])) == (6, 5, 2)
    assert "pmids_requested" not in payload and "offset=2" in payload["next"]


async def test_a_page_cut_by_size_says_so_in_line_one(
    literature: Literature, tools: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBMED_RESPONSE_BUDGET_CHARS", "4000")
    literature.add("1", "Landmark")
    for number in range(100, 160):
        literature.add(str(number), f"Citing paper {number} " + "with a long title " * 8, cites=("1",))
    first = (await tools["find_citing_articles"](pmid="1", limit=50)).splitlines()[0]
    assert re.search(r"Showing 1-\d+ of 60, newest PMID first \(page cut by size: 50 asked for\)", first)


async def test_a_long_untagged_list_names_the_call_for_all_and_is_not_repeated(
    literature: Literature, tools: dict
) -> None:
    literature.add("1", "Landmark")
    for number in range(100, 104):
        literature.add(str(number), "Trial", 2020, RCT, cites=("1",))
    for number in range(200, 260):
        literature.add(str(number), "Drug A versus placebo: a randomized controlled trial", cites=("1",))

    async def page(**kwargs: Any) -> str:
        return await tools["find_citing_articles"](pmid="1", publication_type=RCT, limit=2, **kwargs)

    first, second = await page(), await page(offset=2)
    assert "60 more read as" in first and "First 50: " in first and "All: title_only_matches in `find_citing" in first
    assert "60 more read as" in second and "listed on the first page" in second and "First 50" not in second


async def test_edges_that_were_not_computed_are_null_not_empty(literature: Literature, tools: dict) -> None:
    literature.add("1", "Landmark")
    pmids = [str(number) for number in range(100, 160)]
    for pmid in pmids:
        literature.add(pmid, "Paper", cites=("1",))
    large = json.loads(await tools["get_article_references"](pmids=",".join(pmids), output_format="json"))
    small = json.loads(await tools["get_article_references"](pmids="100,101", output_format="json"))
    assert large["edges_among_papers"] is None and "listed only for sets of up to" in large["edges_among_papers_note"]
    assert small["edges_among_papers"] == {} and "edges_among_papers_note" not in small


async def test_the_last_search_is_named_by_a_shortened_query(tmp_path: Any) -> None:
    query = "psilocybin AND depression AND " + "very long clause " * 20
    manager = SessionManager(data_dir=tmp_path)
    journal = await SearchRunJournal.start(query=query, request={"query": query}, manager=manager)
    ranked = [UnifiedArticle(title="Paper", primary_source="pubmed", pmid="20")]
    await journal.complete(SimpleNamespace(ranked=ranked, pubmed_total_count=1), artifact=None)
    with bind_tool_session_runtime(ToolSessionRuntime(session_manager=manager)):
        note = last_search_note(["last"])
        assert last_search_note(["20"]) == ""
    named = note.partition(": ")[2]
    assert named.startswith("psilocybin AND depression") and named.endswith("...") and len(named) == 100


async def test_a_citation_of_a_record_newer_than_the_citing_paper_is_named(literature: Literature, tools: dict) -> None:
    literature.add("30", "A review, updated", 2018)
    literature.add("20", "Cites the version of 2010", 2015, cites=("30", "31"))
    literature.add("21", "Cites the version of 2018", 2018, cites=("30", "31"))
    literature.add("31", "In press when it was cited", 2016)
    said = "over a year newer than the citing paper, which cites an earlier or unpublished version of it"

    for name, pmids in (
        ("find_citing_articles", {"pmid": "30"}),
        ("get_article_references", {"pmids": "20"}),
        ("get_article_references", {"pmids": "20,21"}),
    ):
        text = await tools[name](**pmids)
        assert text.count(said) == 1 and "(1): 20 -> 30." in text
        payload = json.loads(await tools[name](**pmids, output_format="json"))
        assert payload["cited_is_newer"]["references"] == {"20": ["30"]}
        assert "dates_unchecked" not in payload
    for name, pmids in (("find_citing_articles", {"pmid": "31"}), ("get_article_references", {"pmids": "21"})):
        assert said not in await tools[name](**pmids)
        assert "cited_is_newer" not in await tools[name](**pmids, output_format="json")
