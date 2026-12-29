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
from typing import TYPE_CHECKING, Any, NoReturn

import httpx

from pubmed_search.application.search.source_models import SourceSearchPage, coerce_optional_total
from pubmed_search.infrastructure.sources.base_client import (
    APIRequestError,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.shared.async_utils import (
    CircuitBreakerPolicy,
    RateLimitPolicy,
    RequestExecutionPolicy,
    RetryableOperationError,
    RetryPolicy,
    create_async_http_client,
    get_transport_kernel,
    parse_retry_after,
)
from pubmed_search.shared.exceptions import PublicRequestError
from pubmed_search.shared.markdown import escape_markdown_text, markdown_link

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pubmed_search.application.trials.registry import TrialQuery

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
#: Rows of a structured registry search. Kept apart from ``ROW_FIELDS``, whose rows go into unified_search replies.
REGISTERED_FIELDS = (
    f"{ROW_FIELDS},NCTIdAlias,OrgStudyId,Acronym,StudyType,CollaboratorName,StartDateType,PrimaryCompletionDate,PrimaryCompletionDateType,"
    "CompletionDate,CompletionDateType,ResultsFirstPostDate,ReferenceCitation,PrimaryOutcomeMeasure,"
    "PrimaryOutcomeTimeFrame,SecondaryOutcomeMeasure,SecondaryOutcomeTimeFrame,StudyFirstPostDate,"
    "StudyFirstSubmitDate,Keyword,SecondaryId,SecondaryIdType,DesignInterventionModel,DesignMasking,DesignWhoMasked,ArmGroupLabel,ArmGroupType,"
    "ArmGroupDescription,ArmGroupInterventionName,InterventionDescription,LocationCountry,PrimaryOutcomeDescription,"
    "SecondaryOutcomeDescription"
)
#: Markdown escapes in the descriptions and notes of the API, not in its titles, terms and time frames.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
#: The groups of the posted adverse events with their totals. The terms, half a megabyte for some, are ``AdverseEventsModule``.
_ADVERSE_GROUP_FIELDS = "NCTId,EventGroup,EventsTimeFrame,EventsDescription,EventsFrequencyThreshold"
#: The most the API allows. A page is about 6 MB and takes a second or two.
MAX_REGISTERED_PAGE = 1_000
#: The registry answers HTTP 429 without a Retry-After from about the 11th request within ten seconds, for every
#: client at the same address (measured 2026-12-24). Requests this far apart were all answered, also 35 in a row.
SECONDS_BETWEEN_REQUESTS = 1.2
_INTERACTIVE_RETRY = RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=10.0)
#: A set is worth waiting for: a refusal lasted less than ten seconds, and one lost page loses the whole set.
_SET_RETRY = RetryPolicy(max_attempts=4, base_delay=8.0, max_delay=30.0)
_SET_TIMEOUT = 30.0
_DATE_AREAS = {
    "start": "StartDate",
    "primary-completion": "PrimaryCompletionDate",
    "completion": "CompletionDate",
    "registered": "StudyFirstPostDate",
    "results": "ResultsFirstPostDate",
}


def _query_params(query: TrialQuery) -> dict[str, str]:
    """The registry's own search fields; every restriction applies."""
    params = {
        "query.cond": query.condition,
        "query.intr": query.intervention,
        "query.term": query.term,
        "query.spons": query.sponsor,
        "filter.overallStatus": ",".join(query.status),
    }
    clauses = [
        f"AREA[{area}]({' OR '.join(values)})"
        for area, values in (("DesignAllocation", query.allocation), ("Phase", query.phase))
        if values
    ]
    if query.results is not None:
        clauses.append(f"AREA[HasResults]{str(query.results).lower()}")
    area = _DATE_AREAS[query.date]
    if query.undated:
        clauses.append(f"AREA[{area}]MISSING")
    elif query.since or query.until:
        since = f"{query.since}-01-01" if query.since else "MIN"
        until = f"{query.until}-12-31" if query.until else "MAX"
        clauses.append(f"AREA[{area}]RANGE[{since},{until}]")
    params["filter.advanced"] = " AND ".join(clauses)
    return {name: value for name, value in params.items() if value}


