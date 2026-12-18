"""
Discovery Tools - Search and explore PubMed literature.

Tools:
- find_related_articles: Find related papers (similar articles)
- find_citing_articles: Find papers that cite this article (forward in time)
- get_article_references: Get this article's bibliography (backward in time)
- fetch_article_details: Get full article details
- get_citation_metrics: Get NIH iCite citation metrics (RCR, percentile)

Phase 2.1 Updates:
- InputNormalizer for flexible input handling
- ResponseFormatter for consistent error messages
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.value_objects import (
    IdentifierValidationError,
)
from pubmed_search.shared.exceptions import APIError, ErrorContext, PubMedSearchError, ServiceUnavailableError
from pubmed_search.shared.markdown import escape_markdown_text
from pubmed_search.shared.settings import load_settings

from ._common import InputNormalizer, ResponseFormatter, format_search_results
from .agent_output import (
    OutputFormat,
    finalize_next_tools,
    fit_markdown_records_to_budget,
    fit_record_list_to_budget,
    hint_pmids,
    is_structured_output_format,
    make_next_tool,
    make_section_provenance,
    make_source_count_row,
    markdown_budget_note,
    normalize_output_format,
    preferred_structured_output_format,
    serialize_structured_payload,
)
from .tool_input import ExplicitPMIDBatchInput, PMIDBatchInput, PMIDText  # noqa: TC001 - runtime MCP schema annotations

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mcp.server.mcpserver import MCPServer

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)

CitationSortField = Literal[
    "citation_count",
    "relative_citation_ratio",
    "nih_percentile",
    "citations_per_year",
]
MAX_CITATION_COUNT_FILTER = 2_000_000_000
MAX_RCR_FILTER = 1_000_000.0
NonNegativeCitationCount = Annotated[int, Field(strict=True, ge=0, le=MAX_CITATION_COUNT_FILTER)]
NonNegativeMetric = Annotated[float, Field(strict=True, ge=0, le=MAX_RCR_FILTER, allow_inf_nan=False)]
PercentileThreshold = Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]
RelatedLimit = Annotated[int, Field(strict=True, ge=1, le=50)]
CitationLinkLimit = Annotated[int, Field(strict=True, ge=1, le=100)]
_CITATION_SORT_FIELDS = {
    "citation_count",
    "relative_citation_ratio",
    "nih_percentile",
    "citations_per_year",
}


def _public_source_failure(message: str, error: PubMedSearchError, *, operation: str) -> APIError:
    """Preserve typed retry metadata without exposing an upstream message."""
    retry_after = error.context.retry_after
    return APIError(
        message,
        context=ErrorContext(operation=operation, retry_after=retry_after),
        retryable=error.retryable,
    )


def _normalize_public_pmid_batch(value: object, *, allow_last: bool = True) -> list[str]:
    """Apply the shared public PMID parser before contacting a provider."""
    return InputNormalizer.normalize_pmids(value, allow_last=allow_last)


def _normalize_public_pmid(value: object) -> str:
    """Parse exactly one PMID from the public string-only contract."""
    pmids = _normalize_public_pmid_batch(value, allow_last=False)
    if len(pmids) != 1:
        raise IdentifierValidationError("Exactly one PMID is required")
    return pmids[0]


def _validate_limit(value: object, *, maximum: int) -> int:
    """Apply bounds to direct Python calls as well as MCP protocol calls."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"limit must be an integer between 1 and {maximum}")
    return value


def _validate_citation_metric_inputs(
    *,
    sort_by: str,
    min_citations: int | None,
    min_rcr: float | None,
    min_percentile: float | None,
) -> None:
    """Apply the MCP schema boundaries to direct Python callers as well."""
    if sort_by not in _CITATION_SORT_FIELDS:
        raise ValueError("sort_by must be a supported iCite metric")
    if min_citations is not None and (
        isinstance(min_citations, bool)
        or not isinstance(min_citations, int)
        or not 0 <= min_citations <= MAX_CITATION_COUNT_FILTER
    ):
        raise ValueError(f"min_citations must be an integer between 0 and {MAX_CITATION_COUNT_FILTER}")
    if min_rcr is not None and (
        isinstance(min_rcr, bool)
        or not isinstance(min_rcr, (int, float))
        or not math.isfinite(min_rcr)
        or not 0 <= min_rcr <= MAX_RCR_FILTER
    ):
        raise ValueError(f"min_rcr must be a finite number between 0 and {MAX_RCR_FILTER:g}")
    if min_percentile is not None and (
        isinstance(min_percentile, bool)
        or not isinstance(min_percentile, (int, float))
        or not math.isfinite(min_percentile)
        or not 0 <= min_percentile <= 100
    ):
        raise ValueError("min_percentile must be between 0 and 100")


# Fields an agent can ask fetch_article_details for. Projection keeps a batch of
# hundreds of records small: in the R1 harness a 300-record classification task
# cost twice as much with full records as with files, because every page stayed
# in context; native agents only ever saw a summarized answer.
ARTICLE_FIELDS = (
    "title",
    "year",
    "journal",
    "doi",
    "pmc_id",
    "authors",
    "abstract",
    "publication_types",
    "mesh_terms",
    "keywords",
    "integrity",
    "design",
)


def parse_article_fields(value: str | None) -> tuple[str, ...] | None:
    """Validated field projection for fetch_article_details, or ``None`` for full records."""
    if value is None or not value.strip():
        return None
    fields = tuple(dict.fromkeys(token.strip() for token in value.split(",") if token.strip()))
    unknown = [field for field in fields if field not in ARTICLE_FIELDS]
    if unknown:
        msg = f"unknown fields {', '.join(unknown)}; choose from {', '.join(ARTICLE_FIELDS)}"
        raise ValueError(msg)
    return fields


def _project_article(article: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    row: dict[str, Any] = {"pmid": str(article.get("pmid") or "")}
    for field in fields:
        if field == "integrity":
            row["integrity"] = assess_integrity([("pubmed", article)]).status
        elif field == "design":
            from pubmed_search.domain.services.study_design import classify_study_design

            row["design"] = classify_study_design(
                article.get("publication_types"), article.get("mesh_terms"), title=article.get("title")
            ).family
        elif field == "year":
            row["year"] = str(article.get("year") or "")
        elif field in {"authors", "publication_types", "mesh_terms", "keywords"}:
            row[field] = [str(value) for value in article.get(field) or []]
        else:
            row[field] = article.get(field) or ""
    return row


def _format_projection(
    requested_pmids: list[str], articles: list[dict[str, Any]], fields: tuple[str, ...], output_format: str
) -> str:
    rows = [_project_article(article, fields) for article in articles]
    found = {row["pmid"] for row in rows}
    missing = [pmid for pmid in requested_pmids if pmid not in found]
    payload: dict[str, Any] = {
        "tool": "fetch_article_details",
        "fields": list(fields),
        "article_count": len(rows),
        "missing_pmids": missing,
        "articles": rows,
    }
    field_arg = ",".join(fields)

    def rest_call(rest: list[dict[str, Any]]) -> str:
        return f'fetch_article_details(pmids="{",".join(row["pmid"] for row in rest)}", fields="{field_arg}")'

    budget = load_settings().response_budget_chars or None
    if is_structured_output_format(output_format):
        return fit_record_list_to_budget(
            payload, key="articles", output_format=output_format, budget_chars=budget, remainder_call=rest_call
        )
    lines = [f"## {len(rows)} articles: {field_arg}", "", "| PMID | " + " | ".join(fields) + " |"]
    lines.append("|" + "---|" * (len(fields) + 1))
    shown = 0
    for row in rows:
        cells = [
            escape_markdown_text("; ".join(value) if isinstance(value, list) else str(value))
            for value in (row[field] for field in fields)
        ]
        line = f"| {row['pmid']} | " + " | ".join(cells) + " |"
        if budget and shown and sum(len(text) + 1 for text in lines) + len(line) > budget - 400:
            break
        lines.append(line)
        shown += 1
    if missing:
        lines += ["", f"PubMed returned no record for: {', '.join(missing)}"]
    if shown < len(rows):
        lines += ["", f"{len(rows) - shown} more within the response budget: `{rest_call(rows[shown:])}`"]
    return "\n".join(lines)


def _format_fetch_article_details_json(
    requested_pmids: list[str],
    articles: list[dict[str, Any]],
    output_format: OutputFormat = "json",
) -> str:
    """Format fetch_article_details as an agent-oriented JSON envelope."""
    structured_output_format = preferred_structured_output_format(output_format)
    lead_pmid = next((str(article.get("pmid")) for article in articles if article.get("pmid")), None)
    pmid_csv, pmid_note = hint_pmids([article.get("pmid") for article in articles], listed_in="pmids_requested")

    next_tool_candidates: list[dict[str, str]] = []
    if lead_pmid:
        next_tool_candidates.append(
            make_next_tool(
                "find_related_articles",
                "Use the lead PMID as a seed before widening the exploration graph.",
                f'find_related_articles(pmid="{lead_pmid}", limit=10)',
            )
        )
        next_tool_candidates.append(
            make_next_tool(
                "get_fulltext",
                "Pivot from metadata into fulltext or OA link discovery for the lead article.",
                (
                    f'get_fulltext(source={{"kind":"pmid","value":"{lead_pmid}"}}, extended_sources=True, '
                    f'output_format="{structured_output_format}")'
                ),
            )
        )
    if pmid_csv:
        next_tool_candidates.append(
            make_next_tool(
                "get_citation_metrics",
                "Rank these detailed records by impact before exporting or narrowing further." + pmid_note,
                f'get_citation_metrics(pmids="{pmid_csv}")',
            )
        )
        if len(articles) > 1:
            next_tool_candidates.append(
                make_next_tool(
                    "prepare_export",
                    "You already have multiple resolved records; export them once you are ready to shortlist offline."
                    + pmid_note,
                    f'prepare_export(pmids="{pmid_csv}", format="ris")',
                )
            )

    next_tools, next_commands = finalize_next_tools(next_tool_candidates)
    visible_fields = sorted(
        {key for article in articles for key, value in article.items() if value not in (None, "", [], {}, ())}
    )

    articles = [{**article, "integrity": assess_integrity([("pubmed", article)]).to_dict()} for article in articles]
    payload = {
        "tool": "fetch_article_details",
        "pmids_requested": requested_pmids,
        "article_count": len(articles),
        "articles": articles,
        "source_counts": [make_source_count_row("pubmed", len(articles))],
        "next_tools": next_tools,
        "next_commands": next_commands,
        "section_provenance": {
            "articles": make_section_provenance(
                surfacing_source="PubMed / NCBI Entrez",
                canonical_host="PubMed",
                provenance="direct",
                note="Detailed article metadata is fetched directly from PubMed/NCBI records.",
                fields=visible_fields,
            ),
            "source_counts": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host=None,
                provenance="derived",
                note="Counts reflect how many PubMed records were successfully materialized for this request.",
                upstream_sources=["pubmed"],
            ),
            "next_tools": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host="pubmed-search-mcp",
                provenance="derived",
                note="Next-tool suggestions are inferred locally from resolved PMIDs and article metadata.",
            ),
        },
    }
    return fit_record_list_to_budget(
        payload,
        key="articles",
        output_format=output_format,
        budget_chars=load_settings().response_budget_chars or None,
        remainder_call=lambda rest: (
            'fetch_article_details(pmids="' + ",".join(str(row.get("pmid")) for row in rest if row.get("pmid")) + '")'
        ),
    )


def _format_fetch_article_details_markdown(results: list[dict[str, Any]]) -> str:
    """Markdown records within the response budget; the omitted tail is named as one call."""
    budget = load_settings().response_budget_chars or None

    def render(shown: int) -> str:
        rest = ",".join(str(row.get("pmid")) for row in results[shown:] if row.get("pmid"))
        return format_search_results(results[:shown], include_doi=True) + markdown_budget_note(
            shown, len(results), budget, f'fetch_article_details(pmids="{rest}")'
        )

    return fit_markdown_records_to_budget(len(results), render, budget_chars=budget)


def _format_citation_metrics_structured(
    requested_pmids: list[str],
    resolved_pmids: list[str],
    articles: list[dict[str, Any]],
    *,
    sort_by: str,
    min_citations: int | None,
    min_rcr: float | None,
    min_percentile: float | None,
    total_metrics: int,
    output_format: OutputFormat = "json",
) -> str:
    """Format get_citation_metrics as a structured agent-facing payload."""
    structured_output_format = preferred_structured_output_format(output_format)
    normalized_articles: list[dict[str, Any]] = []
    for article in articles:
        icite = article.get("icite", {})
        normalized_articles.append(
            {
                "pmid": str(icite.get("pmid") or article.get("pmid") or ""),
                "title": icite.get("title"),
                "journal": icite.get("journal"),
                "year": icite.get("year"),
                "citation_count": icite.get("citation_count"),
                "relative_citation_ratio": icite.get("relative_citation_ratio"),
                "nih_percentile": icite.get("nih_percentile"),
                "citations_per_year": icite.get("citations_per_year"),
                "apt": icite.get("apt"),
            }
        )

    lead_pmid = next((article["pmid"] for article in normalized_articles if article.get("pmid")), None)
    pmid_csv, pmid_note = hint_pmids([article["pmid"] for article in normalized_articles], listed_in="pmids_resolved")

    next_tool_candidates: list[dict[str, str]] = []
    if pmid_csv:
        next_tool_candidates.append(
            make_next_tool(
                "fetch_article_details",
                "Hydrate the ranked PMIDs with richer PubMed metadata before deeper review or export." + pmid_note,
                f'fetch_article_details(pmids="{pmid_csv}", output_format="{structured_output_format}")',
            )
        )
    if lead_pmid:
        next_tool_candidates.append(
            make_next_tool(
                "get_fulltext",
                "Move from citation impact into fulltext access for the strongest PMID first.",
                (
                    f'get_fulltext(source={{"kind":"pmid","value":"{lead_pmid}"}}, extended_sources=True, '
                    f'output_format="{structured_output_format}")'
                ),
            )
        )
        next_tool_candidates.append(
            make_next_tool(
                "find_related_articles",
                "Use the highest-impact PMID as a seed for neighborhood exploration.",
                f'find_related_articles(pmid="{lead_pmid}", limit=10)',
            )
        )
    if len(normalized_articles) > 1 and pmid_csv:
        next_tool_candidates.append(
            make_next_tool(
                "prepare_export",
                "Export the ranked citation set once you are ready to compare it offline." + pmid_note,
                f'prepare_export(pmids="{pmid_csv}", format="ris")',
            )
        )

    next_tools, next_commands = finalize_next_tools(next_tool_candidates)
    visible_fields = sorted(
        {
            key
            for article in normalized_articles
            for key, value in article.items()
            if value not in (None, "", [], {}, ())
        }
    )
    filters = {
        key: value
        for key, value in {
            "min_citations": min_citations,
            "min_rcr": min_rcr,
            "min_percentile": min_percentile,
        }.items()
        if value is not None
    }

    payload = {
        "tool": "get_citation_metrics",
        "pmids_requested": requested_pmids,
        "pmids_resolved": resolved_pmids,
        "article_count": len(normalized_articles),
        "sort_by": sort_by,
        "filters": filters,
        "articles": normalized_articles,
        "source_counts": [make_source_count_row("nih-icite", len(normalized_articles), total_metrics)],
        "next_tools": next_tools,
        "next_commands": next_commands,
        "section_provenance": {
            "articles": make_section_provenance(
                surfacing_source="NIH iCite",
                canonical_host="NIH iCite",
                provenance="direct",
                note="Citation metrics are fetched directly from the NIH iCite service for the resolved PMIDs.",
                fields=visible_fields,
            ),
            "source_counts": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host=None,
                provenance="derived",
                note="Counts reflect how many iCite metric rows survived sorting and filter constraints.",
                upstream_sources=["nih-icite"],
            ),
            "next_tools": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host="pubmed-search-mcp",
                provenance="derived",
                note="Next-tool suggestions are inferred locally from the ranked PMID set and chosen metric sort.",
            ),
        },
    }
    rest_call = _citation_metrics_rest_call(
        sort_by=sort_by,
        filters=filters,
        output_format=structured_output_format,
    )
    return fit_record_list_to_budget(
        payload,
        key="articles",
        output_format=output_format,
        budget_chars=load_settings().response_budget_chars or None,
        remainder_call=lambda rest: rest_call([str(row.get("pmid")) for row in rest if row.get("pmid")]),
    )


def _citation_metrics_rest_call(
    *, sort_by: str, filters: dict[str, Any], output_format: str | None = None
) -> Callable[[list[str]], str]:
    """The get_citation_metrics call that returns the given PMIDs with the same sort, filters and format."""
    options = "".join(f", {name}={value!r}" for name, value in filters.items() if value is not None)
    fmt = f', output_format="{output_format}"' if output_format else ""

    def call(pmids: list[str]) -> str:
        return f'get_citation_metrics(pmids="{",".join(pmids)}", sort_by="{sort_by}"{options}{fmt})'

    return call


def _format_citation_metrics_markdown(
    articles: list[dict[str, Any]],
    *,
    sort_by: str,
    min_citations: int | None,
    min_rcr: float | None,
    min_percentile: float | None,
) -> str:
    """Markdown citation rows within the response budget; the omitted tail is named as one call."""
    header = f"📊 **Citation Metrics** ({len(articles)} articles)\nSorted by: {sort_by}\n"
    if any(value is not None for value in (min_citations, min_rcr, min_percentile)):
        filters = []
        if min_citations is not None:
            filters.append(f"citations≥{min_citations}")
        if min_rcr is not None:
            filters.append(f"RCR≥{min_rcr}")
        if min_percentile is not None:
            filters.append(f"percentile≥{min_percentile}")
        header += f"Filters: {', '.join(filters)}\n"
    header += "\n"

    rows: list[str] = []
    for i, article in enumerate(articles, 1):
        icite = article["icite"]
        pmid = icite.get("pmid", article["pmid"])
        title = escape_markdown_text(str(icite.get("title") or "Unknown")[:80])
        year = escape_markdown_text(icite.get("year") or "?")
        journal = escape_markdown_text(icite.get("journal") or "Unknown")

        citations = icite.get("citation_count", 0) or 0
        rcr = icite.get("relative_citation_ratio")
        percentile = icite.get("nih_percentile")
        cpy = icite.get("citations_per_year")
        apt = icite.get("apt")

        row = f"**{i}. [{pmid}]** {title}...\n"
        row += f"   📅 {year} | 📰 {journal}\n"
        row += f"   📈 Citations: **{citations}**"
        if rcr is not None:
            row += f" | RCR: **{rcr:.2f}**"
        if percentile is not None:
            row += f" | Percentile: **{percentile:.1f}%**"
        if cpy is not None:
            row += f" | {cpy:.1f}/yr"
        if apt is not None and apt > 0.5:
            row += f" | 🏥 APT: {apt:.2f}"
        rows.append(row + "\n\n")

    legend = (
        "---\n**Legend**: RCR=Relative Citation Ratio (1.0=field average), "
        "APT=Approximate Potential to Translate (clinical relevance)\n"
    )
    budget = load_settings().response_budget_chars or None
    rest_call = _citation_metrics_rest_call(
        sort_by=sort_by,
        filters={"min_citations": min_citations, "min_rcr": min_rcr, "min_percentile": min_percentile},
    )

    def render(shown: int) -> str:
        rest = [str(article["pmid"]) for article in articles[shown:]]
        note = markdown_budget_note(shown, len(articles), budget, rest_call(rest))
        return header + "".join(rows[:shown]) + legend + (note.lstrip("\n") + "\n" if note else "")

    return fit_markdown_records_to_budget(len(articles), render, budget_chars=budget)


@dataclass(frozen=True, slots=True)
class _LinkedRecords:
    """Records a citation-link lookup returned, with optional reply notes."""

    articles: list[dict[str, Any]]
    note: str = ""
    no_result_note: str = ""


def _plain_lookup(
    method: Callable[[str, int], Awaitable[list[dict[str, Any]]]],
) -> Callable[[str, int], Awaitable[_LinkedRecords]]:
    async def lookup(pmid: str, limit: int) -> _LinkedRecords:
        return _LinkedRecords(await method(pmid, limit))

    return lookup


_REFERENCE_SOURCE_NOTES = {
    "pubmed": "Reference list: PubMed/PMC reference links (references deposited in PMC).",
    "icite": (
        "Reference list: NIH iCite. PubMed has no PMC-deposited reference links for this article; "
        "the records themselves come from PubMed."
    ),
}


def _references_lookup(searcher: LiteratureSearcher) -> Callable[[str, int], Awaitable[_LinkedRecords]]:
    """get_article_references lookup that says which source listed the references."""

    async def lookup(pmid: str, limit: int) -> _LinkedRecords:
        found = await searcher.get_article_references_with_source(pmid, limit)
        return _LinkedRecords(
            list(found.articles),
            note=_REFERENCE_SOURCE_NOTES.get(found.source or "", ""),
            no_result_note=(
                "NIH iCite, which lists references PubMed lacks, could not be read; retry later"
                if found.icite_unavailable
                else ""
            ),
        )

    return lookup


def _format_linked_records(heading: str, records: _LinkedRecords, *, pmid: str) -> str:
    """Records within the response budget; the omitted tail is named as one fetch_article_details call."""
    articles = records.articles
    budget = load_settings().response_budget_chars or None
    header = heading.format(pmid=pmid, count=len(articles)) + (f"{records.note}\n\n" if records.note else "")

    def render(shown: int) -> str:
        rest = ",".join(str(row.get("pmid")) for row in articles[shown:] if row.get("pmid"))
        return (
            header
            + format_search_results(articles[:shown])
            + markdown_budget_note(shown, len(articles), budget, f'fetch_article_details(pmids="{rest}")')
        )

    return fit_markdown_records_to_budget(len(articles), render, budget_chars=budget)


async def _citation_link_reply(
    *,
    tool_name: str,
    pmid: object,
    limit: object,
    maximum: int,
    lookup: Callable[[str, int], Awaitable[_LinkedRecords]],
    heading: str,
    no_result_suggestions: list[str],
    failure: str,
) -> str:
    """Validate, look up and render one citation-link tool (related, citing, references)."""
    try:
        normalized_pmid = _normalize_public_pmid(pmid)
        normalized_limit = _validate_limit(limit, maximum=maximum)
    except (IdentifierValidationError, ValueError) as exc:
        return ResponseFormatter.error(
            error=exc,
            suggestion=f"Provide one PMID string and a limit between 1 and {maximum}",
            example=f'{tool_name}(pmid="12345678")',
            tool_name=tool_name,
        )

    logger.info("%s for one PMID", tool_name)
    try:
        records = await lookup(normalized_pmid, normalized_limit)
    except PubMedSearchError as exc:
        logger.warning("%s failed (%s)", tool_name, type(exc).__name__)
        return ResponseFormatter.error(
            error=_public_source_failure(failure, exc, operation=tool_name),
            suggestion="Check PMID format and try again",
            tool_name=tool_name,
        )
    except Exception as exc:
        logger.warning("%s failed (%s)", tool_name, type(exc).__name__)
        return ResponseFormatter.error(
            error=failure,
            suggestion="Check PMID format and try again",
            tool_name=tool_name,
        )
    if not records.articles:
        return ResponseFormatter.no_results(
            query=f"PMID {normalized_pmid}",
            suggestions=[*([records.no_result_note] if records.no_result_note else []), *no_result_suggestions],
        )
    return _format_linked_records(heading, records, pmid=normalized_pmid)


