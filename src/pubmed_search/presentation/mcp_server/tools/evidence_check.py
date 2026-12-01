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

from .tool_response import ResponseFormatter

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from pubmed_search.application.evidence_check import EvidenceCheckReport
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

logger = logging.getLogger(__name__)


class EvidenceItemInput(BaseModel):
    """One cited record: its PMID and, optionally, the verbatim quote and number it relies on."""

    model_config = ConfigDict(extra="forbid")

    pmid: Annotated[str, Field(min_length=1, max_length=20)]
    quote: Annotated[str | None, Field(default=None, max_length=MAX_QUOTE_CHARS)] = None
    number: Annotated[int | None, Field(default=None, ge=1)] = None
    label: Annotated[str | None, Field(default=None, max_length=200)] = None


def _markdown(report: EvidenceCheckReport) -> str:
    data = report.to_dict()
    lines = [f"## Evidence check: {'passed' if data['passed'] else 'problems found'} ({data['checked']} records)", ""]
    for problem in data["problems"]:
        label = f" ({problem['label']})" if problem.get("label") else ""
        lines.append(f"- #{problem['index']} PMID {problem['pmid']}{label}: {'; '.join(problem['problems'])}")
    if data["unknown_pmids"]:
        lines.append(f"- PubMed has no record for: {', '.join(data['unknown_pmids'])}")
    for flag in data["integrity_flags"]:
        lines.append(f"- PMID {flag['pmid']} is flagged: {flag['status'].replace('_', ' ')}")
    coverage = data.get("coverage")
    if coverage:
        if coverage["missing"]:
            lines.append(f"- Expected but not cited: {', '.join(coverage['missing'])}")
        if coverage["outside"]:
            lines.append(f"- Cited but outside the expected set: {', '.join(coverage['outside'])}")
        if coverage["duplicates"]:
            lines.append(f"- Cited more than once: {', '.join(coverage['duplicates'])}")
    lines += ["", f"_Scope: {data['scope']}._"]
    return "\n".join(lines)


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

        Deterministic, no model judge. For each item: the PMID exists in
        PubMed; ``quote`` appears verbatim (after case, whitespace, dash and
        quote-mark normalization; "..." separates fragments) in the record's
        title or abstract; ``number`` appears inside its quote. Cited records
        that are retracted or carry an expression of concern are flagged, and
        so are retraction or erratum notices cited as if they were studies.
        With ``expected_pmids`` (e.g. the included set of a screening), it
        also reports expected records the answer misses, cited records outside
        the set, and records cited twice.

        Run it on an evidence table or a cited list before handing it over;
        fix what it reports, then deliver. Quotes from full text are not
        checked yet: quote the abstract or say the value is from full text.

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
