"""``pubmed-search``: what a shell sees on stdout and stderr, and the exit code, with faked providers."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest

from pubmed_search.application.search import complete_set
from pubmed_search.domain.value_objects.linked_pmids import LinkedPmids
from pubmed_search.presentation import cli
from pubmed_search.presentation.cli.output import cell
from pubmed_search.shared.exceptions import ServiceUnavailableError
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
    from collections.abc import Callable, Sequence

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

    async def get_pubmed_links(self, pmids: Sequence[str], relation: str) -> dict[str, tuple[str, ...]]:
        if "PubMed" in self.broken:
            raise ServiceUnavailableError("down", service="PubMed")
        return {pmid: (await self.get_linked_pmids(pmid, relation)).pmids for pmid in pmids}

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
            low_year, high_year = options.get("min_year") or 0, options.get("max_year") or 9999
            hits = [pmid for pmid in hits if low_year <= int(self.records[pmid]["year"]) <= high_year]
            if asked := set(re.findall(r"(\d+)\[uid\]", query)) - set(re.findall(r":(\d+)\[uid\]", query)):
                hits = [pmid for pmid in hits if pmid in asked]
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
    assert out[1] == "records\t2" and "retracted\t1\tnotice 77" in out and "type\treview\t1" in out
    assert len((tmp_path / "found.tsv").read_text(encoding="utf-8").splitlines()) == 3


def test_the_page_is_stated_and_all_takes_the_whole_set(library: Library, shell: Any) -> None:
    for pmid in range(1, 61):
        library.add(str(pmid), f"Paper {pmid}", cited=pmid)

    code, out, err = shell("search", "topic")
    assert (code, len(out)) == (0, 51)
    assert err == ["pubmed-search: 50 of 60 records | ran: topic"]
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
    for command in (("search", "tea"), ("citing", "9")):
        assert "1 more read as meta by title or abstract" in shell(*command, "--type", "meta")[2][0]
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
    monkeypatch.setattr("pubmed_search.presentation.cli.records.MAX_READ", 1)
    for pmid in "123":
        library.add(pmid, "A randomized trial of the drug", *([RCT] if pmid == "1" else []))
    code, _, err = shell("search", "drug", "--type", "rct")
    assert code == 0
    assert "2 records use words of rct but are not tagged so" in err[0] and "is unknown" in err[0]


def test_a_long_query_is_cut_on_stderr_but_whole_in_count(library: Library, shell: Any) -> None:
    query = " OR ".join(f"term{number}[tiab]" for number in range(60))
    library.hits = {query: ["1"]}
    library.add("1", "term1")
    library.diagnostics[query] = {
        "translation_set": [{"from": "a", "to": "b"}],
        "provider_errors": {"phrases_not_found": [f"gone{number}" for number in range(9)]},
    }
    code, _, err = shell("search", query)
    assert code == 0 and len(err) == 2 and all(len(line) < 700 for line in err)
    assert "did not find 9 terms" in err[0] and "gone0" in err[0] and "gone8" not in err[0]
    assert f"({len(query):,} characters)" in err[1] and "pubmed-search count" in err[1]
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
    assert {f"PubMed tag\t{tag}\t1" for tag in (RCT, "Meta-Analysis", "Systematic Review")} <= {*out}
    assert "1 without an iCite citation count: 2" in err[-1]
    out = shell("fetch", "1", "2", "--fields", "pmid,title", "-o", str(tmp_path / "b.tsv"))[1]
    assert not [line for line in out if line.startswith(("type", "PubMed tag"))]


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

    library.hits["delirium"] = ["2", "3"]
    _, out, err = shell("citing", "1", "--match", "delirium[mesh]", "--fields", "pmid")
    assert [line.split("\t")[0] for line in out[1:]] == ["3", "2"] and "3 before the filters" in err[-1]
    assert shell("citing", "1", "--all", "-n", "1")[0] == 2
    # An unset variable in a script gives an empty query; all records came back as if they matched it.
    for empty in ("", "   "):
        code, out, err = shell("citing", "1", "--match", empty, "--fields", "pmid")
        assert (code, out) == (2, []) and "the query is empty" in err[-1]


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
        (("shared", "1", "2"), "cited_in_set cited_by co_published"),
        (("expand", "--included", "1", "--screened", "2"), "score cites cited_by similar_to"),
    ):
        _, out, _ = shell(*command, "--fields", "pmid,title")
        assert out[0].split("\t") == ["pmid", "title", *columns.split()], command
        shown = shell(command[0], "--help")[1]
        assert all(name in " ".join(shown) for name in columns.split()), command


def test_a_record_without_a_type_is_named_as_the_file_shows_it(library: Library, shell: Any) -> None:
    library.add("1", "Paper")
    assert shell("fetch", "1", "--fields", "type")[1][1] == ""
    out = shell("fetch", "1", "-o", "found.tsv")[1]
    assert "type\tno type (empty cell)\t1" in out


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
    for pmid in range(1, 451):
        library.add(str(pmid), "Paper")
    library.unread = {"250"}

    code, out, err = shell("search", "topic", "--all")
    assert code == 3
    assert len(out) == 451
    assert out[1].endswith("\tPaper") and out[250] == "250\t\t\t\t\t0\t"
    assert "PubMed did not return 200 records" in err[0]
    assert err[-1].startswith("pubmed-search: INCOMPLETE: 250 of 450 records")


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


def test_papers_without_a_reference_list_share_one_line(library: Library, shell: Any) -> None:
    for pmid in range(1, 11):
        library.add(str(pmid), "Paper", cites=["99"] if pmid < 3 else [])
    library.add("99", "The root")
    err = shell("shared", *map(str, range(1, 11)))[2]
    assert "8 of 10 papers have no reference list: 3, 4, 5, 6, 7, ..." in err[0] and len(err) == 2


def test_an_icite_outage_is_not_an_empty_reference_list(library: Library, shell: Any) -> None:
    library.add("1", "Paper", cites=["3"])
    library.add("2", "Paper", cites=["3"])
    library.broken = {"iCite"}
    for options in ((), ("--edges",)):
        code, out, err = shell("shared", "1", "2", *options)
        assert (code, out) == (3, []) and "INCOMPLETE" in err[-1]


def test_records_not_read_are_not_counted_as_unclassified(library: Library, shell: Any) -> None:
    for pmid in range(1, 451):
        library.add(str(pmid), "A review", "Review")
    library.unread = {"250"}
    out = shell("search", "topic", "--all", "-o", "found.tsv")[1]
    assert "type\treview\t250" in out and "type\tnot read\t200" in out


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
            return JATS if pmcid == "PMC123" else None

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
    assert out[0] == "# A trial" and "PMID 1" in out[2] and "no retraction" in out[2]
    assert text.count("Filler sentence.") == 5000 and "Costs rose." in text


def test_parts_of_an_article(library: Library, shell: Any, article: list[Any]) -> None:
    toc = [line.split("\t") for line in shell("fulltext", "PMC123", "--toc")[1]]
    assert toc[0] == ["id", "section", "chars", "table_rows"]
    assert ["PMC123", "Results > Table 1", "3"] in [[*row[:2], row[3]] for row in toc]
    assert toc[-1][1] == "References" and "123" in shell("fulltext", "PMC123", "--section", "references")[1][-1]
    assert shell("fulltext", "PMC123", "--grep", "Table 6")[1][1].startswith("PMC123\tSupplement\t")

    code, out, _ = shell("fulltext", "PMC123", "--table", "1", "--format", "tsv")
    assert (code, out) == (0, ["Outcome\tDrug\tControl", "Delirium | any\t8.5%\t12.1%", "Death\t\t1%"])

    out = shell("fulltext", "PMC123", "--grep", r"8\.5%")[1]
    assert out == [
        "id\twhere\ttext",
        "PMC123\tResults\tDelirium fell to 8.5%.",
        "PMC123\tResults > Table 1, row 2\tDelirium | any | 8.5% | 12.1%",
    ]

    code, out, err = shell("fulltext", "PMC123", "--section", "methods", "--section", "Appendix")
    assert code == 3
    assert out == ["## Methods", "", "We used 5 mg. Patients were blinded."]
    assert "no section 'Appendix'" in err[0] and "Results" in err[0]
    assert "it has: Results > Table 1" in shell("fulltext", "PMC123", "--table", "9")[2][0]

    code, out, _ = shell("fulltext", "PMC123", "--table", "1", "--section", "methods", "--format", "jsonl")
    assert code == 0 and [json.loads(line)["section"] for line in out] == ["Methods", "Results > Table 1"]


def test_grep_counts_the_reference_list_and_a_part_names_its_article(shell: Any, article: list[Any]) -> None:
    code, out, err = shell("fulltext", "PMC123", "--grep", "Lancet")
    assert (code, out) == (0, ["id\twhere\ttext"])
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
    assert err[0].endswith("PMC123: no Table 2, Table 3; it has: Results > Table 1; Results > Table S1")
    assert len(err) == 2 and len(two_tables) == 1

    # What is asked for beside "all" is not dropped.
    code, out, err = shell("fulltext", "PMC123", "--table", "all,99", "--format", "tsv")
    assert code == 3 and len(out) == 5 and "no Table 99" in err[0]

    # The format follows the request, not what the article turns out to have.
    assert shell("fulltext", "PMC123", "--table", "1", "--format", "tsv")[1][0] == "Outcome\tDrug\tControl"
    assert shell("fulltext", "PMC123", "--table", "1,9", "--format", "tsv")[1][0].startswith("Table 1\t")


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
    assert code == 3 and "PMC999: no readable full text" in err[0] and "1 of 2 articles read" in err[-1]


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
    assert rows[0] == ["n", "verdict", "pmid", "wrong_fields", "detail", "reference"]
    assert [row[:3] for row in rows[1:]] == [
        ["1", "OK", "33301246"],
        ["2", "FIX", "33301246"],
        ["3", "RETRACTED", "9500320"],
        ["4", "NOT_FOUND", ""],
    ]
    assert rows[1][3:5] == ["", ""] and rows[2][3] == "year" and "year 2019 -> 2020" in rows[2][4]
    assert "20137807" in rows[3][4] and "\\" not in rows[3][4]
    assert code == 1 and len(err) == 1

    assert reference_shell("check-refs", "-", stdin=POLACK_TEXT)[0] == 0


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
    code, out, err = shell("check-quotes", "-", stdin=f"{good}\nno tab here\n")
    assert (code, out) == (2, []) and "line 2" in err[0]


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
    assert len(re.findall(r"^  (?:pubmed-search|cut) .+", result.stdout, re.MULTILINE)) == 2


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
