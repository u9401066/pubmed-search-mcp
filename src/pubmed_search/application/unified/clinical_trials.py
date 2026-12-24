"""Typed provenance for the optional ClinicalTrials.gov unified-search adjunct."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pubmed_search.application.reference_verification.queries import PUBMED_STOPWORDS
from pubmed_search.application.search.query_dialect import neutralize_pubmed_query
from pubmed_search.application.search.query_validator import pubmed_field_tags
from pubmed_search.application.search.question_wording import drop_question_phrasing
from pubmed_search.shared.source_contracts import (
    SourceAdapterError,
    normalize_source_adapter_error,
)

ClinicalTrialsRetrievalStatus = Literal["not_requested", "pending", "complete", "empty", "timeout", "error"]
ClinicalTrialsFormatStatus = Literal["not_requested", "pending", "complete", "not_applicable", "error"]
ClinicalTrialsStatus = Literal["not_requested", "pending", "complete", "empty", "timeout", "error", "format_error"]

_BOOLEAN_OPERATOR_RE = re.compile(r"\b(?:AND|OR|NOT)\b")
# "HER2(+)" matches no trial and a lone "(OR)" is HTTP 400; neither pair is searchable text.
_SIGN_OR_OPERATOR_PAIR_RE = re.compile(r'\((?:AND|OR|NOT|(?:[^\w()"]|\([^\w()"]*\))*)\)')
# "respiratory failure (AHRF)": a separate bracketed token with two capitals, after other text.
_BRACKETED_ABBREVIATION_RE = re.compile(
    r"(?<=\S)\s+\((?=[^()\s]*[A-Z][^()\s]*[A-Z])[^()\s]+\)(?=[\s.,;:?!]|$)",
)
# A bracket pair without a space in it belongs to its word, as in "25(OH)D", and group 1 keeps it
# for the word count. The registry finds nothing for "NAD(P)H" but reads "NAD P H" as the same term.
_BRACKET_RE = re.compile(r'(\((?:[^()\s"]|\([^()\s"]+\))+\))|[()]')
_PHRASE_OR_WORD_RE = re.compile(r'"[^"]*[^"\s][^"]*"|[^\s"]+')
_PLAIN_QUERY_WORDS = 5
DEFAULT_TRIALS = 3
MAX_TRIALS = 50
_DEFAULT_REQUEST_LIMIT = 10
_NCT_ID_RE = re.compile(r"^NCT[0-9]{8}$")
_RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def clinical_trials_search_text(neutral_query: str) -> str:
    """Return the query text sent to ClinicalTrials.gov.

    Bracketed signs and lone bracketed operators are dropped. A query with an
    uppercase Boolean operator is not cut: a cut leaves an invalid expression
    or silently drops a required concept. Any other query is shortened to about
    five words, because the registry requires every word and a long one matches
    nothing. PubMed field tags, which the registry rejects, question and trial wording and
    stopwords are left out first, so the five words name the topic. The cut never splits a
    quoted phrase and leaves no lone bracket or quote behind, which the registry rejects.
    """
    query = neutral_query
    if pubmed_field_tags(query):
        query = neutralize_pubmed_query(query).boolean or query
    query = _SIGN_OR_OPERATOR_PAIR_RE.sub(" ", query)
    if _BOOLEAN_OPERATOR_RE.search(query):
        return query

    query = _BRACKETED_ABBREVIATION_RE.sub("", query)
    query = drop_question_phrasing(_BRACKET_RE.sub(lambda m: m[1] or " ", query))
    kept: list[str] = []
    word_count = 0
    for part in _PHRASE_OR_WORD_RE.findall(query):
        if word_count >= _PLAIN_QUERY_WORDS:
            break
        # A capital that is not the first word names something: "hepatitis A", "childhood ALL".
        if part.casefold() in PUBMED_STOPWORDS and not (kept and part.isupper()):
            continue
        kept.append(part)
        word_count += len(part.split())
    # A query of nothing but punctuation stays as it is: empty text matches every trial.
    return " ".join(re.sub(r"[()]", " ", " ".join(kept)).split()) or neutral_query


def clinical_trials_limit(requested: int) -> int:
    """Three related trials by default; a caller who asked for more records gets as many trials."""
    return DEFAULT_TRIALS if requested <= _DEFAULT_REQUEST_LIMIT else min(requested, MAX_TRIALS)


class ClinicalTrialsResponseError(TypeError):
    """Raised when the adjunct violates its normalized result-list contract."""


class ClinicalTrialsFormatError(RuntimeError):
    """Raised when a non-empty adjunct result cannot be rendered."""


@dataclass(slots=True)
class ClinicalTrialsCoverage:
    """Mutable execution-to-render handoff with sanitized adjunct provenance."""

    requested: bool = False
    attempted: bool = False
    retrieval_status: ClinicalTrialsRetrievalStatus = "not_requested"
    format_status: ClinicalTrialsFormatStatus = "not_requested"
    returned: int = 0
    # The text sent, which can be shorter than the caller's query, and how many records match it (None: unknown).
    registry_query: str | None = None
    registry_total: int | None = None
    error: SourceAdapterError | None = None
    error_type: str | None = None
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def requested_search(cls, *, markdown_output: bool) -> ClinicalTrialsCoverage:
        """Create the initial state for one explicitly requested adjunct."""
        return cls(
            requested=True,
            attempted=True,
            retrieval_status="pending",
            format_status="pending" if markdown_output else "not_applicable",
        )

    @property
    def status(self) -> ClinicalTrialsStatus:
        """Return the effective end-to-end adjunct state."""
        if not self.requested:
            return "not_requested"
        if self.format_status == "error":
            return "format_error"
        if self.retrieval_status == "pending" or (
            self.retrieval_status == "complete" and self.format_status == "pending"
        ):
            return "pending"
        return self.retrieval_status

    @property
    def complete(self) -> bool:
        """Whether retrieval and every applicable projection completed."""
        return self.retrieval_status in {"complete", "empty"} and self.format_status in {
            "complete",
            "not_applicable",
        }

    def record_retrieval(self, returned: int, *, registry_total: int | None = None) -> None:
        """Record a validated success, preserving a real zero-result outcome."""
        self.returned = returned
        self.registry_total = registry_total
        self.retrieval_status = "complete" if returned else "empty"
        if not returned:
            self.format_status = "not_applicable"

    def record_failure(
        self,
        error: Exception,
        *,
        status: Literal["timeout", "error"] = "error",
        operation: str = "adjunct_search",
    ) -> None:
        """Record a normalized retrieval failure without raw exception text."""
        self.retrieval_status = status
        self.format_status = "not_applicable"
        self.error = normalize_clinical_trials_error(error, operation=operation)
        self.error_type = type(error).__name__
        warning = "ClinicalTrials.gov adjunct timed out" if status == "timeout" else "ClinicalTrials.gov adjunct failed"
        if warning not in self.warnings:
            self.warnings.append(warning)

    def record_validation_failure(self, error: Exception) -> None:
        """Record a response-contract violation as a non-retryable failure."""
        self.retrieval_status = "error"
        self.format_status = "not_applicable"
        self.error = SourceAdapterError(
            source="clinical_trials",
            operation="adjunct_search",
            message="ClinicalTrials.gov returned an invalid response",
            kind="validation",
            retryable=False,
        )
        self.error_type = type(error).__name__
        if "ClinicalTrials.gov adjunct returned an invalid response" not in self.warnings:
            self.warnings.append("ClinicalTrials.gov adjunct returned an invalid response")

    def record_format_success(self) -> None:
        """Mark the requested Markdown projection as successfully rendered."""
        if self.retrieval_status == "complete":
            self.format_status = "complete"

    def record_format_failure(self, error: Exception) -> None:
        """Record a sanitized presentation failure while retaining result counts."""
        self.format_status = "error"
        self.error = SourceAdapterError(
            source="clinical_trials",
            operation="format_markdown",
            message="ClinicalTrials.gov results could not be rendered",
            kind="unexpected",
            retryable=False,
        )
        self.error_type = type(error).__name__
        if "ClinicalTrials.gov results could not be rendered" not in self.warnings:
            self.warnings.append("ClinicalTrials.gov results could not be rendered")

    def to_dict(self) -> dict[str, Any]:
        """Return the versioned, JSON-safe coverage contract."""
        error_payload: dict[str, Any] | None = None
        if self.error is not None:
            error_payload = {
                "source": self.error.source,
                "operation": self.error.operation,
                "message": self.error.message,
                "kind": self.error.kind,
                "retryable": self.error.retryable,
                "status_code": self.error.status_code,
                "exception_type": self.error_type,
            }
        return {
            "schema_version": "clinical-trials-adjunct/v1",
            "source": "clinical_trials",
            "requested": self.requested,
            "attempted": self.attempted,
            "status": self.status,
            "retrieval_status": self.retrieval_status,
            "format_status": self.format_status,
            "returned": self.returned,
            "registry_query": self.registry_query,
            "registry_total": self.registry_total,
            "complete": self.complete,
            "warnings": list(self.warnings),
            "error": error_payload,
        }


def normalize_clinical_trials_error(error: Exception, *, operation: str) -> SourceAdapterError:
    """Normalize adjunct errors, including sanitized provider wrapper errors."""
    normalized = normalize_source_adapter_error("clinical_trials", operation, error)
    if normalized.kind != "unexpected":
        return normalized

    raw_status_code = getattr(error, "status_code", None)
    status_code = (
        raw_status_code
        if isinstance(raw_status_code, int) and not isinstance(raw_status_code, bool) and 100 <= raw_status_code <= 599
        else None
    )
    if status_code is not None:
        return SourceAdapterError(
            source="clinical_trials",
            operation=operation,
            message=f"Upstream returned HTTP {status_code}",
            kind="http",
            retryable=status_code in _RETRYABLE_HTTP_STATUSES,
            status_code=status_code,
        )
    if bool(getattr(error, "retryable", False)):
        return SourceAdapterError(
            source="clinical_trials",
            operation=operation,
            message="Upstream request failed",
            kind="retryable",
            retryable=True,
        )
    return normalized


def clinical_trials_error_payload(coverage: ClinicalTrialsCoverage) -> dict[str, Any] | None:
    """Project the current sanitized error into unified source-errors format."""
    error = coverage.error
    if error is None:
        return None
    payload: dict[str, Any] = {
        "source": error.source,
        "operation": error.operation,
        "message": error.message,
        "kind": error.kind,
        "retryable": error.retryable,
        "status": "timeout" if error.kind == "timeout" else "error",
        "exception_type": coverage.error_type,
    }
    if error.status_code is not None:
        payload["status_code"] = error.status_code
    return payload


def validate_clinical_trials_rows(raw_rows: Any, *, limit: int) -> list[dict[str, Any]]:
    """Validate the normalized ClinicalTrials.gov row contract fail-closed."""
    if not isinstance(raw_rows, list) or len(raw_rows) > limit:
        raise ClinicalTrialsResponseError

    rows: list[dict[str, Any]] = []
    scalar_fields = ("title", "official_title", "status", "phase", "start_date", "url", "sponsor", "allocation")
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            raise ClinicalTrialsResponseError
        nct_id = raw_row.get("nct_id")
        if not isinstance(nct_id, str) or not _NCT_ID_RE.fullmatch(nct_id):
            raise ClinicalTrialsResponseError
        if any(field in raw_row and not isinstance(raw_row[field], str) for field in scalar_fields):
            raise ClinicalTrialsResponseError
        conditions = raw_row.get("conditions", [])
        if not isinstance(conditions, list) or any(not isinstance(condition, str) for condition in conditions):
            raise ClinicalTrialsResponseError
        interventions = raw_row.get("interventions", [])
        if not isinstance(interventions, list) or any(
            not isinstance(intervention, dict)
            or any(field in intervention and not isinstance(intervention[field], str) for field in ("type", "name"))
            for intervention in interventions
        ):
            raise ClinicalTrialsResponseError
        enrollment = raw_row.get("enrollment")
        if enrollment is not None and (
            not isinstance(enrollment, int) or isinstance(enrollment, bool) or enrollment < 0
        ):
            raise ClinicalTrialsResponseError

        linked = raw_row.get("linked_pmids", [])
        if not isinstance(linked, list) or any(not isinstance(pmid, str) or not pmid.isdigit() for pmid in linked):
            raise ClinicalTrialsResponseError

        row = dict(raw_row)
        row["url"] = f"https://clinicaltrials.gov/study/{nct_id}"
        rows.append(row)
    return rows


__all__ = [
    "ClinicalTrialsCoverage",
    "ClinicalTrialsFormatError",
    "ClinicalTrialsResponseError",
    "clinical_trials_limit",
    "clinical_trials_search_text",
    "clinical_trials_error_payload",
    "normalize_clinical_trials_error",
    "validate_clinical_trials_rows",
]
