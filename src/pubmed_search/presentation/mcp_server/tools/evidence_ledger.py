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
from pubmed_search.application.evidence_ledger import EvidenceLedgerError, EvidenceLedgerService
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

LedgerId = Annotated[
    str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$", description="Ledger name, e.g. 'iqcode-dementia'.")
]
Agent = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$",
        description="Your stable label in this team, e.g. 'screener-2'. Use the same label for every call.",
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
SubmissionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]
Text = Annotated[str, Field(min_length=1, max_length=1000)]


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
    purpose: Literal["counter", "conflict", "consensus", "evolution", "related", "gap"] | None = Field(
        default=None, description="Run the purpose's PubMed searches and log each one."
    )
    query: Annotated[str, Field(min_length=1, max_length=4000)] | None = None
    min_year: Annotated[int, Field(ge=1800, le=2100)] | None = None
    max_year: Annotated[int, Field(ge=1800, le=2100)] | None = None
    seed_pmids: FewPmids | None = None
    rows: Annotated[dict[str, Text], Field(max_length=12)] | None = None
    columns: Annotated[dict[str, Text], Field(max_length=12)] | None = None


class _NextBatch(_Request):
    action: Literal["next_batch"]
    ledger: LedgerId
    agent: Agent
    kind: Literal["screen", "extract", "adjudicate", "auto"] = "auto"
    limit: Annotated[int, Field(ge=1, le=50)] = 15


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
    findings: Annotated[list[_Finding], Field(max_length=200)] = []
    next_limit: Annotated[int, Field(ge=1, le=50)] | None = Field(
        default=None,
        description="Also return your next batch (as next_batch with this limit) when nothing was rejected.",
    )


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
    _Create | _Seed | _NextBatch | _Record | _Adjudicate | _Link | _Summary | _Check | _Close | _List | _Read,
    Field(discriminator="action"),
]


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps({"tool": "evidence_ledger", **payload}, ensure_ascii=False)


def _fit_batch(batch: dict[str, Any], budget: int | None) -> str:
    return fit_record_list_to_budget(
        {"tool": "evidence_ledger", **batch},
        key="items",
        output_format="json",
        budget_chars=budget,
        remainder_call=lambda rest: (
            f"{len(rest)} more leased items: call next_batch again with the same agent; items you hold come first"
        ),
    )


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
        if request.pmids is not None:
            return _dump(
                await asyncio.to_thread(service.seed_pmids, request.ledger, request.pmids, agent=request.agent)
            )
        if request.pipeline is not None:
            return _dump(
                await asyncio.to_thread(service.seed_pipeline, request.ledger, request.pipeline, agent=request.agent)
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
        batch = await service.next_batch(request.ledger, agent=request.agent, kind=request.kind, limit=request.limit)
        return _fit_batch(batch, budget)
    if isinstance(request, _Record):
        recorded = await service.record(
            request.ledger,
            agent=request.agent,
            dispositions=[item.model_dump() for item in request.dispositions],
            findings=[item.model_dump() for item in request.findings],
        )
        if request.next_limit is None or recorded["rejected"]:
            return _dump(recorded)
        # One call instead of two: the agent's next batch, with what was just recorded.
        batch = await service.next_batch(request.ledger, agent=request.agent, limit=request.next_limit)
        recorded = {key: value for key, value in recorded.items() if key not in {"progress", "next"}}
        return _fit_batch({**batch, "recorded": recorded}, budget)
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
        """Screen a candidate set of any size, or build an evidence table covering every study, for one question.

        Use it when the records will not fit in one reading: thousands of search
        results to screen, an evidence table that must account for every study,
        or work split across agents or sessions. The agents judge; the server
        keeps the books and checks. A ledger holds
        claims, candidate records, include/exclude dispositions, findings (a
        direction per study and claim with a verbatim quote) and every search
        that seeded it.

        Team workflow (one agent can play every role):
        1. create: ledger name, question, claims ("Drug X reduces outcome Y").
        2. seed: from pmids, a saved pipeline (unified_search options="all"
           saves one), or a purpose: counter (contradicting results, comments,
           retractions, stopped trials), conflict (primary studies), consensus
           (reviews, guidelines, trials), evolution, related (seed_pmids) or
           gap (count grid over rows x columns). Each search is logged.
        3. Each agent loops next_batch (with its own agent label) and record
           until next_batch returns no items. Batches are leased: agents
           working at the same time never get the same record. Screen
           batches come likely includes first (priority_rank, prioritized_by):
           ordered by the question until one include and one exclude exist,
           then by a classifier retrained on the recorded decisions. Order
           only; every record needs a decision unless you stop early. record
           with next_limit returns your next batch in the same call. Prioritized
           screen batches carry stopping: the rules met (budget, 100
           consecutive excludes) and the records left. Stopping early is your
           call: close with force and a note, and report what was left
           unscreened. Screen items
           need dispositions; extract items need a finding per listed claim.
           A quote must be verbatim from the title or abstract (checked), or
           quote_field "full_text" (kept as unverified).
        4. Disagreements become conflicts: next_batch kind "adjudicate" and
           adjudicate. link joins several reports of one study.
        5. summary (directions by claim and design; integrity_events lists
           retractions other tools, such as a Research Chronicle build,
           recorded for included reports), check (re-verifies every quote and
           reads retraction status fresh), close (refused while records,
           findings or conflicts are open, unless force with a note).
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
