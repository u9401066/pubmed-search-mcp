"""MCP requests for a tenant's evidence ledgers: shared, checked evidence state for several agents."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainValidator, TypeAdapter

from pubmed_search.application.deciders.screening import ScreeningDeciders
from pubmed_search.application.evidence_ledger import (
    MAX_BATCH,
    EvidenceLedgerError,
    EvidenceLedgerService,
    expand_ledger,
)
from pubmed_search.application.evidence_ledger.purposes import run_purpose
from pubmed_search.infrastructure.decision_model import decision_model_from_settings
from pubmed_search.infrastructure.event_log import SQLiteEventLog
from pubmed_search.infrastructure.evidence_ledger import SQLiteEvidenceLedgerStore
from pubmed_search.presentation.mcp_server.tenancy import durable_storage_denied
from pubmed_search.shared.settings import load_settings
from pubmed_search.shared.tenancy import current_tenant

from .agent_output import fit_record_list_to_budget
from .tool_response import ResponseFormatter
from .tool_session import get_session_registry

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp.server.mcpserver import MCPServer

    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

    from .pipeline_tools import PipelineToolRuntime

logger = logging.getLogger(__name__)

LedgerId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
Agent = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$",
    ),
]
Pmid = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")]
_PMID_TEXT = Annotated[str, Field(min_length=1, max_length=120_000)]


def _pmid_list(maximum: int) -> Callable[[object], list[str]]:
    """Validator for PMIDs as a list, or as one string separated by commas, semicolons or whitespace."""
    items: TypeAdapter[list[str]] = TypeAdapter(Annotated[list[Pmid], Field(max_length=maximum)])

    def validate(value: object) -> list[str]:
        if isinstance(value, str):
            value = [item for item in re.split(r"[\s,;]+", value.strip()) if item]
        return list(dict.fromkeys(items.validate_python(value, strict=True)))

    return validate


_PMID_BATCH = Field(json_schema_extra={"x-pubmed-input": "pmid_batch"})
SeedPmids = Annotated[
    list[str],
    PlainValidator(
        _pmid_list(10_000), json_schema_input_type=_PMID_TEXT | Annotated[list[Pmid], Field(max_length=10_000)]
    ),
    _PMID_BATCH,
]
FewPmids = Annotated[
    list[str],
    PlainValidator(_pmid_list(10), json_schema_input_type=_PMID_TEXT | Annotated[list[Pmid], Field(max_length=10)]),
    _PMID_BATCH,
]
BatchPmids = Annotated[
    list[str],
    PlainValidator(_pmid_list(200), json_schema_input_type=_PMID_TEXT),
    _PMID_BATCH,
]
SubmissionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]
Text = Annotated[str, Field(min_length=1, max_length=1000)]

Year = Annotated[int, Field(ge=1800, le=2100)]
BatchLimit = Annotated[int, Field(ge=1, le=MAX_BATCH)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Claim(_Request):
    claim_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")] | None = None
    text: Text
    population: Annotated[str, Field(max_length=300)] | None = None
    intervention: Annotated[str, Field(max_length=300)] | None = None
    comparator: Annotated[str, Field(max_length=300)] | None = None
    outcome: Annotated[str, Field(max_length=300)] | None = None


class _Create(_Request):
    action: Literal["create"]
    ledger: LedgerId
    question: Annotated[str, Field(min_length=1, max_length=2000)]
    claims: Annotated[list[_Claim | Text], Field(max_length=20)] = []
    reviews_per_record: Literal[1, 2] = Field(default=1, description="2 for independent dual screening.")
    lease_seconds: Annotated[int, Field(ge=60, le=7200)] = 900


class _Seed(_Request):
    action: Literal["seed"]
    ledger: LedgerId
    agent: Agent
    pmids: SeedPmids | None = None
    pipeline: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, description="A saved pipeline whose latest run's records seed the ledger."
    )
    decision: Literal["include", "exclude"] | None = Field(
        default=None,
        description="Import pmids or pipeline records as already screened. Existing decisions stay: import the "
        "includes first, then the whole search as exclude.",
    )
    purpose: Literal["counter", "conflict", "consensus", "evolution", "related", "gap"] | None = Field(
        default=None, description="Run the purpose's PubMed searches and log each one."
    )
    query: Annotated[str, Field(min_length=1, max_length=4000)] | None = None
    min_year: Year | None = None
    max_year: Year | None = None
    seed_pmids: FewPmids | None = None
    rows: Annotated[dict[str, Text], Field(max_length=12)] | None = None
    columns: Annotated[dict[str, Text], Field(max_length=12)] | None = None


class _NextBatch(_Request):
    action: Literal["next_batch"]
    ledger: LedgerId
    agent: Agent
    kind: Literal["screen", "extract", "adjudicate", "auto"] = "auto"
    limit: BatchLimit = 15
    titles_only: bool = Field(default=False, description="One title line per record to screen, no abstracts.")


class _Expand(_Request):
    action: Literal["expand"]
    ledger: LedgerId
    agent: Agent
    limit: BatchLimit = Field(default=50, description="Records to add this round.")
    min_year: Year | None = None
    max_year: Year | None = None


class _Disposition(_Request):
    pmid: Pmid
    decision: Literal["include", "exclude"]
    reason: Annotated[str, Field(max_length=500)] | None = None
    submission_id: SubmissionId | None = None


class _Finding(_Request):
    pmid: Pmid = Field(description="The report the quote comes from.")
    claim_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")]
    direction: Literal["supports", "refutes", "no_difference", "mixed", "not_addressed"]
    effect: Annotated[str, Field(max_length=500)] | None = None
    quote: Annotated[str, Field(max_length=2000)] | None = Field(
        default=None, description="Verbatim from the title or abstract; required unless not_addressed."
    )
    quote_field: Literal["title", "abstract", "full_text"] = "abstract"
    submission_id: SubmissionId | None = None


class _Record(_Request):
    action: Literal["record"]
    ledger: LedgerId
    agent: Agent
    dispositions: Annotated[list[_Disposition], Field(max_length=200)] = []
    exclude: BatchPmids = Field(default=[], description="PMIDs to exclude with one reason.")
    reason: Annotated[str, Field(max_length=500)] = ""
    findings: Annotated[list[_Finding], Field(max_length=200)] = []
    next_limit: BatchLimit | None = Field(
        default=None, description="Also return your next batch of this size when nothing was rejected."
    )
    titles_only: bool = Field(default=False, description="For that next batch.")


class _Resolution(_Request):
    conflict: Annotated[str, Field(min_length=3, max_length=80)]
    resolution: Literal["include", "exclude", "supports", "refutes", "no_difference", "mixed", "not_addressed"]
    note: Annotated[str, Field(max_length=500)] | None = None


class _Adjudicate(_Request):
    action: Literal["adjudicate"]
    ledger: LedgerId
    agent: Agent
    resolutions: Annotated[list[_Resolution], Field(min_length=1, max_length=100)]


class _Link(_Request):
    action: Literal["link"]
    ledger: LedgerId
    agent: Agent
    study: Pmid = Field(description="The study's primary report.")
    reports: Annotated[list[Pmid], Field(min_length=1, max_length=50)]


class _Summary(_Request):
    action: Literal["summary"]
    ledger: LedgerId
    per_direction: Annotated[int, Field(ge=1, le=50)] = 10


class _Check(_Request):
    action: Literal["check"]
    ledger: LedgerId


class _Close(_Request):
    action: Literal["close"]
    ledger: LedgerId
    agent: Agent
    force: bool = False
    note: Annotated[str, Field(max_length=1000)] | None = None


class _List(_Request):
    action: Literal["list"]
    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1, le=100)] = 20


class _Read(_Request):
    action: Literal["read"]
    ledger: LedgerId


LedgerRequest = Annotated[
    _Create | _Seed | _NextBatch | _Expand | _Record | _Adjudicate | _Link | _Summary | _Check | _Close | _List | _Read,
    Field(discriminator="action"),
]


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps({"tool": "evidence_ledger", **payload}, ensure_ascii=False)


def _fit_records(payload: dict[str, Any], key: str, budget: int | None, rest: str) -> str:
    return fit_record_list_to_budget(
        {"tool": "evidence_ledger", **payload},
        key=key,
        output_format="json",
        budget_chars=budget,
        remainder_call=lambda omitted: f"{len(omitted)} more {rest}",
    )


async def _deliver_batch(service: EvidenceLedgerService, batch: dict[str, Any], budget: int | None) -> str:
    """Fit a batch to the budget and note which abstracts the reply really holds."""
    text = _fit_records(
        batch, "items", budget, "leased items: call next_batch again with the same agent; items you hold come first"
    )
    if batch["kind"] == "screen" and not batch.get("titles_only"):
        shown = [item["pmid"] for item in json.loads(text)["items"] if item.get("abstract")]
        await asyncio.to_thread(service.mark_shown, batch["ledger"], agent=batch["agent"], pmids=shown)
    return text


def _pipeline_pmids(runtime: PipelineToolRuntime | None) -> Any:
    def latest(name: str) -> list[str]:
        store = runtime.store_for_current_tenant() if runtime is not None else None
        if store is None:
            raise EvidenceLedgerError("Pipeline persistence is not enabled on this server")
        run = store.get_latest_run(name, successful_only=True)
        if run is None:
            return []
        return [str(row["pmid"]) for row in store.load_run_records(name, run.run_id)]

    return latest


async def _execute(
    service: EvidenceLedgerService, searcher: LiteratureSearcher, request: Any, budget: int | None
) -> str:
    if isinstance(request, _Create):
        claims = [claim.model_dump() if isinstance(claim, _Claim) else claim for claim in request.claims]
        return _dump(
            await asyncio.to_thread(
                service.create,
                request.ledger,
                request.question,
                claims,
                reviews_per_record=request.reviews_per_record,
                lease_seconds=request.lease_seconds,
            )
        )
    if isinstance(request, _Seed):
        sources = sum(value is not None for value in (request.pmids, request.pipeline, request.purpose))
        if sources != 1:
            raise EvidenceLedgerError("Seed from exactly one of pmids, pipeline or purpose")
        if request.purpose is not None and request.decision is not None:
            raise EvidenceLedgerError("decision applies to pmids or pipeline; a purpose's records are leads to screen")
        for seed, records in ((service.seed_pmids, request.pmids), (service.seed_pipeline, request.pipeline)):
            if records is not None:
                return _dump(
                    await asyncio.to_thread(
                        seed,  # type: ignore[arg-type]
                        request.ledger,
                        records,
                        agent=request.agent,
                        decision=request.decision,
                    )
                )
        return _dump(
            await run_purpose(
                service,
                searcher,
                request.ledger,
                agent=request.agent,
                purpose=request.purpose or "",
                query=request.query,
                min_year=request.min_year,
                max_year=request.max_year,
                seed_pmids=request.seed_pmids or [],
                rows=request.rows,
                columns=request.columns,
            )
        )
    if isinstance(request, _NextBatch):
        batch = await service.next_batch(
            request.ledger,
            agent=request.agent,
            kind=request.kind,
            limit=request.limit,
            titles_only=request.titles_only,
        )
        return await _deliver_batch(service, batch, budget)
    if isinstance(request, _Expand):
        expanded = await expand_ledger(
            service,
            searcher,
            request.ledger,
            agent=request.agent,
            limit=request.limit,
            min_year=request.min_year,
            max_year=request.max_year,
        )
        if "records" not in expanded:
            return _dump(expanded)
        return _fit_records(expanded, "records", budget, "added: list them with next_batch and titles_only")
    if isinstance(request, _Record):
        # A decision given by name outranks the shorthand for the rest of the batch.
        decided = {item.pmid for item in request.dispositions}
        kept = [pmid for pmid in request.exclude if pmid in decided]
        recorded = await service.record(
            request.ledger,
            agent=request.agent,
            dispositions=[
                *(item.model_dump() for item in request.dispositions),
                *(
                    {"pmid": pmid, "decision": "exclude", "reason": request.reason or None}
                    for pmid in request.exclude
                    if pmid not in decided
                ),
            ],
            findings=[item.model_dump() for item in request.findings],
        )
        if kept:
            recorded["exclude_skipped"] = {"pmids": kept, "reason": "dispositions decides these PMIDs"}
        if request.next_limit is None or recorded["rejected"]:
            return _dump(recorded)
        # One call instead of two: the agent's next batch, with what was just recorded.
        batch = await service.next_batch(
            request.ledger, agent=request.agent, limit=request.next_limit, titles_only=request.titles_only
        )
        recorded = {key: value for key, value in recorded.items() if key not in {"progress", "next"}}
        return await _deliver_batch(service, {**batch, "recorded": recorded}, budget)
    if isinstance(request, _Adjudicate):
        resolutions = [item.model_dump() for item in request.resolutions]
        return _dump(
            await asyncio.to_thread(service.adjudicate, request.ledger, agent=request.agent, resolutions=resolutions)
        )
    if isinstance(request, _Link):
        return _dump(
            await asyncio.to_thread(
                service.link, request.ledger, agent=request.agent, study=request.study, reports=request.reports
            )
        )
    if isinstance(request, _Summary):
        return _dump(await service.summary(request.ledger, per_direction=request.per_direction))
    if isinstance(request, _Check):
        return _dump(await service.check(request.ledger))
    if isinstance(request, _Close):
        return _dump(
            await asyncio.to_thread(
                service.close, request.ledger, agent=request.agent, force=request.force, note=request.note
            )
        )
    if isinstance(request, _List):
        return _dump(await asyncio.to_thread(service.list_ledgers, offset=request.offset, limit=request.limit))
    return _dump(await asyncio.to_thread(service.read, request.ledger))


def register_evidence_ledger_tools(
    mcp: MCPServer, searcher: LiteratureSearcher, *, pipeline_runtime: PipelineToolRuntime | None = None
) -> None:
    """Register the shared evidence ledger without initializing storage at startup."""

    @mcp.tool()
    async def evidence_ledger(request: LedgerRequest) -> str:
        """Find studies a search missed, screen any number of records, or build a complete evidence table.

        Use it when the included studies must be complete, when the records do not fit in one
        reading, for an evidence table that must account for every study, or for work split
        across agents or sessions. You judge; the server keeps the books.
        agent is your label: keep the same one in every call.

        {"action":"create","ledger":"iqcode","question":"...","claims":["IQCODE detects dementia"]}
        {"action":"seed","ledger":"iqcode","agent":"a1","pmids":"123,456"}
          or "pipeline" (unified_search options="all" saves one), each with "decision" to
          import finished screening; or "purpose" with "query": counter, conflict,
          consensus, evolution, related (seed_pmids), gap (rows x columns)
        {"action":"next_batch","ledger":"iqcode","agent":"a1","titles_only":true,"limit":200}
          leases records nobody else gets, likely includes first, with abstracts unless
          titles_only. Repeat until no items come back. stopping reports the rules met; to
          stop early, close with force, a note and the number unscreened.
        {"action":"record","ledger":"iqcode","agent":"a1","next_limit":25,
         "dispositions":[{"pmid":"123","decision":"include","reason":"..."}]}
          and "exclude":"456,789","reason":"..." for the rest of a batch
          or "findings":[{"pmid":"123","claim_id":"c1","direction":"supports","quote":"..."}]
          with a quote verbatim from the title or abstract (checked), or quote_field full_text
        {"action":"expand","ledger":"iqcode","agent":"a1","min_year":2015}
          adds the records most closely tied to your includes by citation and similarity and
          lists them. Screen them, expand again, stop after two rounds without an include.
          Do this before closing a review that must be complete.
        {"action":"adjudicate","ledger":"iqcode","agent":"a1",
         "resolutions":[{"conflict":"screen:123","resolution":"include"}]}
          conflicts come from next_batch kind adjudicate
        {"action":"link","ledger":"iqcode","agent":"a1","study":"123","reports":["456"]}
        {"action":"summary","ledger":"iqcode"}  directions by claim and design, retractions
        {"action":"check","ledger":"iqcode"}  re-verifies quotes and retraction status
        {"action":"close","ledger":"iqcode","agent":"a1"}  refused while anything is open
        {"action":"read","ledger":"iqcode"}  claims, search log, progress
        {"action":"list"}
        """
        denied = durable_storage_denied("evidence_ledger", output_format="json")
        if denied:
            return denied
        registry = get_session_registry()
        root = registry.tenant_data_dir(current_tenant().tenant_id) if registry else None
        if not root:
            return ResponseFormatter.error(
                "Evidence ledger storage is unavailable", tool_name="evidence_ledger", output_format="json"
            )
        service = EvidenceLedgerService(
            SQLiteEvidenceLedgerStore(root),
            searcher,
            pipeline_pmids=_pipeline_pmids(pipeline_runtime),
            events=SQLiteEventLog(root),
            decision_model=decision_model_from_settings(load_settings()),
            screening_deciders=ScreeningDeciders.parse(load_settings().screening_deciders),
        )
        try:
            return await _execute(service, searcher, request, load_settings().response_budget_chars or None)
        except EvidenceLedgerError as exc:
            return ResponseFormatter.error(exc, tool_name="evidence_ledger", output_format="json")
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Evidence ledger storage failure (%s): %s", type(exc).__name__, exc)
            return ResponseFormatter.error(
                "Could not access evidence ledger storage",
                suggestion="Check data directory availability and retry the same request; submissions are idempotent.",
                tool_name="evidence_ledger",
                output_format="json",
            )
        except Exception as exc:
            logger.warning("Evidence ledger upstream failure (%s)", type(exc).__name__)
            return ResponseFormatter.error(
                "PubMed lookup for the evidence ledger failed",
                suggestion="Retry the same request; leases and submissions are idempotent.",
                tool_name="evidence_ledger",
                output_format="json",
            )


__all__ = ["LedgerRequest", "register_evidence_ledger_tools"]
