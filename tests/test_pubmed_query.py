"""One check decides what PubMed is given for a caller's text, whichever tool or command sent it."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.pubmed_query import (
    operator_note,
    pubmed_query,
    require_operators_read,
    without_misread_names,
)
from pubmed_search.application.unified.request import normalize_unified_search_request
from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.presentation.cli.strategy import checked_query
from pubmed_search.shared.exceptions import PublicRequestError


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("ketamine[tiab] AND (NOT review[pt])", "ketamine[tiab] AND (all[sb] NOT review[pt])"),
        ("NOT review[pt]", "all[sb] NOT review[pt]"),
        ("not (review)", "all[sb] not (review)"),
        ("a[ti] OR (NOT(b[ti] OR c[ti]))", "a[ti] OR (all[sb] NOT(b[ti] OR c[ti]))"),
        ("operating room (OR) noise", "operating room noise"),
    ],
)
def test_what_pubmed_would_drop_is_written_so_that_it_runs(given: str, sent: str) -> None:
    assert pubmed_query(given) == sent
    assert pubmed_query(sent) == sent


@pytest.mark.parametrize(
    "query",
    [
        "a[ti] NOT (b[ti] OR c[ti])",
        '"not invented here"[ti]',
        '"operating room (OR)"[ti] AND noise[ti]',
        "ketamine and not cancer",  # PubMed runs this one as NOT
        "depression not responding to SSRIs",
        "tumor (not otherwise specified)",
        "ketamine midazolam",
    ],
)
def test_what_pubmed_reads_as_meant_is_unchanged(query: str) -> None:
    assert pubmed_query(query) == query


@pytest.mark.parametrize(
    "query",
    [
        "ketamine[tiab] AND (OR review[pt])",
        "ketamine[tiab] AND (review[pt] NOT)",
        "ketamine[tiab] AND NOT review[pt]",
        "ketamine[tiab] and not review[pt]",
        "ketamine[tiab] AND (NOT review[pt] OR letter[pt])",
        "ketamine AND",
        "(ketamine AND midazolam",
    ],
)
def test_what_has_no_single_reading_is_refused_everywhere(query: str) -> None:
    with pytest.raises(PublicRequestError):
        pubmed_query(query)
    with pytest.raises(PublicRequestError, match="line drug: "):
        checked_query(query, "drug")
    for options in (None, "all", "pmids", "purpose:counter"):
        with pytest.raises(PublicRequestError, match="query: "):
            normalize_unified_search_request(query=query, sources="pubmed", options=options)


async def test_analyze_search_query_shows_the_query_sent_or_the_refusal() -> None:
    from pubmed_search.presentation.mcp_server import create_server

    server = create_server()
    shown = await server.call_tool("analyze_search_query", {"query": "ketamine[tiab] AND (NOT review[pt])"})
    assert "ketamine[tiab] AND (all[sb] NOT review[pt])" in shown.content[0].text  # type: ignore[union-attr]
    refused = await server.call_tool("analyze_search_query", {"query": "ketamine[tiab] AND (OR review[pt])"})
    assert "after an opening bracket" in refused.content[0].text  # type: ignore[union-attr]


def test_an_operator_pubmed_searched_as_text_is_refused_after_the_search() -> None:
    query = "ketamine[tiab] Not review[pt]"
    translation = '"ketamine"[Title/Abstract] AND "Not"[All Fields] AND "review"[Publication Type]'
    with pytest.raises(PublicRequestError, match="Not"):
        require_operators_read(query, [], translation)
    require_operators_read('"Not invented here"[ti]', [], '"not invented here"[Title]')
    require_operators_read("ketamine[tiab] AND midazolam", ["and"], "")


def test_a_plain_not_that_pubmed_runs_as_not_is_said() -> None:
    diagnostics = PubMedQueryDiagnostics.from_dict({"query_translation": "", "warning_list": {}, "error_list": {}})
    assert "'responding' are left out" in str(operator_note("depression not responding to SSRIs", diagnostics))
    assert operator_note("ketamine[tiab] NOT review[pt]", diagnostics) is None
    assert operator_note('"not invented here"', diagnostics) is None


def test_words_read_as_an_author_lose_only_the_function_word() -> None:
    translation = '"stroke"[All Fields] AND young, in[Author] AND "adults"[All Fields]'
    assert without_misread_names("stroke in young adults", translation) == "stroke young adults"
    assert without_misread_names("(treat a cough) AND humans[mh]", "treat a[Author]") == "(treat cough) AND humans[mh]"
    assert without_misread_names("stroke smith j", "smith j[Author]") is None
    assert without_misread_names('"stroke in young"', translation) is None


def _reply(count: int, translation: str) -> dict[str, Any]:
    return {"Count": str(count), "IdList": ["1"] * min(count, 1), "RetMax": "1", "QueryTranslation": translation}


async def test_both_pubmed_entry_points_search_again_without_the_misread_word() -> None:
    sent: list[str] = []

    def esearch(**kwargs: Any) -> AsyncMock:
        sent.append(kwargs["term"])
        return AsyncMock(close=lambda: None)

    def read(_handle: Any) -> dict[str, Any]:
        return _reply(0, "stroke AND young, in[Author]") if " in " in sent[-1] else _reply(7, "stroke AND young")

    searcher = LiteratureSearcher(email="tests@example.org")
    with (
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.esearch", side_effect=esearch),
        patch("pubmed_search.infrastructure.ncbi.batch.Entrez.read", side_effect=read),
        patch.object(searcher, "fetch_details", AsyncMock(return_value=[{"pmid": "1", "title": "t"}])),
    ):
        snapshot = await searcher.esearch_snapshot("stroke in young adults", retmax=0, use_history=False)
        page = await searcher.search_page("stroke in young adults", limit=1)
    assert snapshot["count"] == 7 and snapshot["physical_query"] == "stroke young adults"
    assert page.total == 7 and page.metadata["physical_query"] == "stroke young adults"
    assert json.dumps(sent) == json.dumps(["stroke in young adults", "stroke young adults"] * 2)
