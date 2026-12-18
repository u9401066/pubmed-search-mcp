"""The PubMed scope-filter vocabulary has one owner and every reader agrees with it.

``domain.value_objects.pubmed_filters.PUBMED_SCOPE_FILTERS`` holds each
filter key, its canonical values and the PubMed clause each value adds. The
unified_search parser, the pipeline action contracts and the NCBI client read
it; the pipeline's static ``Literal`` aliases are the one copy, kept equal here.
"""

from __future__ import annotations

from typing import get_args

import pytest

from pubmed_search.application.pipeline import action_contracts
from pubmed_search.application.pipeline.action_contracts import BlockAnalysisParams, SearchParams
from pubmed_search.application.unified.helpers import _parse_filters_detailed
from pubmed_search.application.unified.request import normalize_unified_search_request
from pubmed_search.domain.value_objects.pubmed_filters import PUBMED_SCOPE_FILTER_KEYS, PUBMED_SCOPE_FILTERS
from pubmed_search.infrastructure.ncbi.search import scope_filter_clauses

PIPELINE_ALIASES = {
    "age_group": action_contracts.AgeGroup,
    "sex": action_contracts.Sex,
    "species": action_contracts.Species,
    "language": action_contracts.Language,
    "clinical_query": action_contracts.ClinicalQuery,
}


def test_pipeline_literals_match_the_vocabulary() -> None:
    assert tuple(PIPELINE_ALIASES) == PUBMED_SCOPE_FILTER_KEYS
    for key, alias in PIPELINE_ALIASES.items():
        assert set(get_args(alias)) == PUBMED_SCOPE_FILTERS[key].values, key


@pytest.mark.parametrize("model", [SearchParams, BlockAnalysisParams])
def test_pipeline_filtering_actions_accept_every_vocabulary_key(model: type) -> None:
    assert set(PUBMED_SCOPE_FILTER_KEYS) <= set(model.model_fields)


@pytest.mark.parametrize("key", PUBMED_SCOPE_FILTER_KEYS)
def test_unified_parser_accepts_each_value_and_names_the_key_when_rejecting(key: str) -> None:
    scope = PUBMED_SCOPE_FILTERS[key]
    for value in scope.values:
        assert _parse_filters_detailed(f"{key}:{value}") == ({key: value}, ())
    assert _parse_filters_detailed(f"{key}:not_a_value") == ({}, (f"unsupported {scope.label} filter 'not_a_value'",))


@pytest.mark.parametrize("key", PUBMED_SCOPE_FILTER_KEYS)
def test_ncbi_client_adds_the_vocabulary_clause(key: str) -> None:
    for value, clause in PUBMED_SCOPE_FILTERS[key].clauses.items():
        assert scope_filter_clauses(**{key: value}) == [clause]


def test_request_reports_scope_filters_in_vocabulary_order() -> None:
    filters = ",".join(
        f"{key}:{sorted(PUBMED_SCOPE_FILTERS[key].values)[0]}" for key in reversed(PUBMED_SCOPE_FILTER_KEYS)
    )
    request = normalize_unified_search_request(query="sepsis", filters=filters)

    assert tuple(request.advanced_filters) == PUBMED_SCOPE_FILTER_KEYS
