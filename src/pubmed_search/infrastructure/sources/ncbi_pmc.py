"""NCBI PubMed Central adapter for structured fulltext and identifier lookup.

NCBI is the canonical host of PMC. This adapter is the official channel for
articles that are not among PMC's Open Access files, and for identifiers:

- ``efetch db=pmc`` returns the PMC JATS record (one article per request).
- ``esummary db=pubmed`` resolves a PMID to its PMCID and DOI; ``esearch``
  finds the PMID of a DOI first.

All calls carry the configured NCBI ``tool``/``email``/``api_key`` and draw
from the same process-wide ``ncbi-entrez`` rate budget as ``infrastructure.ncbi``, because
NCBI meters E-utilities per key/IP rather than per database or client.

Publishers may forbid XML redistribution of articles deposited in PMC. NCBI
then returns front matter only, with an explicit notice instead of a body.
The adapter reports that state as ``access_restricted`` and never presents the
remaining front matter or the notice itself as article body text.

E-utilities can answer HTTP 200 without answering the question: an
``<ERROR>`` envelope, an empty body, or an empty articleset. Only an
articleset whose entries are NCBI's per-ID ``<error>`` statements (for
example "The following PMCID is not available") means "no record"; anything
else is an invalid response, so a backend hiccup never reads as a completed,
empty check.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any

from defusedxml import ElementTree  # Security: prevent XML attacks

from pubmed_search.domain.value_objects.article_identifiers import (
    normalize_doi,
    normalize_pmcid,
    normalize_pmid,
    try_normalize_doi,
    try_normalize_pmcid,
)
from pubmed_search.infrastructure.ncbi.base import DEFAULT_ENTREZ_TOOL
from pubmed_search.infrastructure.sources.base_client import (
    _CONTINUE,
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.infrastructure.sources.ncbi_extended import NCBI_EUTILS_RATE_LIMIT, _require_summary_item
from pubmed_search.shared.async_utils import RetryableOperationError

from .contact import first_contact_email, get_source_contact_email
from .runtime import get_source_runtime

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PMC_ARTICLE_PAGE = "https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
DEFAULT_EMAIL = "pubmed-search-mcp@example.com"
#: Identical budget to build_ncbi_execution_policy().
SECONDS_BETWEEN_REQUESTS = 1.0 / 3.0
SECONDS_BETWEEN_REQUESTS_WITH_KEY = 1.0 / 10.0

_ARTICLE_ELEMENT_RE = re.compile(r"<(?:[A-Za-z_][\w.-]*:)?article[\s>/]")
_RESTRICTED_XML_RE = re.compile(
    r"does\s+not\s+allow\s+downloading\s+of\s+the\s+full\s+text",
    re.IGNORECASE,
)
_XML_PROLOG_RE = re.compile(r"<\?xml[^>]*\?>|<!DOCTYPE[^>]*>")


def contains_article(xml_content: str) -> bool:
    """Whether the answer has an article at all, and not only an error or nothing."""
    return _ARTICLE_ELEMENT_RE.search(xml_content) is not None


def parse_pmc_article(xml_content: str, *, source: str) -> dict[str, Any]:
    """Parse PMC JATS with the shared parser and flag publisher restrictions.

    The returned mapping has the shared JATS shape plus
    ``access_restricted``. When NCBI states that the publisher does not
    allow XML download, ``sections`` is emptied: whatever remains is front
    matter or the notice itself, not article body. Only the main article
    is consulted; a nested ``<sub-article>`` (decision letter, author
    reply) neither supplies body text nor hides the restriction.
    """
    parsed = parse_jats_article(xml_content, source=source, notice_pattern=_RESTRICTED_XML_RE)
    if not parsed.pop("notice_found", False):
        parsed["access_restricted"] = False
        return parsed
    body_sections = [
        section
        for section in parsed.get("sections", [])
        if _RESTRICTED_XML_RE.search(str(section.get("content") or "")) is None
        and str(section.get("content") or "").strip()
    ]
    restricted = not body_sections
    parsed["sections"] = body_sections
    parsed["access_restricted"] = restricted
    return parsed


def _local_name(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _states_missing_record(payload: str) -> bool:
    """Whether an article-free efetch answer is NCBI's explicit "not available" statement.

    That answer is a ``pmc-articleset`` whose every entry is a per-ID
    ``<error>`` element with text. An E-utilities ``<ERROR>`` envelope (the
    element name is case-sensitive), an empty body, an empty articleset or
    unparsable XML does not say whether the record exists.
    """
    try:
        root = ElementTree.fromstring(_XML_PROLOG_RE.sub("", payload))
    except (ElementTree.ParseError, ValueError):
        return False
    if _local_name(root.tag) != "pmc-articleset":
        return False
    entries = [child for child in root if isinstance(child.tag, str)]
    return bool(entries) and all(_local_name(entry.tag) == "error" and (entry.text or "").strip() for entry in entries)


# ``pmc-id: PMC13882910;embargo-date: 2027/09/30;``
_EMBARGO_RE = re.compile(r"embargo-date:\s*(\d{4})/(\d{1,2})/(\d{1,2})")


def _embargo_until(value: object) -> str:
    """The date from which PMC shows an article, or ``""`` when it does so already or names none."""
    match = _EMBARGO_RE.search(str(value or ""))
    if match is None:
        return ""
    try:
        until = date(*map(int, match.groups()))
    except ValueError:
        return ""
    return until.isoformat() if until > datetime.now(timezone.utc).date() else ""


class NCBIPMCClient(BaseAPIClient):
    """NCBI E-utilities client for PMC JATS records and PubMed ID resolution."""

    _service_name = "NCBI PMC"
    # A fallback must not multiply latency: one retry, then report the outage.
    _MAX_RETRIES = 1

    def __init__(
        self,
        email: str | None = None,
        api_key: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._email = email or DEFAULT_EMAIL
        self._api_key = api_key
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS_WITH_KEY if api_key else SECONDS_BETWEEN_REQUESTS,
            headers={
                "User-Agent": f"pubmed-search-mcp/1.0 (mailto:{self._email})",
                "Accept": "application/xml",
            },
        )
        self._rate_limiter_name = NCBI_EUTILS_RATE_LIMIT

    def _handle_expected_status(self, response: httpx.Response, url: str) -> Any:
        if response.status_code == 404:
            return None
        return _CONTINUE

    def _eutils_params(self, **params: str) -> dict[str, str]:
        """Attach NCBI's required client identification to one request."""
        identified = {**params, "tool": DEFAULT_ENTREZ_TOOL, "email": self._email}
        if self._api_key:
            identified["api_key"] = self._api_key
        return identified

    async def get_article_xml(self, pmcid: str) -> str | None:
        """Fetch the PMC JATS record for one PMCID.

        Returns:
            The raw ``pmc-articleset`` XML, or ``None`` when NCBI states that
            it holds no article for the identifier (HTTP 404 or a per-ID
            "not available" entry).

        Raises:
            ProviderSchemaError: HTTP 200 carried neither an article nor that
                statement (``<ERROR>`` envelope, empty body or articleset).
        """
        normalized = normalize_pmcid(pmcid)
        try:
            result = await self._make_request(
                f"{EUTILS_BASE}/efetch.fcgi",
                params=self._eutils_params(db="pmc", id=normalized[3:], retmode="xml"),
                expect_json=False,
            )
            if result is None:
                return None
            if not isinstance(result, str):
                raise_provider_schema_error(self._service_name)
            if contains_article(result):
                return result
            if _states_missing_record(result):
                return None
            logger.warning("NCBI PMC efetch answered without an article or a missing-record statement")
            raise_provider_schema_error(self._service_name)
        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("NCBI PMC fulltext lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from None

    def parse_article_xml(self, xml_content: str) -> dict[str, Any]:
        """:func:`parse_pmc_article` of this service."""
        return parse_pmc_article(xml_content, source=self._service_name)

    @staticmethod
    def article_page_url(pmcid: str) -> str:
        """Return the human-readable PMC landing page for one PMCID."""
        return PMC_ARTICLE_PAGE.format(pmcid=normalize_pmcid(pmcid))

    async def resolve_article_ids(self, pmid: str) -> dict[str, str] | None:
        """Resolve one PMID to its PMCID and DOI through ESummary.

        Returns:
            ``{"pmc_id": ..., "doi": ...}`` with only the identifiers NCBI
            declares, and ``embargo_until`` (``YYYY-MM-DD``) while PMC does not
            show the article yet, or ``None`` when PubMed has no record for the PMID.
        """
        normalized = normalize_pmid(pmid)
        try:
            payload = await self._make_request(
                f"{EUTILS_BASE}/esummary.fcgi",
                params=self._eutils_params(db="pubmed", id=normalized, retmode="json"),
                headers={"Accept": "application/json"},
            )
            if payload is None:
                return None
            row = _require_summary_item(payload, normalized)
            if row is None:
                return None
            raw_ids = row.get("articleids")
            if not isinstance(raw_ids, list):
                raise_provider_schema_error(self._service_name)
            identifiers: dict[str, str] = {}
            for entry in raw_ids:
                if not isinstance(entry, dict):
                    continue
                id_type, value = entry.get("idtype"), entry.get("value")
                if id_type == "pmc" and "pmc_id" not in identifiers:
                    pmcid = try_normalize_pmcid(value)
                    if pmcid:
                        identifiers["pmc_id"] = pmcid
                elif id_type == "pmcid" and (until := _embargo_until(value)):
                    identifiers["embargo_until"] = until
                elif id_type == "doi" and "doi" not in identifiers:
                    doi = try_normalize_doi(value)
                    if doi:
                        identifiers["doi"] = doi
            return identifiers
        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("NCBI PubMed identifier lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from None

    async def find_article_ids(self, doi: str) -> dict[str, str] | None:
        """The PMID and PMCID of the PubMed record with this DOI, or ``None`` when there is none."""
        wanted = normalize_doi(doi)
        try:
            payload = await self._make_request(
                f"{EUTILS_BASE}/esearch.fcgi",
                params=self._eutils_params(db="pubmed", term=f'"{wanted}"[AID]', retmax="5", retmode="json"),
                headers={"Accept": "application/json"},
            )
            found = payload.get("esearchresult") if isinstance(payload, dict) else None
            pmids = found.get("idlist") if isinstance(found, dict) else None
            if not isinstance(pmids, list):
                raise_provider_schema_error(self._service_name)
        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("NCBI PubMed DOI lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from None
        # An erratum or a duplicate record can list the DOI of another article.
        for pmid in pmids:
            identifiers = await self.resolve_article_ids(str(pmid))
            if identifiers and identifiers.get("doi") == wanted:
                return {**identifiers, "pmid": str(pmid)}
        return None


def get_ncbi_pmc_client(email: str | None = None, api_key: str | None = None) -> NCBIPMCClient:
    """Return the runtime-owned NCBI PMC client for the configured identity."""
    from pubmed_search.shared.settings import load_settings

    settings = load_settings()
    resolved_email = first_contact_email(email, get_source_contact_email(), settings.ncbi_email)
    resolved_api_key = api_key or settings.ncbi_api_key

    def _factory() -> NCBIPMCClient:
        return NCBIPMCClient(email=resolved_email, api_key=resolved_api_key)

    return get_source_runtime().get_or_create_client(("ncbi_pmc", resolved_email, resolved_api_key), _factory)


__all__ = ["EUTILS_BASE", "NCBIPMCClient", "get_ncbi_pmc_client"]
