"""evidence_check MCP tool: verify an answer's citations, quotes and numbers before delivery."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from pubmed_search.application.evidence_check import (
    MAX_CHECK_ITEMS,
    MAX_QUOTE_CHARS,
    EvidenceCheckInputError,
    EvidenceCheckService,
    EvidenceItem,
)
from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.shared.markdown import escape_markdown_text
from pubmed_search.shared.settings import load_settings

from .agent_output import fit_markdown_records_to_budget, markdown_budget_note
from .tool_response import ResponseFormatter

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.application.evidence_check import EvidenceCheckReport, ItemResult
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)


class EvidenceItemInput(BaseModel):
    """One cited record: its PMID and, optionally, the verbatim quote and number it relies on."""

    model_config = ConfigDict(extra="forbid")

    pmid: Annotated[str, Field(min_length=1, max_length=20)]
    quote: Annotated[str | None, Field(default=None, max_length=MAX_QUOTE_CHARS)] = None
    number: Annotated[int | None, Field(default=None, ge=1)] = None
    label: Annotated[str | None, Field(default=None, max_length=200)] = None


def _item_line(item: ItemResult) -> str:
    label = f" ({escape_markdown_text(item.label)})" if item.label else ""
    head = f"{item.index}. PMID {escape_markdown_text(item.pmid)}{label}: "
    if not item.in_pubmed:
        return f"{head}FAIL: {'; '.join(item.problems) or 'no such record in PubMed'}"
    parts = [f"quote {item.quote.replace('_', ' ')}"]
    if item.number != "not_given":
        parts.append(f"number {item.number.replace('_', ' ')}")
    if item.problems:
        parts = [f"FAIL: {'; '.join(item.problems)}"]
    integrity = integrity_text(item.integrity, escape_markdown_text) or item.integrity["status"].replace("_", " ")
    return f"{head}{'; '.join(parts)}; integrity {integrity}"


def _markdown(report: EvidenceCheckReport) -> str:
    lines = [f"## Evidence check: {'passed' if report.passed else 'problems found'} ({report.checked} records)", ""]
    if failing := [str(item.index) for item in report.items if item.problems or not item.in_pubmed]:
        noun = "item" if len(failing) == 1 else "items"
        lines.append(f"- {len(failing)} of {len(report.items)} items failed: {noun} {', '.join(failing)}")
    if report.flagged:
        lines.append(f"- Flagged by an integrity notice: {', '.join(flag['pmid'] for flag in report.flagged)}")
    for name, pmids in (
        ("Expected but not cited", report.missing),
        ("Cited but outside the expected set", report.outside),
        ("Cited more than once", report.duplicates),
    ):
        if pmids:
            lines.append(f"- {name}: {escape_markdown_text(', '.join(pmids))}")
    lines.append("- Quotes are matched against PubMed titles and abstracts; corrections do not fail the check.")
    rows = [_item_line(item) for item in report.items]
    budget = load_settings().response_budget_chars or None

    def render(shown: int) -> str:
        rest = f"evidence_check on items {shown + 1}-{len(rows)}"
        return "\n".join([*lines, "", *rows[:shown]]) + markdown_budget_note(shown, len(rows), budget, rest)

    return fit_markdown_records_to_budget(len(rows), render, budget_chars=budget)


def register_evidence_check_tools(mcp: MCPServer, searcher: LiteratureSearcher) -> None:
    """Register the pre-delivery evidence check."""

    service = EvidenceCheckService(searcher)

    @mcp.tool()
    async def evidence_check(
        items: Annotated[list[EvidenceItemInput], Field(min_length=1, max_length=MAX_CHECK_ITEMS)],
        expected_pmids: Annotated[list[str] | None, Field(default=None, max_length=10_000)] = None,
        output_format: Literal["markdown", "json"] = "markdown",
    ) -> str:
        """Check an answer's cited records, quotes and numbers before delivering it.

        Deterministic, no model judge. One line per item: the PMID exists in
        PubMed; ``quote`` appears verbatim (after case, whitespace, dash and
        quote-mark normalization; "..." separates fragments) in the record's
        title or abstract; ``number`` appears inside its quote; and the
        record's integrity notices by title. Retractions, expressions of
        concern and notices cited as studies fail; corrections are shown.
        Only verify_reference_list looks for errata that PubMed does not link.
        With ``expected_pmids`` (e.g. the included set of a screening), it
        also reports expected records the answer misses, cited records outside
        the set, and records cited twice.

        Quotes from full text are not checked: quote the abstract or say the
        value is from full text.

        Args:
            items: Up to 200 cited records: ``pmid``, optional ``quote``,
                ``number`` (a whole number the quote must contain) and ``label``.
            expected_pmids: The set the answer must cover exactly once.
            output_format: "markdown" (default) or "json".
        """
        try:
            report = await service.check(
                [EvidenceItem(item.pmid, item.quote, item.number, item.label) for item in items],
                expected_pmids=expected_pmids,
            )
        except EvidenceCheckInputError as exc:
            return ResponseFormatter.error(str(exc), tool_name="evidence_check", output_format=output_format)
        except Exception as exc:
            logger.warning("Evidence check failed (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                "PubMed lookup for the evidence check failed",
                suggestion="Retry the same call; the check needs PubMed records for the cited PMIDs.",
                tool_name="evidence_check",
                output_format=output_format,
            )
        if output_format == "json":
            return json.dumps({"tool": "evidence_check", **report.to_dict()}, ensure_ascii=False)
        return _markdown(report)


__all__ = ["EvidenceItemInput", "register_evidence_check_tools"]
