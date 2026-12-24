"""Deterministic and privacy-safe Unified Search enrichment regressions."""

from __future__ import annotations

import copy
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from pubmed_search.application.search.query_analyzer import QueryAnalyzer
from pubmed_search.application.search.result_aggregator import (
    AggregationStats,
    RankingConfig,
    ResultAggregator,
)
from pubmed_search.application.session.artifact_envelope import build_unified_search_artifact_envelope
from pubmed_search.application.unified.execution import _rank_articles_deterministically
from pubmed_search.domain.entities.article import (
    OpenAccessLink,
    OpenAccessStatus,
    SourceMetadata,
    UnifiedArticle,
)
from pubmed_search.domain.services.article_mapper import article_from_europe_pmc, article_from_openalex
from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
from pubmed_search.infrastructure.sources.unified_enrichment import (
    ArticleEnrichmentPatch,
    EnrichmentOutcome,
    EnrichmentReport,
    _apply_enrichment_outcomes,
    _enrich_with_crossref,
    run_unified_enrichments,
)
from pubmed_search.presentation.mcp_server.tools.unified_formatting import _format_as_json, _format_unified_results


@pytest.mark.asyncio
async def test_crossref_partial_failure_returns_patches_without_in_task_mutation() -> None:
    articles = [
        UnifiedArticle(title="First", primary_source="pubmed", doi="10.1000/first"),
        UnifiedArticle(title="Second", primary_source="pubmed", doi="10.1000/second"),
    ]
    client = AsyncMock()

    async def _get_work(doi: str):
        if doi.endswith("second"):
            raise RuntimeError(
                "token=super-secret https://provider.invalid/work?api_key=super-secret /srv/private/key.json"
            )
        return {
            "DOI": doi,
            "title": ["Crossref title"],
            "is-referenced-by-count": 42,
        }

    client.get_work.side_effect = _get_work
    with patch(
        "pubmed_search.infrastructure.sources.unified_enrichment.get_crossref_client",
        return_value=client,
    ):
        outcome = await _enrich_with_crossref(articles)

    assert all(article.citation_metrics is None for article in articles)
    assert outcome.status == "partial"
    assert (outcome.attempted, outcome.succeeded, outcome.failed) == (2, 1, 1)

    diagnostic = json.dumps(EnrichmentReport((outcome,)).to_diagnostic())
    assert "super-secret" not in diagnostic
    assert "provider.invalid" not in diagnostic
    assert "/srv/private" not in diagnostic
    assert "unexpected" in diagnostic

    _apply_enrichment_outcomes(articles, [outcome])
    assert articles[0].citation_metrics is not None
    assert articles[0].citation_metrics.citation_count == 42
    assert articles[1].citation_metrics is None


# Europe PMC search?resultType=lite and Crossref works, PMID 40536760
_EUROPE_PMC_RECORD = {
    "id": "40536760",
    "source": "MED",
    "pmid": "40536760",
    "doi": "10.1007/s12325-025-03261-0",
    "title": "Obesity and Schizophrenia: Results of a Feasibility Study with Semaglutide to Assist Weight Loss.",
    "authorString": "Heald AH, Reynolds G, Nash I.",
    "journalTitle": "Adv Ther",
    "pubYear": "2025",
    "pubType": "research-article; journal article",
    "citedByCount": 4,
    "firstPublicationDate": "2025-06-19",
}
_CROSSREF_WORK = {
    "DOI": "10.1007/s12325-025-03261-0",
    "title": ["Obesity and Schizophrenia: Results of a Feasibility Study with Semaglutide to Assist Weight Loss"],
    "publisher": "Springer Science and Business Media LLC",
    "type": "journal-article",
    "is-referenced-by-count": 8,
    "published": {"date-parts": [[2025, 6, 19]]},
}


async def _europe_pmc_article(cited_by: int) -> UnifiedArticle:
    client = EuropePMCClient()
    try:
        return article_from_europe_pmc(client._normalize_article(_EUROPE_PMC_RECORD | {"citedByCount": cited_by}))
    finally:
        await client.close()


async def _enrich_from_crossref(article: UnifiedArticle) -> EnrichmentOutcome:
    client = AsyncMock()
    client.get_work.return_value = _CROSSREF_WORK
    with patch(
        "pubmed_search.infrastructure.sources.unified_enrichment.get_crossref_client",
        return_value=client,
    ):
        outcome = await _enrich_with_crossref([article])
    _apply_enrichment_outcomes([article], [outcome])
    return outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("merged_into_pubmed", [False, True])