def _refuse(response: httpx.Response) -> NoReturn:
    reason = " ".join(response.text.split())[:300]
    raise PublicRequestError(f"ClinicalTrials.gov could not read the search: {reason}")


def _titled(title: Any, text: Any) -> str:
    return ": ".join(str(part) for part in (title, text) if part)


def _with(text: Any, details: Any, separator: str = ", ") -> str | None:
    """*text* with a list of details in brackets, when the registry states any."""
    return f"{text} [{separator.join(details)}]" if text and details else text or None


def _shown(text: str | None) -> str | None:
    """A description or note as the registry's site shows it: the API escapes these as Markdown (``HbA1c \\<6.5%``)."""
    return _ESCAPED.sub(r"\1", text) if text else text


def _descriptions(items: list[dict[str, Any]], title: str) -> list[str]:
    return [_titled(item.get(title), _shown(item["description"])) for item in items if item.get("description")]


def _identified(study: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The number of a study and its protocol section."""
    protocol = study.get("protocolSection")
    identification = protocol.get("identificationModule") if isinstance(protocol, dict) else None
    nct = identification.get("nctId") if isinstance(identification, dict) else None
    if not isinstance(protocol, dict) or not isinstance(nct, str) or not re.fullmatch(r"NCT[0-9]{8}", nct):
        raise_provider_schema_error("ClinicalTrials.gov")
    return nct, protocol


def _posted_adverse_events(study: dict[str, Any]) -> dict[str, Any]:
    """The adverse events of one trial's posted results; a value the registry leaves out is ``None``, never 0."""
    nct, _protocol = _identified(study)
    posted = (study.get("resultsSection") or {}).get("adverseEventsModule") or {}
    return {
        "nct": nct,
        "time_frame": posted.get("timeFrame"),
        "reporting_description": _shown(posted.get("description")),
        "other_threshold": posted.get("frequencyThreshold"),
        "groups": [
            {
                "group": group["id"],
                "group_title": group.get("title"),
                "group_description": _shown(group.get("description")),
                **{
                    f"{kind}_{name}": group.get(f"{kind}{key}")
                    for kind in ("serious", "other", "deaths")
                    for name, key in (("affected", "NumAffected"), ("at_risk", "NumAtRisk"))
                },
            }
            for group in posted.get("eventGroups") or []
        ],
        "terms": [
            {
                "kind": kind,
                "organ_system": event.get("organSystem"),
                "term": event["term"],
                "notes": _shown(event.get("notes")),
                "vocabulary": event.get("sourceVocabulary"),
                "assessment": event.get("assessmentType"),
                "counts": {
                    item["groupId"]: {
                        "affected": item.get("numAffected"),
                        "at_risk": item.get("numAtRisk"),
                        "events": item.get("numEvents"),
                    }
                    for item in event.get("stats") or []
                },
            }
            for kind in ("serious", "other")
            for event in posted.get(f"{kind}Events") or []
        ],
    }


#: The sponsor's comments on an analysis, each with the name it is shown by.
_ANALYSIS_NOTES = (
    ("groups", "groupDescription"),
    ("test", "nonInferiorityComment"),
    ("p-value", "pValueComment"),
    ("method", "statisticalComment"),
    ("estimate", "estimateComment"),
    ("lower limit", "ciLowerLimitComment"),
    ("upper limit", "ciUpperLimitComment"),
    ("analysis", "otherAnalysisDescription"),
)


def _analyzed(denoms: list[dict[str, Any]], group: str) -> dict[str, Any]:
    """How many participants of *group* were analyzed, and how many of any other unit, such as eyes."""
    counts = {
        denom.get("units"): next((item.get("value") for item in denom["counts"] if item["groupId"] == group), None)
        for denom in denoms
    }
    units = [f"{count} {unit}" for unit, count in counts.items() if unit != "Participants" and count is not None]
    return {"participants": counts.get("Participants"), "units_analyzed": units}


def _measured_rows(outcome: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per class, category and group; a group without a value there has one that says so."""
    groups = [group["id"] for group in outcome.get("groups") or []]
    overall = outcome.get("denoms") or []
    # Where nothing was measured, the reason stands with the population.
    reason = _shown(outcome.get("populationDescription")) if not outcome.get("classes") else None
    rows = []
    for measured in outcome.get("classes") or [{}]:
        for category in measured.get("categories") or [{}]:
            measurements = {item["groupId"]: item for item in category.get("measurements") or []}
            for group in dict.fromkeys((*groups, *measurements)):
                found = measurements.get(group, {})
                rows.append(
                    {
                        "kind": "result" if found else "no_data",
                        "groups": [group],
                        "class": measured.get("title"),
                        "category": category.get("title"),
                        # The numbers of a class, when it has its own, take the place of those of the whole outcome.
                        **_analyzed(measured.get("denoms") or overall, group),
                        "outcome_participants": _analyzed(overall, group)["participants"],
                        "statistic": outcome.get("paramType"),
                        "unit": outcome.get("unitOfMeasure"),
                        "dispersion": outcome.get("dispersionType"),
                        "value": found.get("value"),
                        "spread": found.get("spread"),
                        "lower": found.get("lowerLimit"),
                        "upper": found.get("upperLimit"),
                        "notes": [note] if (note := _shown(found.get("comment")) or reason) else [],
                    }
                )
    return rows


def _analysis_row(analysis: dict[str, Any]) -> dict[str, Any]:
    level, sides = analysis.get("ciPctValue"), analysis.get("ciNumSides")
    limits = {"lower": analysis.get("ciLowerLimit"), "upper": analysis.get("ciUpperLimit")}
    interval = " ".join(filter(None, (level and f"{level}%", sides, "CI"))) if any(limits.values()) else None
    return {
        "kind": "analysis",
        "groups": analysis.get("groupIds") or [],
        "statistic": analysis.get("paramType"),
        "value": analysis.get("paramValue"),
        "spread": analysis.get("dispersionValue"),
        **limits,
        "dispersion": ", ".join(filter(None, (interval, analysis.get("dispersionType")))) or None,
        "ci_percent": level,
        "ci_sides": sides,
        "p_value": analysis.get("pValue"),
        "method": analysis.get("statisticalMethod"),
        "test": analysis.get("nonInferiorityType"),
        "tested_noninferiority": analysis.get("testedNonInferiority"),
        "notes": [f"{name}: {_shown(analysis[key])}" for name, key in _ANALYSIS_NOTES if analysis.get(key)],
    }


def _posted_outcomes(study: dict[str, Any]) -> dict[str, Any]:
    """The outcomes of one trial's posted results, numbered as on the registry's page, each with its rows.

    Nothing is computed; a value the registry leaves out is ``None``.
    """
    nct, _protocol = _identified(study)
    outcomes = []
    posted = (study.get("resultsSection") or {}).get("outcomeMeasuresModule") or {}
    for number, outcome in enumerate(posted.get("outcomeMeasures") or [], start=1):
        due = outcome.get("anticipatedPostingDate")
        if outcome.get("reportingStatus") == "NOT_POSTED":
            rows = [{"kind": "not_posted", "groups": [], "notes": [f"anticipated {due}"] if due else []}]
        else:
            rows = [*_measured_rows(outcome), *map(_analysis_row, outcome.get("analyses") or [])]
        titles = {group["id"]: group.get("title") for group in outcome.get("groups") or []}
        descriptions = {group["id"]: _shown(group.get("description")) for group in outcome.get("groups") or []}
        outcomes.append(
            {
                "outcome": number,
                "type": outcome.get("type"),
                "title": outcome.get("title"),
                "time_frame": outcome.get("timeFrame"),
                "description": _shown(outcome.get("description")),
                "population": _shown(outcome.get("populationDescription")),
                "denominator_unit": outcome.get("denomUnitsSelected"),
                "anticipated_posting": due,
                "rows": [
                    row
                    | {
                        "group_titles": [titles.get(group) for group in row["groups"]],
                        "group_descriptions": [text for group in row["groups"] if (text := descriptions.get(group))],
                    }
                    for row in rows
                ],
            }
        )
    return {"nct": nct, "outcomes": outcomes}


def _registered_study(study: dict[str, Any]) -> dict[str, Any]:
    """One registration in the registry's own words; what it does not state is ``None``.

    ``NA`` (not applicable) is a statement of the registry and stays apart from a missing value.
    """
    nct, protocol = _identified(study)

    def module(name: str) -> dict[str, Any]:
        return protocol.get(f"{name}Module") or {}

    status, design, sponsors = module("status"), module("design"), module("sponsorCollaborators")
    enrollment = design.get("enrollmentInfo") or {}
    info = design.get("designInfo") or {}
    masking = info.get("maskingInfo") or {}
    arms = module("armsInterventions").get("armGroups") or []
    interventions = module("armsInterventions").get("interventions") or []
    dates = {
        name: status.get(f"{key}DateStruct") or {}
        for name, key in (("start", "start"), ("primary_completion", "primaryCompletion"), ("completion", "completion"))
    }
    return {
        "nct": nct,
        "aliases": module("identification").get("nctIdAliases") or [],
        "org_study_id": (module("identification").get("orgStudyIdInfo") or {}).get("id"),
        "acronym": module("identification").get("acronym"),
        "title": module("identification").get("briefTitle"),
        "official_title": module("identification").get("officialTitle"),
        "status": status.get("overallStatus"),
        "study_type": design.get("studyType"),
        "allocation": info.get("allocation"),
        "intervention_model": info.get("interventionModel"),
        "masking": _with(masking.get("masking"), masking.get("whoMasked")),
        "phases": design.get("phases") or [],
        "enrollment": enrollment.get("count"),
        "enrollment_type": enrollment.get("type"),
        **{f"{name}_date": value.get("date") for name, value in dates.items()},
        **{f"{name}_date_type": value.get("type") for name, value in dates.items()},
        "has_results": study.get("hasResults") if isinstance(study.get("hasResults"), bool) else None,
        "results_date": (status.get("resultsFirstPostDateStruct") or {}).get("date"),
        "submitted_date": status.get("studyFirstSubmitDate"),
        "registered_date": (status.get("studyFirstPostDateStruct") or {}).get("date"),
        "secondary_ids": [
            _titled(item.get("type"), item["id"])
            for item in module("identification").get("secondaryIdInfos") or []
            if item.get("id")
        ],
        "countries": list(
            dict.fromkeys(
                item["country"] for item in module("contactsLocations").get("locations") or [] if item.get("country")
            )
        ),
        "conditions": module("conditions").get("conditions") or [],
        "keywords": module("conditions").get("keywords") or [],
        "interventions": [_titled(item.get("type"), item.get("name")) for item in interventions],
        "intervention_descriptions": _descriptions(interventions, "name"),
        "arms": [
            _with(_titled(item.get("type"), item.get("label")), item.get("interventionNames"), "; ") for item in arms
        ],
        "arm_descriptions": _descriptions(arms, "label"),
        "sponsor": (sponsors.get("leadSponsor") or {}).get("name"),
        "collaborators": [item["name"] for item in sponsors.get("collaborators") or [] if item.get("name")],
        **{
            f"{kind}_outcomes": [
                measure + (f" [{frame}]" if (frame := item.get("timeFrame")) else "")
                for item in module("outcomes").get(f"{kind}Outcomes") or []
                if (measure := item.get("measure"))
            ]
            for kind in ("primary", "secondary")
        },
        **{
            f"{kind}_outcome_descriptions": _descriptions(module("outcomes").get(f"{kind}Outcomes") or [], "measure")
            for kind in ("primary", "secondary")
        },
        "references": [
            {
                "pmid": pmid if (pmid := str(item.get("pmid") or "")).isdigit() else None,
                "type": item.get("type"),
                "citation": item.get("citation"),
            }
            for item in module("references").get("references") or []
        ],
    }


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

    def _build_execution_policy(self, *, whole_set: bool = False) -> RequestExecutionPolicy:
        """Every request keeps the registry's pace; one that is part of *whole_set* also waits longer for its answer."""
        return RequestExecutionPolicy(
            service_name="clinical-trials",
            timeout=max(self.timeout, _SET_TIMEOUT) if whole_set else self.timeout,
            retry=_SET_RETRY if whole_set else _INTERACTIVE_RETRY,
            rate_limit=RateLimitPolicy(name="clinical-trials", rate=1, per=SECONDS_BETWEEN_REQUESTS),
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
        whole_set: bool = False,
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

        return await self._transport_kernel.execute(
            do_request, policy=self._build_execution_policy(whole_set=whole_set)
        )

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

        return await self._studies_page(params, self._normalize_study, query=query)

    async def _studies_page(
        self,
        params: dict[str, Any],
        normalize: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        query: str | None = None,
        explain_refusal: bool = False,
        whole_set: bool = False,
    ) -> SourceSearchPage[dict[str, Any]]:
        """One page of ``/studies``; with *explain_refusal* the registry's reason for HTTP 400 reaches the caller."""
        try:
            response = await self._execute_request("/studies", params=params, whole_set=whole_set)
            if explain_refusal and response.status_code == 400:
                _refuse(response)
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
                items=[normalize(s) for s in studies],
                total=total,
                next_token=data.get("nextPageToken") or None,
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
        except (APIRequestError, PublicRequestError):
            raise
        except Exception as exc:
            logger.warning("ClinicalTrials.gov search failed (%s)", type(exc).__name__)
            raise APIRequestError("ClinicalTrials.gov") from exc

    async def registered_page(
        self, query: TrialQuery, *, size: int, token: str | None = None, count_only: bool = False
    ) -> SourceSearchPage[dict[str, Any]]:
        """One page of a structured registry search, most relevant first, with the registry's total.

        Raises:
            PublicRequestError: The registry cannot read a search expression; its reason is given.
        """
        params = {
            **_query_params(query),
            "pageSize": min(size, MAX_REGISTERED_PAGE),
            "countTotal": "true",
            "sort": "@relevance",
            "fields": "NCTId" if count_only else REGISTERED_FIELDS,
        }
        if token:
            params["pageToken"] = token
        return await self._studies_page(params, _registered_study, explain_refusal=True, whole_set=True)

    async def registered_studies(self, nct_ids: Sequence[str]) -> list[dict[str, Any]]:
        """The studies with these numbers, current or earlier ones, in the registry's order."""
        params = {"filter.ids": ",".join(nct_ids), "pageSize": len(nct_ids), "fields": REGISTERED_FIELDS}
        return (await self._studies_page(params, _registered_study, whole_set=True)).items

    async def adverse_events(self, nct_ids: Sequence[str], *, terms: bool) -> dict[str, dict[str, Any]]:
        """The posted adverse events of the trials with these current numbers, each with its groups.

        Args:
            nct_ids: Numbers the registry has.
            terms: Also read every term, which can be a thousand for one trial.
        """
        fields = "NCTId,AdverseEventsModule" if terms else _ADVERSE_GROUP_FIELDS
        return await self._posted(nct_ids, fields, _posted_adverse_events)

    async def outcomes(self, nct_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The posted outcomes of the trials with these current numbers."""
        return await self._posted(nct_ids, "NCTId,OutcomeMeasuresModule", _posted_outcomes)

    async def _posted(
        self, nct_ids: Sequence[str], fields: str, normalize: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        params = {"filter.ids": ",".join(nct_ids), "pageSize": len(nct_ids), "fields": fields}
        page = await self._studies_page(params, normalize, whole_set=True)
        found = {posted["nct"]: posted for posted in page.items}
        if not found.keys() >= {*nct_ids}:
            raise_provider_schema_error("ClinicalTrials.gov")
        return found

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
