"""``pubmed-search``: what a shell sees on stdout and stderr, and the exit code, with faked providers."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest

from pubmed_search.application.fulltext.images import PAGE_REFUSED
from pubmed_search.application.search import complete_set
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids
from pubmed_search.infrastructure.sources.service_catalog import EXTERNAL_SERVICES, ROLES
from pubmed_search.infrastructure.sources.service_status import SERVICE_COLUMNS
from pubmed_search.presentation import cli
from pubmed_search.presentation.cli.options import SERVICE_ROLES, build_parser
from pubmed_search.presentation.cli.output import cell
from pubmed_search.shared.exceptions import RateLimitError, ServiceUnavailableError
from tests.fixtures.pmc_live_shapes import (
    EFETCH_ABSTRACT_COLLECTION,
    EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE,
    EUROPE_PMC_PDF_ONLY,
    NESTED_TRANSLATION,
)
from tests.test_reference_verification_corrections import FakePubMed
from tests.test_reference_verification_report import (
    NOTICES,
    POLACK,
    POLACK_TEXT,
    SMITHSON_TEXT,
    WAKEFIELD,
    WAKEFIELD_TEXT,
    FakeCrossref,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

HEADER = "pmid\tyear\tjournal\ttype\tintegrity\tcitations\ttitle"
RCT = "Randomized Controlled Trial"


class Library:
    """A small PubMed and iCite behind the searcher's methods."""

    window = 9_999

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.citations: dict[str, int] = {}
        self.references: dict[str, list[str]] = {}
        self.hits: dict[str, list[str]] = {}
        self.broken: set[str] = set()
        self.unread: set[str] = set()
        self.diagnostics: dict[str, dict[str, Any]] = {}
        self.queries: list[str] = []
        #: Records left out of a reference list although a reference has their DOI, by citing paper.
        self.misnamed: dict[str, dict[str, str]] = {}
        #: Citations the citing record does not have, and the citing articles whose record was asked for them.
        self.wrong: set[tuple[str, str]] = set()
        self.looked_up: list[str] = []

    def add(
        self, pmid: str, title: str, *types: str, year: int = 2020, cited: int | None = 0, cites: Sequence[str] = ()
    ) -> None:
        self.records[pmid] = {
            "pmid": pmid,
            "title": title,
            "year": str(year),
            "journal_abbrev": "J Test",
            "publication_types": ["Journal Article", *types],
            "comments_corrections": [],
            "epub_date": "",
            "crdt": "",
            "edat": "",
        }
        if cited is not None:
            self.citations[pmid] = cited
        self.references[pmid] = list(cites)

    def use_record_cache(self, cache: Any) -> None:
        """The shared cache is not under test."""

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        if "PubMed" in self.broken or self.unread & set(id_list):
            raise ServiceUnavailableError("down", service="PubMed")
        return [self.records[pmid] for pmid in id_list if pmid in self.records]

    async def get_citation_metrics(
        self, pmids: list[str], fields: list[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        if "iCite" in self.broken:
            raise ServiceUnavailableError("down", service="NIH iCite")
        return {
            pmid: {
                "pmid": int(pmid),
                "citation_count": self.citations[pmid],
                "title": self.records[pmid]["title"],
                "doi": self.records[pmid].get("doi"),
                "year": int(self.records[pmid]["year"]),
                "references": [int(item) for item in self.references[pmid]],
                "journal": self.records[pmid]["journal_abbrev"],
                "authors": [{"fullName": name} for name in self.records[pmid].get("authors", ())],
                "cited_by": [int(item) for item, cited in self.references.items() if pmid in cited],
            }
            for pmid in pmids
            if pmid in self.citations
        }

    async def get_linked_pmids(self, pmid: str, relation: str) -> LinkedPmids:
        if relation == "references":
            return LinkedPmids(tuple(self.references.get(pmid, ())))
        found = [item for item, cited in self.references.items() if pmid in cited]
        return LinkedPmids(tuple(sorted(found, key=int, reverse=True)), icite_unavailable="iCite" in self.broken)

    async def get_linked_lists(self, pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        return {pmid: await self.get_linked_pmids(pmid, relation) for pmid in pmids}

    async def get_pubmed_links(self, pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        if "PubMed" in self.broken:
            raise ServiceUnavailableError("down", service="PubMed")
        return {pmid: dict.fromkeys((await self.get_linked_pmids(pmid, relation)).pmids, "pubmed") for pmid in pmids}

    async def get_reference_links(self, pmids: Sequence[str]) -> tuple[dict[str, dict[str, str]], Any]:
        return await self.get_pubmed_links(pmids, "references"), {pmid: self.misnamed.get(pmid, {}) for pmid in pmids}

    async def get_recorded_citations(self, citations: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
        self.looked_up += citations
        if "records" in self.broken:
            raise ServiceUnavailableError("down", service="PubMed")
        return {
            pmid: tuple(item for item in cited if (pmid, item) not in self.wrong) for pmid, cited in citations.items()
        }

    async def get_similar_article_scores(
        self, pmids: Sequence[str], *, per_article: int = 100
    ) -> dict[str, dict[str, int]]:
        return {}

    async def esearch_snapshot(self, query: str, *, retmax: int, **options: Any) -> dict[str, Any]:
        self.queries.append(query)
        if query in self.broken:
            raise ServiceUnavailableError("down", service="PubMed")
        doi = re.findall(r'"([^"]+)"\[AID\]', query)
        if doi:
            hits = [pmid for pmid, row in self.records.items() if row.get("doi") in doi]
        else:
            hits = next((list(found) for topic, found in self.hits.items() if topic in query), list(self.records))
            wanted, _, unwanted = query.partition(" NOT (")
            if "[pt]" in wanted or "[tiab]" in wanted:
                hits = [pmid for pmid in hits if self._tagged(pmid, wanted) or self._worded(pmid, wanted)]
            hits = [pmid for pmid in hits if not self._tagged(pmid, unwanted)]
            years = [(options.get("min_year") or 0, options.get("max_year") or 9999)]
            years += re.findall(r"(\d+):(\d+)\[pdat\]", query)
            for low_year, high_year in years:
                hits = [pmid for pmid in hits if int(low_year) <= int(self.records[pmid]["year"]) <= int(high_year)]
            if asked := set(re.findall(r"(\d+)\[uid\]", query)) - set(re.findall(r":(\d+)\[uid\]", query)):
                hits = [pmid for pmid in hits if pmid in asked]
            if listed := set(re.findall(r"(\d+)\[pmid\]", query)):
                hits = [pmid for pmid in hits if pmid in listed]
            for low, high in re.findall(r"(\d+):(\d+)\[uid\]", query):
                hits = [pmid for pmid in hits if int(low) <= int(pmid) <= int(high)]
        return {
            "count": len(hits),
            "pmids": hits[: min(retmax, self.window)],
            "webenv": "env",
            "query_key": "1",
            "query_translation": f"read({query})",
            "translation_set": [],
            "physical_query": query,
            **self.diagnostics.get(query, {}),
        }

    def _tagged(self, pmid: str, clause: str) -> bool:
        types = {kind.lower() for kind in re.findall(r'"([^"]+)"\[pt\]', clause)}
        return bool(types & {kind.lower() for kind in self.records[pmid]["publication_types"]})

    def _worded(self, pmid: str, clause: str) -> bool:
        text = f"{self.records[pmid]['title']} {self.records[pmid].get('abstract', '')}".lower()
        return any(
            re.search(rf"\b{word}" if cut else rf"\b{word}\b", text, re.IGNORECASE)
            for word, cut in re.findall(r"([\w-]+)(\*?)\[tiab\]", clause)
        )

    async def fetch_history_pmids(self, *_: Any, **__: Any) -> list[str]:
        return []


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Library:
    found = Library()
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.LiteratureSearcher", lambda **_: found)
    monkeypatch.setenv("PUBMED_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    return found


@pytest.fixture
def shell(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Run the command; return its exit code, stdout lines and stderr lines."""

    def run(*argv: str, stdin: str = "") -> tuple[int, list[str], list[str]]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = int(exc.code or 0)
        printed = capsys.readouterr()
        return code, printed.out.splitlines(), printed.err.splitlines()

    return run


# --- records -----------------------------------------------------------------------------------


def test_every_record_command_has_the_same_first_columns(library: Library, shell: Any) -> None:
    library.add("1", "The seed", cites=["3"])
    library.add("2", "Another seed", RCT, cites=["1", "3"], cited=4)
    library.add("3", "The root", cited=9)

    for command in (
        ("search", "topic"),
        ("fetch", "1"),
        ("citing", "1"),
        ("refs", "1"),
        ("similar", "1"),
        ("shared", "1", "2"),
        ("expand", "--included", "1", "--screened", "2"),
    ):
        code, out, err = shell(*command)
        assert code == 0, (command, err)
        assert out[0].startswith(HEADER), command
        assert len([line for line in err if " records" in line]) == 1, command

    assert shell("citing", "1")[1][1] == "2\t2020\tJ Test\trct\tnone_found\t4\tAnother seed\t1"
    assert shell("shared", "1", "2")[1][1].split("\t")[7:9] == ["2", "1|2"]


def test_values_stay_on_one_line_and_unknown_is_empty_or_null(library: Library, shell: Any) -> None:
    library.add("1", "Tab\there and\r\nbreak\u2028end |<b>&amp;", cited=None)
    library.records["1"] |= {
        "abstract": "AIM: To ask. RESULTS: It works.",
        "abstract_sections": [{"label": "AIM", "start": 0, "end": 12}, {"label": "RESULTS", "start": 13, "end": 31}],
        "authors": ["Lee A", "Wu B"],
    }

    code, out, _ = shell("fetch", "1", "--fields", "pmid,title,citations,doi,authors,abstract")
    assert code == 0
    assert out[1] == "1\tTab here and break end |<b>&amp;\t\t\tLee A|Wu B\tAIM: To ask. RESULTS: It works."

    code, out, _ = shell("fetch", "1", "--fields", "citations,doi,authors,abstract", "--format", "jsonl")
    assert json.loads(out[0]) == {
        "citations": None,
        "doi": None,
        "authors": ["Lee A", "Wu B"],
        "abstract": "AIM: To ask.\nRESULTS: It works.",
    }


def test_a_retraction_is_named_with_its_notice(library: Library, shell: Any, tmp_path: Path) -> None:
    library.add("1", "A trial", RCT, "Retracted Publication")
    library.records["1"]["comments_corrections"] = [
        {"ref_type": "ErratumIn", "pmid": "78"},
        {"ref_type": "RetractionIn", "pmid": "77"},
    ]
    library.add("2", "A review", "Review")

    out = shell("fetch", "1", "2", "--fields", "+notice_pmid,marks")[1]
    assert out[1].split("\t")[4] == "retracted" and out[1].split("\t")[-2:] == ["77", "retracted:77|corrected:78"]
    assert out[2].split("\t")[4] == "none_found" and out[2].split("\t")[-2:] == ["", ""]

    code, out, err = shell("fetch", "1", "2", "--out", "found.tsv")
    assert code == 0 and len(err) == 1
    assert out[1] == "records\t2" and "retracted\t1\tnotice 77" in out and "type\trct 1 | review 1" in out
    assert len((tmp_path / "found.tsv").read_text(encoding="utf-8").splitlines()) == 3


def test_the_page_is_stated_and_all_takes_the_whole_set(library: Library, shell: Any) -> None:
    for pmid in range(1, 61):
        library.add(str(pmid), f"Paper {pmid}", cited=pmid)

    code, out, err = shell("search", "topic")
    assert (code, len(out)) == (0, 51)
    assert err == ["pubmed-search: 50 of 60 records"]
    assert len(shell("search", "topic", "--all")[1]) == 61
    # The most cited of the whole set, not of the first page.
    out = shell("search", "topic", "--sort", "citations", "-n", "2", "--fields", "pmid")[1]
    assert out == ["pmid", "60", "59"]


def test_the_query_runs_as_written_and_a_filter_shows(library: Library, shell: Any) -> None:
    library.add("1", "A trial", RCT)
    library.add("2", "A review", "Review")

    assert shell("search", "a b OR c[ti]")[0] == 0
    assert library.queries == ["a b OR c[ti]"]
    code, out, err = shell("search", "a OR b", "--type", "rct,meta")
    assert code == 0 and [line.split("\t")[0] for line in out[1:]] == ["1"]
    assert 'ran: (a OR b) AND ("randomized controlled trial"[pt] OR "meta-analysis"[pt])' in err[0]


def test_records_that_state_the_type_without_the_tag_are_counted_and_can_be_included(
    library: Library, shell: Any
) -> None:
    library.add("1", "Drug or placebo", RCT)
    library.add("2", "Drug or placebo")
    library.records["2"]["abstract"] = "We randomized 300 subjects to drug or placebo."
    library.add("3", "Randomized data on the drug are lacking")
    library.add("4", "An RCT of the drug", year=2010)

    code, out, err = shell("search", "drug", "--type", "rct", "--since", "2015", "--fields", "pmid,type")
    assert code == 0 and out[1:] == ["1\trct"]
    # Neither a title about missing trials nor a trial outside the years is counted.
    assert "1 more read as rct by title or abstract but are not tagged so by PubMed: 2 (--untagged" in err[0]
    assert "1 of 1 records" in err[1] and len(err) == 2

    code, out, err = shell("search", "drug", "--type", "rct", "--untagged", "--since", "2015", "--fields", "pmid,type")
    assert code == 0 and out[1:] == ["1\trct", "2\trct?"]
    assert "2 of 2 records | 1 of them untagged" in err[0] and len(err) == 1

    # What such a paper says of itself stands beside it, as in the type column of fetch.
    library.add("5", "Drug and sleep")
    library.records["5"]["abstract"] = "This substudy had 90 people. We randomized 300 subjects to drug or placebo."
    asked = ("search", "drug", "--type", "rct", "--untagged", "--since", "2015", "--fields", "pmid,type")
    assert "5\trct?|secondary_analysis?" in shell(*asked)[1]
    del library.records["5"]

    library.add("9", "The root")
    for pmid in "1234":
        library.references[pmid] = ["9"]
    asked = ("citing", "9", "--type", "rct", "--since", "2015", "--fields", "pmid,type")
    assert "1 more read as rct" in shell(*asked)[2][0]
    out = shell(*asked, "--untagged")[1]
    assert sorted(out[1:]) == ["1\trct\t9", "2\trct?\t9"]
    assert shell("search", "drug", "--untagged")[0] == 2


def test_records_with_another_tag_that_state_the_type_are_counted(library: Library, shell: Any) -> None:
    library.add("1", "Berberine: a systematic review and meta-analysis", "Systematic Review")
    library.add("2", "Comment on: Tea: a meta-analysis", "Comment")
    library.add("3", "A nonrandomised trial of tea")
    library.add("8", "A meta-analysis", "Meta-Analysis")
    library.add("9", "The root")
    for pmid in "1238":
        library.references[pmid] = ["9"]
    fields = ("--fields", "pmid,type")
    for command in (("search", "tea"), ("citing", "9"), ("expand", "--included", "9", "--all")):
        assert "1 more read as meta by title or abstract" in "\n".join(shell(*command, "--type", "meta")[2])
        # The type cell says what was asked for, also where PubMed typed the record otherwise.
        rows = shell(*command, "--type", "meta", "--untagged", *fields)[1]
        assert {row.split("\t")[0]: row.split("\t")[1] for row in rows[1:]} == {
            "1": "systematic_review_meta_analysis?",
            "8": "meta_analysis",
        }
        # Without a column that needs the record, no type is counted.
        out = shell(*command, "--type", "meta", "--untagged", "--fields", "pmid", "-o", "found.tsv")[1]
        assert not any(line.startswith("type") for line in out)
    library.add("7", "A trial", "Clinical Trial")
    assert "3\tnon_randomized_trial?" in shell("search", "tea", "--type", "trial", "--untagged", *fields)[1]


def test_too_many_untagged_records_are_unknown_not_none(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pubmed_search.presentation.cli.search.MAX_READ", 1)
    for pmid in "123":
        library.add(pmid, "A randomized trial of the drug", *([RCT] if pmid == "1" else []))
    code, _, err = shell("search", "drug", "--type", "rct")
    assert code == 0
    assert "2 records use words of rct but are not tagged so" in err[0] and "is unknown" in err[0]


def test_a_long_query_is_not_repeated_but_every_missing_term_is_named(library: Library, shell: Any) -> None:
    query = " OR ".join(f"term{number}[tiab]" for number in range(60))
    library.hits = {query: ["1"]}
    library.add("1", "term1")
    library.diagnostics[query] = {
        "translation_set": [{"from": "a", "to": "b"}],
        "provider_errors": {"phrases_not_found": [f"gone{number}" for number in range(9)]},
    }
    code, _, err = shell("search", query)
    assert code == 0 and len(err) == 2 and all(len(line) < 700 for line in err)
    assert "did not find 9 terms" in err[0] and "gone0" in err[0] and "gone8" in err[0]
    assert query not in err[1] and "pubmed-search count" in err[1]
    err = shell("search", query, "--type", "rct")[2]
    assert "characters)" in err[-1] and query not in err[-1]
    assert f"read({query})" in shell("count", query)[1][1]


def test_an_opening_not_runs_as_written_and_the_line_says_what_ran(library: Library, shell: Any, tmp_path: Any) -> None:
    library.add("1", "Paper")
    (tmp_path / "not.txt").write_text(
        "drug: drug[ti]\nnorev: NOT review[pt]\nall: #drug AND #norev\n", encoding="utf-8"
    )
    code, out, err = shell("count", "--file", str(tmp_path / "not.txt"))
    assert code == 0
    assert [line.split("\t")[3] for line in out[1:]] == [
        "drug[ti]",
        "all[sb] NOT review[pt]",
        "(drug[ti]) AND (all[sb] NOT review[pt])",
    ]
    assert any("line norev was run as: all[sb] NOT review[pt]" in line for line in err)
    shell("search", "drug[ti] AND (NOT review[pt])")
    assert "drug[ti] AND (all[sb] NOT review[pt])" in library.queries
    for command in ("count", "search"):
        code, out, err = shell(command, "drug[ti] AND (OR review[pt])")
        assert (code, out) == (2, []) and "after an opening bracket" in err[-1]


def test_a_cut_through_equal_citations_is_named(library: Library, shell: Any) -> None:
    for pmid, cited in (("1", 9), ("2", 5), ("3", 5), ("4", 5), ("5", 1)):
        library.add(pmid, "Paper", cited=cited, cites=["8"])
    library.add("8", "The root", cited=5)
    ordered = ("--sort", "citations", "--fields", "pmid")
    err = shell("search", "topic", *ordered, "-n", "2")[2]
    assert "3 more with 5 citations, as many as the last one written" in err[0]
    assert "2 more with 5 citations" in shell("citing", "8", *ordered, "-n", "2")[2][0]
    assert len(shell("search", "topic", *ordered, "-n", "1")[2]) == 1


def test_an_order_with_unknown_counts_is_incomplete_even_when_the_listed_counts_are_known(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for pmid in range(1, 251):
        library.add(str(pmid), "Paper", cited=1000 - pmid, cites=["900"])
    library.add("900", "The root", cited=0)
    answered = library.get_citation_metrics

    async def last_batch_fails(pmids: list[str], fields: list[str] | None = None) -> dict[str, dict[str, Any]]:
        if "250" in pmids:
            raise ServiceUnavailableError("down", service="NIH iCite")
        return await answered(pmids, fields)

    monkeypatch.setattr(library, "get_citation_metrics", last_batch_fails)
    for command in (("search", "topic"), ("citing", "900")):
        code, out, err = shell(*command, "--sort", "citations", "-n", "1", "--fields", "pmid,citations")
        assert code == 3, command
        assert "the order is not by citations" in err[0] and "INCOMPLETE" in err[-1], command


def test_a_notice_is_cited_also_when_it_has_no_pmid(library: Library, shell: Any) -> None:
    library.add("1", "A trial")
    library.records["1"]["comments_corrections"] = [
        {"ref_type": "ErratumIn", "ref_source": "J Test. 2016 Feb;74(2):394"},
        {"ref_type": "ExpressionOfConcernIn", "ref_source": "J Test. 2025 Nov 07;104(45):e4", "pmid": "9"},
    ]
    row = shell("fetch", "1", "--fields", "notice_pmid,notices")[1][1].split("\t")
    assert row[0] == "9"
    assert "expression_of_concern: J Test. 2025 Nov 07;104(45):e4 (PMID 9)" in row[1].split("|")
    assert "corrected: J Test. 2016 Feb;74(2):394 (no PMID)" in row[1].split("|")


def test_a_field_name_may_be_singular_or_plural(library: Library, shell: Any) -> None:
    library.add("1", "A trial", RCT)
    assert shell("fetch", "1", "--fields", "pmid,types,author")[1][0] == "pmid\ttype\tauthors"
    assert shell("fetch", "1", "--fields", "colour")[0] == 2


def test_the_type_counts_come_with_pubmeds_tags_and_only_when_types_are_written(
    library: Library, shell: Any, tmp_path: Path
) -> None:
    library.add("1", "A trial", RCT, "Multicenter Study")
    library.add("2", "A pooled analysis", "Meta-Analysis", "Systematic Review", cited=None)
    out, err = shell("fetch", "1", "2", "-o", str(tmp_path / "a.tsv"))[1:]
    # Review: what review[pt] counts, which finds a systematic review too.
    assert f"PubMed [pt] count\t{RCT} 1 | Systematic Review 1 | Meta-Analysis 1 | Review 1" in out
    assert "1 without an iCite citation count (empty cell)" in err[-1]
    out = shell("fetch", "1", "2", "--fields", "pmid,title", "-o", str(tmp_path / "b.tsv"))[1]
    assert not [line for line in out if line.startswith(("type", "PubMed"))]


def test_linked_records_can_be_matched_with_a_query_and_name_their_source(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for pmid in ("2", "3", "4"):
        library.add(pmid, f"Paper {pmid}")

    async def linked(pmid: str, relation: str) -> LinkedPmids:
        return LinkedPmids(("4", "3", "2"), sources={"4": ("icite",), "3": ("pubmed", "icite"), "2": ("icite",)})

    monkeypatch.setattr(library, "get_linked_pmids", linked)
    library.add("1", "The seed")
    _, out, err = shell("citing", "1", "--all", "--fields", "pmid,listed_by")
    assert out[1:] == ["4\ticite\t1", "3\tpubmed|icite\t1", "2\ticite\t1"]
    assert "2 listed by NIH iCite only" in err[-1]
    # Only PubMed has similar articles, so nobody failed to confirm these.
    assert "listed by" not in shell("similar", "1")[2][-1]

    library.hits["delirium"] = ["2", "3"]
    _, out, err = shell("citing", "1", "--match", "delirium[mesh]", "--fields", "pmid")
    assert [line.split("\t")[0] for line in out[1:]] == ["3", "2"] and "3 before the filters" in err[-1]
    assert shell("citing", "1", "--all", "-n", "1")[0] == 2
    # An unset variable in a script gives an empty query; all records came back as if they matched it.
    for empty in ("", "   "):
        code, out, err = shell("citing", "1", "--match", empty, "--fields", "pmid")
        assert (code, out) == (2, []) and "the query is empty" in err[-1]


def test_the_lists_of_many_articles_are_read_together_and_filtered_once(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.add("900", "Cited by all", RCT)
    library.add("901", "A review", "Review")
    papers = [str(pmid) for pmid in range(1, 251)]
    for pmid in papers:
        library.add(pmid, "Paper", cites=["900", "901"])
    asked: list[int] = []
    read = library.get_linked_lists

    async def lists(pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        asked.append(len(pmids))
        if "150" in pmids:
            raise ServiceUnavailableError("down", service="PubMed")
        return await read(pmids, relation)

    monkeypatch.setattr(library, "get_linked_lists", lists)
    code, out, err = shell("refs", *papers, "--type", "rct", "--fields", "pmid", "--format", "jsonl")
    # Two requests of three were answered; the third is repeated once and then named.
    assert sorted(asked) == [50, 100, 100, 100] and code == 3
    (row,) = map(json.loads, out)
    assert row["pmid"] == "900" and row["cited_by"] == [*papers[:100], *papers[200:]]
    assert "the articles cited by 100 of 250 could not be read" in err[0]
    assert len(library.queries) == 2 and "1 of 1 records" in err[-1] and "2 before the filters" in err[-1]


def test_citations_of_a_book_are_said_to_be_partial(library: Library, shell: Any) -> None:
    library.add("1", "A chapter")
    library.records["1"] |= {"book_accession": "NBK1", "journal": "StatPearls"}
    library.add("2", "Paper")
    err = shell("citing", "1", "2")[2]
    assert "list no articles citing 2 of them: 1, 2" in err[0] and err[1].startswith("pubmed-search: 1: a book or")
    # The few that are listed do not make the list complete.
    library.add("3", "Paper", cites=["1"])
    code, out, err = shell("citing", "1", "--fields", "pmid")
    assert (code, out[1:]) == (0, ["3\t1"])
    assert "a book or chapter, whose citations are recorded only in part" in err[0] and "1 of 1 records" in err[1]
    assert len(shell("citing", "2", "3", "--fields", "pmid")[2]) == 2


def test_a_record_that_only_the_doi_of_a_reference_names_is_said_to_be_left_out(
    library: Library, shell: Any, monkeypatch: Any
) -> None:
    library.add("1", "Paper", cites=["10"])
    library.add("2", "Paper", cites=["10"])
    library.add("10", "In both lists")
    misnamed = library.misnamed = {"2": {"3416162": "10.1136/bmj.297.6644.319"}}

    async def lists(pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        return {pmid: LinkedPmids(("10",), misnamed=misnamed.get(pmid, {})) for pmid in pmids}

    monkeypatch.setattr(library, "get_linked_lists", lists)
    code, out, err = shell("refs", "1", "2", "--fields", "pmid")
    assert (code, out[1:]) == (0, ["10\t1|2"])
    assert err[0].startswith("pubmed-search: not counted as references: the citation has the DOI of the PubMed")
    assert err[0].endswith("(1): 2 -> 3416162 (10.1136/bmj.297.6644.319)")
    assert len(shell("refs", "1", "--fields", "pmid")[2]) == 1

    # The same is said where the lists are counted together; of the pairs within the set only when it is one.
    assert err[0] in shell("shared", "1", "2")[2]
    assert err[0] not in shell("shared", "1", "2", "--edges")[2]
    library.add("3416162", "Intersalt")
    assert err[0] in shell("shared", "1", "2", "3416162", "--edges")[2]


def test_references_only_elink_has_are_named_and_marked(library: Library, shell: Any, monkeypatch: Any) -> None:
    library.add("1", "Paper", cites=["10", "11", "2"])
    library.add("2", "Paper", cites=["10", "11"])
    library.add("10", "In the record")
    library.add("11", "In the record of paper 2 only")
    doubted = {"1": {"10": "pubmed", "11": "elink", "2": "elink"}, "2": {"10": "pubmed", "11": "pubmed"}}

    async def lists(pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        return {
            pmid: LinkedPmids(tuple(doubted[pmid]), sources={item: (name,) for item, name in doubted[pmid].items()})
            for pmid in pmids
        }

    async def links(pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        return {pmid: doubted[pmid] for pmid in pmids}

    monkeypatch.setattr(library, "get_linked_lists", lists)
    monkeypatch.setattr(library, "get_pubmed_links", links)
    for row in library.references.values():
        row.clear()
    _, out, err = shell("refs", "1", "2", "--fields", "pmid,listed_by")
    assert out[1:] == ["10\tpubmed\t1|2", "11\tpubmed|elink\t1|2", "2\telink\t1"]
    assert err[0].endswith("and often a wrong match (2): 1 -> 11, 2")
    # The other way round the record of the citing paper decides, and that paper is still named first.
    doubted["10"] = {"3": "pubmed", "2": "pubmed", "1": "pubmed"}
    library.wrong = {("1", "10"), ("3", "10")}
    library.add("3", "Paper")
    asked = ("citing", "10", "--fields", "pmid,listed_by")
    code, out, err = shell(*asked)
    assert (code, out[1:]) == (0, ["3\telink\t10", "2\tpubmed\t10", "1\telink\t10"])
    assert err[0].endswith("(2): 3 -> 10; 1 -> 10")
    # Only the records of the rows that are written are read.
    library.looked_up.clear()
    assert shell(*asked, "-n", "1")[2][0].endswith("(1): 3 -> 10") and library.looked_up == ["3"]
    library.broken = {"records"}
    code, out, err = shell(*asked, "-n", "1")
    assert (code, out[1:]) == (3, ["3\tpubmed\t10"]) and "is unknown: 3" in err[0]
    library.broken = set()
    library.hits["kept"] = ["10"]
    assert "ELink" not in shell("refs", "1", "2", "--match", "kept", "--fields", "pmid")[2][0]

    err = shell("shared", "1", "2")[2]
    assert any(line.endswith("(1): 1 -> 11") for line in err)
    _, out, err = shell("shared", "1", "2", "--edges")
    assert out == ["citing\tcited\tlisted_by", "1\t2\telink"] and any(line.endswith("(1): 1 -> 2") for line in err)


def test_a_citation_of_a_record_newer_than_the_citing_paper_is_named(library: Library, shell: Any) -> None:
    # Dates as PubMed has them: a review of 2018 whose version of 2010 was cited in 2015.
    library.add("29388197", "Vaccines for preventing influenza in the elderly", year=2018)
    library.add("25772675", "An economic model of vaccination", year=2015, cites=["29388197", "26000000", "26000001"])
    library.add("30000000", "A trial of vaccines", year=2019, cites=["29388197"])
    # A paper that PubMed added seven years late.
    library.add("32362957", "Severe viral infection", year=2013, cites=["29388197"])
    # Cited while in press, and printed three years later but online the next year.
    library.add("26000000", "A companion trial of vaccines", year=2016)
    library.add("26000001", "A trial online first", year=2018)
    library.records["26000001"]["epub_date"] = "2016-02-01"
    note = "over a year newer than the citing paper"
    named = ": 25772675 -> 29388197"

    code, out, err = shell("citing", "29388197", "--fields", "pmid,year")
    assert (code, len(out)) == (0, 4) and [line for line in err if note in line] == [err[0]]
    assert err[0].endswith("(2): 32362957 -> 29388197; 25772675 -> 29388197")
    assert not any(note in line for line in shell("citing", "29388197", "--since", "2019")[2])
    assert any(line.endswith(named) for line in shell("refs", "25772675")[2])
    assert any(line.endswith(named) for line in shell("shared", "25772675", "30000000")[2])
    # Without a record that is read anyway, those are read whose PMIDs can tell: the paper added late has a higher one.
    library.unread = {"32362957"}
    err = shell("citing", "29388197", "--fields", "pmid")[2]
    assert any(line.endswith("(1)" + named) for line in err) and not any("not checked" in line for line in err)
    library.unread = set()
    every = ("29388197", "25772675", "26000000", "26000001")
    assert any(line.endswith(named) for line in shell("shared", *every, "--edges")[2])
    assert any(note in line for line in shell("expand", "--included", "29388197", "--no-similar")[2])

    # The record of a book has the date of its last revision, and what cannot be read is not judged.
    library.records["29388197"]["book_accession"] = "NBK1"
    assert not any(note in line for line in shell("citing", "29388197")[2])
    del library.records["29388197"]["book_accession"]
    library.unread = {"25772675"}
    err = shell("shared", *every, "--edges")[2]
    assert any("was not checked for them: 25772675" in line for line in err)


def test_many_retracted_records_are_counted_when_the_column_marks_them(library: Library, shell: Any) -> None:
    pmids = [str(pmid) for pmid in range(1, 9)]
    for pmid in pmids:
        library.add(pmid, "Paper", "Retracted Publication")
    library.add("10", "The review", cites=pmids)
    out = shell("refs", "10", "-o", "found.tsv")[1]
    assert [line for line in out if "retracted" in line] == ["integrity\tretracted 8 (marked in column integrity)"]
    out = shell("refs", "10", "--fields", "pmid,title", "-o", "without.tsv")[1]
    assert len([line for line in out if line.startswith("retracted\t")]) == 8
    # The file lacks the marks: each is named.
    out = shell("refs", "10", "-o", "found.tsv", "--fields", "pmid,title")[1]
    assert len([line for line in out if line.startswith("retracted\t")]) == 8


def test_only_matching_records_are_counted_as_untagged(library: Library, shell: Any) -> None:
    library.add("9", "The root")
    library.add("1", "A trial of smell training", RCT)
    for pmid in "234":
        library.add(pmid, "A randomized trial of the drug")
    for pmid in "1234":
        library.references[pmid] = ["9"]
    library.hits["smell"] = ["1", "3"]
    asked = ("citing", "9", "--type", "rct", "--match", "smell", "--fields", "pmid")
    _, out, err = shell(*asked)
    assert out[1:] == ["1\t9"] and "1 more read as rct" in err[0] and "PubMed: 3 (--untagged" in err[0]
    assert sorted(shell(*asked, "--untagged")[1][1:]) == ["1\t9", "3\t9"]


def test_the_more_papers_are_given_the_more_untagged_records_are_read(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pubmed_search.application.citation_network.listing.MAX_READ", 1)
    library.add("8", "One root")
    library.add("9", "Another root")
    for pmid in "23":
        library.add(pmid, "A randomized trial of the drug", cites=["8", "9"])
    assert "2 more read as rct" in shell("citing", "8", "9", "--type", "rct")[2][0]
    assert (
        "more than 1): how many are of that type is unknown (--untagged reads them)"
        in (shell("citing", "8", "--type", "rct")[2][0])
    )


def test_a_registry_number_that_is_nowhere_is_not_explained_as_words(library: Library, shell: Any) -> None:
    """PubMed: 0 hits, translation ``NCT99999999``, "No items found."."""
    library.hits["NCT99999999"] = []
    said = {"quoted_phrases_not_found": ["NCT99999999"], "output_messages": ["No items found."]}
    library.diagnostics["NCT99999999"] = {"query_translation": "NCT99999999", "provider_warnings": said}
    err = " ".join(shell("search", "NCT99999999")[2])
    assert "PubMed did not find term NCT99999999" in err
    assert "separately" not in err and "mention" not in err


def test_an_unindexed_phrase_without_a_tag_was_not_searched_as_one(library: Library, shell: Any) -> None:
    library.add("1", "A trial")
    said = {"quoted_phrases_not_found": ['"fell in both"']}
    ran = "fell[All Fields] AND both[All Fields]"
    library.diagnostics['"fell in both"'] = {"provider_warnings": said, "query_translation": ran}
    assert "searched the words separately" in shell("search", '"fell in both"')[2][0]
    tagged = {"quoted_phrases_not_found": ['"fell in both"[tiab]']}
    library.diagnostics['"fell in both"[tiab]'] = {"provider_warnings": tagged}
    assert "matched nothing" in shell("search", '"fell in both"[tiab]')[2][0]


def test_registry_numbers_are_a_column(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    library.add("2", "Paper")
    library.records["1"]["accession_numbers"] = ["NCT00000001", "GSE1"]
    library.records["2"]["accession_numbers"] = []
    assert shell("fetch", "1", "2", "--fields", "pmid,registry")[1][1:] == ["1\tNCT00000001|GSE1", "2\t"]


def test_the_relation_columns_are_never_dropped(library: Library, shell: Any) -> None:
    library.add("1", "Paper", cites=["3"])
    library.add("2", "Paper", cites=["1", "3"])
    library.add("3", "The root")
    for command, columns in (
        (("citing", "1"), "cites"),
        (("refs", "1"), "cited_by"),
        (("similar", "1"), "similar_to"),
        (("shared", "1", "2"), "cited_in_set cited_by co_published versions merged_on near_identical"),
        (("expand", "--included", "1", "--screened", "2"), "score links cites cited_by similar_to linked_to"),
    ):
        _, out, _ = shell(*command, "--fields", "pmid,title")
        assert out[0].split("\t") == ["pmid", "title", *columns.split()], command
        shown = shell(command[0], "--help")[1]
        assert all(name in " ".join(shown) for name in columns.split()), command


def test_a_record_without_a_type_is_named_as_the_file_shows_it(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    assert shell("fetch", "1", "--fields", "type")[1][1] == ""
    out = shell("fetch", "1", "-o", "found.tsv")[1]
    assert "type\tno type (empty cell) 1" in out


def test_dropped_terms_are_reported(library: Library, shell: Any) -> None:
    library.diagnostics["the xyz"] = {
        "provider_errors": {"phrases_not_found": ["xyz"]},
        "provider_warnings": {"phrases_ignored": ["the"]},
    }
    code, _, err = shell("search", "the xyz")
    assert code == 0
    assert "'xyz'" in err[0] and "'the'" in err[1] and len(err) == 3


def test_a_set_above_the_esearch_window_is_read_whole(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(complete_set, "WINDOW", 10)
    library.window = 10
    pmids = [str(number) for number in (*range(1, 40), 30_000_000, 41_000_000)]
    for pmid in pmids:
        library.add(pmid, "Paper")

    code, out, err = shell("search", "topic", "--all", "--fields", "pmid")
    assert code == 0
    assert out[1:] == sorted(pmids, key=int, reverse=True)
    assert "newest PMID first" in err[0] and "41 of 41 records" in err[1]
    assert "newest PMID first" in shell("search", "topic", "--all", "--sort", "date")[2][0]

    monkeypatch.setattr(
        complete_set.complete_set,
        "__kwdefaults__",
        {"sort": "relevance", "min_year": None, "max_year": None, "maximum": 20},
    )
    code, out, err = shell("search", "topic", "--all")
    assert (code, out) == (2, [])
    assert "41 records" in err[0] and "up to 20" in err[0]


def test_ranges_that_miss_a_record_are_not_a_complete_set(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(complete_set, "WINDOW", 10)
    monkeypatch.setattr(complete_set, "_LAST_UID", 1_000)
    library.window = 10
    for number in (*range(1, 20), 2_000):
        library.add(str(number), "Paper")
    code, out, err = shell("search", "topic", "--all")
    assert (code, out) == (3, [])
    assert "19 of 20" in err[-1]


# --- incomplete results ------------------------------------------------------------------------


def test_a_failed_batch_leaves_its_pmids_and_fails_the_command(library: Library, shell: Any) -> None:
    for pmid in range(1, 1_051):
        library.add(str(pmid), "Paper")
    library.unread = {"550"}

    code, out, err = shell("search", "topic", "--all")
    assert code == 3
    assert len(out) == 1_051
    assert out[1].endswith("\tPaper") and out[550] == "550\t\t\t\t\t0\t"
    assert "PubMed did not return 500 records" in err[0]
    assert err[-1].startswith("pubmed-search: INCOMPLETE: 550 of 1050 records")


@pytest.mark.parametrize("command", [("fetch", "1"), ("citing", "1"), ("search", "topic", "--sort", "citations")])
def test_an_icite_outage_is_not_a_complete_answer(library: Library, shell: Any, command: tuple[str, ...]) -> None:
    library.add("1", "Paper")
    library.add("2", "Citing paper", cites=["1"])
    library.broken = {"iCite"}
    code, out, err = shell(*command)
    assert code == 3
    assert out[1].split("\t")[5] == ""
    assert any("iCite" in line for line in err) and "INCOMPLETE" in err[-1]


def test_a_source_that_is_down_prints_no_data(library: Library, shell: Any) -> None:
    library.broken = {"topic"}
    code, out, err = shell("search", "topic", "-o", "found.tsv")
    assert (code, out, len(err)) == (3, [], 1)
    assert "INCOMPLETE: nothing written" in err[0]
    assert not os.path.lexists("found.tsv")


def test_new_studies_are_expanded_from_the_links_pubmed_has(library: Library, shell: Any) -> None:
    library.add("1", "The root")
    library.add("2", "A new study", cites=["1"], cited=None)
    code, out, err = shell("expand", "--included", "2", "--screened", "2", "--fields", "pmid,cited_by")
    assert code == 0 and [line.split("\t")[:2] for line in out[1:]] == [["1", "1"]]
    assert "lists no references for 1 of the included records (2)" in err[0] and "no source" not in " ".join(err)


def test_the_year_filter_of_expand_says_what_it_left_out(library: Library, shell: Any) -> None:
    library.add("1", "The seed", cites=["2", "3", "4"])
    for pmid, year in (("2", 2010), ("3", 2020), ("4", 2021)):
        library.add(pmid, "Paper", year=year)
    code, out, err = shell("expand", "--included", "1", "--screened", "1", "--since", "2020", "-n", "1")
    assert code == 0 and len(out) == 2
    assert "1 of 2 records" in err[-1] and "1 more tied but outside --since/--until" in err[-1]


def test_expand_takes_the_filters_of_the_other_link_commands(library: Library, shell: Any) -> None:
    library.add("1", "Seed one", cites=["10", "11"])
    library.add("2", "Seed two", cites=["10", "12"])
    library.add("10", "A trial", RCT, year=2010)
    library.add("11", "A randomized controlled trial")
    library.add("12", "A review", "Review")
    for pmid in range(100, 160):
        library.add(str(pmid), "Paper", cites=["1"])
    asked = ("expand", "--included", "1", "2", "--no-similar", "--format", "jsonl", "--fields", "pmid,type")

    # The filter comes before the 50 records of a page, and says what it left out.
    code, out, err = shell(*asked, "--type", "rct")
    assert code == 0 and [json.loads(line)["pmid"] for line in out] == ["10"]
    assert err[0].startswith(
        "pubmed-search: 1 more read as rct by title or abstract but are not tagged so by PubMed: 11"
    )
    assert "1 of 1 records" in err[-1] and "62 more tied but left out by --type" in err[-1]
    rows = [json.loads(line) for line in shell(*asked, "--type", "rct", "--untagged")[1]]
    assert {row["pmid"]: row["type"] for row in rows} == {"10": "rct", "11": "rct?"}
    library.hits["wanted"] = ["10", "12"]
    out, err = shell(*asked, "--match", "wanted[ti]", "--since", "2015")[1:]
    assert [json.loads(line)["pmid"] for line in out] == ["12"]
    assert "1 more tied but outside --since/--until | 61 more tied but left out by --match" in err[-1]
    for wrong in (("--match", " "), ("--untagged",)):
        assert shell(*asked, *wrong)[0] == 2
    # A record that could not be read for its type makes the list incomplete.
    library.unread = {"11"}
    code, _, err = shell(*asked, "--type", "rct")
    assert code == 3 and "INCOMPLETE" in err[-1]
    library.unread = set()

    # A list that nobody asked to cut says how to get all of it.
    err = shell(*asked)[2]
    assert "50 of 63 records | --all writes every one, --min-links 2 those linked to two or more" in err[-1]
    assert not any(
        "--all" in shell(*asked, *options)[2][-1] for options in (("--all",), ("-n", "5"), ("--type", "rct"))
    )


def test_a_clause_of_match_that_pubmed_did_not_find_is_said(library: Library, shell: Any) -> None:
    library.add("1", "Seed")
    library.add("10", "Paper", cites=["1"])
    library.hits["misspelt"] = []
    library.diagnostics['(10[pmid]) AND ("misspelt words"[ti])'] = {
        "provider_warnings": {"quoted_phrases_not_found": ['"misspelt words"[ti]']}
    }
    for command in (("citing", "1"), ("expand", "--included", "1")):
        code, out, err = shell(*command, "--match", '"misspelt words"[ti]')
        # Without it the empty list would look like an answer.
        assert (code, len(out)) == (0, 1)
        assert any("--match:" in line and "misspelt words" in line for line in err)


def test_a_linked_pmid_without_a_record_is_said_and_is_no_failure(library: Library, shell: Any) -> None:
    library.add("1", "Seed", cites=["10", "404"])
    library.add("2", "Seed", cites=["10", "404"])
    library.add("10", "Paper")
    for command in (("refs", "1"), ("shared", "1", "2"), ("expand", "--included", "1")):
        code, out, err = shell(*command)
        assert code == 0 and len(out) == 3 and "404" in {line.split("\t")[0] for line in out}
        assert any("1 linked PMIDs have no PubMed record; their rows have only the PMID: 404" in line for line in err)
    # An identifier that was given, or a request that failed, still is one.
    assert shell("fetch", "404")[0] == shell("refs", "1", "404")[0] == 3
    library.unread = {"10"}
    assert shell("refs", "1")[0] == 3


def test_what_was_screened_is_left_out_before_the_limit(library: Library, shell: Any, tmp_path: Path) -> None:
    library.add("1", "The root")
    for pmid in range(2, 62):
        library.add(str(pmid), "A trial" if pmid % 2 else "A randomized controlled trial", cites=["1"], cited=pmid)
    library.hits["topic"] = [str(pmid) for pmid in range(2, 62)]
    (tmp_path / "read.tsv").write_text("pmid\ttitle\n2\tA\n3\tB\n61\tC\n999\tNot a hit\n", encoding="utf-8")
    asked = ("--screened", "read.tsv", "--fields", "pmid")

    def pmids(out: list[str]) -> list[str]:
        return [line.split("\t")[0] for line in out[1:]]

    code, out, err = shell("search", "topic", "-n", "2", *asked)
    assert (code, pmids(out)) == (0, ["4", "5"])
    assert "2 of 57 records | 3 already screened left out" in err[-1]
    assert pmids(shell("search", "topic", "-n", "1", "--sort", "citations", *asked)[1]) == ["60"]
    assert len(shell("search", "topic", "--all", *asked)[1]) == 58
    # A record that was read is not named again as one whose type PubMed lacks.
    err = shell("search", "topic", "--type", "rct", "--all", *asked)[2]
    assert any("29 more read as rct" in line and ": 4, 6," in line for line in err)
    (tmp_path / "lines.txt").write_text("a: topic\nb: topic\n", encoding="utf-8")
    code, out, err = shell("search", "--file", "lines.txt", "-n", "1", *asked)
    assert pmids(out) == ["4", "4"] and "6 already screened left out" in err[-1]

    code, out, err = shell("citing", "1", "-n", "1", *asked)
    assert (code, pmids(out)) == (0, ["60"]) and "3 already screened left out" in err[-1]
    # Without the closing line that number is still said, by every command.
    for command in (("search", "topic"), ("citing", "1"), ("refs", "2")):
        left_out = ("--screened", "2") if command[0] != "refs" else ("--screened", "1")
        assert "1 already screened left out" in shell(*command, *left_out, "-q")[2][-1]
    # Before the first round the file is empty; an identifier PubMed does not have is said.
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    assert "0 already screened" in shell("search", "topic", "--screened", "empty.txt")[2][-1]
    assert (
        shell("search", "topic", "--screened", "10.1000/none")[0]
        == shell("search", "--file", "lines.txt", "--screened", "10.1000/none")[0]
        == shell("citing", "1", "--screened", "10.1000/none")[0]
        == 3
    )
    code, out, err = shell("search", "--screened", "2", "3")
    assert (code, out) == (2, []) and "put the QUERY first" in err[-1]


def test_stdin_is_not_taken_for_two_inputs(library: Library, shell: Any) -> None:
    library.add("1", "The root")
    library.add("2", "Paper", cites=["1"])
    for command in (("search", "--file", "-"), ("citing", "-"), ("refs", "-"), ("expand", "--included", "-")):
        code, out, err = shell(*command, "--screened", "-", stdin="1\n")
        assert (code, out) == (2, []) and "can be read once only" in err[-1]
    assert shell("citing", "1", "--screened", "-", "--fields", "pmid", stdin="2\n")[1] == ["pmid\tcites"]


def test_screened_records_of_a_query_beyond_one_reply(library: Library, shell: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(Library, "window", 20)
    monkeypatch.setattr("pubmed_search.presentation.cli.search.WINDOW", 20)
    for pmid in range(1, 31):
        library.add(str(pmid), "Paper")
    code, out, err = shell("search", "topic", "-n", "2", "--screened", "1", "25", "--fields", "pmid")
    assert (code, out[1:]) == (0, ["2", "3"])
    assert "2 of 29 records | 1 already screened left out" in err[-1] and "among the first 20 hits only" in err[-1]
    # When the screened records could fill that reply, more of the hits are read.
    monkeypatch.setattr("pubmed_search.application.search.complete_set.WINDOW", 20)
    code, out, err = shell("search", "topic", "-n", "2", "--screened", *map(str, range(1, 21)), "--fields", "pmid")
    assert (code, out[1:]) == (0, ["30", "29"]) and "2 of 10 records | 20 already screened left out" in err[-1]


def test_a_paper_that_icite_lists_as_citing_itself_is_named(library: Library, shell: Any, monkeypatch: Any) -> None:
    library.add("1", "Paper", cites=["1", "2"], cited=2)
    library.add("2", "Paper", cites=["1"])

    async def lists(pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        return {pmid: LinkedPmids(("2" if pmid == "1" else "1",), cites_itself=pmid == "1") for pmid in pmids}

    monkeypatch.setattr(library, "get_linked_lists", lists)
    note = "1: listed by NIH iCite as citing itself: left out here, but in its count of citations"
    for command in (("citing", "1"), ("refs", "1"), ("shared", "1", "2", "--edges")):
        code, out, err = shell(*command)
        assert code == 0 and f"pubmed-search: {note}" in err
    assert out[1:] == ["1\t2\tpubmed|icite", "2\t1\tpubmed|icite"]
    assert not any("citing itself" in line for line in shell("citing", "2")[2])


def test_a_list_without_elink_is_incomplete(library: Library, shell: Any, monkeypatch: Any) -> None:
    library.add("1", "Paper", cites=["2"])
    library.add("2", "Paper")

    async def lists(pmids: Sequence[str], relation: str) -> dict[str, LinkedPmids]:
        return {pmid: LinkedPmids(("2",) if pmid == "1" else (), elink_unavailable=True) for pmid in pmids}

    monkeypatch.setattr(library, "get_linked_lists", lists)
    code, out, err = shell("refs", "1", "2", "--fields", "pmid")
    assert (code, out[1:]) == (3, ["2\t1"])
    # An empty list is not told as one: ELink might have had something.
    assert (
        len(err) == 2 and "did not answer for 2 of 2 articles" in err[0] and err[0].endswith("command again for 1, 2")
    )


def test_versions_of_a_work_are_counted_once_and_named_unless_asked_by_pmid(library: Library, shell: Any) -> None:
    for pmid, journal in (("10", "Br J Anaesth"), ("11", "Anesthesiology")):
        library.add(pmid, "Recommendations for the nomenclature of cognitive change after anaesthesia", year=2018)
        library.records[pmid] |= {"journal_abbrev": journal, "authors": ["Evered, Lisbeth"]}
    library.add("20", "Paper 20", cites=["10"])
    library.add("21", "Paper 21", cites=["11"])
    _, out, err = shell("shared", "20", "21", "--min", "2", "--fields", "pmid")
    assert len(out) == 2 and {*out[1].split("\t")} >= {"2", "20|21"}
    assert any("counted over several PMIDs" in line for line in err)
    assert len(shell("shared", "20", "21", "--min", "2", "--fields", "pmid", "--by-pmid")[1]) == 1


def test_a_merged_work_shows_the_version_most_papers_cite_and_who_cites_which(library: Library, shell: Any) -> None:
    title = "Management of hyperglycemia in type 2 diabetes: a consensus report"
    for pmid, journal, year in (
        ("10", "Diabetologia", 2020),
        ("11", "Diabetes Care", 2020),
        ("12", "Diabetes Care", 2018),
    ):
        library.add(pmid, title, year=year, cited=9 if pmid == "11" else 1)
        library.records[pmid] |= {"journal_abbrev": journal, "authors": ["Buse, John B", "Wexler, Deborah J"]}
    library.add("20", "Paper 20", cites=["10", "12"])
    library.add("21", "Paper 21", cites=["11", "12"])
    fields = ("--fields", "pmid", "--format", "jsonl")
    code, out, err = shell("shared", "20", "21", *fields)
    row = next(row for row in map(json.loads, out) if row["pmid"] != "12")
    # Cited equally often within the set: the lowest PMID, whatever the rest of the world cites.
    assert (row["pmid"], row["co_published"]) == ("10", ["11"])
    assert row["versions"] == ["10 Diabetologia <- 20", "11 Diabetes Care <- 21"]
    assert row["merged_on"] == "title, year 2020, authors Buse, Wexler"
    assert row["near_identical"] == ["12: year 2020 and 2018"]
    # Editions of different years are named, but not as versions of one work.
    assert any("2 have nearly the same title" in line for line in err)
    assert not any("--merge" in line for line in err)

    library.add("22", "Paper 22", cites=["11"])
    row = next(row for row in map(json.loads, shell("shared", "20", "21", "22", *fields)[1]) if row["pmid"] != "12")
    assert (row["pmid"], row["co_published"], row["cited_in_set"]) == ("11", ["10"], 3)


def test_look_alikes_that_only_together_reach_the_minimum_are_named(library: Library, shell: Any) -> None:
    title = "Cognitive outcomes after general and regional {} in older surgical patients: {}a cohort study"
    library.add("10", title.format("anesthesia", ""), year=2018)
    library.add("11", title.format("anesthesia", "results of "), year=2018)
    library.add("12", title.format("anesthesia", "part 2 of "), year=2018)
    for pmid, journal in (("10", "Anesthesiology"), ("11", "Br J Anaesth"), ("12", "BMJ")):
        library.records[pmid] |= {"journal_abbrev": journal, "authors": ["Lee, A"]}
    for paper, cited in (("20", "10"), ("21", "11"), ("22", "12")):
        library.add(paper, f"Paper {paper}", cites=[cited])
    code, out, err = shell("shared", "20", "21", "22")
    assert code == 0 and len(out) == 1
    # A title with another number is another part, not a look-alike.
    assert "1 pairs that look alike are not listed" in err[0] and "--merge PMID,PMID" in err[0]
    assert err[0].endswith(": 10,11 (title differs, same leading authors)")


#: One document in two journals each: titles, years and first five authors as iCite gives them.
_PAIRS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "co_published_records.json").read_text(encoding="utf-8")
)
_NOLAN = next(record["authors"] for record in _PAIRS if record["pmid"] == "26464394")


def _cite_pairs(library: Library) -> None:
    for record in _PAIRS:
        library.add(record["pmid"], record["title"], year=record["year"])
        library.records[record["pmid"]] |= {key: record[key] for key in ("journal_abbrev", "authors")}
    pmids = [record["pmid"] for record in _PAIRS]
    library.add("20", "Paper 20", cites=pmids[::2])
    library.add("21", "Paper 21", cites=pmids[1::2])
    library.add("22", "Paper 22", cites=["18963350"])


def _shared(shell: Any, *options: str) -> tuple[dict[str, dict[str, Any]], str]:
    code, out, err = shell("shared", "20", "21", "22", "--min", "1", *options, "--fields", "pmid", "--format", "jsonl")
    assert code == 0, err
    return {row["pmid"]: row for row in map(json.loads, out)}, "\n".join(err)


def test_likely_versions_of_one_work_are_named_with_the_way_to_merge_them(library: Library, shell: Any) -> None:
    _cite_pairs(library)
    rows, err = _shared(shell)
    # "healthcare" and "health care" are one word; everything else only the reader can decide.
    assert rows["19621070"]["co_published"] == ["19622552"] and len(rows) == 7
    assert rows["18948368"]["near_identical"] == ["18963350: title differs, same leading authors"]
    assert rows["26464394"]["near_identical"] == ["26477702: title differs, same leading authors"]
    assert rows["26434495"]["near_identical"] == ["26449873: year 2015 and 2016, same leading authors"]
    assert "3 pairs" in err and "18948368,18963350 26434495,26449873 26464394,26477702" in err


def test_the_reader_can_say_which_references_are_one_work(library: Library, shell: Any) -> None:
    _cite_pairs(library)
    given = ("--merge", "18948368,18963350 26434495,26449873", "--merge", "26464394,26477702")
    rows, err = _shared(shell, *given)
    assert len(rows) == 4 and "same leading authors" not in err
    # The version that most of the papers cite stands for the work, the others are listed with who cites them.
    row = rows["18963350"]
    assert (row["cited_in_set"], row["co_published"], row["merged_on"]) == (3, ["18948368"], "--merge")
    assert row["versions"] == ["18963350 Resuscitation <- 21,22", "18948368 Circulation <- 20"]
    assert "pmid is the version most of the papers cite" in err
    assert rows["19621070"]["merged_on"].startswith("title, year 2009")


def test_references_without_an_icite_row_can_be_merged(library: Library, shell: Any) -> None:
    """Books and the newest papers are in PubMed's lists only."""
    library.add("30", "A handbook", cited=None)
    library.add("31", "A handbook, second edition", cited=None)
    library.add("20", "Paper 20", cites=["30"])
    library.add("21", "Paper 21", cites=["31"])
    library.add("22", "Paper 22", cites=["30"])
    for fields in ((), ("--fields", "+citations")):
        code, out, err = shell("shared", "20", "21", "22", "--merge", "30,31", "--format", "jsonl", *fields)
        assert code == 0, err
        row = json.loads(out[0])
        assert (row["pmid"], row["cited_in_set"], row["co_published"]) == ("30", 3, ["31"])
        assert row.get("citations") is None


def test_a_named_pair_keeps_the_versions_each_of_them_has(library: Library, shell: Any) -> None:
    """19621070 and 19622552 are merged without a word; the reader adds a third one to either of them."""
    _cite_pairs(library)
    before, _ = _shared(shell)
    assert before["19621070"]["co_published"] == ["19622552"]
    for one in ("19621070", "19622552"):
        rows, _ = _shared(shell, "--merge", f"{one},18963350")
        merged = rows["18963350"]
        assert merged["co_published"] == ["19621070", "19622552"] and merged["cited_in_set"] == 3
        assert len(rows) == len(before) - 1


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (("--merge", "18948368"), "give two or more PMIDs"),
        (("--merge", "18948368,PMC1"), "give two or more PMIDs"),
        (("--merge", "18948368,7"), "no paper of the set cites 7"),
        (("--merge", "18948368,18963350", "--by-pmid"), "--by-pmid, not both"),
        (("--merge", "18948368,18963350", "--edges"), "--edges, not both"),
        (("--edges", "--fields", "citing", "-n", "1", "--min", "2"), "leave out --fields and --min and -n"),
    ],
)
def test_a_merge_that_cannot_be_done_is_refused(
    library: Library, shell: Any, options: tuple[str, ...], message: str
) -> None:
    _cite_pairs(library)
    code, out, err = shell("shared", "20", "21", *options)
    assert (code, out) == (2, []) and message in err[-1]


def test_versions_of_a_cochrane_review_are_named_whatever_their_titles(library: Library, shell: Any) -> None:
    versions = {
        "24402784": (2014, "Antidepressants for smoking cessation.", "CD000031.pub4"),
        "32319681": (2020, "Antidepressants for smoking cessation.", "CD000031.pub5"),
        "36000000": (2023, "Bupropion and other antidepressants for people who smoke", "CD000031.pub6"),
        "31000000": (2014, "Antidepressants for smoking cessation.", "CD009999"),
        "33000000": (2015, "Exercise therapy for adults with chronic low back pain", "CD007777.pub1"),
        "34000000": (2016, "Exercise therapy for adults with chronic low back pain", "CD007777.pub2"),
    }
    for pmid, (year, title, number) in versions.items():
        library.add(pmid, title, year=year)
        library.records[pmid] |= {"doi": f"10.1002/14651858.{number}", "journal_abbrev": "Cochrane Database Syst Rev"}
    library.add("20", "Paper 20", cites=["24402784"])
    library.add("21", "Paper 21", cites=["32319681", "31000000"])
    library.add("22", "Paper 22", cites=["36000000", "33000000", "34000000"])

    code, out, err = shell("shared", "20", "21")
    assert (code, len(out)) == (0, 1)
    assert err[0].endswith(
        "counts one that is the same work once: 24402784,32319681 (version of Cochrane review CD000031)"
    )
    rows, said = _shared(shell)
    assert {pmid: row["near_identical"] for pmid, row in rows.items()} == {
        "24402784": [f"{pmid}: version of Cochrane review CD000031" for pmid in ("32319681", "36000000")],
        "32319681": [f"{pmid}: version of Cochrane review CD000031" for pmid in ("24402784", "36000000")],
        "36000000": [f"{pmid}: version of Cochrane review CD000031" for pmid in ("24402784", "32319681")],
        "31000000": None,
        # Also when the titles are alike, and "same journal" would tell them apart.
        "33000000": ["34000000: version of Cochrane review CD007777"],
        "34000000": ["33000000: version of Cochrane review CD007777"],
    }
    assert "24402784,32319681 24402784,36000000 32319681,36000000" in said
    rows, said = _shared(shell, "--merge", "24402784,32319681,36000000")
    assert rows["24402784"]["cited_in_set"] == 3 and "24402784,32319681" not in said


def test_editions_parts_and_other_groups_are_no_likely_versions(library: Library, shell: Any) -> None:
    held = "Guidelines for the treatment of adults after cardiac arrest in hospital"
    records = {
        "10": (2015, "Resuscitation", _NOLAN, f"{held}."),
        "11": (2021, "Intensive Care Med", _NOLAN, f"{held}: executive summary of the whole document for clinicians."),
        "12": (2015, "BMJ", _NOLAN, f"{held}: part 2, what remains to be done in the years to come."),
        "13": (2015, "Lancet", ["Lee, Ann", "Doe, Jane"], f"{held}: a survey of what clinicians in Asia know of them."),
    }
    for pmid, (year, journal, authors, title) in records.items():
        library.add(pmid, title, year=year)
        library.records[pmid] |= {"journal_abbrev": journal, "authors": authors}
    library.add("20", "Paper 20", cites=[*records])
    library.add("21", "Paper 21", cites=[*records])
    library.add("22", "Paper 22", cites=[*records])
    rows, err = _shared(shell)
    assert len(rows) == 4 and "--merge" not in err
    assert not any(row["near_identical"] or row["co_published"] for row in rows.values())


def test_the_source_of_every_reference_list_is_named(library: Library, shell: Any, monkeypatch: Any) -> None:
    papers = [str(pmid) for pmid in range(1, 9)]
    for pmid in papers:
        library.add(pmid, "Paper", cites=["99"])
    library.add("99", "The root")

    async def none(pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        return {pmid: {} for pmid in pmids}

    monkeypatch.setattr(library, "get_pubmed_links", none)
    err = shell("shared", *papers)[2]
    assert f"8 of 8 papers come from NIH iCite only: {', '.join(papers)}" in err[0]


def test_records_linked_to_several_seeds_in_either_direction(library: Library, shell: Any, monkeypatch: Any) -> None:
    library.add("1", "Seed one", cites=["10", "11"])
    library.add("2", "Seed two", cites=["10", "1"])
    library.add("3", "Seed three")
    library.add("10", "Cited by two")
    library.add("11", "Cited by one, similar to another")
    library.add("12", "Cites two", cites=["2", "3"])
    library.add("13", "Cited by one and citing it", cites=["3"])
    library.references["3"] = ["13"]
    for pmid in range(20, 80):
        library.add(str(pmid), "Cites two", cites=["1", "2"])

    async def scores(pmids: Sequence[str], *, per_article: int = 100) -> dict[str, dict[str, int]]:
        return {pmid: {"11": 5, "14": 4} for pmid in pmids}

    monkeypatch.setattr(library, "get_similar_article_scores", scores)
    library.add("14", "Similar")
    asked = ("expand", "--included", "1", "2", "3", "--format", "jsonl", "--fields", "pmid")
    code, out, err = shell(*asked, "--min-links", "2")
    assert code == 0
    rows = {row["pmid"]: row for row in map(json.loads, out)}
    # All of them, not a page, and neither a second direction nor a similar article makes a second link.
    assert {*rows} == {"10", "12", *map(str, range(20, 80))}
    assert rows["12"]["links"] == 2 and rows["12"]["linked_to"] == ["cites:2", "cites:3"]
    assert rows["10"]["linked_to"] == ["cited_by:1", "cited_by:2"]
    assert "62 of 62 records" in err[-1] and "3 more have fewer" in err[-1]

    code, out, _ = shell(*asked, "--all", "--no-similar")
    rows = {row["pmid"]: row for row in map(json.loads, out)}
    assert len(rows) == 64 and "14" not in rows and rows["11"]["similar_to"] == 0
    assert rows["13"]["linked_to"] == ["cites:3", "cited_by:3"] and rows["13"]["links"] == 1
    assert len(shell(*asked)[1]) == 50

    # A seed that is itself linked to enough of the others is not in the list, and that is said.
    library.references["1"].append("3")
    err = shell(*asked, "--min-links", "2", "--no-similar")[2]
    assert any("1 included (1) records are linked to 2 or more" in line for line in err)
    # Screened records are told apart, and hundreds of them are not all named.
    err = shell(*asked, "--min-links", "2", "--no-similar", "--screened", *map(str, range(20, 80)))[2]
    assert any("1 included (1) and 60 screened (20, 21, 22, 23, 24, ...) records are linked" in line for line in err)
    assert shell(*asked, "--min-links", "4")[0] == 2


def test_expand_names_the_source_of_a_link_and_the_citations_among_the_included(
    library: Library, shell: Any, monkeypatch: Any
) -> None:
    library.add("1", "Seed one", cites=["2", "10"])
    library.add("2", "Seed two", cites=["10"])
    library.add("10", "In both")
    library.add("11", "In PubMed only")
    library.add("12", "In ELink only")

    async def links(pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        listed = {"10": "pubmed", "11": "pubmed", "12": "elink"} if relation == "references" else {"13": "pubmed"}
        return dict.fromkeys(pmids, listed)

    library.add("13", "Said to cite both")
    library.wrong = {("13", "1"), ("13", "2")}
    monkeypatch.setattr(library, "get_pubmed_links", links)
    asked = ("expand", "--included", "1", "2", "--format", "jsonl", "--fields", "pmid,listed_by")
    _, out, err = shell(*asked)
    assert {row["pmid"]: row["listed_by"] for row in map(json.loads, out)} == {
        "10": ["pubmed", "icite"],
        "11": ["pubmed"],
        "12": ["elink"],
        "13": ["elink"],
    }
    assert "listed only by NCBI's ELink" in err[0] and err[0].endswith("(4): 13 -> 1, 2; 1 -> 12; 2 -> 12")
    assert "to 2 included records, which are not listed | 1 citations among the included" in err[-1]


def test_a_wrong_link_back_to_a_reference_is_told_from_the_right_one(
    library: Library, shell: Any, monkeypatch: Any
) -> None:
    """The seed cites 10 in every source; that says nothing about ELink's claim that 10 cites the seed."""
    library.add("1", "Seed", cites=["10"])
    library.add("10", "Cited by the seed")

    async def links(pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        return {pmid: {"10": "pubmed"} for pmid in pmids}

    monkeypatch.setattr(library, "get_pubmed_links", links)
    asked = ("expand", "--included", "1", "--format", "jsonl", "--fields", "pmid,listed_by")
    assert "ELink" not in "\n".join(shell(*asked)[2])
    library.wrong = {("10", "1")}
    _, out, err = shell(*asked)
    assert err[0].endswith("(1): 10 -> 1")
    assert json.loads(out[0])["listed_by"] == ["pubmed", "elink", "icite"]


def test_a_link_only_pubmed_has_is_followed(library: Library, shell: Any, monkeypatch: Any) -> None:
    library.add("1", "The seed", cites=["2"])
    library.add("2", "In both")
    library.add("3", "In PubMed only")

    async def links(pmids: Sequence[str], relation: str) -> dict[str, dict[str, str]]:
        return {pmid: {"3": "pubmed"} if relation == "references" else {} for pmid in pmids}

    monkeypatch.setattr(library, "get_pubmed_links", links)
    out = shell("expand", "--included", "1", "--fields", "pmid")[1]
    assert {line.split("\t")[0] for line in out[1:]} == {"2", "3"}


def test_papers_without_a_reference_list_share_one_line(library: Library, shell: Any) -> None:
    for pmid in range(1, 11):
        library.add(str(pmid), "Paper", cites=["99"] if pmid < 3 else [])
    library.add("99", "The root")
    err = shell("shared", *map(str, range(1, 11)))[2]
    assert "8 of 10 papers have no reference list: 3, 4, 5, 6, 7, 8, 9, 10" in err[0] and len(err) == 2


def test_an_icite_outage_is_not_an_empty_reference_list(library: Library, shell: Any) -> None:
    library.add("1", "Paper", cites=["3"])
    library.add("2", "Paper", cites=["3"])
    library.broken = {"iCite"}
    for options in ((), ("--edges",)):
        code, out, err = shell("shared", "1", "2", *options)
        assert (code, out) == (3, []) and "INCOMPLETE" in err[-1]


def test_records_not_read_are_not_counted_as_unclassified(library: Library, shell: Any) -> None:
    for pmid in range(1, 1_051):
        library.add(str(pmid), "A review", "Review")
    library.unread = {"550"}
    out = shell("search", "topic", "--all", "-o", "found.tsv")[1]
    assert "type\treview 550 | not read 500" in out


def test_untagged_records_that_could_not_be_looked_for(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    library.add("2", "A randomized controlled trial", RCT, cites=["1"])
    library.add("3", "Another randomized controlled trial", cites=["1"])
    library.unread = {"3"}
    code, _, err = shell("search", "topic", "--type", "rct", "--fields", "pmid")
    assert code == 3 and any("1 records use words of rct" in line and "unknown" in line for line in err)


# --- identifiers and chaining ------------------------------------------------------------------


def test_identifiers_come_from_arguments_stdin_and_files(library: Library, shell: Any, tmp_path: Path) -> None:
    for pmid in ("1", "2", "3"):
        library.add(pmid, f"Paper {pmid}")
    library.records["3"]["doi"] = "10.1000/abc"
    (tmp_path / "mine.csv").write_text('title,pmid\n"One, two",2\n', encoding="utf-8")

    def pmids(*argv: str, stdin: str = "") -> list[str]:
        code, out, _ = shell("fetch", *argv, "--fields", "pmid", stdin=stdin)
        assert code == 0
        return out[1:]

    listing = "\n".join(shell("search", "topic")[1])
    jsonl = "\n".join(shell("search", "topic", "--format", "jsonl")[1])
    assert pmids("-", stdin=listing) == ["1", "2", "3"]
    assert pmids("-", stdin=jsonl) == ["1", "2", "3"]
    assert pmids("-", stdin="3\n1\n3\n") == ["3", "1"]
    assert pmids("-", stdin="2\tkeep\n1\tkeep\n") == ["2", "1"]
    assert pmids("mine.csv", "PMID:1", "https://doi.org/10.1000/ABC") == ["2", "1", "3"]
    assert pmids("-", stdin="title\tdoi\nThree\t10.1000/abc\n") == ["3"]
    # A search without hits is an empty input, not an error.
    assert pmids("-", stdin=HEADER + "\n") == []


@pytest.mark.skipif(not os.path.exists("/dev/fd"), reason="needs /dev/fd")
def test_a_pipe_or_device_is_read_like_a_file(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    reader, writer = os.pipe()
    os.write(writer, b"pmid\n1\n")
    os.close(writer)
    try:
        assert shell("fetch", f"/dev/fd/{reader}", "--fields", "pmid")[:2] == (0, ["pmid", "1"])
    finally:
        os.close(reader)
    assert shell("expand", "--included", "1", "--screened", "/dev/null")[0] == 0


@pytest.mark.skipif(not os.path.exists("/dev/fd"), reason="needs /dev/fd")
def test_an_open_stream_as_output_file_is_written_not_replaced(tmp_path: Path) -> None:
    from pubmed_search.presentation.cli.output import WriteError, write_file

    log = tmp_path / "log"
    log.write_text("earlier line\n", encoding="utf-8")
    with log.open("a", encoding="utf-8") as stream:
        write_file(Path(f"/dev/fd/{stream.fileno()}"), ["pmid", "1"])
    assert log.read_text(encoding="utf-8") == "earlier line\npmid\n1\n"
    for number in ("999999999", "9" * 20):
        with pytest.raises(WriteError):
            write_file(Path(f"/dev/fd/{number}"), ["pmid"])


def test_identifiers_nobody_knows_are_named(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    code, out, err = shell("fetch", "1", "99", "10.1000/none")
    assert code == 3
    assert [line.split("\t")[0] for line in out[1:]] == ["1", "99"]
    assert "10.1000/none" in err[0] and "99" in err[1]
    assert "INCOMPLETE: 1 of 3 records" in err[2]


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (("fetch", "nonsense"), "nonsense"),
        (("fetch", "-"), "empty"),
        (("search", "(open"), "parenthes"),
        (("search", "a", "--fields", "titel"), "titel"),
        (("search", "a", "--type", "rct]"), "publication_type"),
        (("search", "a", "-n", "0"), "count"),
        (("search", "a", "--out", "no/such/dir.tsv"), "no such directory"),
        (("shared", "1"), "two papers"),
        (("fulltext", "1", "--grep", "("), "regular expression"),
        (("count",), "QUERY"),
        (("count", "#1 AND x"), "--file"),
        (("search", "#1 AND 2"), "--file"),
        (("search", "a", "--since", "2025", "--until", "2020"), "--since 2025 is after --until 2020"),
        (("expand", "--included", "1", "--screened", "1", "--since", "2025", "--until", "2020"), "is after"),
        (("fulltext", "1", "2", "--table", "1", "--format", "tsv"), "jsonl"),
        (("fulltext", "1", "--table", "1", "--section", "methods", "--format", "tsv"), "jsonl"),
        (("fulltext", "1", "--table", " , "), "such as 1,3 or S1, or all"),
        (("fulltext", "1", "--table", "1", "--section", "methods", "--format", "tsv"), "jsonl"),
        (("fulltext", "1", "--images", "--skip", "references,figures", "-o", "new"), "use it alone"),
        (("fulltext", "1", "--images", "--skip", "figures", "-o", "new"), "use it alone"),
    ],
)
def test_wrong_arguments_exit_2_with_one_message(
    library: Library, shell: Any, argv: tuple[str, ...], says: str
) -> None:
    library.add("1", "Paper")
    code, out, err = shell(*argv)
    assert (code, out) == (2, [])
    assert says in err[-1]


# --- strategy ----------------------------------------------------------------------------------


def test_a_strategy_file_shows_counts_and_missed_seeds(library: Library, shell: Any, tmp_path: Path) -> None:
    library.add("1", "One")
    library.add("2", "Two")
    library.hits = {"drug[ti]) AND (outcome[ti]": ["2"], "drug[ti]": ["1", "2"], "outcome[ti]": ["2"]}
    library.diagnostics["outcome[ti]"] = {"provider_warnings": {"quoted_phrases_not_found": ['"x y"[mh]']}}
    (tmp_path / "s.txt").write_text(
        "# notes\ndrug: drug[ti]\noutcome[ti]\nboth: (#drug) AND (#2)\n".replace("(#drug) AND (#2)", "#drug AND #2"),
        encoding="utf-8",
    )

    code, out, err = shell("count", "--file", "s.txt", "--seeds", "1,2")
    assert code == 0
    rows = [line.split("\t") for line in out]
    assert rows[0] == ["line", "count", "not_found", "seeds_found", "seeds_missed", "query", "translation"]
    assert rows[1][:6] == ["drug", "2", "", "2", "", "drug[ti]"]
    assert rows[2][:5] == ["2", "1", '"x y"[mh]', "1", "1"]
    assert rows[3][:6] == ["both", "1", "", "1", "1", "(drug[ti]) AND (outcome[ti])"]
    assert "3 of 3 queries counted" in err[-1]


def test_a_query_beside_a_file_never_replaces_a_line_of_it(library: Library, shell: Any) -> None:
    out = shell("count", "--file", "-", "propofol", "midazolam", stdin="2: ketamine\nboth: #2 AND x\n")[1]
    assert [line.split("\t")[0] for line in out[1:]] == ["2", "both", "3", "4"]
    out = shell("count", "--file", "-", "propofol", stdin="2: ketamine\n")[1]
    assert [(row.split("\t")[0], row.split("\t")[3]) for row in out[1:]] == [("2", "ketamine"), ("3", "propofol")]


def test_seeds_do_not_swallow_the_query_and_bare_numbers_are_named(library: Library, shell: Any) -> None:
    library.add("1", "One")
    code, out, err = shell("count", "--seeds", "1", "drug[ti]")
    assert code == 0 and out[1].startswith("1\t1\t\t1\t")
    assert len(err) == 1
    assert "line 1 has only numbers" in shell("count", "(1 OR 2)")[2][0]


def test_strategy_lines_that_cannot_be_resolved_or_counted(library: Library, shell: Any, tmp_path: Path) -> None:
    (tmp_path / "s.txt").write_text("a: #b OR x\nb: #a\n", encoding="utf-8")
    assert shell("count", "--file", "s.txt")[0] == 2
    assert "#gone" in shell("count", "--file", "-", stdin="a: #gone OR x")[2][0]

    library.broken = {"bad"}
    code, out, err = shell("count", "good", "bad")
    assert code == 3
    assert out[2].split("\t")[1] == "" and "INCOMPLETE: 1 of 2" in err[-1]


# --- full text ---------------------------------------------------------------------------------

JATS = """<article><front><article-meta><article-id pub-id-type="pmid">1</article-id>
<title-group><article-title>A trial</article-title></title-group><abstract><p>Short.</p></abstract></article-meta></front>
<body><sec sec-type="methods"><title>Methods</title><p>We used 5 mg. Patients were blinded.</p></sec>
<sec sec-type="results"><title>Results</title><p>{long}Delirium fell to 8.5%. Costs rose.</p>
<table-wrap id="t1"><label>Table 1</label><caption><p>Outcomes</p></caption><table>
<tr><th>Outcome</th><th>Drug</th><th>Control</th></tr><tr><td>Delirium | any</td><td>8.5%</td><td>12.1%</td></tr>
<tr><td>Death</td><td></td><td>1%</td></tr></table></table-wrap></sec>
<sec sec-type="supplementary-material"><title>Supplement</title><supplementary-material><caption>
<p>Supplementary Table 6. All input features.</p></caption></supplementary-material></sec></body>
<back><ref-list><title>References</title><ref><label>1</label><mixed-citation>Lee A. Sedation. Lancet 2020.
<pub-id pub-id-type="pmid">123</pub-id></mixed-citation></ref></ref-list></back></article>""".replace(
    "{long}", "Filler sentence. " * 5000
)


@pytest.fixture
def article(library: Library, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """PMC123 is open access; the requests the service receives are recorded."""
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient

    class EuropePMC(EuropePMCClient):
        async def get_fulltext_xml(self, pmcid: str) -> str | None:
            return JATS if pmcid in {"PMC123", "PMC124"} else None

    library.add("1", "A trial", RCT)
    library.records["1"]["pmc_id"] = "PMC123"
    monkeypatch.setattr("pubmed_search.presentation.cli.fulltext.get_europe_pmc_client", EuropePMC)
    for name in ("PUBMED_FULLTEXT_NCBI_PMC_FALLBACK", "PUBMED_FULLTEXT_PMC_HTML", "INSTITUTIONAL_DIRECT_FETCH"):
        monkeypatch.setenv(name, "false")
    requests: list[Any] = []
    retrieve = FulltextService.retrieve

    async def recorded(self: FulltextService, request: Any, **options: Any) -> Any:
        requests.append(request)
        return await retrieve(self, request, **options)

    monkeypatch.setattr(FulltextService, "retrieve", recorded)
    return requests


def test_the_whole_article_is_printed(library: Library, shell: Any, article: list[Any]) -> None:
    code, out, err = shell("fulltext", "PMC123")
    text = "\n".join(out)
    assert code == 0 and len(err) == 1
    assert out[0] == "# A trial" and "PMID 1" in out[2] and "integrity in PubMed: none_found" in out[2]
    # A search of saved texts for a notice finds only the articles that have one.
    assert not re.search("retract|correct", text, re.IGNORECASE)
    assert text.count("Filler sentence.") == 5000 and "Costs rose." in text


def test_parts_of_an_article(library: Library, shell: Any, article: list[Any]) -> None:
    toc = [line.split("\t") for line in shell("fulltext", "PMC123", "--toc")[1]]
    assert toc[0] == ["id", "section", "chars", "table_rows", "caption"]
    assert ["PMC123", "Results > Table 1", "3", "Outcomes"] in [[*row[:2], *row[3:]] for row in toc]
    assert toc[-1][1] == "References" and "123" in shell("fulltext", "PMC123", "--section", "references")[1][-1]
    assert shell("fulltext", "PMC123", "--grep", "Table 6")[1][1].startswith("PMC123\tSupplement\t")

    code, out, _ = shell("fulltext", "PMC123", "--table", "1", "--format", "tsv")
    assert (code, out) == (0, ["Outcome\tDrug\tControl", "Delirium | any\t8.5%\t12.1%", "Death\t\t1%"])

    out = shell("fulltext", "PMC123", "--grep", r"8\.5%")[1]
    assert out == [
        "id\twhere\ttext\tcolumns",
        "PMC123\tResults\tDelirium fell to 8.5%.\t",
        "PMC123\tResults > Table 1, row 2\tDelirium | any | 8.5% | 12.1%\tOutcome | Drug | Control",
    ]

    code, out, err = shell("fulltext", "PMC123", "--section", "methods", "--section", "Appendix")
    assert code == 3
    assert out == ["## Methods", "", "We used 5 mg. Patients were blinded."]
    assert "no section 'Appendix'" in err[0] and "Results" in err[0]
    assert "it has: Results > Table 1" in shell("fulltext", "PMC123", "--table", "9")[2][0]

    code, out, _ = shell("fulltext", "PMC123", "--table", "1", "--section", "methods", "--format", "jsonl")
    assert code == 0 and [json.loads(line)["section"] for line in out] == ["Methods", "Results > Table 1"]


def test_table_rows_stand_between_pipes_where_the_text_is_printed(shell: Any, article: list[Any]) -> None:
    rows = ["| Outcome | Drug | Control |", "|---|---|---|", r"| Delirium \| any | 8.5% | 12.1% |", "| Death | | 1% |"]
    text = "\n".join(shell("fulltext", "PMC123", "--table", "1")[1])
    assert text == "\n".join(("## Results > Table 1", "", "Table 1", "Outcomes", "", *rows))
    assert [line for line in shell("fulltext", "PMC123")[1] if line.startswith("|")] == rows
    # The rows that other programs read are as they were.
    article_rows = map(json.loads, shell("fulltext", "PMC123", "--format", "jsonl")[1])
    (table,) = [row for row in article_rows if row["section"] == "Results > Table 1"]
    assert "Death | | 1%" in table["text"].splitlines()


def test_grep_names_the_references_of_a_passage_when_asked(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = ("fulltext", "PMC123", "--grep", "blinded|Delirium", "--fields", "+cites")
    code, out, err = shell(*asked)
    assert code == 0 and out[0] == "id\twhere\ttext\tcolumns\tcites"
    assert "cites is empty, the source has no links from the text to a reference list: PMC123" in err[0]

    linked = JATS.replace("were blinded.", 'were blinded [<xref ref-type="bibr" rid="b1">1</xref>].')
    monkeypatch.setattr(sys.modules[__name__], "JATS", linked.replace("<ref><label>", '<ref id="b1"><label>'))
    code, out, err = shell(*asked)
    assert code == 0 and len(err) == 1
    assert out[1] == "PMC123\tMethods\tPatients were blinded [1].\t\t1:123" and out[2].endswith("8.5%.\t\t")
    rows = [json.loads(line) for line in shell(*asked[:4], "--fields", "text,cites", "--format", "jsonl")[1]]
    assert rows[0] == {"text": "Patients were blinded [1].", "cites": ["1:123"]} and rows[1]["cites"] is None

    monkeypatch.setattr(sys.modules[__name__], "JATS", linked)
    assert (
        "cites is empty, none of the links in the text leads to an entry of the reference list" in shell(*asked)[2][0]
    )

    code, _, err = shell("fulltext", "PMC123", "--fields", "+cites")
    assert code == 2 and "--fields goes with --grep" in err[0]


def test_grep_says_that_the_links_of_a_web_page_are_not_read(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PMC5308117: the page has a link behind the sentence, but only those of the XML are read."""
    from pubmed_search.infrastructure.sources.pmc_html import PMCArticlePageClient, parse_pmc_article_html
    from tests.fixtures.pmc_html import FIXTURE_PMCID, pmc_article_page

    async def read_page(self: PMCArticlePageClient, pmcid: str) -> str:
        return json.dumps(parse_pmc_article_html(pmc_article_page(), pmcid=pmcid))

    monkeypatch.setenv("PUBMED_FULLTEXT_PMC_HTML", "true")
    monkeypatch.setenv("NCBI_EMAIL", "reader@university.edu")
    monkeypatch.setattr(PMCArticlePageClient, "fetch_article_document", read_page)
    code, out, err = shell("fulltext", FIXTURE_PMCID, "--grep", "and a citation", "--fields", "text,cites")
    assert code == 0 and out[1] == "Synthetic introduction with inline markup and a citation.[1]\t"
    assert "cites is empty, only the links in the XML of an article are read" in "\n".join(err)
    assert f"this text is from PMC article page (HTML): {FIXTURE_PMCID}" in "\n".join(err)


def test_records_cached_without_the_new_columns_are_read_again(
    library: Library, shell: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.add("1", "A trial")
    library.records["1"] |= {"authors": ["Lee Ann"], "authors_full": [{"last_name": "Lee", "affiliations": ["Unit A"]}]}
    new = {"orcids": ["0000-0002-1825-0097"], "received": "2023-01-07", "accepted": "2023-11-07"}
    read = library.fetch_details

    async def fetch_details(ids: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        return [row | (new if max_age_seconds == 0 else {}) for row in await read(ids)]

    monkeypatch.setattr(library, "fetch_details", fetch_details)
    code, out, _ = shell("fetch", "1", "--fields", "orcids,received,accepted")
    assert code == 0 and out[1] == "Lee Ann:0000-0002-1825-0097\t2023-01-07\t2023-11-07"
    author = {"name": "Lee Ann", "group": False, "orcid": "0000-0002-1825-0097", "affiliations": ["Unit A"]}
    # Names and places can hold every separator, so that in a table this cell is JSON.
    assert json.loads(shell("fetch", "1", "--fields", "author_details")[1][1]) == [author]


def test_a_table_that_lost_rows_is_said_to_be_incomplete(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    head, _, rest = JATS.partition("<table-wrap")
    unread = "<question-wrap><table-wrap><label>Table 9</label><table><tr><td>Lost</td></tr></table></table-wrap></question-wrap>"
    monkeypatch.setattr(sys.modules[__name__], "JATS", f"{head}{unread}<table-wrap{rest}")
    code, _, err = shell("fulltext", "PMC123", "--table", "1")
    assert code == 3
    assert "PMC123: not all of the source's table rows are in this text: Table 9 (1 of 1 rows missing)" in err[0]
    assert "a table is INCOMPLETE" in err[-1]


def test_grep_counts_the_reference_list_and_a_part_names_its_article(shell: Any, article: list[Any]) -> None:
    code, out, err = shell("fulltext", "PMC123", "--grep", "Lancet")
    assert (code, out) == (0, ["id\twhere\ttext\tcolumns"])
    assert "1 more in the reference list (--section references)" in err[0] and "0 matches" in err[-1]
    assert len(shell("fulltext", "PMC123", "--grep", "Lancet", "--section", "references")[1]) == 2

    code, _, err = shell("fulltext", "PMC123", "--table", "9")
    assert code == 3 and "1 of 1 articles read | a part asked for is not in the article" in err[-1]
    assert "PMC123" in err[-1] and "source " in err[-1]


@pytest.fixture
def two_tables(article: list[Any], monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    more = """<table-wrap id="s1"><label>Table S1</label><caption><p>Harms</p></caption><table>
<tr><th>Harm</th><th>n</th></tr><tr><td>Nausea</td><td>4</td></tr></table></table-wrap></sec>"""
    head, _, rest = JATS.partition("</table-wrap></sec>")
    monkeypatch.setattr(sys.modules[__name__], "JATS", f"{head}</table-wrap>{more}{rest}")
    return article


@pytest.mark.parametrize(
    "asked", [("--table", "S1,1"), ("--table", "all"), ("--table", "1", "--table", "S1"), ("--table", "Table 1, 1,S1")]
)
def test_several_tables_take_one_read_of_the_article(shell: Any, two_tables: list[Any], asked: tuple[str, ...]) -> None:
    code, out, err = shell("fulltext", "PMC123", *asked, "--format", "tsv")
    assert code == 0 and len(err) == 1
    assert out == [
        "Table 1\tOutcome\tDrug\tControl",
        "Table 1\tDelirium | any\t8.5%\t12.1%",
        "Table 1\tDeath\t\t1%",
        "Table S1\tHarm\tn",
        "Table S1\tNausea\t4",
    ]
    assert len(two_tables) == 1

    text = "\n".join(shell("fulltext", "PMC123", *asked)[1])
    assert text.index("Results > Table 1") < text.index("Results > Table S1") and "Filler" not in text

    rows = [json.loads(line) for line in shell("fulltext", "PMC123", *asked, "--format", "jsonl")[1]]
    assert {row["section"] if "section" in row else row["table"] for row in rows} == {"Table 1", "Table S1"}


def test_tables_the_article_lacks_are_named_once_beside_those_it_has(shell: Any, two_tables: list[Any]) -> None:
    code, out, err = shell("fulltext", "PMC123", "--table", "1,2,3", "--format", "tsv")
    assert code == 3
    assert [line.split("\t")[0] for line in out] == ["Table 1"] * 3
    assert err[0].endswith(
        "PMC123: no Table 2, Table 3; it has: Results > Table 1 (Outcomes); Results > Table S1 (Harms)"
    )
    assert len(err) == 2 and len(two_tables) == 1

    # What is asked for beside "all" is not dropped.
    code, out, err = shell("fulltext", "PMC123", "--table", "all,99", "--format", "tsv")
    assert code == 3 and len(out) == 5 and "no Table 99" in err[0]

    # The format follows the request, not what the article turns out to have.
    assert shell("fulltext", "PMC123", "--table", "1", "--format", "tsv")[1][0] == "Outcome\tDrug\tControl"
    assert shell("fulltext", "PMC123", "--table", "1,9", "--format", "tsv")[1][0].startswith("Table 1\t")


def test_tables_are_picked_by_words_of_their_caption(shell: Any, two_tables: list[Any]) -> None:
    code, out, err = shell("fulltext", "PMC123", "--table", "harm", "--format", "tsv")
    assert code == 0 and out == ["Harm\tn", "Nausea\t4"]
    assert "PMC123: picked by caption or heading for 'harm': Results > Table S1" in err[0]
    # Words of the cells, or the middle of a word, are no caption; a number is never looked for in one.
    for absent in ("nausea", "arms", "7"):
        code, out, err = shell("fulltext", "PMC123", "--table", absent)
        assert (code, out) == (3, []) and "Results > Table S1 (Harms)" in err[0]


def test_words_find_a_caption_also_when_a_heading_has_them(
    shell: Any, two_tables: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    more = """<sec><title>Differences in outcomes</title><table-wrap><label>Table 3</label><table><tr><td>x</td></tr>
</table></table-wrap></sec>"""
    head, _, rest = JATS.partition("</body>")
    monkeypatch.setattr(sys.modules[__name__], "JATS", f"{head}{more}</body>{rest}")
    code, out, err = shell("fulltext", "PMC123", "--table", "outcomes", "--format", "tsv")
    assert code == 0 and {line.split("\t")[0] for line in out} == {"Table 1", "Table 3"}
    assert "for 'outcomes': Results > Table 1, Differences in outcomes > Table 3" in err[0]
    # A whole heading is asked for as such.
    code, out, err = shell("fulltext", "PMC123", "--table", "Differences in outcomes", "--format", "tsv")
    assert (code, out, len(err)) == (0, ["x"], 1)


def test_a_table_request_stays_one_beside_parts_to_leave_out(shell: Any, two_tables: list[Any]) -> None:
    one = shell("fulltext", "PMC123", "--table", "1")[1]
    assert shell("fulltext", "PMC123", "--table", "1", "--skip", "back matter")[1] == one
    assert shell("fulltext", "PMC123", "--table", "1", "--skip", "methods", "--format", "tsv")[1][0].startswith(
        "Outcome"
    )
    code, out, err = shell("fulltext", "PMC123", "--table", "all", "--skip", "Table S1")
    assert (code, out) == (0, one) and "PMC123: left out by --skip: Results > Table S1" in err[0]
    code, out, err = shell("fulltext", "PMC123", "--table", "1", "--skip", "results")
    assert (code, out, len(err)) == (0, [], 2) and "left out by --skip: Results > Table 1" in err[0]


def test_parts_that_are_left_out(shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def headings(*asked: str) -> list[str]:
        code, out, _ = shell("fulltext", "PMC123", *asked)
        assert code == 0
        return [line[3:] for line in out if line.startswith("## ")]

    everything = headings()
    assert headings("--skip", "references", "--skip", "nosuch", "--skip", "back matter") == everything[:-1]
    assert headings("--skip", "table 1") == [name for name in everything if name != "Results > Table 1"]
    # Names can stand between commas, and one that left nothing out is told.
    assert headings("--skip", "methods, references") == headings("--skip", "methods", "--skip", "references")
    err = shell("fulltext", "PMC123", "--skip", "methods,backmatter")[2]
    assert len(err) == 2 and "--skip left nothing out for backmatter; --toc lists the names" in err[0]
    # A word within a heading does not name it.
    assert headings("--skip", "supp") == everything
    topics = JATS.replace("<title>Supplement<", "<title>Discussion topics<")
    with monkeypatch.context() as patched:
        patched.setattr(sys.modules[__name__], "JATS", topics)
        assert "Discussion topics" in headings("--skip", "discussion")
    assert "Results" not in "".join(shell("fulltext", "PMC123", "--grep", "8.5%", "--skip", "results")[1])

    # A section of two parts goes only when both are named.
    joined = JATS.replace('sec-type="results"><title>Results<', "><title>Results and discussion<")
    monkeypatch.setattr(sys.modules[__name__], "JATS", joined)
    assert "Results and discussion" in headings("--skip", "discussion")
    assert not any("discussion" in name for name in headings("--skip", "discussion", "--skip", "results"))


def test_all_tables_of_an_article_without_any(shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    start, end = JATS.index("<table-wrap"), JATS.index("</table-wrap>") + len("</table-wrap>")
    monkeypatch.setattr(sys.modules[__name__], "JATS", JATS[:start] + JATS[end:])
    code, out, err = shell("fulltext", "PMC123", "--table", "all")
    assert (code, out) == (0, []) and "PMC123: the article has no tables" in err[0]
    code, _, err = shell("fulltext", "PMC123", "--table", "1")
    assert code == 3 and "no Table 1; it has no tables" in err[0]


def test_text_from_a_pdf_is_not_said_to_have_no_tables(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.application.fulltext.sections import select_sections
    from pubmed_search.application.fulltext.service import FulltextServiceResult

    plain = {"sections": [{"title": "Extracted PDF Text", "content": "Table 1. Outcomes 8.5% 12.1%"}]}
    result = FulltextServiceResult(pmid="1", section_selection=select_sections(plain, None, structured=False))
    monkeypatch.setattr(FulltextService, "retrieve", AsyncMock(return_value=result))
    for asked in ("all", "1"):
        code, out, err = shell("fulltext", "1", "--table", asked, "--format", "tsv")
        assert (code, out) == (3, [])
        assert "came without table structure" in err[0] and "no tables" not in err[0]


def test_a_retracted_article_says_so_whatever_part_is_read(library: Library, shell: Any, article: list[Any]) -> None:
    library.records["1"]["comments_corrections"] = [{"ref_type": "RetractionIn", "pmid": "77"}]
    code, _, err = shell("fulltext", "PMC123", "--section", "methods")
    assert code == 0 and "RETRACTED: 77" in err[0]


def test_an_earlier_version_says_so_whatever_part_is_read(library: Library, shell: Any, article: list[Any]) -> None:
    library.records["1"] |= {"title": "A trial of sedation in hip surgery", "volume": "384", "issue": "8"}
    assert len(shell("fulltext", "PMC123", "--toc")[2]) == 1

    library.records["1"]["title"] = "Something else altogether, corrected"
    for part in (("--section", "methods"), ("--table", "1"), ("--grep", "Costs"), ("--toc",)):
        code, _, err = shell("fulltext", "PMC123", *part)
        assert code == 0 and len(err) == 2
        assert "PMC123: this text has another title than the PubMed record (2020;384(8))" in err[0]
    assert "another title" in "\n".join(shell("fulltext", "PMC123")[1][:4])


def test_a_capital_letter_makes_grep_case_sensitive(library: Library, shell: Any, article: list[Any]) -> None:
    def found(pattern: str) -> int:
        return len(shell("fulltext", "PMC123", "--grep", pattern)[1]) - 1

    assert found("delirium") == 2
    assert found("DELIRIUM") == 0 and found(r"Delirium\S*") == 2
    assert found(r"costs\S*") == 1  # the letter of an escape is no capital
    assert "case-sensitive" in " ".join(" ".join(shell("fulltext", "--help")[1]).split())


def _abstract_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.application.fulltext.service import FulltextServiceResult

    async def retrieve(self: FulltextService, request: Any, **options: Any) -> FulltextServiceResult:
        return FulltextServiceResult(pmid="1", title="A trial", abstract="Delirium fell. Costs rose.")

    monkeypatch.setattr(FulltextService, "retrieve", retrieve)


def test_an_article_without_text_gives_its_abstract_and_says_so(
    library: Library, shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _abstract_only(monkeypatch)
    library.records["1"]["comments_corrections"] = [{"ref_type": "RetractionIn", "pmid": "77"}]
    code, out, err = shell("fulltext", "1")
    assert code == 3
    assert "ABSTRACT ONLY, no readable full text" in out[2] and "RETRACTED: 77" in out[2]
    assert out[-3:] == ["## Abstract only", "", "Delirium fell. Costs rose."]
    assert "1: no readable full text" in err[0] and "0 of 1 articles read | abstract only for 1" in err[-1]

    assert shell("fulltext", "1", "--grep", "costs")[1][1:] == ["1\tAbstract only\tCosts rose.\t"]
    assert json.loads(shell("fulltext", "1", "--format", "jsonl")[1][0])["section"] == "Abstract only"
    # The abstract does not stand in for another part.
    for part in (("--section", "methods"), ("--table", "1")):
        code, out, _ = shell("fulltext", "1", *part)
        assert (code, out) == (3, [])


def test_abstracts_alone_are_read_from_pubmed(library: Library, shell: Any, article: list[Any]) -> None:
    library.records["1"] |= {"abstract": "Delirium fell. Costs rose.", "doi": "10.1016/x"}
    library.records["1"]["comments_corrections"] = [{"ref_type": "RetractionIn", "pmid": "77"}]
    code, out, err = shell("fulltext", "1", "--section", "abstract")
    assert (code, out) == (0, ["## Abstract", "", "Delirium fell. Costs rose."])
    assert "RETRACTED: 77" in err[0] and "1 of 1 abstracts read" in err[-1] and article == []

    library.add("2", "Another trial")
    code, out, err = shell("fulltext", "1", "2", "--section", "abstract")
    assert "ABSTRACT ONLY, from PubMed, the full text was not asked for" in out[2] and "RETRACTED: 77" in out[2]
    assert article == []
    assert code == 3 and "INCOMPLETE: 1 of 2 abstracts read" in err[-1]

    article.clear()
    shell("fulltext", "1", "--section", "abstract", "--section", "methods")
    assert len(article) == 1


def test_an_article_without_an_abstract_in_pubmed_is_named_and_its_text_not_asked_for(
    library: Library, shell: Any, article: list[Any]
) -> None:
    """PMID 31891581, an editorial with a text in PMC, and 10480842, a letter of which PMC gives none."""
    library.records["1"]["abstract"] = "Costs rose."
    library.add("2", "An editorial")
    library.records["2"]["pmc_id"] = "PMC124"
    for ids in (("2",), ("1", "2")):
        code, _, err = shell("fulltext", *ids, "--section", "abstract")
        assert code == 3
        assert err[:-1] == ["pubmed-search: no abstract in PubMed: 2; run fulltext ID for the text"]
    assert "1 of 2 abstracts read" in err[-1]
    assert article == []


def test_an_abstract_that_pubmed_has_in_another_language_only_is_read_from_the_article(
    library: Library, shell: Any, article: list[Any]
) -> None:
    """PMID 41473471: PubMed keeps the Korean abstract, the text in PMC has the English one."""
    library.records["1"]["other_abstracts"] = ["Publisher (kor)"]
    shell("fulltext", "1", "--section", "abstract")
    assert len(article) == 1


def test_a_batch_asks_once_more_after_a_failure_of_the_moment(
    library: Library, shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient

    library.add("2", "Another trial")
    library.records["2"] |= {"pmc_id": "PMC124", "abstract": "Costs rose."}
    asked: list[str] = []
    failures = 1

    class EuropePMC(EuropePMCClient):
        async def get_fulltext_xml(self, pmcid: str) -> str | None:
            asked.append(pmcid)
            if pmcid == "PMC124" and asked.count(pmcid) <= failures:
                raise RateLimitError("busy", retry_after=0.0)
            return JATS if pmcid != "PMC999" else None

    monkeypatch.setattr("pubmed_search.presentation.cli.fulltext.get_europe_pmc_client", EuropePMC)
    monkeypatch.setattr("pubmed_search.application.fulltext.retry._PAUSE_SECONDS", 0.0)
    code, _, err = shell("fulltext", "PMC123", "PMC124", "--toc")
    assert code == 0 and "2 of 2 articles read" in err[-1] and asked.count("PMC124") == 2

    asked.clear()
    failures = 9
    code, _, err = shell("fulltext", "PMC999", "PMC123", "PMC124", "-o", "ft/")
    assert code == 3 and asked.count("PMC124") == 2 and asked.count("PMC999") == 1
    assert "temporary failure, not read, run again: PMC124 (europe_pmc rate limited)" in err[0]
    assert "PMC999: PMC gave no text" in err[1]
    assert not any("PMC124" in line for line in err[1:])
    assert "1 of 3 articles read" in err[-1] and "temporary failure for 1" in err[-1]

    # One article is not asked for twice; its message begins with the failure.
    asked.clear()
    code, _, err = shell("fulltext", "PMC124", "--toc")
    assert code == 3 and asked.count("PMC124") == 1
    assert "PMC124: not read; temporary failure, ask again: europe_pmc rate limited; open https://pmc" in err[0]


def test_the_heading_of_an_abstract_names_a_temporary_failure(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.application.fulltext.coverage import FulltextSourceError
    from pubmed_search.application.fulltext.service import FulltextServiceResult

    limited = FulltextServiceResult(
        pmid="1",
        pmcid="PMC123",
        abstract="Delirium fell.",
        sources_tried=["ncbi_pmc"],
        source_errors=[FulltextSourceError("ncbi_pmc", "rate_limited")],
    )
    monkeypatch.setattr(FulltextService, "retrieve", AsyncMock(return_value=limited))
    code, out, err = shell("fulltext", "1")
    assert code == 3 and "ABSTRACT ONLY, the full text was not read: temporary failure, run again" in out[2]
    assert "no readable full text" not in " ".join((*out, *err))


def test_what_unread_articles_of_a_batch_share_is_said_once(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.application.fulltext.coverage import PDF_READER_MISSING
    from pubmed_search.application.fulltext.service import FulltextServiceResult

    async def retrieve(self: FulltextService, request: Any, **_: Any) -> FulltextServiceResult:
        return FulltextServiceResult(
            pmid=request.identifier,
            doi=f"10.1016/{request.identifier}",
            sources_without_copy=["core", "pmc"],
            failed_links=[("https://a.example/x.pdf", PDF_READER_MISSING)],
            pdf_links=[{"url": "https://b.example/3", "access": "green", "version": "acceptedVersion"}]
            if request.identifier == "3"
            else [],
        )

    monkeypatch.setattr(FulltextService, "retrieve", retrieve)
    err = [line.removeprefix("pubmed-search: ") for line in shell("fulltext", "1", "2", "3")[2]]
    assert [line for line in err if "b.example" in line or "free copy" in line] == [
        "3: a PDF was found, not read; free copy, not checked: https://b.example/3 (accepted manuscript)"
    ]
    assert [line for line in err if "10.1016" in line] == [
        "1: a PDF was found, not read; https://doi.org/10.1016/1",
        "2: a PDF was found, not read; https://doi.org/10.1016/2",
    ]
    assert [line for line in err if "pypdfium2" in line] == [
        "a PDF was found, but pypdfium2, which reads PDFs, is missing or has no build for this system: 3 articles"
    ]


def test_a_notice_that_there_is_only_a_pdf_is_not_the_text(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "JATS", EUROPE_PMC_PDF_ONLY)
    code, out, err = shell("fulltext", "PMC123")
    assert code == 3 and "ABSTRACT ONLY, no readable full text" in out[2]
    assert "Full Text of this article" not in "\n".join(out) and "only a PDF, no text at europe_pmc" in err[0]
    assert "0 of 1 articles read" in err[-1]

    # Its reference list is known all the same, and is no text.
    reference = "[1] Yamada, R. Hepatic artery embolization in 32 patients with unresectable hepatoma."
    assert out[-1] == reference and "## References" in out
    code, out, err = shell("fulltext", "PMC123", "--section", "references")
    assert (code, out) == (3, ["## References", "", reference])
    assert "no readable full text" in err[0] and "abstract only" not in err[-1]
    code, out, err = shell("fulltext", "PMC123", "--grep", "hepatoma")
    assert (code, out[1:]) == (3, []) and "1 more in the reference list (--section references)" in " ".join(err)
    # PMC5917486: the passages may be of the reference list alone, so the reason names no part as the one that was read.
    asked = ("fulltext", "PMC123", "--grep", "hepatoma", "--section", "references", "--fields", "text,cites")
    code, out, err = shell(*asked)
    assert (code, out[1:]) == (3, [f"{reference}\t"])
    assert "cites is empty, no full text was read: PMC123" in "\n".join(err)
    assert shell("fulltext", "PMC123", "--section", "methods")[:2] == (3, [])


@pytest.mark.parametrize(
    ("pmcid", "page", "several"),
    [
        (None, "https://doi.org/10.1016/x", ["1: no readable full text; https://doi.org/10.1016/x"]),
        (
            "PMC5",
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC5/",
            ["1: PMC gave no text", "run fulltext ID for each alone, which also reads its page in PMC: 1, 2"],
        ),
    ],
)
def test_the_link_to_open_is_a_page_of_the_article_itself(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch, pmcid: str | None, page: str, several: list[str]
) -> None:
    """PMID 37423228, for which Unpaywall lists a preprint, and PMID 41216552, for which it lists another paper."""
    from pubmed_search.application.fulltext import FulltextService
    from pubmed_search.application.fulltext.service import FulltextServiceResult

    links = [
        {"url": "https://doi.org/10.2139/ssrn.4307691", "source": "unpaywall", "version": "submittedVersion"},
        {"url": "https://files.example/EJ1209689.pdf", "source": "core"},
    ]

    async def retrieve(self: FulltextService, request: Any, **_: Any) -> FulltextServiceResult:
        return FulltextServiceResult(pmid="1", pmcid=pmcid, doi="10.1016/x", pdf_links=links, abstract="Delirium fell.")

    monkeypatch.setattr(FulltextService, "retrieve", retrieve)
    err = shell("fulltext", "1")[2][0]
    assert f"no readable full text; open {page} in a browser" in err
    assert "not checked: https://doi.org/10.2139/ssrn.4307691 (submitted version or preprint), https://files" in err
    # In a batch one line for each, and what they share once.
    _, out, err = shell("fulltext", "1", "2")
    assert [line.removeprefix("pubmed-search: ") for line in err if "1:" in line or "alone" in line] == several
    # The saved text says it too: the page is read for one article only, so its text may well be there.
    assert ("its page in PMC was not tried; run fulltext 1 alone" in out[2]) is bool(pmcid)


def test_the_abstracts_of_a_meeting_are_searched(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "JATS", EFETCH_ABSTRACT_COLLECTION)
    code, out, err = shell("fulltext", "PMC123", "--grep", "BrainCheck can")
    assert code == 0 and out[1].startswith(
        "PMC123\tDevelopment of a Metric Score for a Digital Marker of Head Injury\t"
    )
    assert "all of its text" not in " ".join(err)


def test_a_text_that_is_left_out_is_named(shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "JATS", JATS.replace("</article>", f"{NESTED_TRANSLATION}</article>"))
    code, _, err = shell("fulltext", "PMC123", "--section", "methods")
    assert code == 0
    assert "This record also holds, not in this text: 1 translation (es)." in err[0]


def test_a_conference_abstract_with_a_figure_is_read_whole(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "JATS", EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE)
    lookup = AsyncMock(return_value={})
    monkeypatch.setattr("pubmed_search.infrastructure.sources.figure_client.FigureClient.image_urls", lookup)
    code, out, err = shell("fulltext", "PMC123")
    text = "\n".join(out)
    assert code == 0 and "conference abstract" in text + err[0] and "ABSTRACT ONLY" not in text
    assert text.count("73.5%") == 1 and "Image: " in text
    code, out, _ = shell("fulltext", "PMC123", "--grep", "73.5%")
    assert code == 0 and [row.split("\t")[1] for row in out if row.startswith("PMC123\t")] == ["Abstract > Results:"], (
        out
    )
    assert shell("fulltext", "PMC123", "--section", "figures")[0] == 0


def test_a_directory_as_output_gets_one_file_per_article(
    shell: Any, article: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "JATS", JATS.replace("Filler sentence. ", ""))
    folder = tmp_path / "texts"
    folder.mkdir()
    code, out, _ = shell("fulltext", "PMC123", "PMC124", "--section", "methods", "--out", str(folder))
    assert code == 0
    assert sorted(path.name for path in folder.iterdir()) == ["PMC123.md", "PMC124.md"]
    assert [line.split("\t")[:2] for line in out] == [
        ["file", str(folder / f"{name}.md")] for name in ("PMC123", "PMC124")
    ]
    texts = [(folder / name).read_text(encoding="utf-8") for name in ("PMC123.md", "PMC124.md")]
    assert all(text.startswith("# A trial\n") and text.count("We used 5 mg.") == 1 for text in texts)

    shell("fulltext", "PMC123", "PMC124", "--grep", "8.5%", "--out", str(folder))
    for name in ("PMC123", "PMC124"):
        lines = (folder / f"{name}.tsv").read_text(encoding="utf-8").splitlines()
        assert lines[0] == "id\twhere\ttext\tcolumns" and [line.split("\t")[0] for line in lines[1:]] == [name] * 2

    # Only full texts are one file per article.
    code, _, err = shell("fetch", "1", "--out", str(folder))
    assert code == 2 and "is a directory" in err[0]


def test_a_new_name_is_a_directory_when_it_ends_with_a_slash_or_several_texts_go_there(
    shell: Any, article: list[Any], tmp_path: Path
) -> None:
    code, out, _ = shell("fulltext", "PMC123", "PMC124", "-o", "ft")
    assert code == 0 and sorted(path.name for path in (tmp_path / "ft").iterdir()) == ["PMC123.md", "PMC124.md"]
    # One line for each text says where it went, how long it is and where it is from.
    assert len(out) == 2 and re.fullmatch(r"file\tft.PMC123\.md\t\d+ characters\tEurope PMC", out[0])

    shell("fulltext", "PMC123", "--grep", "8.5%", "-o", "hits/")
    assert [path.name for path in (tmp_path / "hits").iterdir()] == ["PMC123.tsv"]

    # A name with an extension, one article, and rows that belong in one table stay one file.
    _, out, _ = shell("fulltext", "PMC123", "PMC124", "-o", "all.md")
    assert [line.partition("\t")[0] for line in out] == ["file", "PMC123", "PMC124"]
    assert len(shell("fulltext", "PMC123", "-o", "one")[1]) == 1
    shell("fulltext", "PMC123", "PMC124", "--grep", "8.5%", "-o", "rows")
    shell("fulltext", "PMC123", "PMC124", "--format", "jsonl", "-o", "records")
    assert all((tmp_path / name).is_file() for name in ("all.md", "one", "rows", "records"))

    code, _, err = shell("fulltext", "PMC123", "-o", "no/such/")
    assert code == 2 and "no such directory" in err[0]


def test_images_are_saved_beside_the_text(
    shell: Any, article: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pubmed_search.shared.exceptions import PublicRequestError

    figures = """<fig id="f1"><label>Fig 1</label><caption><p>Flow of patients.</p></caption><graphic xlink:href="a-g1"/></fig>
<fig id="f2"><label>Fig 2</label><caption><p>Survival.</p></caption><graphic xlink:href="a-g2"/></fig>
<fig id="f3"><label>Fig 3</label><caption><p>A video.</p></caption></fig></body>"""
    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">')
    monkeypatch.setattr(sys.modules[__name__], "JATS", source.replace("</body>", figures))
    client = "pubmed_search.infrastructure.sources.figure_client.FigureClient"
    urls = {f"a-g{number}": f"https://files.example/x/a-g{number}.jpg" for number in (1, 2)}
    monkeypatch.setattr(f"{client}.image_urls", AsyncMock(return_value=urls))

    async def read_image(_client: Any, url: str, _max_bytes: int) -> bytes:
        if url.endswith("g2.jpg"):
            raise PublicRequestError("HTTP 404")
        return b"image"

    monkeypatch.setattr(f"{client}.read_image", read_image)
    code, out, err = shell("fulltext", "PMC123", "--images", "-o", "ft")
    assert code == 3 and (tmp_path / "ft" / "PMC123_a-g1.jpg").read_bytes() == b"image"
    assert sorted(path.name for path in (tmp_path / "ft").iterdir()) == ["PMC123.md", "PMC123_a-g1.jpg"]
    text = (tmp_path / "ft" / "PMC123.md").read_text(encoding="utf-8")
    assert "Flow of patients.\nImage: PMC123_a-g1.jpg (https://files.example/x/a-g1.jpg)" in text
    assert "Survival.\nImage: https://files.example/x/a-g2.jpg" in text
    assert out[0].endswith("\t1 image") and len(out) == 1
    assert "image of Fig 2 not saved: HTTP 404; it is at https://files.example/x/a-g2.jpg" in " ".join(err)
    assert "no image address for Fig 3;" in " ".join(err)

    # A batch does not look on the page of the article, so it names the command that does.
    monkeypatch.setattr(f"{client}.image_urls", AsyncMock(return_value={}))
    code, _, err = shell("fulltext", "PMC123", "PMC124", "--images", "-o", "two")
    assert code == 3 and "2 of 2 articles read | images missing for 2" in err[-1]
    said = [line for line in err if "--images" in line]
    assert len(said) == 1 and "missing for PMC123, PMC124; run each alone" in said[0]
    assert said[0].endswith("pubmed-search fulltext PMC123 -o two/ --images")

    for wrong in (
        ["--images"],
        ["--images", "--toc", "-o", "new"],
        ["--images", "--section", "methods", "-o", "new"],
        ["--images", "-o", "new.md"],
    ):
        assert shell("fulltext", "PMC123", *wrong)[0] == 2
    assert not (tmp_path / "new").exists() and not (tmp_path / "new.md").exists()


def test_images_of_a_text_without_figures_are_saved_or_said_to_be_none(
    shell: Any, article: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PMID 29382684 prints the corrected figure as a bare image."""
    client = "pubmed_search.infrastructure.sources.figure_client.FigureClient"
    monkeypatch.setattr(f"{client}.image_urls", AsyncMock(return_value={"f01.jpg": "https://files.example/f01.jpg"}))
    monkeypatch.setattr(f"{client}.read_image", AsyncMock(return_value=b"image"))
    code, out, err = shell("fulltext", "PMC123", "--images", "-o", "none")
    assert code == 0 and out[0].endswith("\t0 images") and "PMC123: no figures in the source" in " ".join(err)

    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">')
    monkeypatch.setattr(
        sys.modules[__name__], "JATS", source.replace("</body>", '<graphic xlink:href="f01.jpg"/></body>')
    )
    assert "no figures" not in shell("fulltext", "PMC123")[1][2]
    code, out, err = shell("fulltext", "PMC123", "--images", "-o", "ft")
    assert code == 0 and out[0].endswith("\t1 image") and "no figures" not in " ".join(err)
    assert (tmp_path / "ft" / "PMC123_f01.jpg").read_bytes() == b"image"


def test_options_that_apply_are_named_once_after_files_were_written(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = "pubmed_search.infrastructure.sources.figure_client.FigureClient"
    monkeypatch.setattr(f"{client}.image_urls", AsyncMock(return_value={"f01.jpg": "https://files.example/f01.jpg"}))
    monkeypatch.setattr(f"{client}.read_image", AsyncMock(return_value=b"image"))
    two = ("fulltext", "PMC123", "PMC124")

    def advice(*argv: str) -> list[str]:
        return [line for line in shell(*argv)[2] if "to read less" in line or "saves the figures" in line]

    assert advice(*two, "-o", "a/") == ["pubmed-search: to read less: --skip references or --grep REGEX"]
    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">')
    monkeypatch.setattr(
        sys.modules[__name__], "JATS", source.replace("</body>", '<graphic xlink:href="f01.jpg"/></body>')
    )
    assert advice(*two, "-o", "a/") == [
        "pubmed-search: --images also saves the figures of 2 texts; to read less: "
        "--skip introduction,references or --grep REGEX"
    ]
    assert advice("fulltext", "PMC123", "--skip", "references", "-o", "one.md") == [
        "pubmed-search: -o DIR/ --images also saves the figures"
    ]
    for nothing in (
        ["-q", "-o", "a/"],
        ["--images", "--skip", "references", "-o", "a/"],
        ["--grep", "mg", "-o", "a/"],
        ["--toc", "-o", "a/"],
        [],
    ):
        assert advice(*two, *nothing) == []


def test_a_saved_article_is_not_taken_for_a_list(shell: Any, article: list[Any]) -> None:
    shell("fulltext", "PMC123", "-o", "one.md")
    code, out, err = shell("fulltext", "one.md", "--grep", "mg")
    assert (code, out, len(err)) == (2, [], 1)
    assert "one.md is a saved article, not a list of identifiers: search it with grep, or name the article:" in err[0]
    assert err[0].rsplit(": ")[-1] in {"1", "PMC123"}
    Path("list.txt").write_text("# my papers\nPMC123\n", encoding="utf-8")
    assert "is not a PMID" in shell("fulltext", "list.txt")[2][0]


def test_what_is_not_in_the_text_is_said(shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    files = "".join(
        f'<supplementary-material><media xlink:href="a-s{number}.pdf"/></supplementary-material>' for number in range(7)
    )
    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">')
    source = source.replace("</body>", f"<sec><title>Files</title>{files}</sec></body>")
    # The table stands behind the methods, as PMC3341383 has it.
    table = source[source.index("<table-wrap") : source.index("</table-wrap>") + 13]
    source = source.replace(table, "").replace("blinded.</p>", f"blinded.</p>{table}")
    source = source.replace(
        "Costs rose.", 'Costs rose. In <xref ref-type="table" rid="t1">Table 1</xref>, 23 studies cite Figure 2.'
    )
    monkeypatch.setattr(sys.modules[__name__], "JATS", source)

    named = "7 supplementary files not read: a-s0.pdf, a-s1.pdf, a-s2.pdf, a-s3.pdf, a-s4.pdf and 2 more; at https://"
    heading = shell("fulltext", "PMC123")[1][2]
    assert named in heading
    assert heading.endswith("no figures in the source")

    err = " ".join(shell("fulltext", "PMC123", "--grep", "Costs")[2])
    assert named in err and "no figures" not in err
    err = " ".join(shell("fulltext", "PMC123", "PMC124", "--grep", "Costs")[2])
    assert "supplementary files not read: PMC123, PMC124" in err and "a-s0" not in err

    code, _, err = shell("fulltext", "PMC123", "--section", "results")
    assert code == 0
    assert "the text cites Table 1, which the source has under Methods; add --table 1" in err[0]
    err = shell("fulltext", "PMC123", "--skip", "Methods, methods")[2]
    assert "Table 1 stands under Methods and went with it; to read only these: --table 1" in err[0] and len(err) == 2
    # Nothing is missing that was named itself.
    assert len(shell("fulltext", "PMC123", "--skip", "methods,tables")[2]) == 1
    code, out, err = shell("fulltext", "PMC123", "--section", "results", "--table", "1")
    assert "8.5%" in "\n".join(out) and len(err) == 1
    assert "no figures in the source; it has: Abstract" in shell("fulltext", "PMC123", "--section", "figures")[2][0]


_FOLDER = "https://pmc-oa-opendata.s3.amazonaws.com/PMC123.1"


@pytest.mark.parametrize(
    ("files", "missing", "said"),
    [
        (1, 0, f"1 supplementary file not read: s0.pdf; at {_FOLDER}/s0.pdf"),
        (2, 0, f"2 supplementary files not read: s0.pdf, s1.pdf; each at {_FOLDER}/ + its name"),
        (
            7,
            0,
            "7 supplementary files not read: s0.pdf, s1.pdf, s2.pdf, s3.pdf, s4.pdf and 2 more; all named at "
            f"https://pmc.ncbi.nlm.nih.gov/articles/PMC123/, each at {_FOLDER}/ + its name",
        ),
        # Not all of them are among the files, so nothing is said of where one is.
        (2, 1, "2 supplementary files not read: s0.pdf, s1.pdf; at https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"),
        (1, 1, "1 supplementary file not read: s0.pdf; at https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"),
    ],
)
def test_supplementary_files_are_named_with_their_address(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch, files: int, missing: int, said: str
) -> None:
    media = "".join(
        f'<supplementary-material><media xlink:href="s{number}.pdf"/></supplementary-material>'
        for number in range(files)
    )
    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">')
    monkeypatch.setattr(
        sys.modules[__name__], "JATS", source.replace("</body>", f"<sec><title>Files</title>{media}</sec></body>")
    )
    listing = {f"s{number}.pdf": f"{_FOLDER}/s{number}.pdf" for number in range(missing, files)}
    lookup = AsyncMock(return_value=listing | dict.fromkeys(["s0.pdf"][:missing]))
    monkeypatch.setattr("pubmed_search.infrastructure.sources.figure_client.FigureClient.image_urls", lookup)

    how = 'read with --supplement all, or its number or name (get_fulltext: sections="supplement all")'
    assert f" | {said}; {how} | " in shell("fulltext", "PMC123")[1][2]
    lookup.assert_awaited_once()

    lookup.side_effect = OSError("no answer")
    assert f"; at https://pmc.ncbi.nlm.nih.gov/articles/PMC123/; {how} | " in shell("fulltext", "PMC123")[1][2]


def test_a_figure_caption_comes_with_the_address_of_its_image(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    figures = """<fig id="f1"><label>Fig 1</label><caption><p>Flow of patients.</p></caption><graphic xlink:href="a-g1"/></fig>
<fig id="f2"><label>Fig 2</label><caption><p>Survival.</p></caption><graphic xlink:href="a-g2"/></fig>
<fig id="f3"><label>Fig 3</label><caption><p>A video.</p></caption></fig></body>"""
    source = JATS.replace("<article>", '<article xmlns:xlink="http://www.w3.org/1999/xlink">').replace(
        "</body>", figures
    )
    monkeypatch.setattr(sys.modules[__name__], "JATS", source)
    lookup = AsyncMock(return_value={"a-g1": "https://files.example/a-g1.jpg", "a-g2": None})
    monkeypatch.setattr("pubmed_search.infrastructure.sources.figure_client.FigureClient.image_urls", lookup)

    text = "\n".join(shell("fulltext", "PMC123", "--section", "figures")[1])
    page = "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"
    assert "Flow of patients.\nImage: https://files.example/a-g1.jpg" in text
    assert f"Survival.\nImage: no address found; see {page}" in text
    assert f"A video.\nImage: none in the source; see {page}" in text
    assert lookup.await_args.kwargs["on_page"] is True

    # Pages are read for one requested article only, so in a batch the reader is told how to look there.
    text = "\n".join(shell("fulltext", "PMC123", "PMC124", "--section", "figures")[1])
    assert lookup.await_args.kwargs == {"others": [], "on_page": False}
    assert f"not in the PMC Open Access files; read this article alone to look on its page, {page}" in text

    # The lookup failed or took too long: nothing is known of the file.
    lookup.return_value = {}
    text = "\n".join(shell("fulltext", "PMC123", "--section", "figures")[1])
    assert f"Survival.\nImage: address not known, the lookup did not finish; retry, or see {page}" in text
    assert "no address found" not in text

    # PMC refused for the moment to show the page: that is known, and that asking at once does not help.
    lookup.return_value = {"a-g1": "https://files.example/a-g1.jpg", "a-g2": PAGE_REFUSED}
    code, out, err = shell("fulltext", "PMC123", "--section", "figures")
    line = f"Image: address not known, PMC answered with a browser check; ask again in a few minutes, or open {page}"
    assert code == 0 and f"Survival.\n{line}" in "\n".join(out)
    assert len([said for said in err if "browser check" in said]) == 1
    code, out, err = shell("fulltext", "PMC123", "--images", "--section", "fig 2", "-o", "ft/")
    assert code == 3 and out[0].endswith("\t0 images") and "images missing for 1" in err[-1]

    lookup.reset_mock()
    shell("fulltext", "PMC123", "--section", "methods")
    shell("fulltext", "PMC123", "--grep", "patients")
    lookup.assert_not_awaited()


def test_a_match_in_a_table_footnote_prints_its_sentence(
    shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    items = "; ".join(f"A{number}, a term that is spelled out here" for number in range(8))
    foot = f"<table-wrap-foot><p>Values are means. Model 2 was adjusted for age. {items}; BMI, body mass index.</p></table-wrap-foot>"
    monkeypatch.setattr(
        sys.modules[__name__], "JATS", JATS.replace("</table></table-wrap>", f"</table>{foot}</table-wrap>")
    )
    where = "PMC123\tResults > Table 1, text\t"
    assert shell("fulltext", "PMC123", "--grep", "Model 2")[1][1:] == [f"{where}Model 2 was adjusted for age.\t"]
    assert shell("fulltext", "PMC123", "--grep", "BMI")[1][1:] == [f"{where}BMI, body mass index.\t"]
    # What spans two sentences is still found.
    (line,) = shell("fulltext", "PMC123", "--grep", "means. Model")[1][1:]
    assert line.startswith(f"{where}Values are means. Model 2")


def test_notices_without_an_abstract_are_named_when_pmc_has_their_text(library: Library, shell: Any) -> None:
    """PMID 33632756 has no abstract; that of an erratum in Dovepress journals is only its own citation."""
    cites = "[This corrects the article DOI: 10.2147/IDR.S1.]."
    for pmid, kind, abstract, pmcid in (
        ("1", "Published Erratum", "", "PMC1"),
        ("2", "Published Erratum", cites, "PMC2"),
        ("3", "Published Erratum", "The dose was 5 mg.", "PMC3"),
        ("4", "Published Erratum", "", ""),
        ("5", RCT, "", "PMC5"),
    ):
        library.add(pmid, f"Record {pmid}", kind)
        library.records[pmid] |= {"abstract": abstract, "pmc_id": pmcid}
    code, out, err = shell("fetch", "1", "2", "3", "4", "5", "--fields", "pmid,abstract")
    assert code == 0 and len(out) == 6
    # The page in PMC, the only place for some of them, is read for one article and not for a batch.
    said = "no text of the change for 2 notices that PMC lists; read them one at a time with pubmed-search fulltext ID: 1 2"
    assert " ".join(err).count(said) == 1
    err = shell("fetch", "2", "3", "--fields", "pmid,abstract")[2]
    assert "no text of the change for 1 notice that PMC lists; read it with pubmed-search fulltext 2" in " ".join(err)
    # Not said when no abstract was asked for, or none is missing.
    assert "PMC lists" not in " ".join(shell("fetch", "1", "2")[2])
    assert "PMC lists" not in " ".join(shell("fetch", "3", "4", "5", "--fields", "pmid,abstract")[2])


def test_an_unchecked_retraction_status_is_incomplete(library: Library, shell: Any, article: list[Any]) -> None:
    library.broken = {"PubMed"}
    code, out, err = shell("fulltext", "PMC123", "--section", "methods")
    assert code == 3 and out[0] == "## Methods"
    assert "retraction status not checked: PubMed did not answer" in err[0]

    library.broken = set()
    del library.records["1"]
    code, _, err = shell("fulltext", "PMC123", "--section", "methods")
    assert code == 0 and "retraction status unknown" in err[0]


def test_an_identifier_in_a_reference_is_labelled_once() -> None:
    from pubmed_search.application.fulltext.sections import reference_section

    text = "Lee. doi: 10.1097/ALN.0005276. PMID 123"
    section = reference_section(
        [
            {"label": "1.", "text": text, "doi": "10.1097/aln.0005276", "pmid": "123"},
            {"label": "2", "text": "Wu. 10.1097/1234", "doi": "10.1097/123", "pmid": "123"},
        ]
    )
    assert section is not None
    assert section.content.splitlines() == [f"[1] {text}", "[2] Wu. 10.1097/1234 doi 10.1097/123 PMID 123"]


def test_a_batch_names_each_article_and_prints_it_as_soon_as_it_is_read(
    library: Library, shell: Any, article: list[Any], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient

    library.add("2", "Another trial")
    library.records["2"]["pmc_id"] = "PMC124"
    running = printed_before_last = 0

    class EuropePMC(EuropePMCClient):
        async def get_fulltext_xml(self, pmcid: str) -> str | None:
            nonlocal running, printed_before_last
            running += 1
            await asyncio.sleep(0.3 if pmcid == "PMC124" else 0)
            if pmcid == "PMC124":
                assert running == 2
                printed_before_last = len(capsys.readouterr().out)
            return JATS

    monkeypatch.setattr("pubmed_search.presentation.cli.fulltext.get_europe_pmc_client", EuropePMC)
    monkeypatch.setattr("pubmed_search.presentation.cli.fulltext._BATCH_HEDGE_SECONDS", 30.0)
    code, out, err = shell("fulltext", "PMC123", "PMC124", "--section", "methods")
    assert code == 0 and "2 of 2 articles read" in err[-1]
    assert printed_before_last > 0
    assert out[1] == "# A trial" and "PMC124" in out[3] and "## Methods" in out


def test_only_a_single_article_counts_as_an_explicit_read(library: Library, shell: Any, article: list[Any]) -> None:
    """The public PMC page may never be read for a batch."""
    shell("fulltext", "PMC123")
    code, _, err = shell("fulltext", "PMC123", "PMC999", "--toc")
    assert [request.explicit_article_read for request in article] == [True, False, False]
    assert code == 3 and "PMC999: PMC gave no text" in err[0] and "1 of 2 articles read" in err[-1]


# --- references --------------------------------------------------------------------------------


@pytest.fixture
def reference_shell(monkeypatch: pytest.MonkeyPatch, library: Library, shell: Any) -> Any:
    fake = FakePubMed([POLACK, WAKEFIELD, *NOTICES])
    fake.use_record_cache = lambda cache: None  # type: ignore[attr-defined]
    monkeypatch.setattr("pubmed_search.infrastructure.ncbi.LiteratureSearcher", lambda **_: fake)
    monkeypatch.setattr("pubmed_search.infrastructure.sources.get_crossref_client", lambda: FakeCrossref([]))
    return shell


def test_each_reference_gets_a_verdict(reference_shell: Any) -> None:
    wrong_year = POLACK_TEXT.replace("2020;", "2019;")
    listing = f"{POLACK_TEXT}\n{wrong_year}\n{WAKEFIELD_TEXT}\n{SMITHSON_TEXT}"
    code, out, err = reference_shell("check-refs", "-", stdin=listing)
    rows = [line.split("\t") for line in out]
    assert rows[0] == ["n", "verdict", "pmid", "wrong_fields", "detail", "reference", "number"]
    assert [row[:3] for row in rows[1:]] == [
        ["1", "OK", "33301246"],
        ["2", "FIX", "33301246"],
        ["3", "RETRACTED", "9500320"],
        ["4", "NOT_FOUND", ""],
    ]
    assert rows[1][3:5] == ["", ""] and rows[2][3] == "year" and "year 2019 -> 2020" in rows[2][4]
    assert "20137807" in rows[3][4] and "\\" not in rows[3][4]
    assert code == 1 and len(err) == 2
    assert "1 works match more than one reference: n 1, 2 PMID 33301246" in err[0]

    assert reference_shell("check-refs", "-", stdin=POLACK_TEXT)[0] == 0


def test_a_checked_list_shows_its_own_numbers(reference_shell: Any) -> None:
    listing = f"12. {POLACK_TEXT}\n14. {WAKEFIELD_TEXT}\n38. {SMITHSON_TEXT}"
    _, out, _ = reference_shell("check-refs", "-", stdin=listing)
    assert [(row.split("\t")[0], row.split("\t")[6]) for row in out[1:]] == [("1", "12"), ("2", "14"), ("3", "38")]


def test_a_long_list_says_how_far_it_is_and_what_it_repeats(reference_shell: Any) -> None:
    listing = "\n".join([WAKEFIELD_TEXT, *[POLACK_TEXT] * 51])
    _, out, err = reference_shell("check-refs", "-", stdin=listing)
    assert len(out) == 53 and "50 of 52 references checked" in err[0]
    # Across the batches, too.
    assert "n 2, 3, 4" in err[1] and "52 PMID 33301246" in err[1]
    assert not any("50 of 52" in line for line in reference_shell("check-refs", "-", "-q", stdin=listing)[2])


def test_a_checked_reference_is_structured_in_jsonl(reference_shell: Any) -> None:
    listing = f"{POLACK_TEXT.replace('2020;', '2019;')}\n{WAKEFIELD_TEXT}\n{SMITHSON_TEXT}"
    rows = [json.loads(line) for line in reference_shell("check-refs", "-", "--format", "jsonl", stdin=listing)[1]]
    wrong, retracted, unknown = rows
    assert [(item["field"], item["cited"], item["pubmed"]) for item in wrong["corrections"]] == [
        ("year", "2019", "2020")
    ]
    assert wrong["record"]["pmid"] == "33301246" and wrong["record"]["doi"] == POLACK["doi"]
    assert "every field compared matches" in retracted["detail"] and not retracted["corrections"]
    assert not any(row["differences"] for row in rows)
    assert "20137807" in [notice["pmid"] for notice in retracted["notices"]]
    assert unknown["record"] is None and not unknown["notices"]


def test_a_wrong_field_is_named_beside_a_retraction(reference_shell: Any) -> None:
    listing = WAKEFIELD_TEXT.replace("1998;", "1997;")
    assert listing != WAKEFIELD_TEXT
    _, out, err = reference_shell("check-refs", "-", stdin=listing)
    assert out[1].split("\t")[1:4] == ["RETRACTED", "9500320", "year"]
    assert "1 with a notice also have a wrong field" in err[-1]


def test_a_retracted_paper_cited_as_another_work_names_the_fields_that_differ(reference_shell: Any) -> None:
    listing = f"Pemberton MJ. Dietary zinc and wound healing in dogs. Lancet. 1998;351(9103):637-41. PMID: {WAKEFIELD['pmid']}"
    row = json.loads(reference_shell("check-refs", "-", "--format", "jsonl", stdin=listing)[1][0])
    assert row["verdict"] == "RETRACTED"
    assert {"first_author", "title"} <= set(row["wrong_fields"])


def test_two_references_on_one_line_are_unsure(reference_shell: Any) -> None:
    code, out, _ = reference_shell("check-refs", "-", stdin=f"{POLACK_TEXT} {WAKEFIELD_TEXT}")
    assert code == 1 and len(out) == 2
    assert out[1].split("\t")[1] == "UNSURE" and "holds more than one reference" in out[1]


def test_a_failed_quote_shows_what_the_record_says(library: Library, shell: Any) -> None:
    library.add("1", "A trial")
    library.records["1"]["abstract"] = "We gave 5 mg. Delirium fell from 12.1% to 8.5% with the drug. Costs rose."
    listing = "1\tDelirium fell from 12.1% to 9.5% with the drug\n1\tNobody was ever asked about sleep"
    out = shell("check-quotes", "-", stdin=listing)[1]
    assert '"Delirium fell from 12.1% to 8.5% with the drug."' in out[1]
    assert "nothing there is like it" in out[2]


def test_values_of_an_unconfirmed_match_are_no_corrections(reference_shell: Any) -> None:
    other = POLACK_TEXT.replace("Safety and Efficacy of the BNT162b2 mRNA Covid-19", "Storage of an Influenza")
    listing = f"PMID: {WAKEFIELD['pmid']}\n{other.replace('2020;', '2019;')} PMID: {POLACK['pmid']}"
    rows = [json.loads(line) for line in reference_shell("check-refs", "-", "--format", "jsonl", stdin=listing)[1]]
    assert "no field but the identifier was compared" in rows[0]["detail"]
    assert rows[1]["verdict"] == "UNSURE" and not rows[1]["corrections"]
    assert {"year", "title"} <= {item["field"] for item in rows[1]["differences"]}


def test_quotes_are_checked_against_pubmed(library: Library, shell: Any) -> None:
    library.add("1", "A trial")
    library.records["1"]["abstract"] = "Delirium fell to 8.5% with the drug."
    good, bad, gone = "1\tDelirium fell to 8.5%", "1\tDelirium rose to 9.5%", "99\tDelirium fell"
    code, out, err = shell("check-quotes", "-", stdin=f"pmid\tquote\n{good}\n{bad}\n{gone}\n")
    assert out[0].split("\t") == ["n", "verdict", "pmid", "detail", "quote"]
    assert [line.split("\t")[:3] for line in out[1:]] == [
        ["1", "OK", "1"],
        ["2", "FAIL", "1"],
        ["3", "NOT_FOUND", "99"],
    ]
    assert code == 1 and "3 quotes checked" in err[0]
    library.add("5", "A trial", "Retracted Publication")
    out = shell("check-quotes", "-", stdin="5\tA trial\n5\tinvented\n")[1]
    assert [line.split("\t")[1] for line in out[1:]] == ["RETRACTED", "RETRACTED"]
    assert "quote is verbatim" in out[1] and "quote is not verbatim" in out[2]
    assert shell("check-quotes", "-", stdin="\n".join([good] * 60))[0] == 0
    code, out, err = shell("check-quotes", "-", stdin=f"{good}\n12345678 no tab here\n")
    assert (code, out) == (2, []) and "line 2" in err[0]


def test_the_table_shows_the_start_of_a_reference_and_fields_print_it_whole(reference_shell: Any) -> None:
    wrong_year = POLACK_TEXT.replace("2020;", "2019;")
    _, out, err = reference_shell("check-refs", "-", stdin=wrong_year)
    shown = out[1].split("\t")[5]
    assert shown.endswith(" ...") and len(shown) < 70 and POLACK_TEXT.startswith(shown.removesuffix(" ..."))
    # The time says whether a longer list is worth waiting for.
    assert re.search(r" \| \d+ s$", err[0])

    _, out, _ = reference_shell("check-refs", "-", "--fields", "+reference", stdin=wrong_year)
    assert out[1].split("\t")[5] == wrong_year
    _, out, _ = reference_shell("check-refs", "-", "--fields", "n,reference,corrections", stdin=wrong_year)
    assert out[0].split("\t") == ["n", "reference", "corrections"]
    number, reference, corrections = out[1].split("\t")
    assert (number, reference) == ("1", wrong_year)
    assert json.loads(corrections) == [{"field": "year", "cited": "2019", "pubmed": "2020"}]
    _, out, _ = reference_shell("check-refs", "-", "--format", "jsonl", "--fields", "n,verdict", stdin=wrong_year)
    assert json.loads(out[0]) == {"n": 1, "verdict": "FIX"}
    code, out, err = reference_shell("check-refs", "-", "--fields", "title", stdin=wrong_year)
    assert (code, out) == (2, []) and "unknown field title" in err[0]


def test_a_pmid_without_a_tab_is_not_searched_for_as_a_quote(reference_shell: Any) -> None:
    for line in ("33301246 lower survival of patients with stroke", "33301246", "PMID: 33301246", "33301246\t"):
        code, out, err = reference_shell("check-quotes", "-", stdin=f"{line}\n")
        assert (code, out) == (2, []) and "line 1" in err[0] and "a tab and the quote" in err[0]


def test_a_line_that_starts_with_a_doi_is_no_numbered_item(reference_shell: Any) -> None:
    """Read as item 10 of a numbered list it would hide the retracted reference in the one before."""
    listing = f"References\n{POLACK_TEXT}\n{WAKEFIELD_TEXT}\n10.1056/NEJMoa2034577\n"
    code, out, _ = reference_shell("check-refs", "-", stdin=listing)
    assert code == 1
    rows = [line.split("\t") for line in out[1:]]
    assert [row[:3] for row in rows[:2]] == [["1", "OK", "33301246"], ["2", "RETRACTED", "9500320"]]
    assert [row[5] for row in rows[2:]] == ["10.1056/NEJMoa2034577"]


def test_an_invalid_reference_is_named_by_its_line_before_any_check(reference_shell: Any) -> None:
    code, out, err = reference_shell("check-refs", "-", stdin="\n".join([*[POLACK_TEXT] * 55, "x" * 30_000]))
    assert (code, out) == (2, []) and "reference entry 56" in err[0]


def test_a_long_reference_list_is_checked_to_the_end(reference_shell: Any) -> None:
    code, out, _ = reference_shell("check-refs", "-", stdin="\n".join([POLACK_TEXT] * 230))
    assert code == 0
    assert [line.split("\t")[:2] for line in out[1:]] == [[str(n), "OK"] for n in range(1, 231)]


# --- provider behaviour the command relies on ----------------------------------------------------


@pytest.mark.parametrize(("failures", "status", "requests"), [(2, 503, 3), (3, 503, 3), (1, 400, 1), (1, None, 1)])
async def test_icite_is_asked_again_only_after_a_transient_failure(
    monkeypatch: pytest.MonkeyPatch, failures: int, status: int | None, requests: int
) -> None:
    from pubmed_search.infrastructure.ncbi import icite

    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status is None:  # a caller has already waited for the whole client timeout
            raise httpx.ReadTimeout("", request=request)
        return httpx.Response(status if len(seen) <= failures else 200, json={"data": [{"pmid": 1}]})

    monkeypatch.setattr(icite, "RETRY_DELAYS", (0, 0))
    source = icite.ICiteMixin()
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        monkeypatch.setattr(source, "_get_icite_client", AsyncMock(return_value=client))
        if requests > failures:
            assert await source._fetch_icite_batch(["1"], ["pmid"]) == {"1": {"pmid": 1}}
        else:
            with pytest.raises(ServiceUnavailableError):
                await source._fetch_icite_batch(["1"], ["pmid"])
    assert len(seen) == requests


def test_every_language_of_a_record_is_listed(library: Library, shell: Any) -> None:
    from pubmed_search.infrastructure.ncbi.search import SearchMixin

    assert SearchMixin._extract_languages({"Language": ["fre", "eng"]}) == ["fre", "eng"]
    assert SearchMixin._extract_languages({}) == []
    library.add("1", "Paper")
    library.records["1"] |= {"language": "fre", "languages": ["fre", "eng"]}
    assert shell("fetch", "1", "--fields", "language")[1][1] == "fre|eng"


def test_the_online_date_is_kept_beside_the_issue_year(library: Library, shell: Any) -> None:
    from pubmed_search.infrastructure.ncbi.search import SearchMixin

    article = {"ArticleDate": [{"Year": "2020", "Month": "12", "Day": "5"}]}
    assert SearchMixin._extract_epub_date(article) == "2020-12-05"
    assert SearchMixin._extract_epub_date({}) == ""

    library.add("1", "Paper", year=2021)
    library.records["1"]["epub_date"] = "2020-12-05"
    assert shell("fetch", "1", "--fields", "year,epub_year")[1][1] == "2021\t2020"


# --- the process -------------------------------------------------------------------------------


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_a_full_disk_is_one_line_and_incomplete() -> None:
    code = (
        "from pubmed_search.presentation import cli\nfrom pubmed_search.presentation.cli.output import Output\n"
        "import sys\nasync def fake(args):\n    return Output(['data'], 'all')\n"
        "cli._run = fake\nsys.argv = ['pubmed-search', 'search', 'x']\ncli.run()"
    )
    with open("/dev/full", "w") as full:
        result = subprocess.run(
            [sys.executable, "-c", code], stdout=full, stderr=subprocess.PIPE, text=True, check=False
        )
    assert result.returncode == 3
    assert result.stderr == "pubmed-search: INCOMPLETE: stdout could not be written: No space left on device\n"


def test_a_bad_setting_names_the_variable_only(shell: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBMED_FULLTEXT_DEADLINE_SECONDS", "abc")
    code, _, err = shell("fetch", "1")
    assert code == 2 and "PUBMED_FULLTEXT_DEADLINE_SECONDS" in err[0] and "abc" not in err[0]


def _python(code: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False, **options)


def test_help_fits_a_screen_and_starts_without_the_server() -> None:
    result = _python(
        "import sys\nfrom pubmed_search.presentation.cli import run\nsys.argv = ['pubmed-search', '--help']\n"
        "try:\n    run()\nfinally:\n"
        "    loaded = {'mcp', 'Bio', 'httpx', 'pydantic', 'pubmed_search.presentation.mcp_server'} & set(sys.modules)\n"
        "    sys.stderr.write(repr(loaded))"
    )
    assert result.returncode == 0 and result.stderr == "set()"
    assert len(result.stdout.splitlines()) <= 30
    assert len(re.findall(r"^  (?:pubmed-search|cut) .+", result.stdout, re.MULTILINE)) == 3
    assert re.search(r"fulltext PMC\d+ PMC\d+ .*-o \w+/ ", result.stdout)  # Several articles in one run.


def test_the_examples_of_fulltext_read_several_articles_and_leave_out_parts(shell: Any, article: list[Any]) -> None:
    text = "\n".join(shell("fulltext", "-h")[1]).replace("\\\n", "")
    # Those that save the most reading stand above the options, where a reader of the first lines sees them.
    first = text[: text.index("positional arguments")]
    assert all(option in first for option in ("--images", "--table all", "--grep", "--fields +cites"))
    assert "Row 1 of a table" not in first
    examples = re.findall(r"^  pubmed-search .+", text, re.MULTILINE)
    every, table, passages, files, parts = (shlex.split(line, comments=True)[1:] for line in examples)
    assert build_parser("0").parse_args(table).table == ["all"]
    assert build_parser("0").parse_args(passages).fields == "+cites"
    assert build_parser("0").parse_args(files).supplement == "all"
    read = build_parser("0").parse_args(every)
    assert len(read.ids) > 1 and read.out_is_directory and read.images
    read = build_parser("0").parse_args(parts)
    assert len(read.ids) > 1 and read.skip == ["introduction", "discussion", "back matter", "references"]

    code, out, err = shell("fulltext", "PMC123", *(word for name in read.skip for word in ("--skip", name)))
    # A heading that no name covers stays, and a part that the article lacks is no error.
    assert (
        code == 0
        and len(err) == 2
        and [line for line in out if line.startswith("## ")]
        == [
            "## Abstract",
            "## Methods",
            "## Results",
            "## Results > Table 1",
            "## Supplement",
        ]
    )


def test_no_command_imports_the_server() -> None:
    result = _python(
        "import sys\nimport pubmed_search.presentation.cli as c\nfrom importlib import import_module\n"
        "[import_module('.' + module, c.__name__) for module, _ in c._COMMANDS.values()]\n"
        "print({'mcp', 'pubmed_search.presentation.mcp_server'} & set(sys.modules))"
    )
    assert result.stdout.strip() == "set()", result.stderr


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_a_reader_that_stops_early_is_no_error() -> None:
    code = (
        "import sys\nfrom pubmed_search.presentation import cli\nfrom pubmed_search.presentation.cli.output import Output\n"
        "async def fake(args):\n    return Output((f'{n:09}' for n in range(200000)), '200000 lines')\n"
        "cli._run = fake\nsys.argv = ['pubmed-search', 'search', 'x']\ncli.run()"
    )
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert process.stdout is not None and process.stderr is not None
    assert process.stdout.readline() == "000000000\n"
    process.stdout.close()
    assert process.stderr.read() == "pubmed-search: 200000 lines\n"
    assert process.wait(timeout=30) == 0


def test_an_incomplete_command_does_not_wait_for_the_request_that_hangs() -> None:
    code = (
        "import asyncio, sys, time\nfrom pubmed_search.presentation import cli\n"
        "from pubmed_search.presentation.cli.output import Output\n"
        "async def fake(args):\n    asyncio.get_running_loop().run_in_executor(None, time.sleep, 60)\n"
        "    return Output(['row'], '1 of 2', code=3, problems=['a source failed'])\n"
        "cli._run = fake\nsys.argv = ['pubmed-search', 'search', 'x']\ncli.run()"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=False)
    assert (done.returncode, done.stdout) == (3, "row\n") and "INCOMPLETE" in done.stderr


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_ctrl_c_ends_at_once_while_a_request_is_running() -> None:
    code = (
        "import asyncio, sys, time\nfrom pubmed_search.presentation import cli\n"
        "async def fake(args):\n    print('started', flush=True)\n    await asyncio.to_thread(time.sleep, 60)\n"
        "cli._run = fake\nsys.argv = ['pubmed-search', 'search', 'x']\ncli.run()"
    )
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert process.stdout is not None
    process.stdout.readline()
    started = time.monotonic()
    process.send_signal(signal.SIGINT)
    _, errors = process.communicate(timeout=30)
    assert process.returncode == 130 and time.monotonic() - started < 10
    assert errors == "pubmed-search: interrupted\n"


#: A PubMed that answers for the links and the first 500 records, and then hangs in a worker thread.
_SLOW_LIBRARY = """
import asyncio, sys, time
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids
from pubmed_search.presentation import cli
import pubmed_search.infrastructure.ncbi as ncbi
class Slow:
    def __init__(self, **_): pass
    def use_record_cache(self, _): pass
    async def get_linked_lists(self, pmids, relation):
        if HANG_AT == 'links': await self.hang()
        return {p: LinkedPmids(tuple(str(n) for n in range(1000, 1750))) for p in pmids}
    async def get_citation_metrics(self, pmids, fields=None): return {p: {'pmid': p, 'citation_count': 1} for p in pmids}
    async def fetch_details(self, pmids, **_):
        if HANG_AT == 'records' and '1000' not in pmids: await self.hang()
        return [{'pmid': p, 'title': 'T' * TITLE + p, 'epub_date': ''} for p in pmids]
    async def get_recorded_citations(self, citations): return {p: tuple(c) for p, c in citations.items()}
    async def hang(self):
        print('hanging', file=sys.stderr, flush=True)
        await asyncio.to_thread(time.sleep, 60)
ncbi.LiteratureSearcher = Slow
cli._PROGRESS_SECONDS = (0.2, 60)
cli._STUCK_SECONDS = 2.0
finish = cli._finish
def slowly(args, output):
    print('finishing', file=sys.stderr, flush=True)
    end = time.monotonic() + WRITE_SECONDS
    while time.monotonic() < end: time.sleep(0.05)
    return finish(args, output)
cli._finish = slowly
sys.argv = ['pubmed-search', 'refs', '1', '--fields', 'pmid,title']
cli.run()
"""


def _slow_command(
    tmp_path: Path, hang_at: str, *, write_seconds: float = 0, title: int = 1, terminal: int | None = None
) -> subprocess.Popen[str]:
    # A session leader without a terminal takes the first one it opens as its own.
    own = "import os; os.open(os.ttyname(0), os.O_RDWR)\n" if terminal is not None else ""
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            f"{own}HANG_AT, WRITE_SECONDS, TITLE = {hang_at!r}, {write_seconds}, {title}\n{_SLOW_LIBRARY}",
        ],
        stdin=subprocess.DEVNULL if terminal is None else terminal,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PUBMED_DATA_DIR": str(tmp_path)},
        start_new_session=terminal is not None,
    )


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("hang_at", ["links", "records"])
def test_a_time_limit_leaves_the_rows_that_are_known(tmp_path: Path, hang_at: str) -> None:
    process = _slow_command(tmp_path, hang_at)
    assert process.stderr is not None
    seen = ""
    while "s, reading" not in seen:
        seen = process.stderr.readline()
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    out, err = process.communicate(timeout=30)
    assert process.returncode == 3 and time.monotonic() - started < 10
    if hang_at == "links":
        assert "reading reference lists 0 of 1" in seen and out == ""
        assert err.splitlines()[-1] == "pubmed-search: INCOMPLETE: interrupted while reading reference lists 0 of 1"
        return
    rows = out.splitlines()
    assert "reading PubMed records 500 of 750" in seen and len(rows) == 751
    assert (rows[1], rows[500], rows[501]) == ("1000\tT1000\t1", "1499\tT1499\t1", "1500\t\t1")
    assert "PubMed did not return 250 records" in err
    assert "(interrupted); their rows have only the PMID" in err and "INCOMPLETE" in err.splitlines()[-1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("hang_at", ["records", "nowhere"])
def test_more_signals_do_not_lose_a_result_that_is_being_written(tmp_path: Path, hang_at: str) -> None:
    """``timeout`` signals its child and then the group, and uvx passes each signal on."""
    process = _slow_command(tmp_path, hang_at, write_seconds=1)
    assert process.stderr is not None
    cut = hang_at == "records"
    while ("s, reading" if cut else "finishing") not in process.stderr.readline():
        pass
    for number in (signal.SIGTERM, signal.SIGTERM, signal.SIGINT, signal.SIGTERM):
        process.send_signal(number)
        time.sleep(0.1)
    out, err = process.communicate(timeout=30)
    assert process.returncode == (3 if cut else 0)
    assert len(out.splitlines()) == 751
    assert ("their rows have only the PMID" in err) == cut


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_a_result_nobody_reads_does_not_outlive_its_time_limit(tmp_path: Path) -> None:
    """``Popen(stdout=PIPE)``, then ``terminate()`` and ``wait()``, with more output than a pipe holds."""
    process = _slow_command(tmp_path, "nowhere", title=1_000)
    assert process.stderr is not None and process.stdout is not None
    while "finishing" not in process.stderr.readline():
        pass
    time.sleep(1)
    process.terminate()
    assert process.wait(timeout=20) == 3
    assert "the output is no longer read" in process.stderr.read()
    # A reader that is only late gets everything.
    process = _slow_command(tmp_path, "nowhere", title=1_000)
    assert process.stderr is not None
    while "finishing" not in process.stderr.readline():
        pass
    process.terminate()
    time.sleep(1)
    out, _ = process.communicate(timeout=30)
    assert process.returncode == 0 and len(out.splitlines()) == 751


@pytest.mark.skipif(sys.platform != "linux", reason="opens a controlling terminal the Linux way")
def test_ctrl_c_at_a_terminal_still_ends_a_result_that_is_being_written(tmp_path: Path) -> None:
    import pty

    keyboard, terminal = pty.openpty()
    process = _slow_command(tmp_path, "records", write_seconds=30, terminal=terminal)
    os.close(terminal)
    assert process.stderr is not None
    while "s, reading" not in process.stderr.readline():
        pass
    process.send_signal(signal.SIGTERM)
    while "finishing" not in process.stderr.readline():
        pass
    os.write(keyboard, b"\x03")
    _, err = process.communicate(timeout=20)
    os.close(keyboard)
    assert process.returncode == 130 and err == "pubmed-search: interrupted\n"


def test_a_cell_never_breaks_a_line() -> None:
    assert cell("a\t\n\u2028b") == "a b"
    assert cell(0) == "0" and cell(None) == ""


def test_an_interrupted_write_keeps_the_old_file(tmp_path: Path) -> None:
    from pubmed_search.presentation.cli.output import write_file

    target = tmp_path / "found.tsv"
    target.write_text("old\n", encoding="utf-8")

    def lines() -> Any:
        yield "new"
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_file(target, lines())
    assert target.read_text(encoding="utf-8") == "old\n"
    assert [path.name for path in tmp_path.iterdir()] == ["found.tsv"]


@pytest.mark.parametrize("wanted", ["follow-up", "follow\u2010up"])
def test_a_record_pattern_finds_words_as_typed_and_shows_them_as_published(wanted: str) -> None:
    from pubmed_search.application.record_filter import matching_text, text_pattern

    values = {"title": "Outcomes", "abstract": "We enrolled 40. Median follow\u2010up was 2 years. No harm."}
    assert matching_text(text_pattern(wanted), values) == ["abstract: Median follow\u2010up was 2 years."]


def test_count_says_once_what_pubmed_did_not_search_with(library: Library, shell: Any) -> None:
    query = '(gout OR psoriasis)[tiab] AND "barking cough*"[tiab:~3]'
    library.diagnostics[query] = {
        "query_translation": '("gout"[All Fields] OR "psoriasis"[All Fields]) AND "barking cough*"[Title/Abstract]',
        "provider_errors": {"fields_not_found": ["tiab"], "phrases_not_found": ["zzq"]},
    }
    _, out, err = shell("count", query)
    assert "[tiab]" in dict(zip(*(line.split("\t") for line in out), strict=True))["not_found"]
    assert [line for line in err if "[tiab] behind a parenthesis" in line] == [
        "pubmed-search: line 1: PubMed ignored [tiab] behind a parenthesis: terms inside it without a tag of their own "
        "were searched without a field. Tag every term"
    ]
    assert sum("ignored the distance" in line for line in err) == 1
    assert "pubmed-search: PubMed did not find or use these terms: line 1: zzq" in err


def test_sources_lists_every_service_without_a_request_or_a_secret(shell: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_request(*_: Any, **__: Any) -> httpx.Response:
        raise AssertionError("sources is offline")

    monkeypatch.setattr(httpx.AsyncClient, "send", no_request)
    monkeypatch.setenv("CORE_API_KEY", "a-secret")
    code, out, err = shell("sources")
    assert code == 0
    assert out[0].split("\t") == list(SERVICE_COLUMNS)
    assert len(out) - 1 == len(EXTERNAL_SERVICES) and "a-secret" not in "\n".join(out)
    assert err[-1].startswith(f"pubmed-search: {len(EXTERNAL_SERVICES)} services: ")

    rows = [json.loads(line) for line in shell("sources", "--role", "fulltext", "--format", "jsonl")[1]]
    assert [row["key"] for row in rows[:3]] == ["pmc_open_data", "ncbi_pmc", "europe_pmc_files"]
    assert all("fulltext" in row["roles"] for row in rows)


def test_the_roles_the_command_takes_are_those_of_the_catalog() -> None:
    assert tuple(ROLES) == SERVICE_ROLES