@pytest.mark.parametrize(("cited_by", "expected"), [(0, 8), (4, 8), (9, 9)])
async def test_europe_pmc_citation_count_does_not_replace_crossref(
    cited_by: int, expected: int, merged_into_pubmed: bool
) -> None:
    article = await _europe_pmc_article(cited_by)
    if merged_into_pubmed:
        pubmed = UnifiedArticle(
            title=article.title,
            primary_source="pubmed",
            pmid=article.pmid,
            sources=[SourceMetadata(source="pubmed", raw_data={"pmid": article.pmid})],
        )
        pubmed.merge_from(article)
        article = pubmed
    assert article.citation_metrics is not None
    assert article.citation_metrics.citation_count == cited_by

    outcome = await _enrich_from_crossref(article)

    assert (outcome.attempted, outcome.succeeded) == (1, 1)
    assert article.publisher == "Springer Science and Business Media LLC"
    assert article.publication_date == date(2025, 6, 19)
    assert article.citation_metrics.citation_count == expected


@pytest.mark.asyncio
async def test_article_counted_by_another_index_needs_no_crossref_request() -> None:
    article = await _europe_pmc_article(4)
    article.merge_from(
        article_from_openalex({"title": article.title, "doi": article.doi, "cited_by_count": 5}),
    )

    assert (await _enrich_from_crossref(article)).attempted == 0


@pytest.mark.asyncio
async def test_all_provider_failures_are_reported_without_secret_or_path_leakage(caplog) -> None:
    article = UnifiedArticle(
        title="Article",
        primary_source="openalex",
        doi="10.1000/article",
        sources=[
            SourceMetadata(
                source="openalex",
                raw_data={"_openalex_source_id": "https://openalex.org/S123"},
            )
        ],
    )
    raw_failure = RuntimeError(
        "token=super-secret https://provider.invalid/work?api_key=super-secret /srv/private/key.json"
    )

    with (
        patch(
            "pubmed_search.infrastructure.sources.unified_enrichment.get_crossref_client",
            side_effect=raw_failure,
        ),
        patch(
            "pubmed_search.infrastructure.sources.unified_enrichment.get_openalex_client",
            side_effect=raw_failure,
        ),
        patch(
            "pubmed_search.infrastructure.sources.unified_enrichment.get_unpaywall_client",
            side_effect=raw_failure,
        ),
    ):
        report = await run_unified_enrichments(
            [article],
            include_crossref=True,
            include_journal_metrics=True,
            include_unpaywall=True,
        )

    diagnostic = json.dumps(report.to_diagnostic())
    assert report.status == "failed"
    assert report.failed == 3
    assert [outcome.source for outcome in report.outcomes] == [
        "crossref",
        "journal_metrics",
        "unpaywall",
    ]
    for rendered in (diagnostic, caplog.text):
        assert "super-secret" not in rendered
        assert "provider.invalid" not in rendered
        assert "/srv/private" not in rendered


@pytest.mark.asyncio
async def test_bounded_enrichment_candidates_ignore_tied_input_arrival_order() -> None:
    articles = [
        UnifiedArticle(
            title="Identical relevance",
            primary_source="pubmed",
            doi=f"10.1000/{index:02d}",
            year=2025,
        )
        for index in range(12)
    ]
    aggregator = ResultAggregator()
    config = RankingConfig.default()

    async def _requested_dois(input_articles: list[UnifiedArticle]) -> list[str]:
        ranked = _rank_articles_deterministically(
            input_articles,
            aggregator,
            config,
            "identical relevance",
        )
        client = AsyncMock()
        client.get_work.return_value = None
        with patch(
            "pubmed_search.infrastructure.sources.unified_enrichment.get_crossref_client",
            return_value=client,
        ):
            await _enrich_with_crossref(ranked)
        return [call.args[0] for call in client.get_work.await_args_list]

    forward = await _requested_dois(articles)
    reverse = await _requested_dois(list(reversed(articles)))

    expected = [f"10.1000/{index:02d}" for index in range(10)]
    assert forward == reverse == expected


def test_central_patch_application_has_deterministic_provider_precedence() -> None:
    original = UnifiedArticle(title="Article", primary_source="pubmed", doi="10.1000/article")
    crossref_article = UnifiedArticle(
        title="Crossref article",
        primary_source="crossref",
        doi="10.1000/article",
        oa_links=[
            OpenAccessLink(
                url="https://repository.invalid/article",
                version="unknown",
                license="crossref-license",
            )
        ],
    )
    crossref = EnrichmentOutcome(
        source="crossref",
        attempted=1,
        succeeded=1,
        skipped=0,
        patches=(
            ArticleEnrichmentPatch(
                source="crossref",
                article_index=0,
                crossref_article=crossref_article,
            ),
        ),
    )
    unpaywall = EnrichmentOutcome(
        source="unpaywall",
        attempted=1,
        succeeded=1,
        skipped=0,
        patches=(
            ArticleEnrichmentPatch(
                source="unpaywall",
                article_index=0,
                is_open_access=True,
                oa_status=OpenAccessStatus.GOLD,
                oa_links=(
                    OpenAccessLink(
                        url="https://repository.invalid/article",
                        version="publishedVersion",
                        license="cc-by",
                        is_best=True,
                    ),
                ),
            ),
        ),
    )

    first = [copy.deepcopy(original)]
    second = [copy.deepcopy(original)]
    _apply_enrichment_outcomes(first, [unpaywall, crossref])
    _apply_enrichment_outcomes(second, [crossref, unpaywall])

    assert first[0].to_dict() == second[0].to_dict()
    assert first[0].oa_status is OpenAccessStatus.GOLD
    assert first[0].oa_links[0].license == "cc-by"
    assert first[0].oa_links[0].is_best is True


