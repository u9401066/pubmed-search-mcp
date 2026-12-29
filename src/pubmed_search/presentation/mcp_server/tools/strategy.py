"""Strategy tool for generating bounded query intelligence.

Tools:
- generate_search_queries: Generate multiple search strategies with MeSH expansion

"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from pubmed_search.application.search.query_materials import (
    attach_cooccurrence_candidates,
    build_fallback_query_materials,
)

from ._common import InputNormalizer, ResponseFormatter, get_mesh_correction_service, get_strategy_generator

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)

StrategyMode = Literal["comprehensive", "focused", "exploratory"]
StrategyTopic = Annotated[str, Field(min_length=1, max_length=2_000)]


def register_strategy_tools(mcp: MCPServer, searcher: LiteratureSearcher):
    """Register search strategy tools."""

    @mcp.tool()
    async def generate_search_queries(
        topic: StrategyTopic,
        strategy: StrategyMode = "comprehensive",
        check_spelling: bool = True,
        include_suggestions: bool = True,
    ) -> str:
        """
        Gather search intelligence for a topic - returns RAW MATERIALS for Agent to decide.

        MODE 1: KEYWORD SEARCH (single topic)
        1. generate_search_queries("remimazolam")
        2. Build a Boolean query from the returned materials.
        3. analyze_search_query(comparison={"blocks": {...}}): PubMed counts per block.
        4. unified_search(query="<combined_boolean_query>")

        MODE 2: PICO SEARCH (clinical question)
        "remimazolam 在 ICU 鎮靜比 propofol 好嗎？會減少 delirium 嗎？"
        1. Extract P/I/C/O yourself. Full profile: validate_pico_plan(description=..., p=...,
           i=..., c=..., o=...) returns a runnable PICO pipeline.
        2. For EACH element call generate_search_queries() IN PARALLEL: "ICU patients",
           "remimazolam", "propofol", "delirium".
        3. Combine: high precision (P) AND (I) AND (C) AND (O); recall-oriented
           (P) AND (I OR C), checked against eligible seed papers.
        4. Optional filters="clinical_query:therapy" (or diagnosis, prognosis, etiology).
        5. Check with analyze_search_query(), then run unified_search().

        Features:
        - Spelling correction via NCBI ESpell, only where PubMed uses the corrected word far
          more often; spelling.refused lists the others with both counts
        - MeSH lookup of stopword-bounded topic phrases, longest first; a phrase
          maps only when it equals a record's preferred term or an entry term
          (ignoring case, hyphen spacing and simple plurals)
        - Data-driven MeSH candidates for up to 2 unmapped phrases (multi-word
          first): MeSH headings most often indexed on MEDLINE records that use
          the phrase in title/abstract, ranked by the F1 of recall and precision in
          PubMed counts; see coverage.mesh_cooccurrence
        - How PubMed actually interprets each suggested query

        Args:
            topic: Search topic - can be a single keyword or PICO element
            strategy: Affects suggested_queries (if included)
                - "comprehensive": Multiple angles, with reviews
                - "focused": Adds RCT publication-type filter; study quality still requires appraisal
                - "exploratory": Broader, with more synonyms
            include_suggestions: Include pre-built queries (default: True)

        Returns:
            JSON with RAW MATERIALS:
            - corrected_topic: Spell-checked topic
            - keywords: Extracted significant keywords
            - mesh_terms: Confirmed mappings only. Each has input, preferred,
              synonyms (entry terms, plurals and inversions folded; synonyms_total when cut),
              mesh_id, search_field, matched_on ("preferred" or "entry_term"), matched_term and
              pubmed_atm (whether PubMed's own term mapping agrees, differs or has none)
            - mesh_candidates: Unconfirmed links with a reason
              ("pubmed_atm_only", "ambiguous_exact_term", "co_occurrence");
              review before use. co_occurrence entries list candidates with
              preferred, search_clause, share, counts, recall, precision and score,
              plus evidence. They are related concepts, not equivalents, and never
              appear in mesh_terms or suggested_queries
            - unmapped_phrases: Topic phrases without a confirmed MeSH term;
              cover them with free-text [Title/Abstract] terms
            - all_synonyms: all of them
            - suggested_queries: Optional pre-built queries (MeSH clauses come
              from confirmed mappings only) with:
              - estimated_count: How many results PubMed would return
              - pubmed_translation: How PubMed actually interprets the query
        """
        # Normalize inputs
        topic = InputNormalizer.normalize_query(topic)
        if not topic:
            return ResponseFormatter.error(
                "Empty topic",
                suggestion="Provide a search topic",
                example='generate_search_queries(topic="remimazolam sedation")',
                tool_name="generate_search_queries",
            )
        if len(topic) > 2_000:
            return ResponseFormatter.error(
                "Topic exceeds 2000 characters",
                suggestion="Provide one bounded biomedical topic or PICO element",
                tool_name="generate_search_queries",
            )

        if strategy not in {"comprehensive", "focused", "exploratory"}:
            return ResponseFormatter.error(
                f"Unsupported strategy: {strategy}",
                suggestion="Use comprehensive, focused, or exploratory",
                tool_name="generate_search_queries",
            )

        logger.info("Generating search queries: strategy=%s", strategy)

        _strategy_generator = get_strategy_generator()
        fallback_reason = "strategy_generator_not_configured"

        # Use intelligent strategy generator if available
        if _strategy_generator:
            try:
                result = await _strategy_generator.generate_strategies(
                    topic=topic,
                    strategy=strategy,
                    use_mesh=True,
                    check_spelling=check_spelling,
                    include_suggestions=include_suggestions,
                    analyze_queries=True,  # Enable PubMed query analysis
                )
                result = await attach_cooccurrence_candidates(result, get_mesh_correction_service())

                # Add usage hint (Agent can ignore)
                result["_hint"] = {
                    "usage": "Use mesh_terms and all_synonyms to build your own queries, or use suggested_queries as reference",
                    "mesh_review": (
                        "mesh_terms are exact preferred/entry-term matches; verify mesh_candidates "
                        "(co_occurrence ones are related headings, not equivalents) and cover "
                        "unmapped_phrases with text words"
                    ),
                    "example_mesh_query": '"{preferred}"[{search_field}]',
                    "example_synonym_query": '"{synonym}"[Title/Abstract]',
                    "note": 'Check pubmed_translation. For counts per block and the effect of dropping one use analyze_search_query(comparison={"blocks": named_clauses}).',
                }

                return json.dumps(result, separators=(",", ":"), ensure_ascii=False)

            except Exception as exc:
                fallback_reason = "strategy_generator_failed"
                logger.warning(
                    "Strategy generator failed; returning explicit basic fallback (%s)",
                    type(exc).__name__,
                )

        result = build_fallback_query_materials(
            topic,
            strategy=strategy,
            include_suggestions=include_suggestions,
            fallback_reason=fallback_reason,
        )
        return json.dumps(result, separators=(",", ":"), ensure_ascii=False)
