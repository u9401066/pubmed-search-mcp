"""
ClinicalTrials.gov API Client

Provides access to ongoing and completed clinical trials for research enhancement.
This is a FREE public API with no registration required.

API Documentation: https://clinicaltrials.gov/data-api/api

Features:
- Search trials by condition/intervention
- Get trial status (recruiting, completed, etc.)
- Return structured trial information

Usage:
    >>> client = ClinicalTrialsClient()
    >>> trials = client.search("remimazolam sedation", limit=5)
    >>> for trial in trials:
    ...     print(f"{trial['nct_id']}: {trial['title']} ({trial['status']})")
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from pubmed_search.application.search.source_models import SourceSearchPage, coerce_optional_total
from pubmed_search.infrastructure.sources.base_client import (
    APIRequestError,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.shared.async_utils import (
    CircuitBreakerPolicy,
    RequestExecutionPolicy,
    RetryableOperationError,
    RetryPolicy,
    create_async_http_client,
    get_transport_kernel,
    parse_retry_after,
)
from pubmed_search.shared.markdown import escape_markdown_text, markdown_link

logger = logging.getLogger(__name__)

# Base URL for ClinicalTrials.gov API v2
BASE_URL = "https://clinicaltrials.gov/api/v2"
DEFAULT_TIMEOUT = 10.0
MAX_PAGE_SIZE = 50
# Whole studies carry their results tables, which can be megabytes.
ROW_FIELDS = (
    "NCTId,BriefTitle,OfficialTitle,OverallStatus,Phase,Condition,InterventionType,InterventionName,StartDate,"
    "EnrollmentCount,EnrollmentType,LeadSponsorName,DesignAllocation,HasResults,ReferencePMID,ReferenceType"
)
# "BACKGROUND" references are papers the protocol cites, not reports of the trial.
_TRIAL_REPORTS = frozenset({"RESULT", "DERIVED"})
_LISTED_PMIDS = 5


class ClinicalTrialsClient:
    """Client for ClinicalTrials.gov public API."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT):
        """
        Initialize client.

        Args:
            timeout: Request timeout in seconds
        """
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._transport_kernel = get_transport_kernel()

    def _build_execution_policy(self) -> RequestExecutionPolicy:
        return RequestExecutionPolicy(
            service_name="clinical-trials",
            timeout=self.timeout,
            retry=RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=10.0),
            circuit_breaker_policy=CircuitBreakerPolicy(
                name="clinical-trials",
                failure_threshold=5,
                recovery_timeout=30.0,
                half_open_max_calls=2,
            ),
        )

    async def _execute_request(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        async def do_request() -> httpx.Response:
            response = await self.client.get(f"{BASE_URL}{path}", params=params)
            if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                raise RetryableOperationError(
                    f"ClinicalTrials.gov returned HTTP {response.status_code}",
                    retry_after=parse_retry_after(response.headers.get("Retry-After")),
                    status_code=response.status_code,
                )
            return response

        return await self._transport_kernel.execute(do_request, policy=self._build_execution_policy())

    @property
    def client(self) -> httpx.AsyncClient:
        """Lazy-init HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = create_async_http_client(
                timeout=self.timeout,
                headers={"Accept": "application/json"},
            )
        client = self._client
        if client is None:
            raise RuntimeError("ClinicalTrials client initialization failed")
        return client

    async def search(self, query: str, limit: int = 5, status: list[str] | None = None) -> list[dict[str, Any]]:
        """The rows of :meth:`search_page`."""
        return (await self.search_page(query, limit=limit, status=status)).items

    async def search_page(
        self,
        query: str,
        limit: int = 5,
        status: list[str] | None = None,
    ) -> SourceSearchPage[dict[str, Any]]:
        """
        Search for clinical trials and count every match.

        Args:
            query: Search query (condition, intervention, etc.)
            limit: Maximum number of results (default 5)
            status: Filter by status (e.g., ["RECRUITING", "COMPLETED"])
                   Options: RECRUITING, NOT_YET_RECRUITING, ACTIVE_NOT_RECRUITING,
                           COMPLETED, TERMINATED, WITHDRAWN, SUSPENDED, UNKNOWN

        Returns:
            A page with the registry's total and trial dictionaries with keys:
            - nct_id: NCT identifier
            - title: Brief title
            - status: Overall status
            - phase: Trial phase(s)
            - conditions: List of conditions
            - interventions: List of interventions
            - start_date: Study start date
            - enrollment: Expected enrollment
            - allocation, has_results: as registered, when stated
            - linked_pmids: publications of the trial itself (not its background reading)
            - url: Link to ClinicalTrials.gov page
        """
        try:
            params: dict[str, Any] = {
                "query.term": query,
                "pageSize": min(limit, MAX_PAGE_SIZE),
                "countTotal": "true",
                # The API's own default order is not relevance. Relevance weighs title, condition and intervention most.
                "sort": "@relevance",
                "fields": ROW_FIELDS,
            }

            # Add status filter if specified
            if status:
                params["filter.overallStatus"] = ",".join(status)

            response = await self._execute_request("/studies", params=params)
            response.raise_for_status()

            data = response.json()
            if not isinstance(data, dict):
                raise_provider_schema_error("ClinicalTrials.gov")
            studies = data.get("studies")
            if not isinstance(studies, list) or any(not isinstance(study, dict) for study in studies):
                raise_provider_schema_error("ClinicalTrials.gov")

            total, warnings = coerce_optional_total(data.get("totalCount"))
            return SourceSearchPage(
                source="clinical_trials",
                items=[self._normalize_study(s) for s in studies],
                total=total,
                query=query,
                warnings=warnings,
            )

        except RetryableOperationError as exc:
            raise_sanitized_retryable_error("ClinicalTrials.gov", exc)
        except httpx.HTTPStatusError as exc:
            logger.warning("ClinicalTrials.gov HTTP error (status=%s)", exc.response.status_code)
            raise APIRequestError("ClinicalTrials.gov", status_code=exc.response.status_code) from None
        except httpx.RequestError as exc:
            logger.warning("ClinicalTrials.gov search failed (%s)", type(exc).__name__)
            raise APIRequestError("ClinicalTrials.gov") from None
        except APIRequestError:
            raise
        except Exception as exc:
            logger.warning("ClinicalTrials.gov search failed (%s)", type(exc).__name__)
            raise APIRequestError("ClinicalTrials.gov") from exc

    def _normalize_study(self, study: dict) -> dict[str, Any]:
        """Normalize API response to simplified format."""
        protocol = study.get("protocolSection")
        if not isinstance(protocol, dict):
            raise_provider_schema_error("ClinicalTrials.gov")
        id_module = protocol.get("identificationModule") or {}
        status_module = protocol.get("statusModule") or {}
        design_module = protocol.get("designModule") or {}
        conditions_module = protocol.get("conditionsModule") or {}
        arms_module = protocol.get("armsInterventionsModule") or {}

        nct_id = id_module.get("nctId", "")
        if not isinstance(nct_id, str) or not re.fullmatch(r"NCT[0-9]{8}", nct_id):
            raise_provider_schema_error("ClinicalTrials.gov")

        # Extract interventions
        interventions = []
        for interv in arms_module.get("interventions") or []:
            interventions.append(
                {
                    "type": interv.get("type", ""),
                    "name": interv.get("name", ""),
                }
            )

        # "NA" is the API's own "not applicable", for phases and for allocation.
        phases = [phase for phase in design_module.get("phases") or [] if phase != "NA"]
        phase_str = ", ".join(phases) if phases else "N/A"
        allocation = (design_module.get("designInfo") or {}).get("allocation") or ""

        # Extract enrollment
        enrollment_info = design_module.get("enrollmentInfo") or {}
        enrollment = enrollment_info.get("count")

        # Extract start date
        start_date_struct = status_module.get("startDateStruct") or {}
        start_date = start_date_struct.get("date", "")

        return {
            "nct_id": nct_id,
            "title": id_module.get("briefTitle", ""),
            "official_title": id_module.get("officialTitle", ""),
            "status": status_module.get("overallStatus", "UNKNOWN"),
            "phase": phase_str,
            "conditions": conditions_module.get("conditions", []),
            "interventions": interventions,
            "start_date": start_date,
            "enrollment": enrollment,
            "enrollment_type": enrollment_info.get("type"),
            "allocation": "" if allocation == "NA" else allocation,
            "has_results": study.get("hasResults") if isinstance(study.get("hasResults"), bool) else None,
            "linked_pmids": list(
                dict.fromkeys(
                    str(reference["pmid"])
                    for reference in (protocol.get("referencesModule") or {}).get("references") or []
                    if reference.get("type") in _TRIAL_REPORTS and str(reference.get("pmid") or "").isdigit()
                )
            ),
            "url": f"https://clinicaltrials.gov/study/{nct_id}",
            "sponsor": ((protocol.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name", ""),
        }

    async def get_study(self, nct_id: str) -> dict[str, Any] | None:
        """
        Get a specific study by NCT ID.

        Args:
            nct_id: NCT identifier (e.g., "NCT12345678")

        Returns:
            Study dictionary or None if not found
        """
        nct_id = nct_id.strip().upper()
        if not nct_id.startswith("NCT"):
            nct_id = f"NCT{nct_id}"
        if not re.fullmatch(r"NCT[0-9]{8}", nct_id):
            raise ValueError("NCT ID must contain exactly eight ASCII digits")
        try:
            response = await self._execute_request(f"/studies/{nct_id}")

            if response.status_code == 404:
                return None

            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise_provider_schema_error("ClinicalTrials.gov")
            normalized = self._normalize_study(data)
            if normalized["nct_id"] != nct_id:
                raise_provider_schema_error("ClinicalTrials.gov")
            return normalized

        except RetryableOperationError as exc:
            raise_sanitized_retryable_error("ClinicalTrials.gov", exc)
        except httpx.HTTPStatusError as exc:
            logger.warning("ClinicalTrials.gov study lookup failed (status=%s)", exc.response.status_code)
            raise APIRequestError("ClinicalTrials.gov", status_code=exc.response.status_code) from None
        except httpx.RequestError as exc:
            logger.warning("ClinicalTrials.gov study lookup failed (%s)", type(exc).__name__)
            raise APIRequestError("ClinicalTrials.gov") from None
        except APIRequestError:
            raise
        except Exception as exc:
            logger.warning("ClinicalTrials.gov study lookup failed (%s)", type(exc).__name__)
            raise APIRequestError("ClinicalTrials.gov") from exc

    async def close(self):
        """Close HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.close()


def _registered_facts(trial: dict[str, Any]) -> str:
    """Enrolment, allocation, results and publications, each only when the registry states it."""
    facts = []
    if trial.get("enrollment") is not None:
        label = {"ACTUAL": "Actual enrollment", "ESTIMATED": "Target enrollment"}.get(
            str(trial.get("enrollment_type") or ""), "Enrollment"
        )
        facts.append(f"{label}: {escape_markdown_text(trial['enrollment'])}")
    if trial.get("allocation"):
        facts.append(escape_markdown_text(str(trial["allocation"]).lower().replace("_", "-")))
    if trial.get("has_results") is not None:
        facts.append("results posted" if trial["has_results"] else "no results posted")
    if pmids := trial.get("linked_pmids"):
        more = f" and {len(pmids) - _LISTED_PMIDS} more" if len(pmids) > _LISTED_PMIDS else ""
        facts.append(f"PMID {', '.join(pmids[:_LISTED_PMIDS])}{more}")
    return " | ".join(facts)


def format_trials_section(trials: list[dict], max_display: int = 3) -> str:
    """
    Format clinical trials as markdown section.

    Args:
        trials: List of trial dictionaries
        max_display: Maximum trials to display inline

    Returns:
        Formatted markdown string
    """
    if not trials:
        return ""

    lines = ["\n---", "\n## 📋 Related Clinical Trials\n"]

    # Status emoji mapping
    status_emoji = {
        "RECRUITING": "🟢",
        "ACTIVE_NOT_RECRUITING": "🟡",
        "NOT_YET_RECRUITING": "🔵",
        "COMPLETED": "✅",
        "TERMINATED": "🔴",
        "WITHDRAWN": "⚫",
        "SUSPENDED": "🟠",
        "UNKNOWN": "⚪",
    }

    for i, trial in enumerate(trials[:max_display]):
        raw_status = str(trial.get("status") or "UNKNOWN")
        emoji = status_emoji.get(raw_status, "⚪")
        raw_phase = trial.get("phase")
        phase = escape_markdown_text(raw_phase) if raw_phase and raw_phase != "N/A" else ""
        phase_str = f" ({phase})" if phase else ""
        trial_link = markdown_link(trial.get("nct_id") or "Unknown trial", trial.get("url"))

        lines.append(f"**{i + 1}. {trial_link}**{phase_str} {emoji} {escape_markdown_text(raw_status)}")
        lines.append(f"   {escape_markdown_text(trial.get('title') or 'Untitled trial')}")

        if facts := _registered_facts(trial):
            lines.append(f"   *{facts}*")
        lines.append("")

    if len(trials) > max_display:
        remaining = len(trials) - max_display
        lines.append(f"*...and {remaining} more trials*")

    # Add search link
    lines.append("\n[→ Search all on ClinicalTrials.gov](https://clinicaltrials.gov/)")

    return "\n".join(lines)


def get_clinical_trials_client() -> ClinicalTrialsClient:
    """Get the ClinicalTrials client owned by the current source runtime."""
    from pubmed_search.infrastructure.sources.runtime import get_source_runtime

    return get_source_runtime().get_or_create_client(
        ("clinical_trials",),
        ClinicalTrialsClient,
    )


async def search_related_trials(query: str, limit: int = 5) -> SourceSearchPage[dict[str, Any]]:
    """The registry's most relevant trials for ``query``, with the count of all matches."""
    return await get_clinical_trials_client().search_page(query, limit=limit)
