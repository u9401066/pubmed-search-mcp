"""
Preprint Sources - arXiv, medRxiv, bioRxiv Integration

Provides search capabilities for preprint servers:
- arXiv: Physics, Math, CS, Q-Bio, Q-Fin, Stats, EE
- medRxiv: Medical preprints (searched through Europe PMC)
- bioRxiv: Biology preprints (searched through Europe PMC)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING, Any

import defusedxml.ElementTree as ET  # noqa: N817  # Security: prevent XML attacks

from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.infrastructure.sources.base_client import (
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.source_contracts import (
    SourceAdapterCall,
    SourceAdapterResult,
    format_source_adapter_error,
    gather_source_adapter_calls,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

# API endpoints
ARXIV_API_URL = "http://export.arxiv.org/api/query"
SECONDS_BETWEEN_REQUESTS = 3.0

# arXiv category prefixes relevant to medicine/biology
ARXIV_MEDICAL_CATEGORIES = [
    "q-bio",  # Quantitative Biology
    "stat",  # Statistics (often medical)
    "cs.AI",  # AI in medicine
    "cs.LG",  # Machine Learning
    "physics.med-ph",  # Medical Physics
]
PREPRINT_SOURCE_TIMEOUT_SECONDS = 20.0

# Europe PMC's publisher names for the two openRxiv servers.
_RXIV_PUBLISHERS = {"medrxiv": "medRxiv", "biorxiv": "bioRxiv"}

_ARXIV_TOKEN_RE = re.compile(r'"[^"]*"|[()]|[^\s()"]+')
_ARXIV_OPERATORS = frozenset({"AND", "OR", "NOT", "ANDNOT"})
# arXiv does not index these words, so requiring one of them matches nothing.
_ARXIV_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "if",
        "in",
        "into",
        "is",
        "it",
        "no",
        "not",
        "of",
        "on",
        "or",
        "such",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "will",
        "with",
    }
)


def _has_arxiv_word(text: str) -> bool:
    """Whether arXiv indexes any part of the text; it does not index "-", "&" or "and/or"."""
    return any(word not in _ARXIV_STOP_WORDS for word in re.findall(r"[^\W_]+", text.lower()))


def _compile_arxiv_group(parts: Iterator[str]) -> str:
    """Compile query parts up to the closing parenthesis or the end."""
    compiled = ""
    operator: str | None = None
    for part in parts:
        if part == ")":
            break
        if part in _ARXIV_OPERATORS:
            negated = part in {"NOT", "ANDNOT"}
            if negated and (not compiled or operator == "OR"):
                raise ValueError("arXiv can only exclude terms from the results of another term")
            operator = "ANDNOT" if negated else part
            continue
        if part == "(":
            group = _compile_arxiv_group(parts)
            clause = f"({group})" if group else ""
        elif not _has_arxiv_word(part):
            clause = ""
        elif part.startswith('"'):
            phrase = part.strip('" ')
            clause = f'all:"{phrase}"'
        else:
            clause = f"all:{part.strip(',;.?!')}"
        if clause:
            compiled = f"{compiled} {operator or 'AND'} {clause}" if compiled else clause
            operator = None
    return compiled


def compile_arxiv_query(query: str, categories: list[str] | None = None) -> str:
    """Compile the exact arXiv ``search_query`` parameter.

    arXiv joins the words of an unquoted query with OR. Every word therefore
    becomes its own ``all:`` clause, joined with AND unless the caller wrote
    an operator.

    Raises:
        ValueError: If the query has no searchable word or an exclusion that
            arXiv cannot express.
    """

    search_parts: list[str] = []
    if query:
        tokens = _ARXIV_TOKEN_RE.findall(query.replace(":", " "))
        depths = list(accumulate({"(": 1, ")": -1}.get(token, 0) for token in tokens))
        if depths and (min(depths) < 0 or depths[-1] != 0):
            tokens = [token for token in tokens if token not in {"(", ")"}]
        text = _compile_arxiv_group(iter(tokens))
        if not text:
            raise ValueError("arXiv search requires at least one searchable word")
        search_parts.append(f"({text})" if categories else text)
    if categories:
        cat_query = " OR ".join(f"cat:{category}*" for category in categories)
        search_parts.append(f"({cat_query})")
    return " AND ".join(search_parts) if search_parts else "all:*"


def compile_rxiv_query(
    query: str,
    source: str,
    *,
    min_year: int | None = None,
    max_year: int | None = None,
) -> str:
    """Compile the exact Europe PMC query for one openRxiv server."""

    return EuropePMCClient.compile_query(_rxiv_server_query(query, source), min_year=min_year, max_year=max_year)


def _rxiv_server_query(query: str, source: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("medRxiv/bioRxiv search requires a non-empty query")
    return f'({query}) AND SRC:PPR AND PUBLISHER:"{_RXIV_PUBLISHERS[source]}"'


@dataclass
class PreprintArticle:
    """Standardized preprint article representation."""

    id: str
    title: str
    abstract: str
    authors: list[str]
    published: str
    updated: str | None
    source: str  # "arxiv", "medrxiv", "biorxiv"
    categories: list[str]
    pdf_url: str | None
    doi: str | None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "title": self.title,
            "abstract": self.abstract,
            "authors": list(self.authors),
            "published": self.published,
            "updated": self.updated,
            "source": self.source,
            "categories": list(self.categories),
            "pdf_url": self.pdf_url,
            "doi": self.doi,
            "source_url": self._get_source_url(),
        }

    def _get_source_url(self) -> str:
        """Get URL to view article on source website."""
        if self.source == "arxiv":
            return f"https://arxiv.org/abs/{self.id}"
        if self.source == "medrxiv":
            return f"https://www.medrxiv.org/content/{self.doi}" if self.doi else ""
        if self.source == "biorxiv":
            return f"https://www.biorxiv.org/content/{self.doi}" if self.doi else ""
        return ""


class ArXivClient(BaseAPIClient):
    """Client for arXiv API."""

    _service_name = "preprints:arxiv"

    def __init__(self, timeout: float = 30.0):
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS,
            concurrency_limit=1,
            concurrency_name="source:preprints:arxiv",
            headers={
                "User-Agent": "pubmed-search-mcp/1.0",
                "Accept": "application/atom+xml",
            },
        )

    async def search(
        self,
        query: str,
        limit: int = 10,
        categories: list[str] | None = None,
        sort_by: str = "relevance",  # relevance, lastUpdatedDate, submittedDate
    ) -> list[PreprintArticle]:
        """
        Search arXiv for preprints.

        Args:
            query: Search query
            limit: Maximum results (max 100)
            categories: Filter by categories (e.g., ["q-bio", "cs.AI"])
            sort_by: Sort order

        Returns:
            List of PreprintArticle objects
        """
        try:
            full_query = compile_arxiv_query(query, categories)

            # Map sort parameter
            sort_map = {
                "relevance": "relevance",
                "date": "lastUpdatedDate",
                "submitted": "submittedDate",
                "lastUpdatedDate": "lastUpdatedDate",
                "submittedDate": "submittedDate",
            }
            sort_param = sort_map.get(sort_by, "relevance")

            params: dict[str, str | int] = {
                "search_query": full_query,
                "start": 0,
                "max_results": min(limit, 100),
                "sortBy": sort_param,
                "sortOrder": "descending",
            }

            logger.info("Executing arXiv search")

            response_text = await self._make_request(
                ARXIV_API_URL,
                params=params,
                expect_json=False,
            )
            if not isinstance(response_text, str):
                raise_provider_schema_error(self._service_name)

            return self._parse_atom_response(response_text)

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("arXiv search failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

    def _parse_atom_response(self, xml_text: str) -> list[PreprintArticle]:
        """Parse Atom XML response from arXiv."""
        articles = []

        try:
            # Define namespaces
            ns = {
                "atom": "http://www.w3.org/2005/Atom",
                "arxiv": "http://arxiv.org/schemas/atom",
            }

            root = ET.fromstring(xml_text)
            if root.tag != "{http://www.w3.org/2005/Atom}feed":
                raise_provider_schema_error(self._service_name)

            for entry in root.findall("atom:entry", ns):
                try:
                    # Extract ID (arxiv ID from URL)
                    id_elem = entry.find("atom:id", ns)
                    arxiv_id = ""
                    if id_elem is not None and id_elem.text:
                        # Extract ID from URL like http://arxiv.org/abs/1234.5678v1
                        match = re.fullmatch(r"https?://arxiv\.org/abs/(.+)", id_elem.text.strip())
                        if match:
                            arxiv_id = match.group(1)
                    if not arxiv_id:
                        raise_provider_schema_error(self._service_name)

                    # Extract title
                    title_elem = entry.find("atom:title", ns)
                    title = (
                        title_elem.text.strip().replace("\n", " ") if title_elem is not None and title_elem.text else ""
                    )

                    # Extract abstract
                    summary_elem = entry.find("atom:summary", ns)
                    abstract = (
                        summary_elem.text.strip().replace("\n", " ")
                        if summary_elem is not None and summary_elem.text
                        else ""
                    )

                    # Extract authors
                    authors = []
                    for author in entry.findall("atom:author", ns):
                        name_elem = author.find("atom:name", ns)
                        if name_elem is not None and name_elem.text:
                            authors.append(name_elem.text)

                    # Extract dates
                    published_elem = entry.find("atom:published", ns)
                    published = published_elem.text[:10] if published_elem is not None and published_elem.text else ""

                    updated_elem = entry.find("atom:updated", ns)
                    updated = updated_elem.text[:10] if updated_elem is not None and updated_elem.text else None

                    # Extract categories
                    categories = []
                    for cat in entry.findall("atom:category", ns):
                        term = cat.get("term")
                        if term:
                            categories.append(term)

                    # Extract PDF link
                    pdf_url = None
                    for link in entry.findall("atom:link", ns):
                        if link.get("title") == "pdf":
                            pdf_url = link.get("href")
                            break

                    # Extract DOI if available
                    doi = None
                    doi_elem = entry.find("arxiv:doi", ns)
                    if doi_elem is not None and doi_elem.text:
                        doi = doi_elem.text

                    articles.append(
                        PreprintArticle(
                            id=arxiv_id,
                            title=title,
                            abstract=abstract,
                            authors=authors,
                            published=published,
                            updated=updated,
                            source="arxiv",
                            categories=categories,
                            pdf_url=pdf_url,
                            doi=doi,
                        )
                    )

                except Exception as exc:
                    logger.warning("Error parsing arXiv entry (%s)", type(exc).__name__)
                    raise APIRequestError(self._service_name) from exc

        except APIRequestError:
            raise
        except Exception as exc:
            logger.warning("Error parsing arXiv XML (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc

        return articles

    async def get_by_id(self, arxiv_id: str) -> PreprintArticle | None:
        """Get article by arXiv ID."""
        try:
            params = {"id_list": arxiv_id}
            response_text = await self._make_request(
                ARXIV_API_URL,
                params=params,
                expect_json=False,
            )
            if not isinstance(response_text, str):
                raise_provider_schema_error(self._service_name)

            articles = self._parse_atom_response(response_text)
            return articles[0] if articles else None

        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("arXiv identifier lookup failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from exc


class MedBioRxivClient(EuropePMCClient):
    """medRxiv and bioRxiv search, run by Europe PMC.

    The servers' own API only lists preprints by date, 30 at a time, and has no
    keyword search. Europe PMC indexes both servers with their abstracts.
    """

    async def search_medrxiv(
        self,
        query: str,
        limit: int = 10,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> SourceSearchPage[PreprintArticle]:
        """
        Search medRxiv for medical preprints.

        Args:
            query: Search query (Europe PMC syntax, including Boolean operators)
            limit: Maximum results
            min_year: Earliest year of first posting
            max_year: Latest year of first posting
        """
        return await self._search_rxiv("medrxiv", query, limit, min_year, max_year)

    async def search_biorxiv(
        self,
        query: str,
        limit: int = 10,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> SourceSearchPage[PreprintArticle]:
        """Search bioRxiv for biology preprints."""
        return await self._search_rxiv("biorxiv", query, limit, min_year, max_year)

    async def _search_rxiv(
        self,
        source: str,
        query: str,
        limit: int,
        min_year: int | None,
        max_year: int | None,
    ) -> SourceSearchPage[PreprintArticle]:
        """Common search logic for medRxiv/bioRxiv."""
        result = await self.search(
            _rxiv_server_query(query, source),
            limit=limit,
            result_type="core",
            min_year=min_year,
            max_year=max_year,
        )
        publisher = _RXIV_PUBLISHERS[source]
        return SourceSearchPage(
            source=source,
            items=[
                PreprintArticle(
                    id=row["doi"] or row["_epmc_id"],
                    title=row["title"],
                    abstract=row["abstract"],
                    authors=row["authors"],
                    published="-".join(part for part in (row["year"], row["month"], row["day"]) if part),
                    updated=None,
                    source=source,
                    categories=[],
                    pdf_url=None,
                    doi=row["doi"] or None,
                )
                for row in result["results"]
                # The server name becomes the journal label, so it must match.
                if row["source"] == "PPR" and row["publisher"] == publisher
            ],
            total=result["hit_count"],
            query=compile_rxiv_query(query, source, min_year=min_year, max_year=max_year),
        )


class PreprintSearcher:
    """Unified preprint searcher for arXiv, medRxiv, bioRxiv."""

    def __init__(self):
        self.arxiv = ArXivClient()
        self.rxiv = MedBioRxivClient()

    async def search(
        self,
        query: str,
        sources: list[str] | None = None,
        limit: int = 10,
        categories: list[str] | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
    ) -> dict[str, Any]:
        """
        Search across preprint servers.

        Args:
            query: Search query
            sources: Which sources to search. Default: all.
                     Options: ["arxiv", "medrxiv", "biorxiv"]
            limit: Max results per source
            categories: arXiv category filter (e.g., ["q-bio", "cs.AI"])
            min_year: Earliest year of first posting (medRxiv and bioRxiv only)
            max_year: Latest year of first posting (medRxiv and bioRxiv only)

        Returns:
            Dictionary with results from each source. ``total_available`` holds
            the match count of each source that reports one.
        """
        if sources is None:
            sources = ["arxiv", "medrxiv", "biorxiv"]
        unknown_sources = set(sources) - {"arxiv", "medrxiv", "biorxiv"}
        if unknown_sources:
            raise ValueError("Unsupported preprint source")

        results = {
            "query": query,
            "sources_searched": sources,
            "articles": [],
            "by_source": {},
            "total_available": {},
            "errors": [],
        }  # type: dict[str, Any]

        calls: list[SourceAdapterCall[PreprintArticle]] = []

        if "arxiv" in sources:

            async def _search_arxiv() -> SourceAdapterResult[PreprintArticle]:
                articles = await self.arxiv.search(
                    query=query,
                    limit=limit,
                    categories=categories if categories is not None else ARXIV_MEDICAL_CATEGORIES,
                )
                return SourceAdapterResult(
                    source="arxiv",
                    operation="search",
                    items=articles,
                    total_count=len(articles),
                    status="ok" if articles else "empty",
                )

            calls.append(
                SourceAdapterCall(
                    source="arxiv",
                    operation="search",
                    execute=_search_arxiv,
                )
            )
        if "medrxiv" in sources:

            async def _search_medrxiv() -> SourceAdapterResult[PreprintArticle]:
                page = await self.rxiv.search_medrxiv(
                    query=query,
                    limit=limit,
                    min_year=min_year,
                    max_year=max_year,
                )
                return SourceAdapterResult(
                    source="medrxiv",
                    operation="search",
                    items=page.items,
                    total_count=len(page.items),
                    status="ok" if page.items else "empty",
                    metadata={"total_available": page.total},
                )

            calls.append(
                SourceAdapterCall(
                    source="medrxiv",
                    operation="search",
                    execute=_search_medrxiv,
                )
            )
        if "biorxiv" in sources:

            async def _search_biorxiv() -> SourceAdapterResult[PreprintArticle]:
                page = await self.rxiv.search_biorxiv(
                    query=query,
                    limit=limit,
                    min_year=min_year,
                    max_year=max_year,
                )
                return SourceAdapterResult(
                    source="biorxiv",
                    operation="search",
                    items=page.items,
                    total_count=len(page.items),
                    status="ok" if page.items else "empty",
                    metadata={"total_available": page.total},
                )

            calls.append(
                SourceAdapterCall(
                    source="biorxiv",
                    operation="search",
                    execute=_search_biorxiv,
                )
            )

        adapter_results = await gather_source_adapter_calls(
            calls,
            per_call_timeout=PREPRINT_SOURCE_TIMEOUT_SECONDS,
        )
        for adapter_result in adapter_results:
            if len(calls) == 1 and adapter_result.errors:
                error = adapter_result.errors[0]
                if error.retryable:
                    raise RetryableOperationError(
                        f"{adapter_result.source} request failed",
                        status_code=error.status_code,
                    ) from None
                raise APIRequestError(adapter_result.source) from None
            serialized = [article.to_dict() for article in adapter_result.items]
            results["by_source"][adapter_result.source] = serialized
            results["articles"].extend(serialized)
            total_available = adapter_result.metadata.get("total_available")
            if total_available is not None:
                results["total_available"][adapter_result.source] = total_available
            results["errors"].extend(format_source_adapter_error(error) for error in adapter_result.errors)

        results["total"] = len(results["articles"])

        return results

    async def get_arxiv_paper(self, arxiv_id: str) -> dict[str, Any] | None:
        """Get specific arXiv paper by ID."""
        article = await self.arxiv.get_by_id(arxiv_id)
        return article.to_dict() if article else None

    async def close(self) -> None:
        """Close both owned provider pools, including on failed searches."""
        try:
            await self.arxiv.close()
        finally:
            await self.rxiv.close()
