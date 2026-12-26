"""Reference verification MCP tool: check a pasted reference list against PubMed."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from pubmed_search.application.reference_verification import (
    MAX_REFERENCE_TEXT_CHARS,
    MAX_REFERENCES,
    MAX_SOURCE_NAME_CHARS,
    ReferenceVerificationInputError,
    ReferenceVerificationService,
)
from pubmed_search.application.reference_verification.findings import (
    Markup,
    reference_findings,
    reference_verdict,
    repeated_works,
)
from pubmed_search.infrastructure.sources.crossref import CrossrefTitles
from pubmed_search.shared.markdown import escape_markdown_code, escape_markdown_inline
from pubmed_search.shared.markdown import escape_markdown_text as esc
from pubmed_search.shared.settings import load_settings

from .agent_output import fit_markdown_records_to_budget, markdown_budget_note
from .tool_response import ResponseFormatter

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)

ReferenceText = Annotated[
    str,
    Field(min_length=1, max_length=MAX_REFERENCE_TEXT_CHARS),
]
ReferenceSourceName = Annotated[str, Field(max_length=MAX_SOURCE_NAME_CHARS)]
ReferenceLimit = Annotated[int, Field(ge=1, le=MAX_REFERENCES)]

_LEGEND = (
    "cited -> PubMed. `verified`: every field that could be compared matches (claim support is not assessed); "
    "a matched row without a notice has none that PubMed links, and an erratum it does not link can be missed; "
    "`unresolved` is not proof of fabrication."
)


#: Verdicts about the cited work itself; they outrank how well the reference is written.
_NOTICES = ("RETRACTED", "CONCERN")
_MARKDOWN = Markup(text=esc, inline=escape_markdown_inline, code=lambda query: f"`{escape_markdown_code(query)}`")


def _row_line(row: dict[str, Any]) -> str:
    parsed = row["parsed_reference"]
    pmid = (row["matched_article"] or {}).get("pmid")
    verdict = reference_verdict(row)
    status = f"{verdict}; reference {row['status']}" if verdict in _NOTICES else row["status"]
    cited = " ".join(part for part in (parsed["first_author"], parsed["year"]) if part)
    head = " ".join(
        part
        for part in (
            f"{_place(row)} {status}",
            f"PMID {esc(pmid)}" if pmid else "",
            f"({esc(cited)})" if cited else "",
        )
        if part
    )
    return " | ".join([head, *reference_findings(row, _MARKDOWN)])


def _place(row: dict[str, Any]) -> str:
    """The number the list gives an entry, and its position when that is another one."""
    number = row.get("number") or str(row["index"])
    return f"{number}." if number == str(row["index"]) else f"{number} (entry {row['index']})."


def _markdown(report: dict[str, Any]) -> str:
    rows = report["results"]
    verdicts = [reference_verdict(row) for row in rows]
    flagged = "".join(f"{verdicts.count(name)} {name}; " for name in _NOTICES if name in verdicts)
    counts = flagged + ", ".join(f"{count} {status}" for status, count in report["summary"].items() if count)
    source = f"{esc(report['source_name'])}: " if report["source_name"] else ""
    lines = [_row_line(row) for row in rows]
    repeated = "; ".join(
        f"entries {', '.join(map(str, places))} {esc(work)}" for work, places in repeated_works(rows).items()
    )
    note = f"Same work in several entries: {repeated}\n" if repeated else ""
    if failed := report["degraded_sources"]:
        note += f"INCOMPLETE, not every source answered: {', '.join(failed)}\n"
    budget = load_settings().response_budget_chars or None

    def render(shown: int) -> str:
        rest = f"verify_reference_list on references {shown + 1}-{len(rows)}"
        return (
            f"{source}{len(rows)} references: {counts}\n{note}_{_LEGEND}_\n\n"
            + "\n".join(lines[:shown])
            + markdown_budget_note(shown, len(rows), budget, rest)
        )

    return fit_markdown_records_to_budget(len(rows), render, budget_chars=budget)


def register_reference_verification_tools(mcp: MCPServer, searcher: LiteratureSearcher) -> None:
    """Register MCP tools for evidence-first reference verification."""

    service = ReferenceVerificationService(searcher, crossref=CrossrefTitles())

    @mcp.tool()
    async def verify_reference_list(
        reference_text: ReferenceText,
        source_name: ReferenceSourceName = "",
        max_references: ReferenceLimit = 100,
        output_format: Literal["markdown", "json"] = "markdown",
    ) -> str:
        """Verify a plain-text reference list against PubMed evidence.

        Pass the pasted list (Vancouver, AMA, APA, Harvard, MLA, Chicago,
        Nature or Elsevier style). One line per reference: status, PMID, each wrong field as cited -> PubMed, and
        retraction, concern and erratum notices by title.

        - ``verified``: every field that could be compared matches, co-authors,
          issue and last page included. ``not checked`` names the rest.
          Co-authors are compared by surname; ``initials differ`` is a remark.
        - ``partial_match``: fields differ or PubMed cannot confirm them. The
          search does not trust the cited year, volume, page, PMID or DOI;
          "confirm the match" marks a weak match or one of several.
          English or original titles, titles without their subtitle and
          online years match.
        - ``unresolved``: no PubMed record. The line says what occupies the
          cited pages, whether Crossref has the title or chapter, and the
          closest records; compare them, for one may be the cited work under
          another translation. This is not proof of fabrication, least of all
          when it says that no title, journal or year could be read.
        - ``source_unavailable`` / ``not_checked``: retry these rows, but
          check one by hand that names an error in this program.

        Args:
            reference_text: One reference per line, or a numbered list; up to
                200,000 characters, 4,000 per entry.
            source_name: Label for the report.
            max_references: Longer lists are rejected, not truncated.
            output_format: "markdown" (default) or "json", the full report
                with parsed fields, matched records and per-field evidence.
        """
        if not reference_text.strip():
            return ResponseFormatter.error(
                error="Empty reference_text",
                suggestion="Pass the reference list as plain text",
                tool_name="verify_reference_list",
                output_format=output_format,
            )

        try:
            report = await service.verify_reference_list(
                reference_text,
                source_name=source_name,
                limit=max_references,
            )
            return json.dumps(report, ensure_ascii=False) if output_format == "json" else _markdown(report)
        except ReferenceVerificationInputError as exc:
            return ResponseFormatter.error(
                error=exc,
                suggestion="Check the reference-list boundaries and source label",
                tool_name="verify_reference_list",
                output_format=output_format,
            )
        except Exception as exc:
            logger.warning("verify_reference_list failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                error="Reference verification could not be completed",
                suggestion="Check that the reference list is plain text and retry",
                tool_name="verify_reference_list",
                output_format=output_format,
            )


__all__ = ["register_reference_verification_tools"]