def test_enrichment_diagnostics_reach_structured_result_and_artifact_metadata() -> None:
    diagnostic = {
        "status": "partial",
        "attempted": 2,
        "succeeded": 1,
        "skipped": 0,
        "failed": 1,
        "providers": [
            {
                "source": "crossref",
                "status": "partial",
                "attempted": 2,
                "succeeded": 1,
                "skipped": 0,
                "failed": 1,
                "failure_categories": {"provider_unavailable": 1},
            }
        ],
    }
    article = UnifiedArticle(
        title="Result",
        primary_source="pubmed",
        pmid="12345",
        doi="10.1000/result",
        year=2025,
    )
    analysis = QueryAnalyzer().analyze("enrichment diagnostics")
    stats = AggregationStats(total_input=1, unique_articles=1, by_source={"pubmed": 1})
    structured = json.loads(
        _format_as_json(
            [article],
            analysis,
            stats,
            source_api_counts={"pubmed": (1, 1)},
            source_statuses={"pubmed": "ok"},
            enrichment_metadata=diagnostic,
            output_format="json",
        )
    )
    assert structured["search_status"]["state"] == "completed"
    assert structured["enrichment"] == diagnostic

    request = SimpleNamespace(
        query="enrichment diagnostics",
        limit=10,
        sources="pubmed,crossref",
        ranking="balanced",
        output_format="json",
        advanced_filters={},
        deep_search=False,
        retrieval_mode="auto",
        include_clinical_trials=False,
    )
    plan = SimpleNamespace(
        request=request,
        query=request.query,
        provider_neutral_query=request.query,
        analysis=analysis,
        icd_matches=[],
        enhanced_query=None,
        matched_entity_names=[],
        user_sources=["pubmed", "crossref"],
        dispatch_sources=["pubmed", "crossref"],
        effective_min_year=None,
        effective_max_year=None,
    )
    execution = SimpleNamespace(
        ranked=[article],
        stats=stats,
        source_api_counts={"pubmed": (1, 1)},
        source_errors=[],
        source_metadata={"pubmed": {}},
        source_statuses={"pubmed": "ok"},
        deep_search_metrics=None,
        relaxation_result=None,
        source_disagreement=None,
        reproducibility_score=None,
        clinical_trials_query=None,
        result_filter_counts={"eligible_unique": 1, "returned": 1},
        enrichment_metadata=diagnostic,
    )
    envelope = build_unified_search_artifact_envelope(
        request=request,
        plan=plan,
        execution=execution,
        structured_payload=json.dumps(structured),
    )

    assert envelope.summary["enrichment"] == diagnostic
    assert envelope.metadata["enrichment"] == diagnostic
    audit = envelope.files["audit.json"]
    assert any(check["check"] == "enrichment_coverage" and check["severity"] == "warn" for check in audit["checks"])


async def test_missing_unpaywall_contact_is_reported_as_configuration_not_as_an_outage(monkeypatch) -> None:
    from pubmed_search.infrastructure.sources.runtime import SourceRuntime, bind_source_runtime
    from pubmed_search.shared.settings import DEFAULT_EMAIL

    monkeypatch.delenv("NCBI_EMAIL", raising=False)
    monkeypatch.delenv("UNPAYWALL_EMAIL", raising=False)
    article = UnifiedArticle(title="Result", primary_source="pubmed", pmid="1", doi="10.1001/jama.2020.1585")
    with bind_source_runtime(SourceRuntime(contact_email=DEFAULT_EMAIL)):
        report = await run_unified_enrichments(
            [article], include_crossref=False, include_journal_metrics=False, include_unpaywall=True
        )

    diagnostic = report.to_diagnostic()
    provider = diagnostic["providers"][0]
    assert provider["failure_categories"] == {"configuration_required": 1}
    assert "UNPAYWALL_EMAIL or NCBI_EMAIL" in provider["action_required"]
    assert article.oa_links == []

    text = await _format_unified_results(
        [article],
        QueryAnalyzer().analyze("aspirin"),
        AggregationStats(total_input=1, unique_articles=1, by_source={"pubmed": 1}),
        enrichment_metadata=diagnostic,
    )
    assert "**unpaywall needs configuration**" in text
    assert "UNPAYWALL_EMAIL or NCBI_EMAIL" in text
