"""
Unified Search Tool - Single Entry Point for Multi-Source Academic Search

Design Philosophy:
    單一入口 + 後端自動分流（像 Google 一樣）
    每次搜尋都又深又廣！

Architecture (Phase 3 Enhanced):
    User Query
         │
         ▼
    QueryAnalyzer → SemanticEnhancer → DispatchStrategy
         │
    ┌────┴────┬──────────┐
    ▼         ▼          ▼
  PubMed   CrossRef   OpenAlex  (parallel)
    │         │          │
    └────┬────┴──────────┘
         │
    ResultAggregator → UnifiedArticle[]

This module only registers the MCP transport adapter.  Provider-independent
request, planning, execution, and policy code lives in ``application/unified``;
``infrastructure/sources/unified_broker.py`` and ``unified_enrichment.py``
implement its ports.  Presentation retains only composition, progress,
formatting, pipeline handoff, journal, and artifact concerns.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Annotated, Literal

from mcp.server.mcpserver import Context  # noqa: TC002 - MCPServer needs runtime access for type annotation injection
from pydantic import Field

from pubmed_search.application.search.pubmed_query import pubmed_query
from pubmed_search.application.search.query_analyzer import (
    QueryAnalyzer,
)
from pubmed_search.application.search.query_comparison import QueryComparison, compare_queries
from pubmed_search.application.search.query_validator import pubmed_field_tags
from pubmed_search.application.unified.decisions import decisions_payload
from pubmed_search.application.unified.planning import plan_unified_search_offline
from pubmed_search.application.unified.request import (
    MAX_UNIFIED_FILTERS_CHARS,
    MAX_UNIFIED_OPTIONS_CHARS,
    MAX_UNIFIED_PIPELINE_CHARS,
    MAX_UNIFIED_QUERY_CHARS,
    MAX_UNIFIED_SOURCES_CHARS,
    MAX_UNIFIED_STOP_AT_CHARS,
    normalize_unified_search_request,
)
from pubmed_search.infrastructure.pubtator.semantic_adapter import get_semantic_enhancer
from pubmed_search.infrastructure.sources.registry import get_source_registry
from pubmed_search.shared.exceptions import PublicRequestError
from pubmed_search.shared.tenancy import current_tenant

from .agent_output import tools_published
from .artifact_memory import artifact_persistence_enabled, artifact_read_command, persist_tool_artifact
from .tool_input import InputNormalizer
from .tool_response import ResponseFormatter
from .tool_session import get_strategy_generator
from .unified_runner import (
    run_unified_search,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

    from .pipeline_tools import PipelineToolRuntime

logger = logging.getLogger(__name__)

__all__ = ["register_unified_search_tools"]


def _table_cell(value: object) -> str:
    if isinstance(value, list | tuple):
        text = ", ".join(str(item) for item in value)
    elif isinstance(value, dict):
        text = ", ".join(f"{key}={item}" for key, item in value.items())
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _decision_row(decision: dict[str, object]) -> str:
    """One plan decision as a Markdown table row."""
    return (
        f"| {decision['point']} | {_table_cell(decision['value'])} | {decision['decided_by']} | "
        f"{_table_cell(decision['basis'])} | {_table_cell(decision.get('override', '-'))} |"
    )


# ============================================================================
# MCP tool registration
# ============================================================================


def register_unified_search_tools(
    mcp: MCPServer,
    searcher: LiteratureSearcher,
    *,
    pipeline_runtime: PipelineToolRuntime,
):
    """Register unified search tools bound to this server's pipeline runtime."""

    @mcp.tool()
    async def unified_search(
        query: Annotated[str, Field(max_length=MAX_UNIFIED_QUERY_CHARS)] = "",
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
        sources: Annotated[str, Field(max_length=MAX_UNIFIED_SOURCES_CHARS)] | None = None,
        ranking: Literal["balanced", "impact", "recency", "quality"] = "balanced",
        output_format: Literal["markdown", "json", "toon"] = "markdown",
        filters: Annotated[str, Field(max_length=MAX_UNIFIED_FILTERS_CHARS)] | None = None,
        options: Annotated[str, Field(max_length=MAX_UNIFIED_OPTIONS_CHARS)] | None = None,
        pipeline: Annotated[str, Field(max_length=MAX_UNIFIED_PIPELINE_CHARS)] | None = None,
        dry_run: bool = False,
        stop_at: Annotated[str, Field(max_length=MAX_UNIFIED_STOP_AT_CHARS)] = "",
        fulltext: Literal["off", "prefetch"] = "off",
        ctx: Context | None = None,
    ) -> str:
        """
        Search PubMed and other literature sources at once: PubMed, Europe PMC,
        OpenAlex, Semantic Scholar, CrossRef, CORE and optional preprint servers.
        The query runs exactly as written first; results are deduplicated, ranked and
        marked with their source, integrity flags and open-access links.

        Examples:
            unified_search("remimazolam ICU sedation")
            unified_search("sepsis[MeSH] AND lactate[tiab]", sources="pubmed", limit=50)
            unified_search("icu sedation", sources="all,-crossref", ranking="impact")
            unified_search("diabetes", filters="year:2020-2025,age_group:aged,clinical_query:therapy")
            unified_search("<query>", sources="pubmed", options="all")
                Every PubMed record of the query, not a ranked sample.
            unified_search("<claim query>", options="purpose:counter")
                Evidence that contradicts a claim; agents rarely search for it.

        Args:
            query: Natural language, PubMed syntax or ICD-9/10 codes (expanded to MeSH).
                Required unless pipeline is given.
            limit: Results per source.
            sources: Comma-separated pubmed, openalex, semantic_scholar, europe_pmc,
                crossref, core; also "auto" (default: chosen from the query) or "all",
                with exclusions such as "auto,-semantic_scholar". scopus and
                web_of_science appear when the server has their keys.
            ranking: balanced, impact (iCite citations), recency, or quality
                (publication-type heuristic, not an assessment).
            output_format: markdown, or json/toon for summary records (identifiers,
                title, year, journal, first author, types, 400-character abstract).
            filters: Comma-separated key:value pairs, exact spelling:
                year:2020-2025 | 2020- | -2025 | 2024 (from 2024 onwards)
                age_group: newborn, infant, preschool, child, adolescent, young_adult,
                    adult, middle_aged, aged, aged_80
                sex: male, female; species: humans, animals; language: english, ...
                clinical_query: therapy, diagnosis, prognosis, etiology or
                    clinical_prediction, each also with _narrow
            options: Comma-separated flags, exact spelling:
                Size: list (one line per record; default when limit > 20), summary
                    (default up to 20), full_records (all fields; JSON/TOON), compact
                    (smallest JSON/TOON, shallow; not with full_records).
                Complete sets: all (every PubMed record up to 10,000, saved with a
                    screening queue; PubMed and year filters only), pmids (that set
                    as PMIDs), systematic (reproducible bulk retrieval).
                Evidence ledger: purpose:counter, purpose:conflict, purpose:consensus,
                    purpose:evolution (run that purpose's PubMed searches into the
                    ledger named in the response; its records are leads to screen).
                Breadth: shallow (your query only, faster), no_relax (never broaden),
                    relax (broaden a query with tags or operators too), no_mesh_correction, native_semantic (OpenAlex, up to
                    50; not with systematic), hybrid (experimental: also Europe PMC full
                    text and OpenAlex, with found_by), breadth_quota (with hybrid).
                Content: preprints (arXiv, medRxiv, bioRxiv), clinical_trials,
                    include_detected_preprints, exclude_seen (skip this session's
                    earlier results), no_oa, no_analysis, no_scores, no_next,
                    no_provenance.
            pipeline: YAML or JSON plan of several steps, run instead of query; only
                output_format, dry_run and stop_at then apply. Either a template
                (pico, comprehensive, exploration, gene_drug, snowball) with
                template_params, or steps with id, action, inputs and params:
                {"template": "pico", "template_params": {"P": "ICU adults", "I": "remimazolam"}}
                Resource pubmed://pipelines/reference lists every action.
            dry_run: With query, return the plan without searching: each decision, who
                made it and the argument that overrides it. With pipeline, validate it.
            stop_at: Run a pipeline only through this step id.
            fulltext: prefetch prepares open-access text of the top three results in the
                background for a later get_fulltext call; not with pipeline.

        Reading the response:
            completeness: how much of PubMed's set you are seeing, and the call for all.
            source_errors with retryable: true are transient; each names its retry.
            broadening and mesh_correction disclose any query the server changed;
            broadened records are marked and ranked last.
        """
        return await run_unified_search(
            searcher=searcher,
            query=query,
            limit=limit,
            sources=sources,
            ranking=ranking,
            output_format=output_format,
            filters=filters,
            options=options,
            pipeline=pipeline,
            dry_run=dry_run,
            stop_at=stop_at,
            fulltext=fulltext,
            ctx=ctx,
            analyzer_factory=QueryAnalyzer,
            enhancer_factory=get_semantic_enhancer,
            source_registry_factory=get_source_registry,
            pipeline_runtime=pipeline_runtime,
        )

    async def titles_of(pmids: list[str]) -> dict[str, str]:
        return {str(row["pmid"]): str(row.get("title") or "") for row in await searcher.fetch_details(pmids)}

    @mcp.tool()
    async def analyze_search_query(
        query: Annotated[str, Field(max_length=MAX_UNIFIED_QUERY_CHARS)] = "",
        comparison: QueryComparison | None = None,
    ) -> str:
        """
        Analyze a query locally, or preview explicit PubMed Boolean combinations.

        With comparison, live PubMed counts for a strategy of 2-5 ANDed blocks: each block's
        own count, the cumulative count, and how many records dropping it adds. seed_pmids
        (papers it must find) report found of N and which block loses each missed one. query
        is then an optional fixed scope. status partial: repeat the call.
            {"comparison": {"blocks": {"drug": "esketamine[tiab] OR ketamine[tiab]",
             "trial": "randomized controlled trial[pt]"}, "seed_pmids": ["31109201"]}}

        Without comparison, offline: complexity, intent, detected PICO elements, and the
        sources, ranking and plan decisions unified_search(query=...) would run.
        """
        if comparison is not None:
            generator = get_strategy_generator()
            if generator is None:
                return ResponseFormatter.error(
                    "PubMed strategy provider unavailable", tool_name="analyze_search_query", output_format="json"
                )
            try:
                summary, files = await compare_queries(query, comparison, generator.probe_query, titles=titles_of)
            except ValueError as exc:
                return ResponseFormatter.error(exc, tool_name="analyze_search_query", output_format="json")
            # The evidence behind the counts is kept only where a published tool reads it back.
            if (
                tools_published("read_session")
                and current_tenant().owns_durable_storage
                and artifact_persistence_enabled()
            ):
                artifact = await persist_tool_artifact(
                    tool="analyze_search_query", kind="query_comparison", files=files, primary_file="plan.json"
                )
                if artifact:
                    summary["artifact_uri"] = artifact["artifact_uri"]
                    summary["read_with"] = artifact_read_command("artifact_uri", artifact["artifact_uri"], "plan.json")
            return json.dumps(summary, separators=(",", ":"), ensure_ascii=False)

        # Normalize input
        query = InputNormalizer.normalize_query(query)
        if not query:
            return ResponseFormatter.error(
                "Empty query",
                suggestion="Provide a search query to analyze",
                example='analyze_search_query(query="remimazolam vs propofol")',
                tool_name="analyze_search_query",
            )

        try:
            sent = pubmed_query(query)
        except PublicRequestError as exc:
            return ResponseFormatter.error(exc, tool_name="analyze_search_query")
        try:
            # The planner a search uses, with entity resolution left out: the
            # dispatch shown is the one unified_search(query=...) would run.
            plan = await plan_unified_search_offline(
                normalize_unified_search_request(query=query),
                analyzer_factory=QueryAnalyzer,
                source_registry_factory=get_source_registry,
            )
            analysis = plan.analysis

            output = [
                "## 🔬 Query Analysis\n",
                f"**Original Query**: {query}",
                f"**Normalized**: {analysis.normalized_query}",
                *([f"**Sent to PubMed as**: `{sent}`"] if sent != query else []),
                "",
                "### Classification",
                f"- **Complexity**: {analysis.complexity.value}",
                f"- **Intent**: {analysis.intent.value}",
                f"- **Confidence**: {analysis.confidence:.0%}",
            ]

            if analysis.clinical_category:
                output.append(f"- **Clinical Category**: {analysis.clinical_category}")

            if analysis.pico:
                output.append("\n### PICO Elements")
                for key, value in analysis.pico.to_dict().items():
                    if value:
                        output.append(f"- **{key}**: {value}")

            if analysis.identifiers:
                output.append("\n### Extracted Identifiers")
                for ident in analysis.identifiers:
                    output.append(f"- {ident.type.upper()}: {ident.value}")

            if analysis.keywords:
                output.append(f"\n### Keywords: {', '.join(analysis.keywords)}")

            if analysis.year_from or analysis.year_to:
                year_str = []
                if analysis.year_from:
                    year_str.append(f"from {analysis.year_from}")
                if analysis.year_to:
                    year_str.append(f"to {analysis.year_to}")
                output.append(f"\n### Year Constraint: {' '.join(year_str)}")

            output.extend(
                [
                    "\n### Dispatch Strategy",
                    "_What `unified_search(query=...)` with default arguments would run; nothing was searched._",
                    f"- **Sources**: {' → '.join(plan.dispatch_sources)}",
                    f"- **Ranking**: {plan.ranking_config.normalized_weights()}",
                    f"- **OA Enrichment**: {'Yes' if plan.enriches_open_access else 'No'}",
                    "",
                    "| Decision | Value | By | Basis | Change with |",
                    "|---|---|---|---|---|",
                    *(_decision_row(decision) for decision in decisions_payload(plan.decisions)),
                ]
            )

            mesh_tags = {"mh", "mh:noexp", "mesh", "mesh terms", "mesh:noexp", "majr", "majr:noexp", "mesh major topic"}
            if " AND " in query.upper() and mesh_tags.intersection(tag.lower() for tag in pubmed_field_tags(query)):
                output.append(
                    "Live counts per block: pass the 2–5 ANDed clauses as comparison.blocks (query then optional)."
                )
            return "\n".join(output)

        except Exception as exc:
            logger.warning("Query analysis failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                "Query analysis failed",
                suggestion="Check the bounded query and retry",
                tool_name="analyze_search_query",
            )
