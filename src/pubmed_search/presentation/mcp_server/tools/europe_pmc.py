"""
Europe PMC Tools - Access Europe PMC for fulltext and search.

Tools:
- get_fulltext: 🔥 Enhanced multi-source fulltext retrieval
  - Supports PMID, PMC ID, or DOI input
  - Auto-tries: PMC Open Access files → NCBI PMC (Europe PMC as the hedge) → Unpaywall → CORE
  - Extended sources: CrossRef, DOAJ, Zenodo, PubMed LinkOut (15 total)
  - Returns fulltext content + PDF links
- get_text_mined_terms: Get text-mined annotations (genes, diseases, chemicals)

Internal (not registered):
- search_europe_pmc: Use unified_search instead
- get_fulltext_xml: Use get_fulltext instead
- get_europe_pmc_citations: Use find_citing_articles instead

Phase 2.2 Updates (v0.1.21):
- Multi-source fulltext: Europe PMC, Unpaywall, CORE
- Flexible input: PMID, PMC ID, or DOI
- PDF link aggregation from all sources

Phase 3 Updates (v0.2.8):
- Extended sources via FulltextDownloader (15 total sources)
- CrossRef, DOAJ, Zenodo, PubMed LinkOut integration
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import textwrap
from functools import partial
from itertools import accumulate, takewhile
from typing import TYPE_CHECKING, Annotated, Any, Literal

from mcp.server.mcpserver import Context  # noqa: TC002 - MCPServer needs runtime access for tool context injection
from pydantic import Field

from pubmed_search.application.fulltext import FulltextRequest
from pubmed_search.application.fulltext.explain import (
    article_page,
    best_links,
    missing_parts,
    other_version,
    table_legend,
    text_warnings,
    why_no_text,
)
from pubmed_search.application.fulltext.notices import retrieve_with_status
from pubmed_search.application.fulltext.racing import FulltextDeadline
from pubmed_search.application.fulltext.sections import (
    FulltextSection,
    fit_sections,
    reference_section,
    requests_for,
    search_pattern,
    search_sections,
)
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.application.fulltext.supplements import read_supplements, supplement_request
from pubmed_search.application.fulltext.table_context import column_headings
from pubmed_search.application.records import read_record
from pubmed_search.domain.value_objects.article_identifiers import IdentifierValidationError, parse_article_identifier
from pubmed_search.infrastructure.http.safe_outbound import untrusted_proxy_in_use
from pubmed_search.infrastructure.sources import get_core_client, get_europe_pmc_client, get_unpaywall_client
from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service
from pubmed_search.infrastructure.sources.supplement_files import PMCSupplementFiles
from pubmed_search.shared.markdown import (
    escape_markdown_block,
    escape_markdown_code,
    escape_markdown_inline,
    escape_markdown_text,
    markdown_link,
)
from pubmed_search.shared.settings import load_settings

from ._common import ResponseFormatter, public_source_failure
from .agent_output import (
    OutputFormat,
    finalize_next_tools,
    is_structured_output_format,
    make_next_tool,
    make_section_provenance,
    make_source_count_row,
    normalize_output_format,
    preferred_structured_output_format,
    serialize_structured_payload,
    sort_source_count_rows,
)
from .article_source import ArticleSource, PubmedSource, normalize_article_source
from .artifact_memory import (
    artifact_inline_reference,
    artifact_markdown_note,
    artifact_persistence_enabled,
    artifact_reachable,
    persist_tool_artifact,
)
from .fulltext_runtime import (
    bind_cached_article_page_fetcher,
    bind_cached_fulltext_fetcher,
    bind_cached_ncbi_fetcher,
    bind_cached_pmc_files_fetcher,
    bind_cached_structured_sources,
    bind_supplied_fulltext_lookup,
    build_fulltext_access_context,
)
from .tool_runtime import safe_log, safe_report_progress

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from mcp.server.mcpserver import MCPServer

    from pubmed_search.application.fulltext.sections import Passage, SectionSelection
    from pubmed_search.application.fulltext.service import FulltextDownloadNotice, FulltextServiceResult
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)

_MAX_SECTIONS_ARGUMENT_CHARS = 2000
SectionFilter = Annotated[str, Field(strict=True, min_length=1, max_length=_MAX_SECTIONS_ARGUMENT_CHARS)]
FindText = Annotated[str, Field(strict=True, min_length=1, max_length=500, pattern=r"[^\s|]")]
ArticleSources = Annotated[list[ArticleSource], Field(min_length=1, max_length=10)]
StrictBool = Annotated[bool, Field(strict=True)]
#: Articles of one call read at once; the clients keep their own rate limits.
_BATCH_CONCURRENCY = 4
#: In a batch the next source is asked this soon, so one slow source does not add up over the articles.
_BATCH_HEDGE_SECONDS = 1.0
#: Of the size limit, what stands around the articles of a list.
_BATCH_FRAME_CHARS = 300
#: What one of several articles keeps of its JSON reply; asked for alone, it comes with the rest.
_BATCH_FIELDS = (
    "status",
    "identifiers",
    "title",
    "fulltext_available",
    "content_sections",
    "abstract_only",
    "passages",
    "reference_count",
    "read_omitted",
    "artifact",
)
#: Of the size limit, what a list of sections, or of the calls for them, may take; a meeting report has thousands.
_LIST_SHARE = 7
#: A requested part longer than this is listed with the sizes of its own parts.
_LONG_SELECTION_CHARS = 10_000
#: A text of so many times the size limit is not rendered as a whole to see how much too long it is.
_FAR_TOO_LONG = 10
SemanticType = Literal["GENE_PROTEIN", "DISEASE", "CHEMICAL", "ORGANISM", "GO_TERM"]
_SEMANTIC_TYPES: frozenset[str] = frozenset({"GENE_PROTEIN", "DISEASE", "CHEMICAL", "ORGANISM", "GO_TERM"})


#: What an article late in a list may still take when the time of the whole list is used up.
_MIN_ARTICLE_SECONDS = 5.0
#: A longer list of calls for what a list leaves out of an article gives way to the call that reads it alone.
_MAX_BATCH_CALL_CHARS = 500


def _max_section_chars(budget: int) -> int:
    """The longest section text that leaves room for the rest of a reply (0: no budget)."""
    return budget * 2 // 3


def _validate_semantic_type(semantic_type: str | None) -> None:
    if semantic_type is not None and semantic_type not in _SEMANTIC_TYPES:
        raise IdentifierValidationError("semantic_type is not a supported Europe PMC entity type")


def _build_fulltext_next_tools(
    *,
    pmcid: str | None,
    pmid: str | None,
    include_figures: bool,
    output_format: OutputFormat = "json",
) -> tuple[list[dict[str, str]], list[str]]:
    """Build pragmatic next-tool suggestions for get_fulltext."""
    structured_output_format = preferred_structured_output_format(output_format)
    suggestions: list[dict[str, str]] = []

    if pmid:
        suggestions.append(
            make_next_tool(
                "fetch_article_details",
                "Resolve the PubMed metadata record alongside the fulltext view before branching further.",
                f'fetch_article_details(pmids="{pmid}", output_format="{structured_output_format}")',
            )
        )
        suggestions.append(
            make_next_tool(
                "get_text_mined_terms",
                "Use Europe PMC annotations to extract entities from this article after confirming access.",
                f'get_text_mined_terms(source={{"kind":"pmid","value":"{pmid}"}})',
            )
        )

    if pmcid and not include_figures:
        suggestions.append(
            make_next_tool(
                "get_article_figures",
                "A PMCID is available, so you can pivot into structured figure extraction next.",
                f'get_article_figures(source={{"kind":"pmcid","value":"{pmcid}"}})',
            )
        )
    elif pmcid:
        suggestions.append(
            make_next_tool(
                "get_text_mined_terms",
                "You already have PMC-backed access; annotate the same article for entities and concepts.",
                f'get_text_mined_terms(source={{"kind":"pmcid","value":"{pmcid}"}})',
            )
        )

    return finalize_next_tools(suggestions)


def _build_fulltext_source_counts(
    *,
    sources_tried: list[str],
    fulltext_source: str | None,
    pdf_links: list[dict[str, Any]],
    figures_count: int,
) -> list[dict[str, Any]]:
    """Summarize how many response artifacts each source contributed."""
    artifact_counts: dict[str, int] = dict.fromkeys(sources_tried, 0)

    if fulltext_source:
        artifact_counts[fulltext_source] = artifact_counts.get(fulltext_source, 0) + 1

    for link in pdf_links:
        source_name = str(link.get("source") or "unknown")
        artifact_counts[source_name] = artifact_counts.get(source_name, 0) + 1

    if figures_count > 0:
        artifact_counts["pmc_figures"] = (
            artifact_counts.get(
                "pmc_figures",
                0,
            )
            + figures_count
        )

    return [
        dict(row)
        for row in sort_source_count_rows(
            [make_source_count_row(source, count) for source, count in artifact_counts.items()]
        )
    ]


def _format_get_fulltext_json(
    *,
    requested_source: dict[str, str],
    pmcid: str | None,
    pmid: str | None,
    doi: str | None,
    title: str | None,
    fulltext_available: bool,
    content_sections: list[dict[str, Any]],
    omitted_sections: list[str] | None = None,
    read_omitted: list[str] | None = None,
    reference_count: int = 0,
    pdf_links: list[dict[str, Any]],
    sources_tried: list[str],
    sources_completed: list[str],
    source_errors: list[dict[str, Any]],
    coverage_status: Literal["complete", "partial", "unavailable"],
    source_counts: list[dict[str, Any]],
    next_tools: list[dict[str, str]],
    next_commands: list[str],
    fulltext_source: str | None,
    fulltext_canonical_host: str | None,
    fulltext_provenance: Literal["direct", "indirect", "derived", "mixed", "supplied"] | None,
    include_figures: bool,
    figures: list[dict[str, Any]],
    output_format: OutputFormat = "json",
    artifact_manifest: dict[str, Any] | None = None,
    section_selection: dict[str, Any] | None = None,
    source_notices: list[dict[str, str]] | None = None,
    sources_skipped: list[dict[str, str]] | None = None,
    fulltext_license: dict[str, str] | None = None,
    deadline_seconds: float | None = None,
    waited_seconds: float | None = None,
    unanswered_hosts: list[str] | None = None,
    fulltext_origin: str | None = None,
    fulltext_retrieval: dict[str, Any] | None = None,
    fulltext_plan: list[dict[str, Any]] | None = None,
    fulltext_plan_reason: str | None = None,
    supplied_fulltext: dict[str, Any] | None = None,
    abstract_only: str | None = None,
    passages: dict[str, Any] | None = None,
    batch_facts: dict[str, Any] | None = None,
) -> str:
    """Format get_fulltext as an agent-oriented JSON or TOON envelope.

    With *batch_facts* (see :func:`_batch_facts`), as the shorter JSON entry of a list of articles.
    """
    section_provenance: dict[str, dict[str, Any]] = {
        "source_counts": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host=None,
            provenance="derived",
            note="Counts describe response artifacts yielded per source in this fulltext workflow (content blocks, links, figures).",
            upstream_sources=sources_tried,
        ),
        "next_tools": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host="pubmed-search-mcp",
            provenance="derived",
            note="Next-tool suggestions are inferred locally from resolved identifiers and access path shape.",
        ),
        "coverage": make_section_provenance(
            surfacing_source="pubmed-search-mcp",
            canonical_host=None,
            provenance="derived",
            note=(
                "Coverage distinguishes completed checks, typed source failures (source_errors[].code), "
                "non-error notices such as front-matter-only PMC records, and sources skipped at the deadline."
            ),
            upstream_sources=sources_tried,
        ),
    }

    if fulltext_source and fulltext_provenance:
        section_provenance["content"] = make_section_provenance(
            surfacing_source=fulltext_source,
            canonical_host=fulltext_canonical_host,
            provenance=fulltext_provenance,
            note=(
                "Text registered by the host agent or user (register_fulltext); not verified against a provider copy."
                if fulltext_origin in {"agent_supplied", "user_supplied"}
                else "Structured or extracted article text came from the reported surfacing source."
            ),
        )

    if pdf_links:
        section_provenance["pdf_links"] = make_section_provenance(
            surfacing_source="fulltext-link-aggregation",
            canonical_host=None,
            provenance="mixed",
            note="Each link preserves the surfacing source; the final OA or publisher host may differ by URL.",
            upstream_sources=[str(link.get("source") or "unknown") for link in pdf_links],
        )

    if figures:
        section_provenance["figures"] = make_section_provenance(
            surfacing_source="pmc_figures",
            canonical_host="PubMed Central",
            provenance="mixed",
            note="Figure metadata is extracted through the PMC-focused figure client and remains article-license scoped.",
        )

    payload: dict[str, Any] = {
        "tool": "get_fulltext",
        "status": (
            "failed" if coverage_status == "unavailable" else "partial" if omitted_sections else coverage_status
        ),
        "content_truncated": bool(omitted_sections),
        "omitted_sections": omitted_sections or [],
        **({"read_omitted": read_omitted} if read_omitted else {}),
        "identifiers": {
            "requested": requested_source,
            "pmcid": pmcid,
            "pmid": pmid,
            "doi": doi,
        },
        "title": title,
        "fulltext_available": fulltext_available,
        "content_sections": content_sections,
        **({"abstract_only": abstract_only} if abstract_only else {}),
        **({"passages": passages} if passages else {}),
        "reference_count": reference_count,
        "section_selection": section_selection,
        "pdf_links": pdf_links,
        "fulltext_license": fulltext_license,
        "fulltext_origin": fulltext_origin,
        "fulltext_retrieval": fulltext_retrieval,
        "fulltext_plan": fulltext_plan or [],
        "fulltext_plan_reason": fulltext_plan_reason,
        "supplied_fulltext": supplied_fulltext,
        "sources_tried": sources_tried,
        "sources_completed": sources_completed,
        "source_errors": source_errors,
        "source_notices": source_notices or [],
        "sources_skipped": sources_skipped or [],
        "coverage_status": coverage_status,
        "deadline_seconds": deadline_seconds,
        "waited_seconds": waited_seconds,
        "unanswered_hosts": unanswered_hosts or [],
        "source_counts": source_counts,
        "next_tools": next_tools,
        "next_commands": next_commands,
        "include_figures": include_figures,
        "figures": figures,
        "section_provenance": section_provenance,
    }
    if artifact_manifest:
        payload["artifact"] = artifact_manifest
    if batch_facts is not None:
        kept = {name: payload[name] for name in _BATCH_FIELDS if payload.get(name) not in (None, [])}
        kept["identifiers"] = {name: value for name, value in payload["identifiers"].items() if value}
        return serialize_structured_payload({**kept, **batch_facts}, "json")
    return serialize_structured_payload(payload, output_format)


def _shown_figures(figures: list[dict[str, Any]], room: int) -> tuple[list[dict[str, Any]], bool]:
    """The figures of an article in a list, without their captions when they need more than *room* characters."""
    if not room or len(json.dumps(figures, ensure_ascii=False)) <= room:
        return figures, False
    names = ("figure_id", "label", "image_url")
    return [{name: figure[name] for name in names if figure.get(name)} for figure in figures], True


def _batch_facts(
    retrieval: FulltextServiceResult, links: Sequence[dict[str, Any]], figures: list[dict[str, Any]]
) -> dict[str, Any]:
    """In a few fields what the whole JSON reply of an article says about its sources and its text."""
    license_info = retrieval.fulltext_license or {}
    selection = retrieval.section_selection
    unmatched = selection.unmatched if selection and selection.body_available else ()
    no_body = not retrieval.has_retrieved_text
    page = article_page(retrieval)
    others = [link for link in best_links(retrieval) if link in links and link["url"] != page][:1]
    facts: dict[str, Any] = {
        # Also when the part asked for is not in the text.
        "fulltext_available": retrieval.has_retrieved_text,
        "fulltext_source": retrieval.fulltext_source_name,
        "license": license_info.get("url")
        or license_info.get("type")
        or textwrap.shorten(license_info.get("text", ""), 160, placeholder="..."),
        "warnings": text_warnings(retrieval),
        "not_in_text": missing_parts(retrieval),
        "sections_not_found": list(unmatched),
        "sections_available": _listed(_headings(selection)) if selection and unmatched else [],
        "why_no_text": why_no_text(retrieval, behind_proxy=untrusted_proxy_in_use())[:3] if no_body else [],
        "source_errors": [{"source": issue.source, "code": issue.code} for issue in retrieval.source_errors],
        "sources_skipped": [
            {"source": skipped.source, "reason": skipped.reason} for skipped in retrieval.sources_skipped
        ],
        "links": list(dict.fromkeys([*([page] if links and page else []), *(link["url"] for link in others)]))[:2],
        "link_versions": {link["url"]: version for link in others if (version := other_version(link))},
        "figures": figures,
    }
    return {name: value for name, value in facts.items() if value or value is False}


def _headings(selection: SectionSelection) -> list[str]:
    return list(dict.fromkeys(section.path[0] for section in selection.outline))


def _listed(names: Sequence[str]) -> list[str]:
    """As many of *names* as there is room for, and the number of the others."""
    room = load_settings().response_budget_chars // _LIST_SHARE or sum(map(len, names))
    for shown, name in enumerate(names):
        room -= len(name)
        if room < 0:
            return [*names[:shown], f"{len(names) - shown} more"]
    return list(names)


def _available(selection: SectionSelection) -> list[str]:
    """What can be asked for by name; of a long list only the top headings."""
    names = list(selection.available)
    return names if _listed(names) == names else _listed(_headings(selection))


def _title_markdown(title: str) -> str:
    """A section title as inert text; the path separators are ours."""
    return " > ".join(map(escape_markdown_text, title.split(" > ")))


def _titles_markdown(titles: Sequence[str]) -> str:
    return "; ".join(map(_title_markdown, titles))


def _section_markdown(section: FulltextSection) -> str:
    """One section under a heading that shows its path; the text itself stays inert."""
    body = "\n".join(
        # Rows of a rendered table: the separators are ours, the cells are not.
        " ".join(" | ".join(map(escape_markdown_text, line.split("|"))).split())
        if " | " in line
        else escape_markdown_block(line)
        for line in section.content.split("\n")
    )
    return f"{'#' * min(len(section.path) + 1, 6)} {_title_markdown(section.title)}\n\n{body}"


def _fit_reply(
    sections: Sequence[FulltextSection],
    budget: int,
    size: Callable[[FulltextSection], int],
    render: Callable[[Sequence[FulltextSection], Sequence[FulltextSection]], str],
    length: Callable[[str], int] = len,
) -> str:
    """Render the reply, leaving out whole sections only when its *length* exceeds the budget."""
    limit = budget
    if budget and sum(len(section.content) for section in sections) > _FAR_TOO_LONG * budget:
        # The sheets of a supplementary file: rendering all of them took 13 s, to leave nearly all of them out.
        def size(section: FulltextSection) -> int:
            return len(section.content)
    else:
        reply = render(sections, ())
        if not budget or length(reply) <= budget:
            return reply
        limit -= length(reply) - sum(map(size, sections))
    while True:
        kept, omitted = fit_sections(sections, limit, size)
        reply = render(kept, omitted)
        excess = length(reply) - budget
        if excess <= 0 or len(kept) <= 1:
            return reply
        limit -= excess


def _format_omission_markdown(requests: Sequence[dict[str, int]], calls: Sequence[str]) -> str:
    """Say what a reply leaves out and which call returns it."""
    if not requests:
        return ""
    reads = "\n".join(
        f"- `{escape_markdown_code(call)}` ({sum(batch.values()):,} characters)"
        for batch, call in zip(requests, calls, strict=True)
    )
    return f"**Not in this reply (size limit); read the rest with:**\n{reads}\n\n"


def _format_selection_markdown(selection: SectionSelection | None, *, brief: bool = False) -> str:
    """Report titles that were not found and the parts of the article that were not asked for."""
    if selection is None or not selection.requested or not selection.body_available:
        return ""
    if not selection.unmatched:
        others = _titles_markdown(_listed(selection.not_selected))
        return (f"Not requested: {others}\n\n" if others else "") + ("" if brief else _format_parts_markdown(selection))
    missing = "; ".join(map(escape_markdown_text, selection.unmatched))
    whole = " The text has no headings, so all of it follows." if selection.returned_whole else ""
    return (
        f"**Requested sections not found:** {missing}.{whole} "
        f"**Available:** {_titles_markdown(_listed(_headings(selection)) if brief else _available(selection))}\n\n"
    )


def _format_parts_markdown(selection: SectionSelection) -> str:
    """The parts of a long request with their sizes, so that the next one can be narrower."""
    if len(selection.sections) < 2 or sum(len(part.content) for part in selection.sections) < _LONG_SELECTION_CHARS:
        return ""
    names = dict(zip(selection.outline, selection.available, strict=True))
    parts = [f"{_title_markdown(names[part])} ({len(part.content):,} characters)" for part in selection.sections]
    return f"Parts: {'; '.join(_listed(parts))}\n\n"


def _format_body_header_markdown(
    retrieval: FulltextServiceResult, links: list[dict[str, Any]], source_problems: list[dict[str, Any]]
) -> str:
    """Identifiers, then one line of source, licence and links; problems only when there are any."""
    identifiers = [
        f"{label} {escape_markdown_inline(value)}"
        for label, value in (("PMID", retrieval.pmid), ("PMCID", retrieval.pmcid), ("DOI", retrieval.doi))
        if value
    ]
    if retrieval.reference_count:
        identifiers.append(f"References: {retrieval.reference_count}")
    facts = [f"Source: {escape_markdown_text(retrieval.fulltext_source_name or 'unknown')}"]
    license_info = retrieval.fulltext_license or {}
    declared = " ".join(filter(None, (license_info.get("type"), license_info.get("url"))))
    if not declared and license_info.get("text"):
        declared = textwrap.shorten(license_info["text"], 160, placeholder="...")
    if declared:
        facts.append(f"Licence: {escape_markdown_inline(declared)}")
    if links:
        facts.append(
            "Links: " + ", ".join(markdown_link(link.get("source", "link"), link.get("url")) for link in links)
        )
    lines = [" | ".join(identifiers), " | ".join(facts)]
    lines += map(escape_markdown_text, text_warnings(retrieval))
    lines.append(escape_markdown_text(" | ".join(missing_parts(retrieval))))
    lines.append(table_legend(retrieval.fulltext_content or ""))
    if source_problems:
        problems = ", ".join(
            f"{escape_markdown_inline(row.get('source'))} ({escape_markdown_inline(row.get('code') or row.get('reason'))})"
            for row in source_problems
        )
        lines.append(f"Not checked or failed: {problems}")
    return "\n".join(line for line in lines if line) + "\n\n"


def _link_facts(link: Mapping[str, Any]) -> list[str]:
    access = str(link.get("access") or "unknown")
    return [fact for fact in (access if access != "unknown" else "", other_version(link)) if fact]


def _format_no_body_markdown(
    retrieval: FulltextServiceResult, links: Sequence[dict[str, Any]], *, with_abstract: bool = True
) -> str:
    """A few lines for an article whose text was not read; the JSON reply has what every source answered."""
    identifiers = [
        f"{label} {escape_markdown_inline(value)}"
        for label, value in (("PMID", retrieval.pmid), ("PMCID", retrieval.pmcid), ("DOI", retrieval.doi))
        if value
    ]
    if retrieval.reference_count:
        identifiers.append(f"References: {retrieval.reference_count}")
    reasons = why_no_text(retrieval, behind_proxy=untrusted_proxy_in_use())
    lines = [
        " | ".join(identifiers),
        *map(escape_markdown_text, text_warnings(retrieval)),
        f"**No full text was read:** {escape_markdown_text('; '.join(reasons[:2]) or 'no source has a copy')}.",
    ]
    unknown = [row.source for row in retrieval.source_errors] + [row.source for row in retrieval.sources_skipped]
    if unknown:
        lines.append(
            f"This does not show that none exists; no answer from: {escape_markdown_text(', '.join(unknown))}."
        )
    if page := article_page(retrieval):
        lines.append(f"Page of the article: {page}")
    if best := [link for link in best_links(retrieval) if link in links and link.get("url") != page][:2]:
        lines.append(
            "Links that other sources give, not checked: "
            + ", ".join(
                markdown_link(link.get("source", "link"), link.get("url"))
                + (f" ({escape_markdown_inline(', '.join(facts))})" if (facts := _link_facts(link)) else "")
                for link in best
            )
        )
    if steps := list(dict.fromkeys(str(step.get("step")) for step in retrieval.fulltext_plan)):
        lines.append(
            f"Next steps, in order: {escape_markdown_text(', '.join(steps))}. Use only a copy the user is entitled to; "
            'output_format="json" describes each step (fulltext_plan) and every source\'s answer.'
        )
    text = (
        "\n".join(line for line in lines if line) + "\n\n" + _format_supplied_note_markdown(retrieval.supplied_fulltext)
    )
    if with_abstract:
        text += (
            f"## Abstract only\n\n{escape_markdown_block(retrieval.abstract)}\n"
            if retrieval.abstract
            else "No abstract was found either.\n"
        )
    return text


def _format_passages_markdown(find: str, shown: Sequence[Passage], count: int, *, where: str) -> str:
    """The passages that contain what was looked for, each with its place, and table rows below their headings."""
    lines = [f"**Passages in {where} that contain** `{escape_markdown_code(find)}`: {count}"]
    if not count:
        lines.append('_Looked for as plain text, not as a pattern; separate alternatives with "|"._')
    if len(shown) < count:
        lines.append(f"_The first {len(shown)} follow (size limit); name `sections` to search only a part._")
    lines.append("")
    columns = ""
    for passage in shown:
        above, columns = columns, column_headings(passage.columns)
        if columns and columns != above:
            lines.append(f"- _Columns of the rows below:_ {escape_markdown_text(columns)}")
        lines.append(f"- **{_title_markdown(passage.where)}**: {escape_markdown_text(passage.text)}")
    return "\n".join(lines)


def _fit_passages(
    passages: Sequence[Passage],
    budget: int,
    render: Callable[[Sequence[Passage]], str],
    length: Callable[[str], int] = len,
) -> str:
    """Render the passages, leaving out the last ones when the *length* of the reply exceeds the budget."""
    if budget:
        room = accumulate(len(passage.text) for passage in passages)
        passages = passages[: 1 + sum(1 for _ in takewhile(lambda used: used <= budget, room))]
    reply = render(passages)
    while budget and (size := length(reply)) > budget and passages:
        passages = passages[: min(len(passages) - 1, len(passages) * budget // size)]
        reply = render(passages)
    return reply


def _format_fulltext_plan_markdown(plan: list[dict[str, Any]]) -> str:
    """Render what an agent can do with its own tools about a text that came without structure."""
    if not plan:
        return ""
    intro = "_The returned text is unstructured PDF text; for citation-ready spans:_"
    lines = ["## 🧭 Fulltext plan", "", intro, ""]
    for step in plan:
        head = f"{step.get('order', '-')}. **{escape_markdown_text(step.get('step', ''))}**"
        if step.get("url"):
            head += f" — {markdown_link(str(step['url']), str(step['url']))}"
        elif step.get("via"):
            head += f" — via {escape_markdown_text(step['via'])}"
        lines.append(head)
        for label, key in (
            ("Why", "why"),
            ("Use", "tool_hint"),
            ("Then", "then"),
            ("Requires", "requires"),
        ):
            if step.get(key):
                lines.append(f"   - {label}: {escape_markdown_text(step[key])}")
        if step.get("retry_after_seconds") is not None:
            lines.append(f"   - Retry after: {math.ceil(step['retry_after_seconds'])} s")
    legal: dict[str, list[str]] = {}
    for step in plan:
        if step.get("legal"):
            legal.setdefault(str(step["legal"]), []).append(str(step.get("order", "-")))
    if legal:
        lines += ["", "Access/legal:"]
        lines += [f"- Step {', '.join(orders)}: {escape_markdown_text(text)}" for text, orders in legal.items()]
    return "\n".join(lines) + "\n\n"


def _format_supplied_note_markdown(note: dict[str, Any] | None) -> str:
    """Mention a registration that was not served because it has no body text."""
    if not note:
        return ""
    location = note.get("source_url") or note.get("source_file") or ""
    return (
        f"🧾 A {escape_markdown_text(note.get('origin', ''))} registration exists "
        f"({escape_markdown_text(note.get('registered_at', ''))}, from {escape_markdown_text(location)}) "
        "but has no body text, so providers were queried instead.\n\n"
    )


def _format_retrieval_markdown(origin: str | None, retrieval: dict[str, Any] | None) -> str:
    """State where the body came from, including supplied-text caveats."""
    if not retrieval:
        return ""
    location = retrieval.get("url") or retrieval.get("source_url") or retrieval.get("source_file") or ""
    when = retrieval.get("retrieved_at") or ""
    if origin in {"agent_supplied", "user_supplied"}:
        text = (
            f"🧾 **{escape_markdown_text(origin)}** text registered "
            f"{escape_markdown_text(retrieval.get('registered_at', ''))} "
            f"(retrieved {escape_markdown_text(when)} via {escape_markdown_text(retrieval.get('retrieval_method', ''))}"
            f" from {escape_markdown_text(location)}). Not verified against a provider copy; pass "
            "`use_registered_fulltext=false` to re-query providers."
        )
    else:
        text = (
            f"🧾 Read from {escape_markdown_text(location)} ({escape_markdown_text(retrieval.get('source', ''))}, "
            f"retrieved {escape_markdown_text(when)}; individual reading)."
        )
        if retrieval.get("courtesy_note"):
            text += f" {escape_markdown_text(retrieval['courtesy_note'])}."
    return text + "\n\n"


def _format_text_mined_terms_structured(
    *,
    pmid: str | None,
    pmcid: str | None,
    semantic_type: str | None,
    terms: list[dict[str, Any]],
    output_format: OutputFormat = "json",
) -> str:
    """Format Europe PMC text-mined terms as a structured agent-facing payload."""
    structured_output_format = preferred_structured_output_format(output_format)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for term in terms:
        term_type = str(term.get("semantic_type") or "OTHER")
        by_type.setdefault(term_type, []).append(term)

    grouped_terms: list[dict[str, Any]] = []
    for term_type in sorted(by_type):
        type_terms = by_type[term_type]
        counts: dict[str, int] = {}
        for term in type_terms:
            name = str(term.get("term") or term.get("name") or "Unknown")
            counts[name] = counts.get(name, 0) + 1

        grouped_terms.append(
            {
                "semantic_type": term_type,
                "annotation_count": len(type_terms),
                "unique_term_count": len(counts),
                "terms": [
                    {"term": name, "count": count}
                    for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
                ],
            }
        )

    next_tool_candidates: list[dict[str, str]] = []
    if pmid:
        next_tool_candidates.append(
            make_next_tool(
                "fetch_article_details",
                "Hydrate PubMed metadata for the annotated article before moving into citation or export workflows.",
                f'fetch_article_details(pmids="{pmid}", output_format="{structured_output_format}")',
            )
        )
        next_tool_candidates.append(
            make_next_tool(
                "get_fulltext",
                "Inspect the article text alongside its extracted entities and concepts.",
                (
                    f'get_fulltext(source={{"kind":"pmid","value":"{pmid}"}}, '
                    f'extended_sources=True, output_format="{structured_output_format}")'
                ),
            )
        )
    if pmcid:
        next_tool_candidates.append(
            make_next_tool(
                "get_article_figures",
                "PMC-backed annotations can be paired with figure evidence from the same open-access article.",
                (
                    f'get_article_figures(source={{"kind":"pmcid","value":"{pmcid}"}}, '
                    f'output_format="{structured_output_format}")'
                ),
            )
        )

    next_tools, next_commands = finalize_next_tools(next_tool_candidates)
    visible_fields = sorted(
        {key for term in terms for key, value in term.items() if value not in (None, "", [], {}, ())}
    )
    payload = {
        "tool": "get_text_mined_terms",
        "identifiers": {"pmid": pmid, "pmcid": pmcid},
        "semantic_type_filter": semantic_type,
        "annotation_count": len(terms),
        "unique_term_count": sum(group["unique_term_count"] for group in grouped_terms),
        "annotations": terms,
        "term_groups": grouped_terms,
        "source_counts": [make_source_count_row("europe-pmc-text-mining", len(terms))],
        "next_tools": next_tools,
        "next_commands": next_commands,
        "section_provenance": {
            "annotations": make_section_provenance(
                surfacing_source="Europe PMC",
                canonical_host="Europe PMC",
                provenance="direct",
                note="Text-mined annotations are retrieved directly from Europe PMC's annotation service.",
                fields=visible_fields,
            ),
            "term_groups": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host=None,
                provenance="derived",
                note="Grouped term counts are derived locally from the raw Europe PMC annotations.",
                upstream_sources=["europe-pmc-text-mining"],
            ),
            "source_counts": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host=None,
                provenance="derived",
                note="Counts reflect the number of annotation rows returned by Europe PMC.",
                upstream_sources=["europe-pmc-text-mining"],
            ),
            "next_tools": make_section_provenance(
                surfacing_source="pubmed-search-mcp",
                canonical_host="pubmed-search-mcp",
                provenance="derived",
                note="Next-tool suggestions are inferred locally from the resolved identifiers and annotation payload.",
            ),
        },
    }
    return serialize_structured_payload(payload, output_format)


def _format_download_notice(notice: FulltextDownloadNotice | None) -> str:
    """Render application download facts without performing retrieval here."""
    if notice is None:
        return ""
    parts: list[str] = []
    if notice.source == "browser_session":
        action = "fetched PDF and extracted text" if notice.has_text else "fetched PDF"
        location = escape_markdown_text(notice.retrieved_url or "institutional access")
        parts.append(f"🔐 Browser-session broker {action} from {location}")
    elif notice.source_name:
        action = "extracted text" if notice.has_text else "retrieved PDF"
        parts.append(f"📄 PDF retrieval fallback {action} via {escape_markdown_text(notice.source_name)}")
    if notice.cut_off:
        parts.append("⚠️ PDF retrieval fallback was stopped before every link had answered; no usable fulltext so far.")
    elif notice.error:
        parts.append("⚠️ PDF retrieval fallback completed without usable fulltext.")
    return "\n".join(parts)


def _format_figures_markdown(figures: list[dict[str, Any]]) -> str:
    if not figures:
        return ""
    output = f"\n\n## Figures ({len(figures)})\n\n"
    for fig in figures:
        output += f"### {escape_markdown_text(fig.get('label') or fig.get('figure_id', 'Figure'))}\n"
        if fig.get("caption_title"):
            output += f"**{escape_markdown_text(fig['caption_title'])}**\n\n"
        if fig.get("caption_text"):
            output += f"{escape_markdown_block(fig['caption_text'])}\n\n"
        if fig.get("image_url"):
            output += f"**Image URL:** {markdown_link('Open image', fig['image_url'])}\n\n"
    return output


async def _read_article(
    source: ArticleSource,
    *,
    sections: str | None,
    find: str | None,
    include_pdf_links: bool,
    include_figures: bool,
    extended_sources: bool,
    output_format: Literal["markdown", "json", "toon"],
    allow_browser_session: bool | None,
    use_registered_fulltext: bool,
    searcher: LiteratureSearcher | None,
    ctx: Context | None,
    batch: int = 1,
    seconds: float | None = None,
) -> str:
    """The reply for one article; of one of a *batch*, the part of the common reply, in JSON when that is structured.

    With *seconds*, what is left of the time of the whole list, in place of the time for one article.
    """

    async def _progress(progress: float, total: float, message: str) -> None:
        await safe_report_progress(ctx, progress, total, message)

    async def _log(level: Literal["debug", "info", "warning", "error"], message: str) -> None:
        await safe_log(ctx, level, message, logger_name=__name__)

    await _progress(1, 6, "Resolving article identifiers...")
    normalized_output_format = normalize_output_format(output_format)
    # The entries of a list are put together as JSON, whatever the format of the common reply.
    error_format: OutputFormat = (
        "json" if batch > 1 and is_structured_output_format(normalized_output_format) else normalized_output_format
    )
    settings = load_settings()
    if seconds is not None:
        settings = settings.model_copy(update={"fulltext_deadline_seconds": max(_MIN_ARTICLE_SECONDS, seconds)})
    whole_budget = settings.response_budget_chars
    response_budget = whole_budget if batch == 1 or not whole_budget else (whole_budget - _BATCH_FRAME_CHARS) // batch

    normalized_source = normalize_article_source(source)
    requested_source = {"kind": normalized_source.kind, "value": normalized_source.value}
    supplement = supplement_request(sections)
    request = FulltextRequest(
        pmid=normalized_source.value if normalized_source.kind == "pmid" else None,
        pmcid=normalized_source.value if normalized_source.kind == "pmcid" else None,
        doi=normalized_source.value if normalized_source.kind == "doi" else None,
        include_pdf_links=include_pdf_links,
        sections=None if supplement else sections,
        include_figures=include_figures,
        extended_sources=extended_sources,
        allow_browser_session=allow_browser_session,
        # A passage is looked for in whole sections and tables.
        max_section_chars=0 if find else response_budget // 2 if batch > 1 else _max_section_chars(response_budget),
        # One explicitly requested article: per-article sources such as the
        # public PMC page may run. Batch and prefetch paths never set this.
        explicit_article_read=batch == 1,
        figure_images=not (include_figures or find or supplement),
        use_registered_fulltext=use_registered_fulltext,
    )

    service = build_fulltext_service(
        settings,
        europe_pmc_client=get_europe_pmc_client(),
        unpaywall_client_factory=get_unpaywall_client,
        core_client_factory=get_core_client,
        include_figures=include_figures,
        caches={
            "europe_pmc": bind_cached_fulltext_fetcher,
            "ncbi_pmc": bind_cached_ncbi_fetcher,
            "pmc_open_access": bind_cached_pmc_files_fetcher,
            "pmc_html": bind_cached_article_page_fetcher,
        },
        cached_structured_sources=bind_cached_structured_sources(),
        supplied_fulltext_lookup=bind_supplied_fulltext_lookup(),
        access_context=lambda page: build_fulltext_access_context(settings, article_page_enabled=page),
        hedge_seconds=_BATCH_HEDGE_SECONDS if batch > 1 else DEFAULT_STRUCTURED_HEDGE_SECONDS,
        record_reader=partial(read_record, searcher) if searcher else None,
    )
    try:
        reading = service.retrieve(request, progress=_progress, log=_log)
        if searcher is None:
            retrieval = await reading
        else:
            retrieval, status = await retrieve_with_status(
                reading, searcher, service, parse_article_identifier(requested_source["value"])
            )
            if status.notice:
                retrieval.record_source_attempted("pubmed")
                if status.checked:
                    retrieval.record_source_completed("pubmed")
                retrieval.record_source_notice("pubmed", "publication_status", status.notice)
        if supplement:
            files = await read_supplements(
                retrieval,
                supplement[0],
                PMCSupplementFiles(),
                sections=supplement[1],
                max_section_chars=request.max_section_chars,
                seconds=settings.fulltext_deadline_seconds,
            )
            if not retrieval.has_retrieved_text:
                reasons = "; ".join([*files.problems, *files.notes])
                return ResponseFormatter.error(
                    error=reasons,
                    suggestion="Omit sections to read the article itself.",
                    tool_name="get_fulltext",
                    output_format=error_format,
                )
    except IdentifierValidationError as exc:
        return ResponseFormatter.error(
            error=exc,
            suggestion="Provide exactly one strict PMID, PMC-prefixed PMCID, or DOI.",
            example='get_fulltext(source={"kind":"pmcid","value":"PMC7096777"})',
            tool_name="get_fulltext",
            output_format=error_format,
        )
    except Exception as exc:
        logger.warning("Fulltext orchestration failed (%s)", type(exc).__name__)
        return ResponseFormatter.error(
            error=public_source_failure(
                "Fulltext retrieval could not be completed because an upstream service was unavailable.",
                exc,
                operation="get_fulltext",
            ),
            suggestion="Retry later or use unified_search to confirm the article identifiers.",
            tool_name="get_fulltext",
            output_format=error_format,
        )

    resolved_pmcid = retrieval.pmcid
    resolved_pmid = retrieval.pmid
    resolved_doi = retrieval.doi
    await _log(
        "info",
        (
            "get_fulltext identifiers resolved "
            f"pmcid={'yes' if resolved_pmcid else 'no'} "
            f"pmid={'yes' if resolved_pmid else 'no'} "
            f"doi={'yes' if resolved_doi else 'no'}"
        ),
    )

    next_tools, next_commands = _build_fulltext_next_tools(
        pmcid=resolved_pmcid,
        pmid=resolved_pmid,
        include_figures=include_figures,
        output_format=normalized_output_format,
    )
    selection = retrieval.section_selection
    if selection and selection.unmatched and selection.body_available:
        next_tools, next_commands = finalize_next_tools(
            [
                make_next_tool(
                    "get_fulltext",
                    "Some requested sections were not found. Omit sections to read the available body from shared XML.",
                    f'get_fulltext(source={{"kind":"{normalized_source.kind}","value":"{normalized_source.value}"}}, '
                    f'include_pdf_links=False, output_format="{preferred_structured_output_format(normalized_output_format)}")',
                ),
                *next_tools,
            ]
        )
    exposed_pdf_links = retrieval.pdf_links if include_pdf_links else []
    source_error_rows = [issue.to_dict() for issue in retrieval.source_errors]
    source_notice_rows = [notice.to_dict() for notice in retrieval.source_notices]
    skipped_rows = [skipped.to_dict() for skipped in retrieval.sources_skipped]
    source_counts = _build_fulltext_source_counts(
        sources_tried=retrieval.sources_tried,
        fulltext_source=retrieval.fulltext_source_name if retrieval.fulltext_content else None,
        pdf_links=exposed_pdf_links,
        figures_count=len(retrieval.figures),
    )
    payload_kwargs: dict[str, Any] = {
        "requested_source": requested_source,
        "pmcid": resolved_pmcid,
        "pmid": resolved_pmid,
        "doi": resolved_doi,
        "title": retrieval.title,
        "fulltext_available": bool(retrieval.fulltext_content),
        "reference_count": retrieval.reference_count,
        "section_selection": {**selection.to_dict(), "available": _available(selection)} if selection else None,
        "pdf_links": exposed_pdf_links,
        "sources_tried": retrieval.sources_tried,
        "sources_completed": retrieval.sources_completed,
        "source_errors": source_error_rows,
        "source_notices": source_notice_rows,
        "sources_skipped": skipped_rows,
        "coverage_status": retrieval.coverage_status,
        "deadline_seconds": retrieval.deadline_seconds,
        "waited_seconds": retrieval.waited_seconds,
        "unanswered_hosts": retrieval.unanswered_hosts,
        "source_counts": source_counts,
        "next_tools": next_tools,
        "next_commands": next_commands,
        "fulltext_source": retrieval.fulltext_source_name,
        "fulltext_canonical_host": retrieval.fulltext_canonical_host,
        "fulltext_provenance": retrieval.fulltext_provenance,
        "fulltext_license": retrieval.fulltext_license,
        "fulltext_origin": retrieval.fulltext_origin,
        "fulltext_retrieval": retrieval.fulltext_retrieval,
        "fulltext_plan": retrieval.fulltext_plan,
        "fulltext_plan_reason": retrieval.fulltext_plan_reason,
        "supplied_fulltext": retrieval.supplied_fulltext,
        "include_figures": include_figures,
        "figures": retrieval.figures,
        "abstract_only": retrieval.abstract,
    }
    artifact_summary = {
        "title": retrieval.title,
        "pmcid": resolved_pmcid,
        "pmid": resolved_pmid,
        "doi": resolved_doi,
        "fulltext_available": bool(retrieval.fulltext_content),
        "pdf_links": len(exposed_pdf_links),
    }
    artifact_metadata = {
        "output_format": normalized_output_format,
        "include_pdf_links": include_pdf_links,
        "include_figures": include_figures,
        "extended_sources": extended_sources,
        "fulltext_source": retrieval.fulltext_source_name,
        "fulltext_canonical_host": retrieval.fulltext_canonical_host,
        "fulltext_provenance": retrieval.fulltext_provenance,
    }
    artifact_provenance = {
        "identifiers": {
            "requested": requested_source,
            "pmcid": resolved_pmcid,
            "pmid": resolved_pmid,
            "doi": resolved_doi,
        },
        "sources_tried": retrieval.sources_tried,
        "sources_completed": retrieval.sources_completed,
        "source_errors": source_error_rows,
        "source_notices": source_notice_rows,
        "sources_skipped": skipped_rows,
        "unanswered_hosts": retrieval.unanswered_hosts,
        "coverage_status": retrieval.coverage_status,
        "source_counts": source_counts,
        "fulltext_source": retrieval.fulltext_source_name,
        "fulltext_canonical_host": retrieval.fulltext_canonical_host,
        "fulltext_provenance": retrieval.fulltext_provenance,
        "fulltext_license": retrieval.fulltext_license,
        "fulltext_origin": retrieval.fulltext_origin,
        "fulltext_retrieval": retrieval.fulltext_retrieval,
        "fulltext_plan": retrieval.fulltext_plan,
    }

    # A recovery call must reach the same copy of the article as this one.
    same_copy = "".join(
        f", {name}={value}"
        for name, value, default in (
            ("extended_sources", extended_sources, False),
            ("allow_browser_session", allow_browser_session, None),
            ("use_registered_fulltext", use_registered_fulltext, True),
        )
        if value is not default
    )
    output_argument = "" if normalized_output_format == "markdown" else f', output_format="{output_format}"'

    def _length(reply: str) -> int:
        if batch > 1 and normalized_output_format == "toon":
            return len(serialize_structured_payload({"articles": [json.loads(reply)]}, "toon"))
        return len(reply)

    def _alone_call() -> str:
        """The same request for this article alone, with the whole size limit."""
        arguments = {"sections": sections, "find": find}
        given = "".join(
            f", {name}={json.dumps(value, ensure_ascii=False)}" for name, value in arguments.items() if value
        )
        return (
            f'get_fulltext(source={{"kind":"{normalized_source.kind}","value":"{normalized_source.value}"}}'
            f"{given}{', include_figures=True' if include_figures else ''}{same_copy}{output_argument})"
        )

    figure_room = response_budget // 2 if batch > 1 else 0
    shown_figures, captions_left_out = _shown_figures(retrieval.figures, figure_room)
    batch_facts = _batch_facts(retrieval, exposed_pdf_links, shown_figures) if batch > 1 else None
    if batch_facts and captions_left_out:
        batch_facts["figure_captions"] = f"not in this reply (size limit): {_alone_call()}"

    def _within_share(reply: str) -> str:
        """The reply, or when nothing more can be left out of an article in a list, how to read it alone."""
        if batch == 1 or not whole_budget or _length(reply) <= response_budget:
            return reply
        title = textwrap.shorten(retrieval.title or "", 200, placeholder="...")
        if is_structured_output_format(normalized_output_format):
            entry = {
                "status": "partial",
                "identifiers": {"requested": requested_source},
                "title": title,
                "fulltext_available": retrieval.has_retrieved_text,
                "read_omitted": [_alone_call()],
            }
            return serialize_structured_payload(entry, "json")
        return (
            f"# {escape_markdown_text(title or 'Fulltext')}\n\n{normalized_source.kind.upper()} "
            f"{escape_markdown_inline(normalized_source.value)}\n\n"
            f"**Too long for its share of this reply; read it alone with:** `{escape_markdown_code(_alone_call())}`"
        )

    sections_found: tuple[FulltextSection, ...] = selection.sections if selection else ()
    if retrieval.figures and not find:
        # The figure list below carries the same captions with their image URLs; passages stand without it.
        sections_found = tuple(section for section in sections_found if section.path[0] != "Figures")
    if find:
        searched = [FulltextSection(("Abstract only",), retrieval.abstract)] if retrieval.abstract else sections_found
        references = reference_section(retrieval.references) if not sections else None
        passages = await asyncio.to_thread(
            search_sections, search_pattern(find, literal=True), [*searched, *([references] if references else [])]
        )

    def _omission(omitted: Sequence[FulltextSection]) -> tuple[list[dict[str, int]], list[str]]:
        requests = requests_for(
            omitted,
            selection.outline if selection else (),
            # It is read alone then, with the whole size limit.
            max_text_chars=_max_section_chars(whole_budget),
            max_request_chars=_MAX_SECTIONS_ARGUMENT_CHARS,
        )
        source_call = f'get_fulltext(source={{"kind":"{normalized_source.kind}","value":"{normalized_source.value}"}}'
        calls = [
            f"{source_call}, sections={json.dumps(', '.join(titles), ensure_ascii=False)}{same_copy}{output_argument})"
            for titles in requests
        ]
        if batch > 1 and sum(map(len, calls)) > _MAX_BATCH_CALL_CHARS:
            return [{"all": sum(sum(titles.values()) for titles in requests)}], [_alone_call()]
        if (shown := _listed(calls)) != calls:
            further = requests[len(shown) - 1 :]
            count = sum(map(len, further))
            requests = [
                *requests[: len(shown) - 1],
                {f"{count} further sections": sum(sum(titles.values()) for titles in further)},
            ]
            calls = [*shown[:-1], f'{source_call}, find="..."{same_copy}{output_argument})']
        return requests, calls

    def _structured_reply(
        kept: Sequence[FulltextSection],
        omitted: Sequence[FulltextSection],
        *,
        artifact: dict[str, Any] | None = None,
        reply_format: OutputFormat | None = None,
    ) -> str:
        """The reply, or with *reply_format* the whole one that is stored in that format."""
        requests, calls = _omission(omitted)
        return _format_get_fulltext_json(
            **payload_kwargs,
            batch_facts=None if reply_format else batch_facts,
            content_sections=[section.to_dict() for section in kept],
            omitted_sections=[title for batch in requests for title in batch],
            read_omitted=calls,
            output_format=reply_format or normalized_output_format,
            artifact_manifest=artifact_inline_reference(artifact)
            if artifact and artifact_reachable(artifact)
            else None,
        )

    async def _persist(primary_file: str, files: dict[str, Any]) -> dict[str, Any] | None:
        return await persist_tool_artifact(
            tool="get_fulltext",
            kind="fulltext",
            files={**files, "links.json": exposed_pdf_links, "provenance.json": artifact_provenance},
            primary_file=primary_file,
            summary=artifact_summary,
            metadata=artifact_metadata,
        )

    # === BUILD OUTPUT ===
    artifact: dict[str, Any] | None = None
    body_available = bool(selection and selection.body_available)
    if find:
        searched_text = "the text"
        if not body_available:
            both = "the abstract and the reference list, the only parts read"
            searched_text = both if retrieval.references else "the abstract, the only text read"

        def _passages_reply(shown: Sequence[Passage]) -> str:
            if is_structured_output_format(normalized_output_format):
                rows = [{name: value for name, value in passage.to_dict().items() if value} for passage in shown]
                return _format_get_fulltext_json(
                    **payload_kwargs,
                    content_sections=[],
                    passages={"find": find, "count": len(passages), "returned": len(shown), "rows": rows},
                    output_format=normalized_output_format,
                    batch_facts=batch_facts,
                )
            return (
                f"# {escape_markdown_text(retrieval.title or 'Fulltext')}\n\n"
                + (
                    _format_body_header_markdown(retrieval, exposed_pdf_links, [*source_error_rows, *skipped_rows])
                    + _format_retrieval_markdown(retrieval.fulltext_origin, retrieval.fulltext_retrieval)
                    + _format_selection_markdown(selection, brief=batch > 1)
                    if body_available
                    else _format_no_body_markdown(retrieval, exposed_pdf_links, with_abstract=False)
                )
                + _format_passages_markdown(find, shown, len(passages), where=searched_text)
            )

        return _within_share(
            await asyncio.to_thread(_fit_passages, passages, response_budget, _passages_reply, _length)
        )
    if is_structured_output_format(normalized_output_format):
        if artifact_persistence_enabled():
            try:
                primary_file = f"fulltext.{normalized_output_format}"
                whole = await asyncio.to_thread(
                    _structured_reply, sections_found, (), reply_format=normalized_output_format
                )
                artifact = await _persist(primary_file, {primary_file: whole})
            except Exception as exc:
                logger.warning("Failed to prepare get_fulltext artifact payload (%s)", type(exc).__name__)
        return _within_share(
            await asyncio.to_thread(
                _fit_reply,
                sections_found,
                response_budget,
                lambda section: len(serialize_structured_payload(section.to_dict())) + 1,
                partial(_structured_reply, artifact=artifact),
                _length,
            )
        )

    if not body_available:
        no_body = f"# {escape_markdown_text(retrieval.title or 'Fulltext')}\n\n" + _format_no_body_markdown(
            retrieval, exposed_pdf_links
        )
        if artifact_persistence_enabled():
            artifact = await _persist(
                "payload.json", {"response.md": no_body, "payload.json": _structured_reply((), (), reply_format="json")}
            )
        return _within_share(no_body + artifact_markdown_note(artifact))

    await _progress(6, 6, "Formatting fulltext response...")
    header = _format_body_header_markdown(retrieval, exposed_pdf_links, [*source_error_rows, *skipped_rows])
    header += _format_retrieval_markdown(retrieval.fulltext_origin, retrieval.fulltext_retrieval)
    header += _format_supplied_note_markdown(retrieval.supplied_fulltext)
    header += _format_fulltext_plan_markdown(retrieval.fulltext_plan)
    download_note = _format_download_notice(retrieval.fallback_notice)
    if download_note:
        header += download_note + "\n\n"
    header += _format_selection_markdown(selection, brief=batch > 1)
    figures = _format_figures_markdown(shown_figures)
    if captions_left_out:
        figures += f"Captions are not in this reply (size limit): `{escape_markdown_code(_alone_call())}`\n"

    def _markdown_reply(
        kept: Sequence[FulltextSection],
        omitted: Sequence[FulltextSection],
        *,
        artifact: dict[str, Any] | None = None,
    ) -> str:
        return (
            f"# {escape_markdown_text(retrieval.title or 'Fulltext')}\n\n"
            + _format_omission_markdown(*_omission(omitted))
            + header
            + "\n\n".join(map(_section_markdown, kept))
            + figures
            + artifact_markdown_note(artifact)
        )

    if artifact_persistence_enabled():
        try:
            artifact = await _persist(
                "payload.json",
                {
                    "fulltext.md": await asyncio.to_thread(_markdown_reply, sections_found, ()),
                    "payload.json": await asyncio.to_thread(_structured_reply, sections_found, (), reply_format="json"),
                },
            )
        except Exception as exc:
            logger.warning("Failed to prepare get_fulltext artifact payload (%s)", type(exc).__name__)
    return _within_share(
        await asyncio.to_thread(
            _fit_reply,
            sections_found,
            response_budget,
            lambda section: len(_section_markdown(section)) + 2,
            partial(_markdown_reply, artifact=artifact),
        )
    )


async def _read_articles(
    sources: Sequence[ArticleSource], output_format: Literal["markdown", "json", "toon"], options: dict[str, Any]
) -> str:
    """The replies for several articles in the order asked for, each within its share of the size limit."""
    structured = is_structured_output_format(normalize_output_format(output_format))
    slots = asyncio.Semaphore(_BATCH_CONCURRENCY)
    time_left = FulltextDeadline(load_settings().fulltext_deadline_seconds).remaining

    async def read(source: ArticleSource) -> str:
        async with slots:
            return await _read_article(
                source, output_format=output_format, ctx=None, batch=len(sources), seconds=time_left(), **options
            )

    replies = await asyncio.gather(*map(read, sources))
    if not structured:
        return "\n\n---\n\n".join(replies)
    payload = {
        "tool": "get_fulltext",
        "note": "Read one article alone for the answer of every source, the plan and the next tools.",
        "articles": [json.loads(reply) for reply in replies],
    }
    return serialize_structured_payload(payload, output_format)


def register_europe_pmc_tools(mcp: MCPServer, searcher: LiteratureSearcher | None = None):
    """
    Register Europe PMC tools for fulltext access and text mining.

    With a *searcher*, an article without readable text comes with its PubMed abstract.

    Note: search_europe_pmc is NOT registered - use unified_search instead.
    Only registers:
    - get_fulltext: Get parsed fulltext content
    - get_text_mined_terms: Get text-mined annotations
    """

    @mcp.tool()
    async def get_fulltext(
        source: ArticleSource | ArticleSources,
        sections: SectionFilter | None = None,
        find: FindText | None = None,
        include_pdf_links: StrictBool = True,
        include_figures: StrictBool = False,
        extended_sources: StrictBool = False,
        output_format: Literal["markdown", "json", "toon"] = "markdown",
        allow_browser_session: StrictBool | None = None,
        use_registered_fulltext: StrictBool = True,
        ctx: Context | None = None,
    ) -> str:
        """
        Read one article: abstract, body, tables and figure captions as text.

        Sources, in order: text registered with register_fulltext (full
        profile), PMC Open Access files, NCBI PMC JATS, Europe PMC JATS when NCBI fails, has no
        body or is slow, the public PMC page (this explicit read only), Unpaywall, institutional
        fetch when enabled, CORE. extended_sources=True adds CrossRef, DOAJ, Zenodo, PubMed
        LinkOut, Semantic Scholar, OpenAlex, arXiv, bioRxiv and medRxiv.

        A normal article comes back whole. If it does not fit one reply, the
        first lines name the sections left out and the call that returns them
        (JSON: content_truncated, omitted_sections, read_omitted).

        Without a usable body the reply gives the main reason, the abstract (marked
        "Abstract only") and the best links. JSON adds what each source answered
        (source_errors[].code, source_notices, sources_skipped: read them before
        taking missing text as evidence that no fulltext exists) and fulltext_plan,
        the ordered next steps; follow only steps the user is entitled to.

        Args:
            source: One object such as {"kind":"pmid","value":"12345678"},
                    {"kind":"pmcid","value":"PMC7096777"}, or
                    {"kind":"doi","value":"10.1001/jama.2024.1234"}; or a list of
                    up to 10, which share one reply's size limit: use sections or find
                    (JSON entries are then short: warnings, why_no_text, links).
            sections: Comma-separated parts to read: "abstract", "introduction",
                "methods", "results", "discussion" (with their subsections),
                "tables", "Table 3", "figures", or a title or path such as
                "Results > Efficacy". Missing ones are reported with the
                available titles; nothing is substituted for them.
                "supplement 2", "supplement all" or "supplement mmc1.docx" reads
                supplementary files instead (Word, Excel, CSV, text, PDF); parts
                of them may follow: "supplement 2, Table S3".
            find: Return only the sentences, table rows and references that
                contain this plain text, with their place in the article.
                Alternatives: "mortality|death". A capital makes it case-sensitive.
            include_pdf_links: Include PDF links. False skips link lookups when
                structured fulltext is already available.
            include_figures: Include figure metadata with image URLs
            extended_sources: Search the extended downloader chain too
            output_format: "markdown", "json", or "toon"
            allow_browser_session: True forces the broker fallback when
                configured, False disables it, None follows its configuration
            use_registered_fulltext: False re-queries the providers instead of
                serving registered text
        """

        options: dict[str, Any] = {
            "sections": sections,
            "find": find,
            "include_pdf_links": include_pdf_links,
            "include_figures": include_figures,
            "extended_sources": extended_sources,
            "allow_browser_session": allow_browser_session,
            "use_registered_fulltext": use_registered_fulltext,
            "searcher": searcher,
        }
        sources = source if isinstance(source, list) else [source]
        if len(sources) == 1:
            return await _read_article(sources[0], output_format=output_format, ctx=ctx, **options)
        return await _read_articles(sources, output_format, options)

    @mcp.tool()
    async def get_text_mined_terms(
        source: PubmedSource,
        semantic_type: SemanticType | None = None,
        output_format: Literal["markdown", "json", "toon"] = "markdown",
        ctx: Context | None = None,
    ) -> str:
        """
        Get text-mined annotations from Europe PMC.

        Returns entities extracted from the article text including genes, diseases,
        chemicals, organisms, and more. ``source`` is exactly one PMID or PMCID.

        Args:
            source: {"kind":"pmid","value":"12345678"} or
                    {"kind":"pmcid","value":"PMC7096777"}.
            semantic_type: Filter by entity type. Options:
                - "GENE_PROTEIN": Genes and proteins
                - "DISEASE": Diseases and conditions
                - "CHEMICAL": Drugs and chemicals
                - "ORGANISM": Species and organisms
                - "GO_TERM": Gene Ontology terms
                - None: Return all types (default)

        Returns:
            List of text-mined entities with counts and sections.
        """

        async def _progress(progress: float, total: float, message: str) -> None:
            await safe_report_progress(ctx, progress, total, message)

        normalized_output_format = normalize_output_format(output_format)

        try:
            await _progress(1, 3, "Resolving article identifier...")
            normalized_source = normalize_article_source(source)
            if normalized_source.kind == "pmid":
                request = FulltextRequest(pmid=normalized_source.value).normalized()
            else:
                request = FulltextRequest(pmcid=normalized_source.value).normalized()
            normalized_pmid = request.pmid
            normalized_pmcid = request.pmcid
            _validate_semantic_type(semantic_type)

            logger.info(
                "Getting text-mined terms for PMID=%s, PMCID=%s",
                normalized_pmid,
                normalized_pmcid,
            )

            client = get_europe_pmc_client()

            # Determine source and ID
            if normalized_pmid:
                source_db = "MED"
                article_id = normalized_pmid
            else:
                source_db = "PMC"
                # Extract digits from normalized PMCID (PMC7096777 -> 7096777)
                if normalized_pmcid and normalized_pmcid.startswith("PMC"):
                    article_id = normalized_pmcid[3:]
                else:
                    article_id = normalized_pmcid or ""

            await _progress(2, 3, "Fetching Europe PMC text-mined annotations...")
            terms = await client.get_text_mined_terms(source_db, str(article_id), semantic_type)

            if not terms:
                id_str = f"PMID:{normalized_pmid}" if normalized_pmid else f"PMC:{normalized_pmcid}"
                return ResponseFormatter.no_results(
                    query=id_str,
                    suggestions=[
                        "Article may not have text-mining data",
                        "Try a different article",
                    ],
                    output_format=normalized_output_format,
                    tool_name="get_text_mined_terms",
                )

            if is_structured_output_format(normalized_output_format):
                await _progress(3, 3, "Formatting structured annotation response...")
                return _format_text_mined_terms_structured(
                    pmid=str(normalized_pmid) if normalized_pmid else None,
                    pmcid=str(normalized_pmcid) if normalized_pmcid else None,
                    semantic_type=semantic_type,
                    terms=terms,
                    output_format=normalized_output_format,
                )

            # Group by semantic type
            by_type: dict[str, list[dict[str, Any]]] = {}
            for term in terms:
                term_type = str(term.get("semantic_type") or "OTHER")
                if term_type not in by_type:
                    by_type[term_type] = []
                by_type[term_type].append(term)

            # Format output
            id_str = f"PMID:{normalized_pmid}" if normalized_pmid else f"PMC:{normalized_pmcid}"
            output = f"🔬 **Text-Mined Terms for {id_str}**\n\n"
            output += f"Total: {len(terms)} annotations\n\n"

            # Type emoji mapping
            type_emoji = {
                "GENE_PROTEIN": "🧬",
                "DISEASE": "🏥",
                "CHEMICAL": "💊",
                "ORGANISM": "🦠",
                "GO_TERM": "📋",
            }

            for term_type, type_terms in sorted(by_type.items()):
                emoji = type_emoji.get(term_type, "📌")
                output += f"### {emoji} {escape_markdown_text(term_type)} ({len(type_terms)})\n\n"

                # Deduplicate and count
                term_counts: dict[str, int] = {}
                for t in type_terms:
                    name = str(t.get("term") or t.get("name") or "Unknown")
                    term_counts[name] = term_counts.get(name, 0) + 1

                # Sort by frequency
                sorted_terms = sorted(term_counts.items(), key=lambda x: x[1], reverse=True)

                # Show top 10 per type
                for name, count in sorted_terms[:10]:
                    output += f"- **{escape_markdown_text(name)}**"
                    if count > 1:
                        output += f" (×{count})"
                    output += "\n"

                if len(sorted_terms) > 10:
                    output += f"- _...and {len(sorted_terms) - 10} more_\n"

                output += "\n"

            await _progress(3, 3, "Text-mined terms ready")
            return output

        except IdentifierValidationError as exc:
            return ResponseFormatter.error(
                error=exc,
                suggestion="Provide one schema-valid PMID or PMCID source object.",
                example='get_text_mined_terms(source={"kind":"pmid","value":"12345678"})',
                tool_name="get_text_mined_terms",
                output_format=normalized_output_format,
            )
        except Exception as e:
            logger.warning("Text-mined term lookup failed (%s)", type(e).__name__)
            return ResponseFormatter.error(
                error=public_source_failure(
                    "Europe PMC text-mining source unavailable.", e, operation="get_text_mined_terms"
                ),
                suggestion="Retry later after confirming the article identifier.",
                tool_name="get_text_mined_terms",
                output_format=normalized_output_format,
            )
