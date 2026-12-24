"""``unified_search(options="purpose:<name>")``: a purpose's searches, seeded into an evidence ledger.

Design:
    Agents call ``unified_search`` first. A purpose option turns that call into
    the searches the purpose needs (counter-evidence, conflict, consensus,
    evolution), logged with their counts in a shared ledger named after the
    query, and answers with the search log and the calls that work it. Nothing
    here judges a record: the arm that found it is a lead.

Maintenance:
    Recipes, logging and storage are ``application.evidence_ledger``; this
    module only resolves the tenant's storage and renders the result.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import TYPE_CHECKING, Any

from pubmed_search.application.evidence_ledger import EvidenceLedgerError, EvidenceLedgerService, run_purpose
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from pubmed_search.presentation.mcp_server.tenancy import durable_storage_denied
from pubmed_search.shared.tenancy import current_tenant

from .agent_output import serialize_structured_payload, tools_published
from .tool_response import ResponseFormatter
from .tool_session import get_session_registry

if TYPE_CHECKING:
    from pubmed_search.application.unified.request import UnifiedSearchRequest


def purpose_ledger_name(purpose: str, query: str, min_year: int | None, max_year: int | None) -> str:
    digest = hashlib.sha256(json.dumps([query, min_year, max_year]).encode()).hexdigest()[:10]
    return f"purpose-{purpose}-{digest}"


def _next_calls(ledger: str, question: str) -> dict[str, str]:
    return {
        "claims": (
            f'evidence_ledger(request={{"action":"create","ledger":"{ledger}","question":{json.dumps(question)},'
            '"claims":["<the claim to judge>"]})'
        ),
        "screen": f'evidence_ledger(request={{"action":"next_batch","ledger":"{ledger}","agent":"<your label>","kind":"screen"}})',
        "summary": f'evidence_ledger(request={{"action":"summary","ledger":"{ledger}"}})',
    }


def _markdown(payload: dict[str, Any]) -> str:
    lines = [f"## Purpose search: {payload['purpose']} → ledger `{payload['ledger']}`", ""]
    lines += ["| Arm | PubMed total | Retrieved | New in ledger |", "|---|---:|---:|---:|"]
    for row in payload["searches"]:
        total = "none found" if row["total"] == 0 else row["total"]
        lines.append(f"| {row['arm']} | {total} | {row['retrieved']} | {row['added']} |")
    lines += ["", f"Records in the ledger: {payload['records']}. Arms are leads, not judgments.", ""]
    lines += [f"- {name}: `{call}`" for name, call in payload["next"].items()]
    return "\n".join(lines)


async def run_purpose_search(request: UnifiedSearchRequest, *, searcher: Any, output_format: str) -> str:
    """Run ``request.purpose``'s PubMed arms into the tenant's ledger for this query."""
    denied = durable_storage_denied("unified_search", output_format=output_format)
    if denied:
        return denied
    if not tools_published("evidence_ledger"):
        return ResponseFormatter.error(
            "Purpose searches are worked through evidence_ledger, which this server's tool profile does not publish",
            suggestion="Run the server with PUBMED_TOOL_PROFILE=full, or use unified_search without a purpose.",
            tool_name="unified_search",
            output_format=output_format,
        )
    registry = get_session_registry()
    root = registry.tenant_data_dir(current_tenant().tenant_id) if registry else None
    if not root:
        return ResponseFormatter.error(
            "Purpose searches need ledger storage, which this server has not enabled",
            suggestion="Use unified_search without a purpose option, or run the server with a writable data directory.",
            tool_name="unified_search",
            output_format=output_format,
        )
    purpose = request.purpose or ""
    ledger = purpose_ledger_name(purpose, request.query, request.min_year, request.max_year)
    service = EvidenceLedgerService(SQLiteEvidenceLedgerStore(root), searcher)
    try:
        await asyncio.to_thread(service.create, ledger, request.query)
        result = await run_purpose(
            service,
            searcher,
            ledger,
            agent="unified_search",
            purpose=purpose,
            query=request.pubmed_query,
            min_year=request.min_year,
            max_year=request.max_year,
        )
        progress = (await asyncio.to_thread(service.read, ledger))["progress"]
    except EvidenceLedgerError as exc:
        return ResponseFormatter.error(exc, tool_name="unified_search", output_format=output_format)
    payload = {
        "tool": "unified_search",
        "mode": "purpose",
        "purpose": purpose,
        "ledger": ledger,
        "searches": result["searches"],
        "records": progress["records"],
        "next": _next_calls(ledger, request.query),
        "note": "Each arm is a lead found by its search; read and judge the records before calling any of them evidence.",
    }
    if output_format in {"json", "toon"}:
        return serialize_structured_payload(payload, output_format)
    return _markdown(payload)


__all__ = ["purpose_ledger_name", "run_purpose_search"]
