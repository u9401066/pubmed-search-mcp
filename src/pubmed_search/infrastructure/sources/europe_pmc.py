"""
Europe PMC Integration

Provides access to Europe PMC's RESTful API for literature search and full text retrieval.
This is an internal module - not exposed as separate MCP tools.

API Documentation: https://europepmc.org/RestfulWebService

Features:
- 33+ million publications from PubMed, Agricola, EPO, NICE, etc.
- 6.5 million open access full text articles
- Full text XML retrieval (unique feature!)
- Citations and references network
- Text-mined annotations (genes, diseases, chemicals) from the annotations API
- No API key required
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects import normalize_pmcid
from pubmed_search.infrastructure.sources.base_client import (
    _CONTINUE,
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.infrastructure.sources.europe_pmc_files import article_file_policy
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.shared.article_identity import plain_title
from pubmed_search.shared.async_utils import RetryableOperationError

if TYPE_CHECKING:
    import httpx

    from pubmed_search.shared.async_utils import RequestExecutionPolicy

logger = logging.getLogger(__name__)

# Europe PMC API endpoints
EPMC_API_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
SECONDS_BETWEEN_REQUESTS = 0.1
EPMC_SEARCH_URL = f"{EPMC_API_BASE}/search"
EPMC_ARTICLE_URL = f"{EPMC_API_BASE}/article"
EPMC_ANNOTATIONS_URL = "https://www.ebi.ac.uk/europepmc/annotations_api/annotationsByArticleIds"

# Europe PMC sends the JSON error body that ``is_fulltext_not_served`` reads only
# when JSON is acceptable; with XML alone the error body is empty.
EPMC_FULLTEXT_ACCEPT = "application/xml, application/json;q=0.5"

# Tool semantic types and their names in the annotations API. An unknown name is
# answered with an empty list, so nothing outside this table may be sent.
_ANNOTATION_TYPES = {
    "GENE_PROTEIN": "Gene_Proteins",
    "DISEASE": "Diseases",
    "CHEMICAL": "Chemicals",
    "ORGANISM": "Organisms",
    "GO_TERM": "Gene Ontology",
}
_SEMANTIC_TYPES_BY_ANNOTATION = {name: semantic_type for semantic_type, name in _ANNOTATION_TYPES.items()}

_ABSTRACT_HEADING_RE = re.compile(r"<(h4|title)>\s*(.*?)\s*:?\s*</\1>", re.IGNORECASE | re.DOTALL)
_ABSTRACT_BLOCK_RE = re.compile(r"</?(?:h4|title|p|br|sec)\s*/?>", re.IGNORECASE)
_ABSTRACT_JATS_INLINE_RE = re.compile(r"</?(?:bold|italic)>", re.IGNORECASE)

# Default email for contact
DEFAULT_EMAIL = "pubmed-search-mcp@example.com"


def is_fulltext_not_served(response: httpx.Response, url: str) -> bool:
    """Return whether Europe PMC answered that it has no full text for this article.

    ``fullTextXML`` answers 500, not 404, for an article outside the open-access
    subset, with a JSON body that names the path. A real application error on this
    path would look the same; callers then still try their next source. A gateway
    error has no such body and stays retryable.
    """
    if response.status_code != 500 or not url.endswith("/fullTextXML"):
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("status") == 500 and str(body.get("path") or "").endswith("/fullTextXML")


def _plain_abstract(value: object) -> str:
    """Return an abstract without markup, keeping section headings as ``Heading: text``."""
    text = plain_title(value)
    text = _ABSTRACT_HEADING_RE.sub(r" \2: ", text)
    text = _ABSTRACT_BLOCK_RE.sub(" ", text)
    text = _ABSTRACT_JATS_INLINE_RE.sub("", text)
    return " ".join(text.split())


class EuropePMCClient(BaseAPIClient):
    """
    Europe PMC API client.

    Usage:
        client = EuropePMCClient(email="your@email.com")
        results = client.search("CRISPR gene editing", limit=10)

        # Get full text XML (unique feature!)
        fulltext = client.get_fulltext_xml("PMC7096777")
    """

    _service_name = "Europe PMC"

    def __init__(self, email: str | None = None, timeout: float = 30.0):
        """
        Initialize client.

        Args:
            email: Contact email (for good citizenship)
            timeout: Request timeout in seconds
        """
        self._email = email or DEFAULT_EMAIL
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS,
            headers={
                "User-Agent": f"pubmed-search-mcp/1.0 (mailto:{self._email})",
                "Accept": "application/json",
            },
        )

    def _execution_policy_for(self, url: str) -> RequestExecutionPolicy:
        """Article files have a stricter limit than searches and records."""
        return article_file_policy(super()._execution_policy_for(url), url)

    def _handle_expected_status(self, response: httpx.Response, url: str) -> Any:
        """Treat only a real provider answer as an absent Europe PMC record or full text."""

        # The annotations API answers 200 with an empty list for an unknown
        # article, so a 404 there means that the endpoint itself is gone.
        if response.status_code == 404 and not url.startswith(EPMC_ANNOTATIONS_URL):
            return None
        if is_fulltext_not_served(response, url):
            return None
        return _CONTINUE

    @staticmethod
    def compile_query(
        query: str,
        *,
        min_year: int | None = None,
        max_year: int | None = None,
        open_access_only: bool = False,
        has_fulltext: bool = False,
    ) -> str:
        """Share the physical query between transport and provenance reporting."""
        filters = []
        if min_year is not None:
            filters.append(f"FIRST_PDATE:[{min_year}-01-01 TO *]")
        if max_year is not None:
            filters.append(f"FIRST_PDATE:[* TO {max_year}-12-31]")
        if open_access_only:
            filters.append("OPEN_ACCESS:y")
        if has_fulltext:
            filters.append("HAS_FT:y")
        return " AND ".join([f"({query})", *filters]) if filters else query

    async def search(
        self,
        query: str,
        limit: int = 10,
        result_type: str = "lite",
        min_year: int | None = None,
        max_year: int | None = None,
        open_access_only: bool = False,
        has_fulltext: bool = False,
        sort: str | None = None,
        cursor_mark: str = "*",
    ) -> dict[str, Any]:
        """
        Search Europe PMC publications.

        Args:
            query: Search query (supports Europe PMC search syntax)
            limit: Maximum results (max 1000 per request)
            result_type: "idlist", "lite" (default), or "core"
            min_year: Minimum publication year
            max_year: Maximum publication year
            open_access_only: Only return open access articles
            has_fulltext: Only return articles with full text
            sort: Sort order (e.g., "CITED desc", "P_PDATE_D desc")
            cursor_mark: Cursor for pagination (use nextCursorMark from response)

        Returns:
            Dict with results and pagination info
        """
        try:
            full_query = self.compile_query(
                query,
                min_year=min_year,
                max_year=max_year,
                open_access_only=open_access_only,
                has_fulltext=has_fulltext,
            )

            params = {
                "query": full_query,
                "resultType": result_type,
                "pageSize": str(min(limit, 1000)),
                "format": "json",
                "cursorMark": cursor_mark,
            }

            if sort:
                params["sort"] = sort

            url = f"{EPMC_SEARCH_URL}?{urllib.parse.urlencode(params)}"
            data = await self._make_request(url)

            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            raw_result_list = data.get("resultList")
            if not isinstance(raw_result_list, dict):
                raise_provider_schema_error(self._service_name)
            results = raw_result_list.get("result")
            if not isinstance(results, list) or any(not isinstance(result, dict) for result in results):
                raise_provider_schema_error(self._service_name)
            hit_count = data.get("hitCount")
            if isinstance(hit_count, bool) or not isinstance(hit_count, int) or hit_count < len(results):
                raise_provider_schema_error(self._service_name)

            return {
                "results": [self._normalize_article(r) for r in results],
                "hit_count": hit_count,
                "next_cursor": data.get("nextCursorMark"),
                "next_page_url": data.get("nextPageUrl"),
            }

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC search failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_article(
        self,
        source: str,
        article_id: str,
        result_type: str = "core",
    ) -> dict[str, Any] | None:
        """
        Get article details by source and ID.

        Args:
            source: Source database (e.g., "MED" for PubMed, "PMC" for PMC)
            article_id: Article identifier (PMID or PMCID)
            result_type: "lite" or "core" (with abstract, MeSH, etc.)

        Returns:
            Article dictionary or None
        """
        try:
            params = {
                "resultType": result_type,
                "format": "json",
            }

            url = f"{EPMC_ARTICLE_URL}/{urllib.parse.quote(source, safe='')}/{urllib.parse.quote(article_id, safe='')}?{urllib.parse.urlencode(params)}"
            data = await self._make_request(url)

            if data is None:
                return None
            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            result = data.get("result")
            if not isinstance(result, dict):
                raise_provider_schema_error(self._service_name)
            if not result:
                # An unknown record is a 200 with an empty result.
                return None
            return self._normalize_article(result)

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC article lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_fulltext_xml(self, pmcid: str) -> str | None:
        """
        Get full text XML for an Open Access article.

        This is the UNIQUE feature of Europe PMC - direct full text access!

        Args:
            pmcid: PMC ID (e.g., "PMC7096777" or just "7096777")

        Returns:
            Full text XML string or None
        """
        try:
            # Normalize PMCID
            pmcid = normalize_pmcid(pmcid)

            url = f"{EPMC_API_BASE}/{pmcid}/fullTextXML"
            result = await self._make_request(url, headers={"Accept": EPMC_FULLTEXT_ACCEPT}, expect_json=False)
            if result is None:
                return None
            if not isinstance(result, str):
                raise_provider_schema_error(self._service_name)
            return result

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC fulltext lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_references(
        self,
        source: str,
        article_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """
        Get references cited by an article.

        Args:
            source: Source database ("MED", "PMC", etc.)
            article_id: Article identifier
            limit: Maximum references to return

        Returns:
            List of reference dictionaries
        """
        try:
            params = {
                "format": "json",
                "pageSize": str(min(limit, 1000)),
            }

            url = f"{EPMC_API_BASE}/{urllib.parse.quote(source, safe='')}/{urllib.parse.quote(article_id, safe='')}/references?{urllib.parse.urlencode(params)}"
            data = await self._make_request(url)

            if data is None:
                return []
            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            reference_list = data.get("referenceList")
            if not isinstance(reference_list, dict):
                raise_provider_schema_error(self._service_name)
            refs = reference_list.get("reference")
            if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
                raise_provider_schema_error(self._service_name)
            return [self._normalize_reference(r) for r in refs]

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC reference lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_citations(
        self,
        source: str,
        article_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """
        Get articles that cite this article.

        Args:
            source: Source database ("MED", "PMC", etc.)
            article_id: Article identifier
            limit: Maximum citations to return

        Returns:
            List of citing article dictionaries
        """
        try:
            params = {
                "format": "json",
                "pageSize": str(min(limit, 1000)),
            }

            url = f"{EPMC_API_BASE}/{urllib.parse.quote(source, safe='')}/{urllib.parse.quote(article_id, safe='')}/citations?{urllib.parse.urlencode(params)}"
            data = await self._make_request(url)

            if data is None:
                return []
            if not isinstance(data, dict):
                raise_provider_schema_error(self._service_name)

            citation_list = data.get("citationList")
            if not isinstance(citation_list, dict):
                raise_provider_schema_error(self._service_name)
            citations = citation_list.get("citation")
            if not isinstance(citations, list) or any(not isinstance(citation, dict) for citation in citations):
                raise_provider_schema_error(self._service_name)
            return [self._normalize_article(c) for c in citations]

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC citation lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    async def get_text_mined_terms(
        self,
        source: str,
        article_id: str,
        semantic_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Get text-mined terms (genes, diseases, chemicals, etc.).

        Args:
            source: Source database
            article_id: Article identifier
            semantic_type: Filter by type ("GENE_PROTEIN", "DISEASE", "CHEMICAL", "ORGANISM", "GO_TERM")

        Returns:
            One dictionary per annotation: ``term`` is the text found in the
            article, ``tags`` the vocabulary entries that Europe PMC linked to it.
            A tag can name the wrong entity, so it never replaces the term.
        """
        if semantic_type is not None and semantic_type not in _ANNOTATION_TYPES:
            raise ValueError(f"Unsupported Europe PMC annotation type: {semantic_type}")
        try:
            params = {"articleIds": f"{source}:{article_id}", "format": "JSON"}
            if semantic_type:
                params["type"] = _ANNOTATION_TYPES[semantic_type]

            data: Any = await self._make_request(f"{EPMC_ANNOTATIONS_URL}?{urllib.parse.urlencode(params)}")

            if not isinstance(data, list) or any(not isinstance(article, dict) for article in data):
                raise_provider_schema_error(self._service_name)

            terms: list[dict[str, Any]] = []
            for article in data:
                annotations = article.get("annotations")
                if not isinstance(annotations, list) or any(not isinstance(item, dict) for item in annotations):
                    raise_provider_schema_error(self._service_name)
                terms.extend(self._normalize_annotation(annotation) for annotation in annotations)
            return terms

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC text-mining lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    @staticmethod
    def _normalize_annotation(annotation: dict[str, Any]) -> dict[str, Any]:
        """Normalize one text-mined annotation."""
        annotation_type = str(annotation.get("type") or "")
        tags = [
            {"name": tag.get("name") or "", "uri": tag.get("uri") or ""}
            for tag in annotation.get("tags") or []
            if isinstance(tag, dict)
        ]
        return {
            "term": annotation.get("exact") or next((tag["name"] for tag in tags if tag["name"]), ""),
            "semantic_type": _SEMANTIC_TYPES_BY_ANNOTATION.get(annotation_type, annotation_type),
            # "Abstract (http://purl.org/dc/terms/abstract)" -> "Abstract"
            "section": str(annotation.get("section") or "").split(" (http", 1)[0],
            "tags": tags,
        }

    def _normalize_article(self, article: dict[str, Any]) -> dict[str, Any]:
        """
        Normalize Europe PMC article to common format compatible with PubMed results.
        """
        # Extract IDs
        pmid = article.get("pmid") or (article.get("id", "") if article.get("source") == "MED" else "")
        pmcid = article.get("pmcid", "")
        doi = article.get("doi", "")

        # Extract authors
        author_string = article.get("authorString") or ""
        author_list = (article.get("authorList") or {}).get("author") or []

        authors = []
        authors_full = []
        for auth in author_list:
            full_name = auth.get("fullName", "")
            if full_name:
                authors.append(full_name)
                authors_full.append(
                    {
                        "fore_name": auth.get("firstName", ""),
                        "last_name": auth.get("lastName", ""),
                        "initials": auth.get("initials", ""),
                    }
                )
            elif collective_name := auth.get("collectiveName"):
                authors.append(collective_name)
                authors_full.append({"collective_name": collective_name})

        if not authors:
            # The string ends with a full stop: "Dolce V, Capobianco L."
            authors = [a.strip() for a in author_string.strip().removesuffix(".").split(",") if a.strip()]

        # Extract date. The first publication date is the online date, often in
        # an earlier year than the issue, so its month and day are used only
        # when they belong to the publication year.
        first_pub_date = article.get("firstPublicationDate") or ""
        year = str(article.get("pubYear") or first_pub_date[:4])
        same_year = first_pub_date[:4] == year
        month = first_pub_date[5:7] if same_year else ""
        day = first_pub_date[8:10] if same_year else ""

        # Extract journal info. Lite results carry the ISO abbreviation as
        # ``journalTitle``, citation rows as ``journalAbbreviation``.
        journal_info = article.get("journalInfo") or {}
        journal_names = journal_info.get("journal") or {}
        short_journal = article.get("journalTitle") or article.get("journalAbbreviation") or ""
        journal = journal_names.get("title") or short_journal
        journal_abbrev = journal_names.get("isoabbreviation") or short_journal

        pub_types = (article.get("pubTypeList") or {}).get("pubType") or []
        if isinstance(pub_types, list):
            pub_types = "; ".join(str(pub_type) for pub_type in pub_types)

        # Extract keywords and MeSH
        keywords = []
        keyword_list = (article.get("keywordList") or {}).get("keyword") or []
        if isinstance(keyword_list, list):
            keywords = keyword_list

        mesh_terms = []
        mesh_list = (article.get("meshHeadingList") or {}).get("meshHeading") or []
        for mesh in mesh_list:
            descriptor = mesh.get("descriptorName", "")
            if descriptor:
                mesh_terms.append(descriptor)

        # Open access info
        is_oa = article.get("isOpenAccess", "N") == "Y"
        has_fulltext = article.get("inEPMC", "N") == "Y" or article.get("inPMC", "N") == "Y"
        has_pdf = article.get("hasPDF", "N") == "Y"

        return {
            # Core fields - matching PubMed format
            "pmid": pmid,
            "title": plain_title(article.get("title")).strip(),
            "abstract": _plain_abstract(article.get("abstractText")),
            "year": year,
            "month": month,
            "day": day,
            "authors": authors,
            "authors_full": authors_full,
            "journal": journal,
            "journal_abbrev": journal_abbrev,
            "volume": article.get("journalVolume") or article.get("volume") or journal_info.get("volume") or "",
            "issue": article.get("issue") or journal_info.get("issue") or "",
            "pages": article.get("pageInfo", ""),
            "doi": doi,
            "pmc_id": pmcid,
            "keywords": keywords,
            "mesh_terms": mesh_terms,
            # Metrics
            "citation_count": article.get("citedByCount"),
            # Access
            "is_open_access": is_oa,
            "has_fulltext": has_fulltext,
            "has_pdf": has_pdf,
            # Europe PMC specific
            "source": article.get("source", ""),  # MED, PMC, etc.
            "pub_type": article.get("pubType") or pub_types or article.get("citationType") or "",
            # The preprint server for "PPR" records.
            "publisher": (article.get("bookOrReportDetails") or {}).get("publisher") or "",
            # Source marker
            "_source": "europe_pmc",
            "_epmc_id": article.get("id", ""),
        }

    def _normalize_reference(self, ref: dict[str, Any]) -> dict[str, Any]:
        """Normalize reference to common format."""
        return {
            "pmid": ref.get("id", "") if ref.get("source") == "MED" else "",
            "title": plain_title(ref.get("title")),
            "authors": ref.get("authorString", ""),
            "journal": ref.get("journalAbbreviation", ""),
            "year": ref.get("pubYear", ""),
            "volume": ref.get("volume", ""),
            "issue": ref.get("issue", ""),
            "pages": ref.get("pageInfo", ""),
            "doi": ref.get("doi", ""),
            "source": ref.get("source", ""),
            "match": ref.get("match", ""),  # Y/N if matched to Europe PMC record
        }

    def parse_fulltext_xml(self, xml_content: str) -> dict[str, Any]:
        """
        Parse JATS XML full text into structured sections.

        Args:
            xml_content: Full text XML string

        Returns:
            Dict with structured content (title, abstract, sections, references,
            figures, license)
        """
        return parse_jats_article(xml_content, source=self._service_name)

    async def get_similar_articles(
        self,
        pmid: str | None = None,
        pmcid: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Get similar articles from Europe PMC.

        Uses Europe PMC's SIMILAR query syntax which returns
        articles ranked by similarity to the seed article.

        Args:
            pmid: PubMed ID of seed article
            pmcid: PMC ID of seed article
            limit: Maximum similar articles

        Returns:
            Similar-query articles with order-derived ``rank_percentile`` metadata
        """
        if not pmid and not pmcid:
            raise ValueError("get_similar_articles requires pmid or pmcid")

        try:
            # Build SIMILAR query
            query = f"SIMILAR:{pmid}" if pmid else f"SIMILAR:PMC{pmcid.replace('PMC', '')}" if pmcid else ""

            result = await self.search(query=query, limit=limit)
            articles = result.get("results", [])

            # Preserve provider order without inventing a similarity metric.
            for i, article in enumerate(articles):
                article["rank_percentile"] = (len(articles) - i) / len(articles)
                article["rank_percentile_source"] = "europe_pmc_similar_query_order"

            return articles

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Europe PMC similar-article lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc
