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

import json
import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from pubmed_search.application.chronicle.citation_source import SearcherCitationSource
from pubmed_search.application.citation_network.listing import LinkSelection, list_linked, shared_references
from pubmed_search.application.records import (
    Reading,
    author_details,
    author_orcids,
    fetch_with,
    missing_abstract,
    newer_keys,
    notice_values,
)
from pubmed_search.domain.services.publication_integrity import STATUS_NONE_FOUND, assess_integrity, refers_to
from pubmed_search.domain.value_objects import MAX_PMIDS_PER_REQUEST, IdentifierValidationError
from pubmed_search.domain.value_objects.publication_types import book_label, publication_type_terms
from pubmed_search.shared.exceptions import ErrorContext, PublicRequestError, ServiceUnavailableError
from pubmed_search.shared.markdown import escape_markdown_table_cell, escape_markdown_text
from pubmed_search.shared.settings import load_settings

from ._common import (
    InputNormalizer,
    LastSearchUnavailableError,
    ResponseFormatter,
    format_search_results,
    public_source_failure,
    resolve_pmid_selection,
)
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
    normalize_output_format,
    preferred_structured_output_format,
    serialize_structured_payload,
)
from .citation_lists import (
    ListFormat,
    PageCall,
    format_linked_list,
    format_shared_references,
)
from .tool_input import ExplicitPMIDBatchInput, PMIDBatchInput, PMIDText  # noqa: TC001 - runtime MCP schema annotations
from .tool_session import last_search_note

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.domain.value_objects.linked_pmids import LinkRelation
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
MAX_LIST_PAGE = 500
DEFAULT_LIST_PAGE = 100
DEFAULT_SHARED_PAGE = 30
ListLimit = Annotated[int, Field(strict=True, ge=1, le=MAX_LIST_PAGE)]
ListOffset = Annotated[int, Field(strict=True, ge=0)]
ListYear = Annotated[int, Field(strict=True, ge=1000, le=2100)]
_METRIC_FIELDS = (
    "title",
    "journal",
    "year",
    "citation_count",
    "relative_citation_ratio",
    "nih_percentile",
    "citations_per_year",
    "apt",
)
_CITATION_SORT_FIELDS = {
    "citation_count",
    "relative_citation_ratio",
    "nih_percentile",
    "citations_per_year",
}


def _normalize_public_pmid_batch(value: object, *, allow_last: bool = True) -> list[str]:
    """Apply the shared public PMID parser before contacting a provider."""
    return InputNormalizer.normalize_pmids(value, allow_last=allow_last)


def _normalize_public_pmid(value: object) -> str:
    """Parse exactly one PMID from the public string-only contract."""
    pmids = _normalize_public_pmid_batch(value, allow_last=False)
    if len(pmids) != 1:
        raise IdentifierValidationError("Exactly one PMID is required")
    return pmids[0]


def _unless(value: str, default: str) -> str | None:
    """*value* for a continuation call, or ``None`` when it is the default."""
    return None if value == default else value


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
    "author_details",
    "orcids",
    "abstract",
    "publication_types",
    "mesh_terms",
    "keywords",
    "epub_date",
    "issue_date",
    "crdt",
    "edat",
    "received",
    "accepted",
    "integrity",
    "marks",
    "notice_dates",
    "refers_to",
    "design",
    "grants",
    "notice_titles",
    "mesh_full",
    "substances",
)


_LIST_FIELDS = frozenset(
    {
        "authors",
        "publication_types",
        "mesh_terms",
        "mesh_full",
        "substances",
        "keywords",
        "notice_dates",
        "notice_titles",
    }
)
#: Record keys that are shown only when a field asks for them.
_ON_REQUEST_KEYS = frozenset({"received", "accepted", "orcids", "grants", "mesh_full", "substances"})
#: What to ask for when complete records of many papers do not fit into one answer.
_SHORTER = (
    'Records of many papers are shorter with fields="title,year,abstract", and with '
    'fields="title,design,integrity" where the abstract is not needed'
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


def _journal(article: dict[str, Any]) -> str:
    return book_label(article) or article.get("journal") or ""


def _project_article(article: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    row: dict[str, Any] = {"pmid": str(article.get("pmid") or "")}
    for field in fields:
        if field == "integrity":
            row["integrity"] = assess_integrity([("pubmed", article)]).label
        elif field == "marks":
            row["marks"] = list(assess_integrity([("pubmed", article)]).marks)
        elif field == "refers_to":
            row["refers_to"] = list(refers_to(article))
        elif field == "author_details":
            row["author_details"] = author_details(article)
        elif field == "orcids":
            row["orcids"] = author_orcids(article)
        elif field == "grants":
            row["grants"] = list(article.get("grants") or ())
        elif field == "journal":
            row["journal"] = _journal(article)
        elif field == "design":
            from pubmed_search.domain.services.study_design import classify_study_design
            from pubmed_search.domain.services.trial_report import beside_type
            from pubmed_search.domain.value_objects.trial_numbers import record_numbers

            text = {"title": str(article.get("title") or ""), "abstract": str(article.get("abstract") or "")}
            design = classify_study_design(article.get("publication_types"), article.get("mesh_terms"), **text)
            row["design"] = beside_type(design.family, design, **text, registered=any(record_numbers(article)))
        elif field == "year":
            row["year"] = str(article.get("year") or "")
        elif field in _LIST_FIELDS:
            row[field] = [str(value) for value in article.get(field) or []]
        else:
            row[field] = article.get(field) or ""
            if field == "abstract" and article.get("other_abstracts"):
                row["other_abstracts"] = article["other_abstracts"]
    return row


def _format_projection(
    requested_pmids: list[str], articles: list[dict[str, Any]], fields: tuple[str, ...], output_format: str
) -> str:
    rows = [_project_article(article, fields) for article in articles]
    missing = _missing_pmids(requested_pmids, articles)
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
    header = [f"PubMed returned no record for: {', '.join(missing)}", ""] if missing else []
    header += ["| PMID | " + " | ".join(fields) + " |", "|" + "---|" * (len(fields) + 1)]
    lines = [
        f"| {row['pmid']} | " + " | ".join(_projection_cell(field, row) for field in fields) + " |" for row in rows
    ]

    def render(shown: int) -> str:
        title, footer = _shown_records(shown, len(rows), budget, rest_call(rows[shown:]))
        return (
            "\n".join([f"## {title}: {field_arg}" if shown == len(rows) else title, "", *header, *lines[:shown]])
            + footer
        )

    return fit_markdown_records_to_budget(len(rows), render, budget_chars=budget)


def _projection_cell(field: str, row: dict[str, Any]) -> str:
    value = row[field]
    if field == "abstract" and not value:
        return escape_markdown_table_cell(missing_abstract(row))
    if field == "integrity" and value == STATUS_NONE_FOUND:
        return "no notices"
    if field in {"author_details", "grants"}:
        value = [json.dumps(entry, ensure_ascii=False) for entry in value]
    return escape_markdown_table_cell("; ".join(value) if isinstance(value, list) else value)


def _shown_records(shown: int, total: int, budget_chars: int | None, rest_call: str) -> tuple[str, str]:
    """First and last line of a record list; a cut is stated in both, its call in the first."""
    if shown >= total:
        return f"{total} article{'s' if total != 1 else ''}", ""
    return (
        f"**Showing {shown} of {total} articles** (response budget {budget_chars or 0:,} characters). "
        f"The rest: `{rest_call}`",
        f"\n\n{total - shown} more articles: use the call in the first line.",
    )


def _format_fetch_article_details_json(
    requested_pmids: list[str],
    articles: list[dict[str, Any]],
    output_format: OutputFormat = "json",
) -> str:
    """Format fetch_article_details as an agent-oriented JSON envelope."""
    structured_output_format = preferred_structured_output_format(output_format)
    articles = [{key: value for key, value in row.items() if key not in _ON_REQUEST_KEYS} for row in articles]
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

    articles = [
        {**article, "journal": _journal(article), "integrity": assess_integrity([("pubmed", article)]).to_dict()}
        for article in articles
    ]
    payload = {
        "tool": "fetch_article_details",
        "pmids_requested": requested_pmids,
        "article_count": len(articles),
        "missing_pmids": _missing_pmids(requested_pmids, articles),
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
        adjust=lambda candidate, _shown: {
            **candidate,
            "response_budget": {**candidate["response_budget"], "shorter": _SHORTER},
        },
    )


def _format_fetch_article_details_markdown(requested_pmids: list[str], results: list[dict[str, Any]]) -> str:
    """Complete records within the response budget; the first line names what is left out."""
    budget = load_settings().response_budget_chars or None
    missing = _missing_pmids(requested_pmids, results)

    def render(shown: int) -> str:
        rest = ",".join(str(row.get("pmid")) for row in results[shown:] if row.get("pmid"))
        heading, footer = _shown_records(shown, len(results), budget, f'fetch_article_details(pmids="{rest}")')
        if missing:
            heading += f"\n\nPubMed returned no record for: {', '.join(missing)}"
        if shown < len(results):
            heading += f"\n\n{_SHORTER}."
        return format_search_results(results[:shown], heading=heading, full_abstracts=True).rstrip() + footer

    return fit_markdown_records_to_budget(len(results), render, budget_chars=budget)


def _missing_pmids(requested_pmids: list[str], articles: list[dict[str, Any]]) -> list[str]:
    found = {str(article.get("pmid") or "") for article in articles}
    return [pmid for pmid in requested_pmids if pmid not in found]


@dataclass(frozen=True)
class _MetricsPage:
    """The ranked iCite rows of one get_citation_metrics call, and what they leave out."""

    rows: list[dict[str, Any]]
    offset: int
    matched: int
    requested: int
    without_data: list[str]
    sort_by: str
    filters: dict[str, Any]
    set_note: str


def _format_citation_metrics_structured(page: _MetricsPage, call: PageCall, output_format: OutputFormat) -> str:
    """Format get_citation_metrics as a structured agent-facing payload."""
    structured = preferred_structured_output_format(output_format)
    rows = [{key: row.get(key) for key in ("pmid", *_METRIC_FIELDS)} for row in page.rows]
    pmid_csv, pmid_note = hint_pmids([row["pmid"] for row in rows], listed_in="articles")
    next_tools, next_commands = finalize_next_tools(
        [
            make_next_tool(
                "fetch_article_details",
                "Read the records behind the ranking." + pmid_note,
                f'fetch_article_details(pmids="{pmid_csv}", output_format="{structured}")',
            )
        ]
    )
    more = page.offset + len(rows) < page.matched
    payload = {
        "tool": call.tool,
        "requested": page.requested,
        "article_count": page.matched,
        "no_icite_data": page.without_data,
        "sort_by": page.sort_by,
        "filters": page.filters,
        "offset": page.offset,
        "next": call.after(len(rows)) if more else None,
        "articles": rows,
        "source_counts": [make_source_count_row("nih-icite", len(rows), page.matched)],
        "next_tools": next_tools,
        "next_commands": next_commands,
        "section_provenance": {
            "articles": make_section_provenance(
                surfacing_source="NIH iCite",
                canonical_host="NIH iCite",
                provenance="direct",
                note="Metrics come directly from NIH iCite; null means iCite reports no value.",
            )
        },
    }
    if page.set_note:
        payload["pmids_note"] = page.set_note
    return fit_record_list_to_budget(
        payload,
        key="articles",
        output_format=output_format,
        budget_chars=load_settings().response_budget_chars or None,
        remainder_call=lambda rest: call.after(len(rows) - len(rest)),
        adjust=lambda candidate, shown: {**candidate, "next": call.after(shown)} if shown < len(rows) else candidate,
    )


def _metric(value: object, digits: int) -> str:
    return "-" if isinstance(value, bool) or not isinstance(value, (int, float)) else f"{value:.{digits}f}"


def _format_citation_metrics_markdown(page: _MetricsPage, call: PageCall) -> str:
    """One line per article; the rest is one call away."""
    head = f"Citation metrics (NIH iCite) for {page.requested:,} PMIDs"
    head += f" ({page.set_note})." if page.set_note else "."
    if page.without_data:
        head += f" No iCite data for {len(page.without_data):,}: {', '.join(page.without_data)}."
    if page.filters:
        head += f" {page.matched:,} pass {', '.join(f'{name}={value}' for name, value in page.filters.items())}."
    legend = "RCR 1.0 = field average; percentile among NIH-funded papers; APT = likelihood of clinical citation."
    lines = [
        " | ".join(
            (
                str(row["pmid"]),
                *(escape_markdown_text(row.get(key) or "-") for key in ("year", "journal")),
                _metric(row.get("citation_count"), 0),
                _metric(row.get("relative_citation_ratio"), 2),
                _metric(row.get("nih_percentile"), 1),
                _metric(row.get("citations_per_year"), 1),
                _metric(row.get("apt"), 2),
                escape_markdown_text(row.get("title") or "-"),
            )
        )
        for row in page.rows
    ]

    def render(shown: int) -> str:
        first, last = page.offset + 1, page.offset + shown
        text = "\n".join(
            [
                f"{head} Showing {first:,}-{last:,} of {page.matched:,} by {page.sort_by}.",
                legend,
                "",
                "PMID | year | journal | citations | RCR | percentile | per year | APT | title",
                *lines[:shown],
            ]
        )
        return text + (f"\n\n{page.matched - last:,} more: `{call.after(shown)}`" if last < page.matched else "")

    return fit_markdown_records_to_budget(
        len(lines), render, budget_chars=load_settings().response_budget_chars or None
    )


def _argument_error(tool_name: str, error: Exception, output_format: str) -> str:
    name = "pmids" if tool_name == "get_article_references" else "pmid"
    return ResponseFormatter.error(
        error=str(error), example=f'{tool_name}({name}="12345678")', tool_name=tool_name, output_format=output_format
    )


async def _linked_list_reply(
    searcher: LiteratureSearcher,
    relation: LinkRelation,
    *,
    tool_name: str,
    pmid: object,
    selection: LinkSelection,
    output_format: ListFormat,
    arguments: dict[str, Any],
    empty: str,
    failure: str,
) -> str:
    """Validate, look up and render the articles linked to one PMID."""
    try:
        article = _normalize_public_pmid(pmid)
        _validate_page(selection.offset, selection.limit, years=(selection.min_year, selection.max_year))
        if selection.publication_type:
            publication_type_terms(selection.publication_type)
    except (IdentifierValidationError, ValueError) as exc:
        return _argument_error(tool_name, exc, output_format)

    logger.info("%s for one PMID", tool_name)
    try:
        result = await list_linked(searcher, article, relation, selection)
    except PublicRequestError as exc:
        return _argument_error(tool_name, exc, output_format)
    except Exception as exc:
        logger.warning("%s failed (%s)", tool_name, type(exc).__name__)
        return ResponseFormatter.error(
            error=public_source_failure(failure, exc, operation=tool_name),
            suggestion="Check PMID format and try again",
            tool_name=tool_name,
            output_format=output_format,
        )
    if not result.linked.pmids:
        outage = "a source of these links (NIH iCite or NCBI's ELink) could not be read; retry later"
        return ResponseFormatter.no_results(
            query=f"PMID {article}",
            suggestions=[outage if result.linked.partial else empty],
            output_format=output_format,
            tool_name=tool_name,
        )
    call = PageCall(tool_name, arguments, selection.offset)
    return format_linked_list(result, relation, article, selection, call, output_format)


def _validate_page(
    offset: object,
    limit: object,
    *,
    maximum: int = MAX_LIST_PAGE,
    years: tuple[int | None, int | None] = (None, None),
) -> None:
    """Apply the paging bounds to direct Python calls as well as MCP protocol calls."""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= maximum):
        raise ValueError(f"limit must be an integer between 1 and {maximum}")
    if years[0] is not None and years[1] is not None and years[0] > years[1]:
        raise ValueError("min_year must not exceed max_year")


async def _paper_set(
    searcher: LiteratureSearcher, pmids: str | list[str] | None, query: str | None
) -> tuple[list[str], str]:
    """The papers get_article_references was asked about, and where they came from."""
    if (pmids is None) == (query is None):
        raise ValueError("Provide either pmids or query")
    if pmids is not None:
        requested = _normalize_public_pmid_batch(pmids)
        return resolve_pmid_selection(requested, complete=True), last_search_note(requested)
    population = await SearcherCitationSource(searcher).population(InputNormalizer.normalize_query(query or ""))
    available = population.provenance["available"]
    if population.provenance["truncated"]:
        return population.pmids, f"the first {len(population.pmids):,} of {available:,} PubMed matches"
    return population.pmids, "every PubMed match of the query"


def register_discovery_tools(mcp: MCPServer, searcher: LiteratureSearcher):
    """Register discovery tools for exploring PubMed."""

    @mcp.tool()
    async def find_related_articles(
        pmid: PMIDText, limit: ListLimit = 20, offset: ListOffset = 0, output_format: ListFormat = "lines"
    ) -> str:
        """
        Find articles related to a given PubMed article.

        PubMed's "Similar articles" (text and MeSH similarity, not citations),
        most similar first, one line per record with the total. For citations
        use find_citing_articles and get_article_references.

        Args:
            output_format: "lines", "abstracts" (full abstract under each line),
                "pmids" (identifiers only) or "json".
        """
        return await _linked_list_reply(
            searcher,
            "related",
            tool_name="find_related_articles",
            pmid=pmid,
            selection=LinkSelection(offset=offset, limit=limit, records=output_format != "pmids"),
            output_format=output_format,
            arguments={"pmid": pmid, "limit": limit, "output_format": _unless(output_format, "lines")},
            empty="PubMed computes no similar articles for this PMID; check that it is correct",
            failure="PubMed related-article lookup failed",
        )

    @mcp.tool()
    async def find_citing_articles(
        pmid: PMIDText,
        min_year: ListYear | None = None,
        max_year: ListYear | None = None,
        publication_type: Annotated[str | None, Field(max_length=80)] = None,
        sort: Literal["newest", "most_cited"] = "newest",
        limit: ListLimit | None = None,
        offset: ListOffset = 0,
        output_format: ListFormat = "lines",
    ) -> str:
        """
        Find articles that cite a given PubMed article.

        The union of NIH iCite and PubMed citation links, one line per record:
        PMID, year, journal, type, citations, retraction or correction flag,
        title. The first line gives the total and the count per source; filters
        run over all citing articles, not over the page.

        Args:
            publication_type: "rct", "trial", "meta", "systematic review",
                "review", "guideline" or any PubMed publication type;
                comma-separated for either.
            limit: Records per page (default 100; every PMID with "pmids").
            output_format: "lines", "abstracts" (full abstract under each line),
                "pmids" (identifiers only) or "json".
        """
        page = limit or (None if output_format == "pmids" else DEFAULT_LIST_PAGE)
        return await _linked_list_reply(
            searcher,
            "citing",
            tool_name="find_citing_articles",
            pmid=pmid,
            selection=LinkSelection(
                min_year=min_year,
                max_year=max_year,
                publication_type=publication_type,
                most_cited_first=sort == "most_cited",
                offset=offset,
                limit=page,
                records=output_format != "pmids",
            ),
            output_format=output_format,
            arguments={
                "pmid": pmid,
                "min_year": min_year,
                "max_year": max_year,
                "publication_type": publication_type,
                "sort": _unless(sort, "newest"),
                "limit": limit,
                "output_format": _unless(output_format, "lines"),
            },
            empty="Neither PubMed nor NIH iCite lists an article citing this one; citations of a book or chapter are recorded only in part",
            failure="PubMed citing-article lookup failed",
        )

    @mcp.tool()
    async def get_article_references(
        pmids: PMIDBatchInput | None = None,
        query: Annotated[str | None, Field(max_length=4000)] = None,
        limit: ListLimit | None = None,
        offset: ListOffset = 0,
        output_format: ListFormat = "lines",
    ) -> str:
        """
        Get the references of one article, or what a set of articles builds on.

        One PMID: its reference list (PubMed links and NIH iCite), one line per
        reference, with the total. Several PMIDs, "last" or a PubMed query: the
        references most cited within the set as n/N, with total citations,
        co-published versions merged, and which of them cite each other.

        Args:
            query: PubMed query; its whole result set is the set of papers.
            limit: References per page (default 100; 30 for a set).
            output_format: "lines", "abstracts" (full abstract under each line),
                "pmids" (identifiers only) or "json".
        """
        tool_name = "get_article_references"
        failure = "PubMed article-reference lookup failed"
        query = (query or "").strip() or None
        try:
            _validate_page(offset, limit)
            papers, note = await _paper_set(searcher, pmids, query)
        except (LastSearchUnavailableError, IdentifierValidationError, ValueError) as exc:
            return _argument_error(tool_name, exc, output_format)
        except Exception as exc:
            logger.warning("%s failed (%s)", tool_name, type(exc).__name__)
            return ResponseFormatter.error(
                error=public_source_failure(failure, exc, operation=tool_name), tool_name=tool_name
            )
        arguments = {
            "pmids": None if query else ("last" if note else papers),
            "query": query,
            "limit": limit,
            "output_format": _unless(output_format, "lines"),
        }
        if len(papers) == 1:
            page = limit or (None if output_format == "pmids" else DEFAULT_LIST_PAGE)
            return await _linked_list_reply(
                searcher,
                "references",
                tool_name=tool_name,
                pmid=papers[0],
                selection=LinkSelection(offset=offset, limit=page, records=output_format != "pmids"),
                output_format=output_format,
                arguments=arguments,
                empty="Neither the PubMed record nor NIH iCite lists references for this article",
                failure=failure,
            )
        if not papers:
            return ResponseFormatter.no_results(query=query, tool_name=tool_name, output_format=output_format)
        try:
            shared = await shared_references(
                searcher, papers, offset=offset, limit=limit or DEFAULT_SHARED_PAGE, records=output_format != "pmids"
            )
        except Exception as exc:
            logger.warning("%s failed (%s)", tool_name, type(exc).__name__)
            return ResponseFormatter.error(
                error=public_source_failure("Reference-list lookup failed", exc, operation=tool_name),
                tool_name=tool_name,
                output_format=output_format,
            )
        return format_shared_references(shared, note, PageCall(tool_name, arguments, offset), output_format)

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
                    '"publication_types,integrity" or "title,year,abstract". crdt: day the record entered PubMed '
                    "(book: last revised or published); notice_dates: that of each notice about it; refers_to: "
                    "what a comment or notice is about; author_details: every author with affiliations and ORCID iD; "
                    "received, accepted: days of the manuscript; notice_titles: tell an editor's note from an erratum; "
                    "mesh_full: headings with subheadings, * before a major topic. One of: " + ", ".join(ARTICLE_FIELDS)
                ),
            ),
        ] = None,
    ) -> str:
        """
        Fetch detailed information for one or more PubMed articles.

        For many records, name the ``fields`` you need (one row per record):
        ``fields="publication_types,integrity"`` classifies 300 in one call.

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
            Full abstracts; line 1 gives the call for records that did not fit.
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
            if needs := newer_keys(projection or ()):
                rows = await fetch_with(searcher, normalized_pmids, needs)
                if {"notice_dates", "notice_titles"} & {*(projection or ())}:
                    of_notices, _notices = await notice_values(searcher, Reading(rows))
                    rows = {pmid: {**row, **of_notices.get(pmid, {})} for pmid, row in rows.items()}
                results = list(rows.values())
            else:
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

            return _format_fetch_article_details_markdown(normalized_pmids, results)
        except Exception as exc:
            logger.warning("Article-detail lookup failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error=public_source_failure(
                    "PubMed article-detail lookup failed", exc, operation="fetch_article_details"
                ),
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
        top: Annotated[int, Field(strict=True, ge=1, le=MAX_PMIDS_PER_REQUEST)] | None = None,
        offset: ListOffset = 0,
        output_format: Literal["markdown", "json", "toon"] = "markdown",
    ) -> str:
        """
        Get citation metrics from NIH iCite for articles, ranked, one line each.

        Citations, relative citation ratio (RCR, 1.0 = field average), NIH
        percentile, citations per year and APT (chance of clinical citation).
        PMIDs iCite has no data for are listed; an iCite outage is an error,
        never an empty result.

        Args:
            pmids: PMIDs in any usual form (up to 1,000), or "last" for the
                records of the last search.
            min_citations: Keep articles with at least this many citations.
                min_rcr and min_percentile filter the same way.
            top: Return only the first N of the ranking.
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
            _validate_page(offset, top, maximum=MAX_PMIDS_PER_REQUEST)
            pmid_list = resolve_pmid_selection(normalized_pmids, complete=True)
        except LastSearchUnavailableError as exc:
            return ResponseFormatter.error(
                error=str(exc),
                example='get_citation_metrics(pmids="12345678,87654321")',
                tool_name="get_citation_metrics",
                output_format=normalized_output_format,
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
            filters = {"min_citations": min_citations, "min_rcr": min_rcr, "min_percentile": min_percentile}
            page = _MetricsPage(
                rows=[{**row["icite"], "pmid": str(row["pmid"])} for row in articles[offset:][:top]],
                offset=offset,
                matched=len(articles),
                requested=len(pmid_list),
                without_data=[pmid for pmid in pmid_list if pmid not in metrics],
                sort_by=sort_by,
                filters={name: value for name, value in filters.items() if value is not None},
                set_note=last_search_note(normalized_pmids),
            )
            call = PageCall(
                "get_citation_metrics",
                {
                    "pmids": "last" if normalized_pmids == ["last"] else pmid_list,
                    "sort_by": sort_by,
                    **filters,
                    "top": top,
                    "output_format": _unless(normalized_output_format, "markdown"),
                },
                offset,
            )
            if not page.rows:
                return ResponseFormatter.error(
                    error=f"offset {offset} is past the {len(articles)} ranked articles",
                    tool_name="get_citation_metrics",
                    output_format=normalized_output_format,
                )
            if is_structured_output_format(normalized_output_format):
                return _format_citation_metrics_structured(page, call, normalized_output_format)
            return _format_citation_metrics_markdown(page, call)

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
                error=public_source_failure(
                    "NIH iCite citation-metrics lookup failed", exc, operation="get_citation_metrics"
                ),
                suggestion="Check PMID format and try again",
                tool_name="get_citation_metrics",
                output_format=normalized_output_format,
            )