def register_discovery_tools(mcp: MCPServer, searcher: LiteratureSearcher):
    """Register discovery tools for exploring PubMed."""

    @mcp.tool()
    async def find_related_articles(pmid: PMIDText, limit: RelatedLimit = 5) -> str:
        """
        Find articles related to a given PubMed article.
        Uses PubMed's "Related Articles" feature to find similar papers.

        ═══════════════════════════════════════════════════════════════
        🔗 CITATION NETWORK EXPLORATION WORKFLOW
        ═══════════════════════════════════════════════════════════════

        This is ONE of THREE tools for exploring citation networks:

        1️⃣ find_related_articles() ← YOU ARE HERE
           │  📌 Algorithm-based similarity (like PubMed "Similar Articles")
           │  📌 Finds papers with similar topics, MeSH terms, authors
           │  📌 Good for: Discovering related research you might have missed
           └─► Returns: Similar papers (not based on citations)

        2️⃣ find_citing_articles()
           │  📌 Forward citation search (who cited THIS paper?)
           │  📌 Finds papers published AFTER the source article
           │  📌 Good for: Tracking impact, finding follow-up studies
           └─► Returns: Papers that cite this article

        3️⃣ get_article_references()
           │  📌 Backward citation search (what did THIS paper cite?)
           │  📌 Finds papers published BEFORE the source article
           │  📌 Good for: Finding foundational papers, methodology sources
           └─► Returns: This article's bibliography

        ═══════════════════════════════════════════════════════════════
        EXAMPLE WORKFLOW:
        ═══════════════════════════════════════════════════════════════

        Step 1: Start with a key paper
            find_related_articles(pmid="23132851")
            → Find similar research directions

        Step 2: Explore backward (foundations)
            get_article_references(pmid="23132851")
            → Find the foundational papers it builds on

        Step 3: Explore forward (impact)
            find_citing_articles(pmid="23132851")
            → Find how the field developed after this paper

        Args:
            pmid: PubMed ID of the source article ("12345678" or "PMID:12345678").
            limit: Maximum number of related articles to return (1-50, default: 5).

        Returns:
            List of related articles with details.
        """
        return await _citation_link_reply(
            tool_name="find_related_articles",
            pmid=pmid,
            limit=limit,
            maximum=50,
            lookup=_plain_lookup(searcher.get_related_articles),
            heading="📚 **Related Articles for PMID {pmid}** ({count} found)\n\n",
            no_result_suggestions=[
                "Check if the PMID is correct",
                "Try find_citing_articles to see papers citing this article",
                "Try get_article_references to see this article's bibliography",
            ],
            failure="PubMed related-article lookup failed",
        )

    @mcp.tool()
    async def find_citing_articles(pmid: PMIDText, limit: CitationLinkLimit = 10) -> str:
        """
        Find articles that cite a given PubMed article.
        Uses PubMed Central's citation data to find papers that reference this article.

        ═══════════════════════════════════════════════════════════════
        📈 FORWARD CITATION SEARCH (Impact Tracking)
        ═══════════════════════════════════════════════════════════════

        Direction: Source Paper → Papers that cite it (FORWARD in time)

        USE CASES:
        ──────────
        - 🔬 Track research impact: Who built on this work?
        - 📊 Find follow-up studies: What happened after this discovery?
        - 🔄 Identify controversies: Papers that challenge or refute findings
        - 📚 Literature review: Ensure you have the latest developments

        COMPLEMENTARY TOOLS:
        ────────────────────
        - get_article_references(): BACKWARD search (what this paper cited)
        - find_related_articles(): Similar papers (topic-based, not citation-based)

        ═══════════════════════════════════════════════════════════════
        EXAMPLE:
        ═══════════════════════════════════════════════════════════════

        # Find papers that cite a landmark CRISPR paper
        find_citing_articles(pmid="23287718", limit=20)
        → Returns papers published AFTER 2012 that reference this work

        # Then analyze citation metrics
        get_citation_metrics(pmids="last")
        → See which citing papers are most influential

        Args:
            pmid: PubMed ID of the source article ("12345678" or "PMID:12345678").
            limit: Maximum number of citing articles to return (1-100, default: 10).

        Returns:
            List of citing articles with details.
        """
        return await _citation_link_reply(
            tool_name="find_citing_articles",
            pmid=pmid,
            limit=limit,
            maximum=100,
            lookup=_plain_lookup(searcher.get_citing_articles),
            heading="📖 **Articles Citing PMID {pmid}** ({count} found)\n\n",
            no_result_suggestions=[
                "Article may not be indexed in PMC",
                "Article may have no citations yet",
                "Try find_related_articles for similar papers",
                "Try get_article_references to see its bibliography",
            ],
            failure="PubMed citing-article lookup failed",
        )

    @mcp.tool()
    async def get_article_references(pmid: PMIDText, limit: CitationLinkLimit = 20) -> str:
        """
        Get the references (bibliography) of a PubMed article.

        Returns the list of articles that this paper cites in its bibliography.
        The reference list comes from PubMed's reference links (references
        deposited in PMC) or, when PubMed has none, from NIH iCite; the reply
        names which source listed it.
        This is the OPPOSITE of find_citing_articles:
        - get_article_references: Papers THIS article cites (backward in time)
        - find_citing_articles: Papers that cite THIS article (forward in time)

        ═══════════════════════════════════════════════════════════════
        📚 BACKWARD CITATION SEARCH (Foundation Discovery)
        ═══════════════════════════════════════════════════════════════

        Direction: Source Paper → Papers it cited (BACKWARD in time)

        USE CASES:
        ──────────
        - 🏛️ Find foundational papers: Core works the field builds on
        - ⚗️ Methodology sources: Papers describing techniques used
        - 📖 Background reading: Build understanding of a topic
        - 🔍 Verify claims: Check sources for specific assertions

        ═══════════════════════════════════════════════════════════════
        EXAMPLE WORKFLOW:
        ═══════════════════════════════════════════════════════════════

        # Start with a recent review article
        get_article_references(pmid="38123456", limit=50)
        → Get the bibliography of this review

        # Find most-cited foundational papers
        get_citation_metrics(pmids="last", sort_by="citation_count")
        → Identify which references are the most influential

        # Read a foundational paper
        fetch_article_details(pmids="12345678")
        → Get full details of an important reference

        Args:
            pmid: PubMed ID of the source article ("12345678" or "PMID:12345678").
            limit: Maximum number of references to return (1-100, default: 20).

        Returns:
            List of referenced articles with details.
        """
        return await _citation_link_reply(
            tool_name="get_article_references",
            pmid=pmid,
            limit=limit,
            maximum=100,
            lookup=_references_lookup(searcher),
            heading=(
                "📚 **References of PMID {pmid}** ({count} found)\n\n"
                "These are the papers cited BY this article (its bibliography):\n\n"
            ),
            no_result_suggestions=[
                "Neither PubMed (references deposited in PMC) nor NIH iCite lists references for this article",
                "Try find_citing_articles to see papers citing this article",
            ],
            failure="PubMed article-reference lookup failed",
        )

    @mcp.tool()
    async def fetch_article_details(
        pmids: ExplicitPMIDBatchInput,
        output_format: Literal["markdown", "json", "toon"] = "markdown",
        fields: Annotated[
            str | None,
            Field(
                default=None,
                max_length=300,
                description=(
                    "Comma-separated fields to return instead of full records, e.g. "
                    '"publication_types,integrity" or "title,year,abstract". One of: ' + ", ".join(ARTICLE_FIELDS)
                ),
            ),
        ] = None,
    ) -> str:
        """
        Fetch detailed information for one or more PubMed articles.

        For many records, ask only for what you need with ``fields`` (one small
        row per record): classifying 300 records by type or retraction status
        is ``fields="publication_types,integrity"``, one call.

        Args:
            pmids: PubMed IDs - accepts multiple formats:
                   - "12345678" (single)
                   - "12345678,87654321" (comma-separated)
                   - "PMID:12345678" (with prefix)
                   - ["12345678", "87654321"] (list)
                   - '["12345678", "87654321"]' (JSON array string)
                   - Newlines, semicolons, pipes, and Chinese separators are also accepted.
                   Inputs are string-only and fail as a complete batch when any PMID is invalid.

        Returns:
            Detailed information for each article.
        """
        normalized_output_format = normalize_output_format(output_format)
        try:
            normalized_pmids = _normalize_public_pmid_batch(pmids, allow_last=False)
        except IdentifierValidationError as exc:
            return ResponseFormatter.error(
                error=exc,
                suggestion="Use PMID strings, a flat string array, or a JSON array string; every item must be valid",
                example='fetch_article_details(pmids="12345678,87654321")',
                tool_name="fetch_article_details",
                output_format=normalized_output_format,
            )
        if not normalized_pmids:
            return ResponseFormatter.error(
                error="No PMIDs provided",
                suggestion="Provide one or more valid PMID numbers",
                example='fetch_article_details(pmids="12345678,87654321")',
                tool_name="fetch_article_details",
                output_format=normalized_output_format,
            )

        try:
            projection = parse_article_fields(fields)
        except ValueError as exc:
            return ResponseFormatter.error(
                error=exc,
                example='fetch_article_details(pmids="12345678,87654321", fields="publication_types,integrity")',
                tool_name="fetch_article_details",
                output_format=normalized_output_format,
            )

        logger.info("Fetching details for %s PMID values", len(normalized_pmids))
        try:
            results = await searcher.fetch_details(normalized_pmids)
            if projection is not None and results:
                return _format_projection(normalized_pmids, results, projection, normalized_output_format)

            if not results:
                if is_structured_output_format(normalized_output_format):
                    structured_output_format = preferred_structured_output_format(normalized_output_format)
                    return serialize_structured_payload(
                        {
                            "tool": "fetch_article_details",
                            "pmids_requested": normalized_pmids,
                            "article_count": 0,
                            "articles": [],
                            "source_counts": [make_source_count_row("pubmed", 0)],
                            "next_tools": [
                                make_next_tool(
                                    "unified_search",
                                    "Resolve valid PubMed records first when the requested PMIDs cannot be materialized.",
                                    f'unified_search(query="<topic>", output_format="{structured_output_format}")',
                                )
                            ],
                            "next_commands": [
                                f'unified_search(query="<topic>", output_format="{structured_output_format}")'
                            ],
                            "section_provenance": {
                                "articles": make_section_provenance(
                                    surfacing_source="PubMed / NCBI Entrez",
                                    canonical_host="PubMed",
                                    provenance="direct",
                                    note="No PubMed records were returned for the requested PMIDs.",
                                ),
                                "source_counts": make_section_provenance(
                                    surfacing_source="pubmed-search-mcp",
                                    canonical_host=None,
                                    provenance="derived",
                                    note="Counts reflect the absence of resolved records from PubMed.",
                                    upstream_sources=["pubmed"],
                                ),
                                "next_tools": make_section_provenance(
                                    surfacing_source="pubmed-search-mcp",
                                    canonical_host="pubmed-search-mcp",
                                    provenance="derived",
                                    note="Fallback navigation is generated locally when no records are returned.",
                                ),
                            },
                        },
                        normalized_output_format,
                    )
                return ResponseFormatter.no_results(
                    query=f"PMIDs: {', '.join(normalized_pmids)}",
                    suggestions=[
                        "Check if the PMIDs are correct",
                        "Use unified_search to find valid PMIDs",
                    ],
                )

            if is_structured_output_format(normalized_output_format):
                return _format_fetch_article_details_json(normalized_pmids, results, normalized_output_format)

            return _format_fetch_article_details_markdown(results)
        except PubMedSearchError as exc:
            logger.warning("Article-detail lookup failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error=_public_source_failure(
                    "PubMed article-detail lookup failed",
                    exc,
                    operation="fetch_article_details",
                ),
                suggestion="Check PMID format and try again",
                tool_name="fetch_article_details",
                output_format=normalized_output_format,
            )
        except Exception as exc:
            logger.warning("Article-detail lookup failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="PubMed article-detail lookup failed",
                suggestion="Check PMID format and try again",
                tool_name="fetch_article_details",
                output_format=normalized_output_format,
            )

    @mcp.tool()
    async def get_citation_metrics(
        pmids: PMIDBatchInput,
        sort_by: CitationSortField = "citation_count",
        min_citations: NonNegativeCitationCount | None = None,
        min_rcr: NonNegativeMetric | None = None,
        min_percentile: PercentileThreshold | None = None,
        output_format: Literal["markdown", "json", "toon"] = "markdown",
    ) -> str:
        """
        Get citation metrics from NIH iCite for articles.

        Returns field-normalized citation data including:
        - citation_count: Total number of citations
        - relative_citation_ratio (RCR): Field-normalized metric (1.0 = average)
        - nih_percentile: Percentile ranking (0-100)
        - citations_per_year: Citation velocity
        - apt: Approximate Potential to Translate (clinical relevance 0-1)

        Can sort and filter results by citation metrics.

        Args:
            pmids: PubMed IDs - accepts multiple formats:
                   - "12345678,87654321" (comma-separated)
                   - ["12345678", "87654321"] (list)
                   - '["12345678", "87654321"]' (JSON array string)
                   - "PMID:12345678" (with prefix)
                   - "last" to use PMIDs from the last search
                   Batches are fail-closed and limited to 1,000 items before deduplication.
            sort_by: Metric to sort by:
                - "citation_count": Raw citation count (default)
                - "relative_citation_ratio": Field-normalized (recommended)
                - "nih_percentile": Percentile ranking
                - "citations_per_year": Citation velocity
            min_citations: Filter out articles with fewer citations
            min_rcr: Filter out articles with RCR below threshold (e.g., 1.0 = average)
            min_percentile: Filter out articles below percentile (e.g., 50 = top half)

        Returns:
            Articles with citation metrics, sorted and filtered as requested.
            iCite transport or response failures return an explicit retryable
            error and are never rendered as an empty/unindexed result.
        """
        normalized_output_format = normalize_output_format(output_format)

        try:
            normalized_pmids = _normalize_public_pmid_batch(pmids)
            _validate_citation_metric_inputs(
                sort_by=sort_by,
                min_citations=min_citations,
                min_rcr=min_rcr,
                min_percentile=min_percentile,
            )
        except (IdentifierValidationError, ValueError) as exc:
            return ResponseFormatter.error(
                error=exc,
                suggestion="Provide valid PMIDs and citation metric controls",
                example='get_citation_metrics(pmids="12345678", sort_by="citation_count")',
                tool_name="get_citation_metrics",
                output_format=normalized_output_format,
            )

        try:
            logger.info("Getting citation metrics for %d PMID values", len(normalized_pmids))

            # Handle "last" keyword
            if normalized_pmids == ["last"]:
                from ._common import get_last_search_pmids

                last_pmids = get_last_search_pmids()
                if not last_pmids:
                    return ResponseFormatter.error(
                        error="No previous search results found",
                        suggestion="Search first or provide PMIDs directly",
                        example='get_citation_metrics(pmids="12345678,87654321")',
                        tool_name="get_citation_metrics",
                        output_format=normalized_output_format,
                    )
                pmid_list = InputNormalizer.normalize_pmids(last_pmids, allow_last=False)
            else:
                pmid_list = normalized_pmids

            if not pmid_list:
                return ResponseFormatter.error(
                    error="No valid PMIDs provided",
                    suggestion="Provide PMIDs or use 'last' for recent search results",
                    example='get_citation_metrics(pmids="12345678")',
                    tool_name="get_citation_metrics",
                    output_format=normalized_output_format,
                )

            # Get metrics from iCite
            metrics = await searcher.get_citation_metrics(pmid_list)

            if not metrics:
                return ResponseFormatter.no_results(
                    query=f"PMIDs: {', '.join(pmid_list[:5])}{'...' if len(pmid_list) > 5 else ''}",
                    suggestions=[
                        "Articles may be too recent (iCite needs time to index)",
                        "Check if PMIDs are correct",
                        "Try fetch_article_details to verify the articles exist",
                    ],
                    output_format=normalized_output_format,
                    tool_name="get_citation_metrics",
                )

            # Convert to list for sorting/filtering
            articles: list[dict[str, Any]] = [{"pmid": pmid, "icite": data} for pmid, data in metrics.items()]

            articles = searcher.filter_by_citations(
                articles, min_citations=min_citations, min_rcr=min_rcr, min_percentile=min_percentile
            )

            if not articles:
                return ResponseFormatter.no_results(
                    query=f"Filtered PMIDs: {', '.join(pmid_list[:5])}{'...' if len(pmid_list) > 5 else ''}",
                    suggestions=[
                        "Relax one or more citation filters",
                        "Try sorting without filters first to inspect the raw iCite rows",
                    ],
                    output_format=normalized_output_format,
                    tool_name="get_citation_metrics",
                )

            articles = searcher.sort_by_citations(articles, metric=sort_by)

            if is_structured_output_format(normalized_output_format):
                return _format_citation_metrics_structured(
                    normalized_pmids,
                    pmid_list,
                    articles,
                    sort_by=sort_by,
                    min_citations=min_citations,
                    min_rcr=min_rcr,
                    min_percentile=min_percentile,
                    total_metrics=len(metrics),
                    output_format=normalized_output_format,
                )

            return _format_citation_metrics_markdown(
                articles,
                sort_by=sort_by,
                min_citations=min_citations,
                min_rcr=min_rcr,
                min_percentile=min_percentile,
            )

        except ServiceUnavailableError as exc:
            logger.warning("Citation-metrics lookup failed (%s)", type(exc).__name__)
            safe_error = ServiceUnavailableError(
                "citation-metrics lookup failed",
                service="NIH iCite",
                context=ErrorContext(
                    operation="get_citation_metrics",
                    retry_after=exc.context.retry_after,
                ),
            )
            return ResponseFormatter.error(
                error=safe_error,
                suggestion="NIH iCite is temporarily unavailable; retry later and do not treat this as missing citation data",
                tool_name="get_citation_metrics",
                output_format=normalized_output_format,
            )
        except Exception as exc:
            logger.warning("Citation-metrics lookup failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="NIH iCite citation-metrics lookup failed",
                suggestion="Check PMID format and try again",
                tool_name="get_citation_metrics",
                output_format=normalized_output_format,
            )
