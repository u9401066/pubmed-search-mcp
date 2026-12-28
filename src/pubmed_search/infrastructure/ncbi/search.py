"""
Entrez Search Module - Core Search Functionality

Provides search and fetch operations using esearch and efetch.
"""

from __future__ import annotations

import asyncio
import logging
import re
from io import BytesIO
from typing import TYPE_CHECKING, Any, Literal, cast

from Bio import Entrez

from pubmed_search.application.records import citation_count, most_cited_first, read_metrics
from pubmed_search.application.search.pubmed_query import (
    pubmed_query,
    require_operators_read,
    reread_query,
)
from pubmed_search.application.search.source_models import SourceSearchPage
from pubmed_search.domain.services.article_mapper import plain_abstract_text
from pubmed_search.domain.services.publication_integrity import PUBMED_LINK_REFTYPES
from pubmed_search.domain.value_objects.pubmed_filters import PUBMED_SCOPE_FILTERS
from pubmed_search.infrastructure.provider_payload import has_provider_error_envelope
from pubmed_search.shared.article_identity import plain_title
from pubmed_search.shared.exceptions import PublicRequestError

from .base import (
    DEFAULT_ENTREZ_TOOL,
    NCBIProviderSchemaError,
    SearchStrategy,
    article_title,
    asked_again_when_refused,
    execute_entrez_operation,
    original_title,
    raise_ncbi_infrastructure_error,
    run_entrez_callable,
)
from .diagnostics import parse_esearch_diagnostics

if TYPE_CHECKING:
    from typing_extensions import Self

    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics
    from pubmed_search.infrastructure.cache.record_cache import PublicRecordCache

logger = logging.getLogger(__name__)

# When the number of requested IDs exceeds this threshold the main search flow
# automatically switches to History-Server-based efetch, which avoids URL-length
# limits and is more efficient for large result sets.
_HISTORY_BATCH_THRESHOLD = 200


MAX_RETRIES = 3
RETRY_DELAY = 2  # seconds
MAX_SEARCH_LIMIT = 10_000
#: Most relevant matches whose citation counts a citation-ranked search compares.
#: PubMed cannot sort by citations and its relevance order favours recent papers:
#: landmark studies of a large topic sit thousands of places down.
CITATION_POOL_LIMIT = 5_000
_CITATION_LOOKUP_BUDGET_SECONDS = 15.0
_CITATION_STRATEGIES = frozenset({SearchStrategy.MOST_CITED.value, SearchStrategy.IMPACT.value})
MIN_PUBLICATION_YEAR = 1000
MAX_PUBLICATION_YEAR = 2100


# ============================================================================
# PubMed Advanced Filters: one vocabulary, owned by the domain
# ============================================================================

AGE_GROUP_FILTERS = PUBMED_SCOPE_FILTERS["age_group"].clauses
SEX_FILTERS = PUBMED_SCOPE_FILTERS["sex"].clauses
SPECIES_FILTERS = PUBMED_SCOPE_FILTERS["species"].clauses
LANGUAGE_FILTERS = PUBMED_SCOPE_FILTERS["language"].clauses
CLINICAL_QUERY_FILTERS = PUBMED_SCOPE_FILTERS["clinical_query"].clauses


def scope_filter_clauses(
    *,
    age_group: str | None = None,
    sex: str | None = None,
    species: str | None = None,
    language: str | None = None,
    clinical_query: str | None = None,
) -> list[str]:
    """The PubMed clauses the search applies for these scope filters (unknown values are skipped)."""
    values = {
        "age_group": age_group,
        "sex": sex,
        "species": species,
        "language": language,
        "clinical_query": clinical_query,
    }
    return [
        scope.clauses[value]
        for key, scope in PUBMED_SCOPE_FILTERS.items()
        if (value := values[key]) is not None and value in scope.clauses
    ]


# MeSH Subheadings (abbreviations for /subheading syntax)
# Reference: https://www.nlm.nih.gov/mesh/subhierarchy.html
MESH_SUBHEADINGS = {
    "therapy": "/therapy",
    "diagnosis": "/diagnosis",
    "drug_therapy": "/drug therapy",
    "adverse_effects": "/adverse effects",
    "surgery": "/surgery",
    "prevention": "/prevention & control",
    "etiology": "/etiology",
    "epidemiology": "/epidemiology",
    "mortality": "/mortality",
    "complications": "/complications",
    "physiopathology": "/physiopathology",
    "metabolism": "/metabolism",
    "genetics": "/genetics",
    "pharmacology": "/pharmacology",
    "therapeutic_use": "/therapeutic use",
    "toxicity": "/toxicity",
    "administration": "/administration & dosage",
    "methods": "/methods",
    "instrumentation": "/instrumentation",
    "nursing": "/nursing",
    "rehabilitation": "/rehabilitation",
    "classification": "/classification",
}

_MONTHS = {
    name: f"{number:02}"
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}
# ``e250061``, ``eaaf9547``, ``3479``, ``bcr2016218959``, ``2024.12.11.628068``, ``arXiv:2303.03793v1``.
_ARTICLE_NUMBER_RE = re.compile(r"(?:arXiv:)?[A-Za-z]{0,5}\d[\w.-]{0,24}")
# PubMed also has some without hyphens, and older ones as an address.
_ORCID_RE = re.compile(r"\b(\d{4})-?(\d{4})-?(\d{4})-?(\d{3}[\dXx])\b")


class ESearchIdList(tuple[list[str], int, str, str]):  # noqa: SLOT001 - instance __dict__ carries diagnostics
    """``(id_list, total_count, webenv, query_key)`` plus PubMed's query diagnostics.

    A tuple subclass so existing four-way unpacking keeps working while the
    diagnostics from the same ESearch response travel with the IDs.
    """

    diagnostics: PubMedQueryDiagnostics

    def __new__(
        cls,
        id_list: list[str],
        total_count: int,
        webenv: str,
        query_key: str,
        *,
        diagnostics: PubMedQueryDiagnostics,
    ) -> Self:
        result = super().__new__(cls, (id_list, total_count, webenv, query_key))
        result.diagnostics = diagnostics
        return result

    def __getnewargs_ex__(self) -> tuple[tuple[list[str], int, str, str], dict[str, Any]]:
        """Let copy and pickle rebuild through ``__new__`` with the keyword-only diagnostics."""
        return (self[0], self[1], self[2], self[3]), {"diagnostics": self.diagnostics}


class SearchMixin:
    """
    Mixin providing core search functionality.

    Methods:
        search_page: Search PubMed with various filters and strategies
        fetch_details: Fetch complete article details by PMID
        filter_results: Filter results by sample size
    """

    async def search_page(
        self,
        query: str,
        limit: int = 5,
        min_year: int | None = None,
        max_year: int | None = None,
        article_type: str | None = None,
        strategy: str = "relevance",
        age_group: str | None = None,
        sex: str | None = None,
        species: str | None = None,
        language: str | None = None,
        clinical_query: str | None = None,
        detail_level: Literal["summary", "full"] = "full",
    ) -> SourceSearchPage[dict[str, Any]]:
        """
        Search PubMed and return one typed provider page.

        This is the sole PubMed search contract. Article rows never carry
        transport metadata, and a successful zero-result search is represented
        by ``items=[]`` rather than a metadata-only pseudo article. Invalid
        request values fail before any Entrez operation is attempted.

        Args:
            query: Search query string.
            limit: Maximum number of results to return.
            min_year: Inclusive minimum publication year.
            max_year: Inclusive maximum publication year.
            article_type: Type of article (e.g., "Review", "Clinical Trial").
            strategy: Search strategy ("recent", "most_cited", "relevance", "impact", "agent_decided").
                ``most_cited`` and ``impact`` return the most cited (iCite) of the
                ``CITATION_POOL_LIMIT`` most relevant matches;
                ``metadata["citation_pool"]`` states the pool.
            age_group: Age group filter. Options:
                       "newborn" (0-1mo), "infant" (1-23mo), "preschool" (2-5y),
                       "child" (6-12y), "adolescent" (13-18y), "young_adult" (19-24y),
                       "adult" (19+), "middle_aged" (45-64y), "aged" (65+), "aged_80" (80+)
            sex: Sex filter. Options: "male", "female"
            species: Species filter. Options: "humans", "animals"
            language: Language filter. Options: "english", "chinese", "japanese",
                      "german", "french", "spanish", "korean", etc.
            clinical_query: Clinical query filter. Options:
                           "therapy", "diagnosis", "prognosis", "etiology", "clinical_prediction"
                           These are validated PubMed clinical query strategies.
            detail_level: Controls how much data is fetched per article.
                          - "full" (default): EFetch for complete records including abstract,
                            MeSH terms, affiliations. Best quality, slower.
                          - "summary": ESummary for lightweight metadata (title, authors,
                            journal, year, DOI). Best for result lists where full abstracts
                            are not immediately needed.

        Returns:
            A ``SourceSearchPage`` containing article dictionaries plus count,
            executed-query, retrieval-mode, and materialization provenance.
            ``metadata["query_diagnostics"]`` carries PubMed's translation and
            WarningList/ErrorList (see ``PubMedQueryDiagnostics.to_dict``), and
            each reported issue is also added to ``warnings``.
        """
        full_query, sort_param = self._compile_search_request(
            query=query,
            limit=limit,
            min_year=min_year,
            max_year=max_year,
            article_type=article_type,
            strategy=strategy,
            age_group=age_group,
            sex=sex,
            species=species,
            language=language,
            clinical_query=clinical_query,
            detail_level=detail_level,
        )
        executed_query: str | None = None
        query_executed = False
        try:
            # Step 1: Search for IDs with retry (usehistory=y for large requests)
            executed_query = full_query
            query_executed = True
            by_citations = strategy in _CITATION_STRATEGIES
            pool_limit = max(limit, CITATION_POOL_LIMIT) if by_citations else limit
            search_ids = await self._search_ids(full_query, pool_limit, sort_param)
            diagnostics: PubMedQueryDiagnostics | None = getattr(search_ids, "diagnostics", None)
            while diagnostics is not None and (reread := reread_query(full_query, search_ids[1], diagnostics)):
                executed_query = full_query = reread
                search_ids = await self._search_ids(full_query, pool_limit, sort_param)
                earlier, diagnostics = diagnostics, getattr(search_ids, "diagnostics", None)
                diagnostics = diagnostics and diagnostics.with_unfound(earlier)
            id_list, total_count, webenv, query_key = search_ids
            if diagnostics is not None:
                require_operators_read(query, diagnostics.output_messages, diagnostics.query_translation or "")
            citation_pool: dict[str, Any] = {}
            if by_citations and id_list:
                counts = await read_metrics(
                    cast("Any", self), map(str, id_list), budget_seconds=_CITATION_LOOKUP_BUDGET_SECONDS
                )
                with_counts = sum(citation_count(row) is not None for row in counts.rows.values())
                citation_pool = {
                    "citation_pool": {
                        "matches": total_count,
                        "compared": len(id_list),
                        "with_counts": with_counts,
                        "lookup_failed": len(counts.failed),
                    }
                }
                id_list = most_cited_first(map(str, id_list), counts.rows)[:limit]
                webenv = query_key = ""  # The stored history is in relevance order.

            # Step 2: Fetch article records.
            # - "summary" mode: ESummary (fast, lightweight metadata only)
            # - "full" mode: EFetch via History Server when IDs are many, direct otherwise
            if detail_level == "summary":
                # quick_fetch_summary is defined in UtilsMixin; resolved via MRO.
                results = await cast("Any", self).quick_fetch_summary(id_list[:limit])
            elif webenv and query_key and len(id_list) >= _HISTORY_BATCH_THRESHOLD:
                # Auto History Server route: avoids large URL ID strings
                raw = await self._fetch_articles(id_list, webenv=webenv, query_key=query_key)
                results = self._parse_fetch_results(raw, expected_pmids=id_list)
            else:
                results = await self.fetch_details(id_list)

            final_results = results[:limit]
            self._validate_search_response(total_count, final_results)
            warnings = diagnostics.issue_messages(full_query) if diagnostics is not None else []
            returned = {str(row.get("pmid")) for row in final_results}
            if missing := [pmid for pmid in dict.fromkeys(map(str, id_list[:limit])) if pmid not in returned]:
                warnings.append(f"PubMed listed these PMIDs but returned no record for them: {', '.join(missing)}")
            diagnostics_metadata = {"query_diagnostics": diagnostics.to_dict()} if diagnostics is not None else {}
            return SourceSearchPage(
                source="pubmed",
                items=final_results,
                total=total_count,
                query=executed_query,
                mode=strategy,
                warnings=warnings,
                metadata={
                    "logical_query": query,
                    "physical_query": executed_query,
                    "query_executed": True,
                    "provider_sort": sort_param,
                    "date_contract": "publication_year",
                    "min_year": min_year,
                    "max_year": max_year,
                    "detail_level": detail_level,
                    "requested_limit": limit,
                    "materialized_count": len(final_results),
                    "bounded": total_count > len(final_results),
                    "continuation_supported": False,
                    **diagnostics_metadata,
                    **citation_pool,
                },
            )

        except PublicRequestError:
            raise
        except Exception as exc:
            raise_ncbi_infrastructure_error(
                "search",
                exc,
                execution_metadata={
                    "physical_query": executed_query if query_executed else None,
                    "query_executed": query_executed,
                },
            )

    @staticmethod
    def _compile_search_request(
        *,
        query: str,
        limit: int,
        min_year: int | None,
        max_year: int | None,
        article_type: str | None,
        strategy: str,
        age_group: str | None,
        sex: str | None,
        species: str | None,
        language: str | None,
        clinical_query: str | None,
        detail_level: str,
    ) -> tuple[str, str]:
        """Validate one canonical request and compile its PubMed query."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        query = pubmed_query(query)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_SEARCH_LIMIT:
            raise ValueError(f"limit must be an integer between 1 and {MAX_SEARCH_LIMIT}")
        for field_name, year in (("min_year", min_year), ("max_year", max_year)):
            if year is not None and (
                not isinstance(year, int)
                or isinstance(year, bool)
                or not MIN_PUBLICATION_YEAR <= year <= MAX_PUBLICATION_YEAR
            ):
                raise ValueError(
                    f"{field_name} must be an integer between {MIN_PUBLICATION_YEAR} and {MAX_PUBLICATION_YEAR}"
                )
        if min_year is not None and max_year is not None and min_year > max_year:
            raise ValueError("min_year must not exceed max_year")
        if article_type is not None and (
            not isinstance(article_type, str)
            or not article_type.strip()
            or any(char in article_type for char in '\r\n"[]')
        ):
            raise ValueError("article_type must be a non-empty string or None")

        allowed_strategies = frozenset(member.value for member in SearchStrategy)
        if not isinstance(strategy, str) or strategy not in allowed_strategies:
            raise ValueError(f"strategy must be one of: {', '.join(sorted(allowed_strategies))}")
        if detail_level not in {"summary", "full"}:
            raise ValueError("detail_level must be one of: full, summary")

        scope_values = {
            "age_group": age_group,
            "sex": sex,
            "species": species,
            "language": language,
            "clinical_query": clinical_query,
        }
        for field_name, scope in PUBMED_SCOPE_FILTERS.items():
            value = scope_values[field_name]
            if value is not None and (not isinstance(value, str) or value not in scope.clauses):
                raise ValueError(f"{field_name} must be one of: {', '.join(sorted(scope.clauses))}")

        sort_param = "pub_date" if strategy == SearchStrategy.RECENT.value else "relevance"
        has_filters = any(
            value is not None
            for value in (min_year, max_year, article_type, age_group, sex, species, language, clinical_query)
        )
        full_query = f"({query})" if has_filters else query
        if min_year is not None or max_year is not None:
            date_range = f"{min_year or MIN_PUBLICATION_YEAR}/01/01:{max_year or MAX_PUBLICATION_YEAR}/12/31[dp]"
            full_query += f" AND {date_range}"
        if article_type is not None:
            full_query += f' AND "{article_type}"[pt]'
        for clause in scope_filter_clauses(**scope_values):
            full_query += f" AND {clause}"
        return full_query, sort_param

    @staticmethod
    def _validate_search_response(total_count: object, articles: object) -> None:
        """Reject malformed provider values before constructing a typed page."""
        if not isinstance(articles, list):
            raise TypeError("NCBI returned an invalid article collection")
        if not isinstance(total_count, int) or isinstance(total_count, bool) or total_count < len(articles):
            raise TypeError("NCBI returned an invalid search total")
        if any(not isinstance(article, dict) or not str(article.get("pmid") or "").strip() for article in articles):
            raise TypeError("NCBI returned an invalid article collection")

    async def _search_ids(self, query: str, retmax: int, sort: str) -> ESearchIdList:
        """Search for PubMed IDs using History Server by default.

        Using ``usehistory="y"`` stores the result set on NCBI servers so that
        the subsequent efetch can reference it via WebEnv/QueryKey instead of
        sending a potentially very long ID list over the wire.

        Returns:
            ``(id_list, total_count, webenv, query_key)`` with the response's
            ``PubMedQueryDiagnostics`` on ``.diagnostics``.
        """
        api_key = getattr(self, "_api_key", None)
        email = getattr(self, "_email", None)
        tool = getattr(self, "_tool", DEFAULT_ENTREZ_TOOL)

        async def do_search() -> ESearchIdList:
            handle = await asyncio.to_thread(
                run_entrez_callable,
                Entrez,
                Entrez.esearch,
                db="pubmed",
                term=query,
                retmax=retmax,
                sort=sort,
                usehistory="y",
                email=email,
                api_key=api_key,
                tool=tool,
            )
            try:
                record: Any = await asyncio.to_thread(Entrez.read, handle)
            finally:
                handle.close()

            # WarningList/ErrorList/TranslationSet are returned to callers and
            # logged as counts only (the phrases may carry the user's query).
            diagnostics = parse_esearch_diagnostics(record)
            if diagnostics.translation_set:
                logger.debug("NCBI translated %s query term(s)", len(diagnostics.translation_set))

            total_count = int(record.get("Count", 0))
            webenv = record.get("WebEnv", "")
            query_key = record.get("QueryKey", "")
            return ESearchIdList(record["IdList"], total_count, webenv, query_key, diagnostics=diagnostics)

        return await execute_entrez_operation(
            do_search,
            api_key=api_key,
            service_name="ncbi-search:esearch",
            timeout=45.0,
            max_attempts=MAX_RETRIES,
            base_delay=float(RETRY_DELAY),
        )

    async def _fetch_articles(self, id_list: list[str], *, webenv: str = "", query_key: str = "") -> Any:
        """Fetch PubMed articles with retry on transient errors.

        When *webenv* and *query_key* are provided the efetch call references the
        stored History Server result set instead of sending the ID list in the
        URL, which avoids URL-length limits for large requests.
        """
        api_key = getattr(self, "_api_key", None)
        email = getattr(self, "_email", None)
        tool = getattr(self, "_tool", DEFAULT_ENTREZ_TOOL)
        efetch = asked_again_when_refused(Entrez.efetch)

        async def do_fetch() -> Any:
            kwargs: dict[str, Any] = {
                "db": "pubmed",
                "retmode": "xml",
                "email": email,
                "api_key": api_key,
                "tool": tool,
            }
            if webenv and query_key:
                # Prefer History Server reference to avoid long URL ID strings
                kwargs["webenv"] = webenv
                kwargs["query_key"] = query_key
                kwargs["retmax"] = len(id_list)
            else:
                kwargs["id"] = id_list
            handle = await asyncio.to_thread(
                run_entrez_callable,
                Entrez,
                efetch,
                **kwargs,
            )
            try:
                return await asyncio.to_thread(Entrez.read, handle)
            finally:
                handle.close()

        return await execute_entrez_operation(
            do_fetch,
            api_key=api_key,
            service_name="ncbi-search:efetch",
            timeout=60.0,
            max_attempts=MAX_RETRIES,
            base_delay=float(RETRY_DELAY),
        )

    #: Shared cache of public records (``infrastructure.cache.record_cache``),
    #: attached by the composition root; ``None`` reads PubMed every time.
    _record_cache: PublicRecordCache | None = None

    def use_record_cache(self, cache: PublicRecordCache | None) -> None:
        """Serve ``fetch_details`` through a shared, coalescing record cache."""
        self._record_cache = cache

    async def fetch_details(self, id_list: list[str], *, max_age_seconds: float | None = None) -> list[dict[str, Any]]:
        """
        Fetch complete details for a list of PMIDs.

        Args:
            id_list: List of PubMed IDs.
            max_age_seconds: Oldest cached record to accept; ``0`` reads PubMed
                (use it when retraction status matters). ``None`` uses the
                cache's TTL. Ignored without a record cache.

        Returns:
            List of dictionaries containing article details including:
            - pmid, title, authors, authors_full
            - journal, journal_abbrev, year, month, day
            - volume, issue, pages, doi, pmc_id
            - abstract, keywords, mesh_terms
        """
        if not id_list:
            return []
        if self._record_cache is not None:
            return await self._record_cache.get_many(
                id_list, self._fetch_details_upstream, max_age_seconds=max_age_seconds
            )
        return await self._fetch_details_upstream(list(id_list))

    async def _fetch_details_upstream(self, id_list: list[str]) -> list[dict[str, Any]]:
        try:
            papers = await self._fetch_articles(id_list)
            return self._parse_fetch_results(papers, expected_pmids=id_list)
        except NCBIProviderSchemaError:
            raise
        except Exception as exc:
            raise_ncbi_infrastructure_error("fetch_details", exc)

    async def _keep_records(self, payload: bytes, pmids: list[str]) -> None:
        """Keep the records of an EFetch reply that was read for their references, so that they are not read again."""
        if self._record_cache is None:
            return
        try:
            papers = await asyncio.to_thread(Entrez.read, BytesIO(payload))
            await self._record_cache.put(self._parse_fetch_results(papers, expected_pmids=pmids))
        except Exception as exc:  # the reply served its purpose, and the records are read when needed
            logger.warning("The records of a reference list were not kept (%s)", type(exc).__name__)

    def _parse_fetch_results(
        self,
        papers: Any,
        *,
        expected_pmids: list[str],
    ) -> list[dict[str, Any]]:
        """Parse one strict EFetch envelope while preserving explicit empty success."""
        if (
            not isinstance(papers, dict)
            or has_provider_error_envelope(papers)
            or "PubmedArticle" not in papers
            or not isinstance(papers["PubmedArticle"], list)
            or not isinstance(papers.get("PubmedBookArticle") or [], list)
        ):
            raise NCBIProviderSchemaError("fetch_details")

        try:
            results = [self._parse_pubmed_article(article) for article in papers["PubmedArticle"]]
            results += [self._parse_pubmed_book(book) for book in papers.get("PubmedBookArticle") or []]
        except Exception:
            raise NCBIProviderSchemaError("fetch_details") from None

        expected = set(expected_pmids)
        returned_pmids: list[str] = []
        for result in results:
            pmid = result.get("pmid")
            if (
                not isinstance(pmid, str)
                or not pmid.isascii()
                or not pmid.isdigit()
                or int(pmid) <= 0
                or pmid not in expected
            ):
                raise NCBIProviderSchemaError("fetch_details")
            returned_pmids.append(pmid)
        if len(returned_pmids) != len(set(returned_pmids)):
            raise NCBIProviderSchemaError("fetch_details")
        by_pmid = {row["pmid"]: row for row in results}
        return [by_pmid[pmid] for pmid in dict.fromkeys(expected_pmids) if pmid in by_pmid]

    def _parse_pubmed_article(self, article: dict) -> dict[str, Any]:
        """
        Parse a single PubMed article record into a structured dictionary.

        Args:
            article: Raw PubMed article data from Entrez.

        Returns:
            Structured article data dictionary.
        """
        if not isinstance(article, dict):
            raise TypeError("NCBI returned an invalid PubMed article")
        medline_citation = article["MedlineCitation"]
        if not isinstance(medline_citation, dict):
            raise TypeError("NCBI returned an invalid Medline citation")
        article_data = medline_citation["Article"]
        if not isinstance(article_data, dict):
            raise TypeError("NCBI returned invalid PubMed article metadata")
        pubmed_data = article.get("PubmedData", {})

        title = article_title(article_data)

        # Extract authors with full details
        authors, authors_full = self._extract_authors(article_data)

        # Extract abstract
        abstract_text, abstract_sections = self._extract_abstract(article_data)

        # Extract Journal info (includes ISSN)
        journal_info = self._extract_journal_info(article_data)
        if not journal_info["pages"] and (number := self._extract_article_number(article_data, pubmed_data)):
            journal_info["article_number"] = number

        epub_date = self._extract_epub_date(article_data)
        if getattr(article_data, "attributes", {}).get("PubModel") == "Electronic-eCollection" and (
            epub_date and epub_date[:4] != journal_info["year"]
        ):
            # PubMed cites such an article with the year it came out, not with that of its collection.
            journal_info["electronic_year"] = epub_date[:4]

        # Extract identifiers (DOI, PMC ID)
        doi, pmc_id = self._extract_identifiers(pubmed_data)

        # Extract PMID
        pmid = str(medline_citation.get("PMID", ""))

        # Extract keywords and MeSH terms
        keywords = self._extract_keywords(medline_citation)
        mesh_terms = self._extract_mesh_terms(medline_citation)

        # Extract language
        language = self._extract_language(article_data)

        # Extract publication types
        publication_types = self._extract_publication_types(article_data)

        # Retraction, erratum, expression-of-concern and update links
        comments_corrections = self._extract_comments_corrections(medline_citation)

        return {
            "pmid": pmid,
            "title": title,
            "authors": authors,
            "authors_full": authors_full,
            "orcids": self._extract_orcids(article_data),
            "abstract": abstract_text,
            "abstract_sections": abstract_sections,
            "keywords": keywords,
            "mesh_terms": mesh_terms,
            "mesh_full": self._extract_full_headings(medline_citation),
            "substances": self._extract_substances(medline_citation),
            "doi": doi,
            "pmc_id": pmc_id,
            "language": language,
            "languages": self._extract_languages(article_data),
            "publication_types": publication_types,
            "comments_corrections": comments_corrections,
            "accession_numbers": self._extract_accession_numbers(article_data),
            "databank_entries": self._extract_databank_entries(article_data),
            "grants": self._extract_grants(article_data),
            "epub_date": epub_date,
            **self._extract_entry_dates(pubmed_data),
            **({"original_title": original} if (original := original_title(article_data)) else {}),
            **(
                {"other_abstracts": others}
                if not abstract_text and (others := self._extract_other_abstracts(medline_citation))
                else {}
            ),
            **journal_info,
            **({} if self._lists_all_authors(article_data, journal_info["year"]) else {"authors_complete": False}),
        }

    def _parse_pubmed_book(self, record: dict) -> dict[str, Any]:
        """Parse a book chapter or whole book (GeneReviews, StatPearls) into the article row shape.

        The book title stands in for the journal. The date is the chapter's
        ``ContributionDate``: ``Book/PubDate`` is when the book started (1993
        for every GeneReviews chapter). ``book_accession`` marks these rows, and
        ``year_of_revision`` those whose year is a chapter's last revision.
        """
        if not isinstance(record, dict) or not isinstance(record["BookDocument"], dict):
            raise TypeError("NCBI returned an invalid PubMed book record")
        document = record["BookDocument"]
        book = document["Book"]
        # The registered mark is not part of the title: GeneReviews<sup>®</sup>.
        book_title = plain_title(str(book["BookTitle"]).replace("<sup>®</sup>", ""))
        # Books carry one author list per role; editors belong to the book, not the chapter.
        # A whole book lists its authors inside ``Book``, always with a role.
        record_authors = [
            author
            for author_list in document.get("AuthorList") or []
            if getattr(author_list, "attributes", {}).get("Type", "authors") == "authors"
            for author in author_list
        ] or [
            author
            for author_list in book.get("AuthorList") or []
            if getattr(author_list, "attributes", {}).get("Type") == "authors"
            for author in author_list
        ]
        authors, authors_full = self._extract_authors({"AuthorList": record_authors})
        doi, pmc_id = self._extract_identifiers(document)
        abstract_text, abstract_sections = self._extract_abstract(document)
        accession = next(
            (
                str(item)
                for item in document.get("ArticleIdList") or []
                if getattr(item, "attributes", {}).get("IdType") == "bookaccession"
            ),
            "",
        )
        published = document.get("ContributionDate") or book.get("PubDate") or {}
        journal_info = self._extract_journal_info(
            {
                "Journal": {"Title": book_title, "JournalIssue": {"PubDate": published}},
                "Pagination": document.get("Pagination") or {},
            }
        )
        return {
            "pmid": str(document.get("PMID", "")),
            "title": plain_title(document.get("ArticleTitle")) or book_title,
            "authors": authors,
            "authors_full": authors_full,
            "orcids": self._extract_orcids({"AuthorList": record_authors}),
            "abstract": abstract_text,
            "abstract_sections": abstract_sections,
            "keywords": self._extract_keywords(document),
            "mesh_terms": [],
            "mesh_full": [],
            "substances": [],
            "doi": doi,
            "pmc_id": pmc_id,
            "language": self._extract_language(document),
            "languages": self._extract_languages(document),
            "publication_types": [str(value) for value in document.get("PublicationType") or []],
            "comments_corrections": [],
            "accession_numbers": [],
            "databank_entries": [],
            "grants": self._extract_grants(document),
            "book_accession": accession,
            "year_of_revision": bool(document.get("ContributionDate") and document.get("ArticleTitle")),
            "publisher": str((book.get("Publisher") or {}).get("PublisherName", "")),
            "epub_date": "",
            **self._extract_entry_dates(record.get("PubmedBookData") or {}),
            **journal_info,
            # A book has no issue; the date of a chapter is its last revision or its contribution.
            "issue_date": "",
        }

    @staticmethod
    def _extract_entry_dates(pubmed_data: dict) -> dict[str, str]:
        """``crdt``, the day the record entered PubMed, and ``edat``, PubMed's entry date, as ``2020-12-10``.

        ``received`` and ``accepted`` are the days of the manuscript, which only a part of the publishers send.
        The history of the XML names the first two ``entrez`` and ``pubmed``. PubMed sets
        the second to the publication date of an article that was added late, and
        both of a book or chapter to the day of its last revision or publication.
        """
        days = {
            str(getattr(date, "attributes", {}).get("PubStatus")): date for date in pubmed_data.get("History") or []
        }
        return {
            key: "-".join(str(days[status].get(part) or "").zfill(2) for part in ("Year", "Month", "Day"))
            if status in days
            else ""
            for key, status in (
                ("crdt", "entrez"),
                ("edat", "pubmed"),
                ("received", "received"),
                ("accepted", "accepted"),
            )
        }

    @staticmethod
    def _extract_issue_date(pub_date: dict) -> str:
        """The date of the issue to the day or month PubMed gives: ``2020-09-10``, ``2022-02``.

        A season or a range stays as PubMed prints it: ``2011 Sep-Oct``, ``1998 Dec-1999 Jan``.
        """
        parts = [str(pub_date.get(key) or "") for key in ("Year", "Month", "Day")]
        if pub_date.get("MedlineDate") or pub_date.get("Season"):
            return str(pub_date.get("MedlineDate") or f"{parts[0]} {pub_date['Season']}").strip()
        parts[1] = _MONTHS.get(parts[1].casefold(), parts[1])
        return "-".join(part.zfill(2) for part in parts if part)

    @staticmethod
    def _extract_epub_date(article_data: dict) -> str:
        """Electronic publication date (``2020-12-10``) from ``ArticleDate``, or ``""``.

        The journal issue's date, which gives ``year``, can be a year later.
        """
        for date in article_data.get("ArticleDate") or []:
            parts = [str(date.get(key) or "") for key in ("Year", "Month", "Day")]
            if parts[0]:
                return "-".join(part.zfill(2) for part in parts if part)
        return ""

    @staticmethod
    def _lists_all_authors(article_data: dict, year: str) -> bool:
        """Whether the author list is whole; ``authors_complete`` is written only where it is not.

        MEDLINE kept 10 authors of an article from 1984 to 1995 and 25 from
        1996 to 1999, and marks only a part of the shortened lists.
        """
        authors = article_data.get("AuthorList") or []
        if getattr(authors, "attributes", {}).get("CompleteYN") == "N":
            return False
        limit = 10 if "1984" <= year <= "1995" else 25 if "1996" <= year <= "1999" else 0
        return len(authors) != limit or not limit

    def _extract_authors(self, article_data: dict) -> tuple:
        """Extract author information from article data."""
        authors = []
        authors_full = []

        if "AuthorList" in article_data:
            for author in article_data["AuthorList"]:
                if "LastName" in author:
                    last_name = author["LastName"]
                    fore_name = author.get("ForeName", "")
                    initials = author.get("Initials", "")

                    affiliations = self._extract_affiliations(author)
                    authors.append(f"{last_name} {fore_name}".strip())
                    author_entry = {
                        "last_name": last_name,
                        "fore_name": fore_name,
                        "initials": initials,
                    }
                    if affiliations:
                        author_entry["affiliations"] = affiliations
                    authors_full.append(author_entry)
                elif "CollectiveName" in author:
                    authors.append(author["CollectiveName"])
                    group = {"collective_name": author["CollectiveName"]}
                    if affiliations := self._extract_affiliations(author):
                        group["affiliations"] = affiliations
                    authors_full.append(group)

        return authors, authors_full

    @staticmethod
    def _extract_affiliations(author: dict) -> list[str]:
        return [item["Affiliation"] for item in author.get("AffiliationInfo") or () if "Affiliation" in item]

    @staticmethod
    def _extract_orcids(article_data: dict) -> list[str]:
        """The ORCID iD of each of the ``authors``, ``""`` for one without: ``0000-0002-1825-0097``."""
        found = []
        for author in article_data.get("AuthorList") or ():
            if "LastName" in author or "CollectiveName" in author:
                given = (
                    _ORCID_RE.search(str(item))
                    for item in author.get("Identifier") or ()
                    if getattr(item, "attributes", {}).get("Source") == "ORCID"
                )
                found.append(next(("-".join(match.groups()).upper() for match in given if match), ""))
        return found

    def _extract_abstract(self, article_data: dict) -> tuple[str, list[dict[str, Any]]]:
        """Return the abstract as plain text and where its structured sections lie.

        A labelled part reads ``RESULTS: ...``. Section offsets index the
        returned text and start after the label, so consumers can quote a
        section such as CONCLUSIONS without re-reading provider XML.
        Unlabelled abstracts yield no sections.
        """
        abstract = article_data.get("Abstract")
        parts = abstract.get("AbstractText") if isinstance(abstract, dict) else None
        text = ""
        sections: list[dict[str, Any]] = []
        for part in parts if isinstance(parts, list) else [parts or ""]:
            body = plain_abstract_text(str(part))
            if not body:
                continue
            raw_attributes = getattr(part, "attributes", None)
            attributes = raw_attributes if isinstance(raw_attributes, dict) else {}
            label = str(attributes.get("Label") or "").strip() or None
            category = str(attributes.get("NlmCategory") or "").strip() or None
            text += " " if text else ""
            # PubMed files text outside any section as UNLABELLED and does not show the label.
            if label and label != "UNLABELLED" and not body.casefold().startswith(f"{label.rstrip(':')}:".casefold()):
                text += f"{label} " if label.endswith((":", ".", "?")) else f"{label}: "
            if label or category:
                sections.append(
                    {"label": label, "nlm_category": category, "start": len(text), "end": len(text) + len(body)}
                )
            text += body
        return text, sections

    @staticmethod
    def _extract_other_abstracts(medline_citation: dict) -> list[str]:
        """Type and language of each ``OtherAbstract``, such as ``PIP (eng)``; a record can have one and no abstract."""
        found = []
        for other in medline_citation.get("OtherAbstract") or []:
            if any(plain_abstract_text(str(part)) for part in other.get("AbstractText") or []):
                attributes = getattr(other, "attributes", {})
                found.append(f"{attributes.get('Type') or 'no type'} ({attributes.get('Language') or 'no language'})")
        return list(dict.fromkeys(found))

    def _extract_journal_info(self, article_data: dict) -> dict[str, str]:
        """Extract journal information from article data."""
        journal_data = article_data.get("Journal", {})
        journal_issue = journal_data.get("JournalIssue", {})
        pub_date = journal_issue.get("PubDate", {})

        year = pub_date.get("Year", "")
        month = pub_date.get("Month", "")
        day = pub_date.get("Day", "")

        if not year and "MedlineDate" in pub_date:
            year_match = re.search(r"(\d{4})", pub_date["MedlineDate"])
            if year_match:
                year = year_match.group(1)

        pagination = article_data.get("Pagination", {})
        # Book chapters have only the first and last page, not the citation form.
        page_range = "-".join(str(pagination[key]) for key in ("StartPage", "EndPage") if pagination.get(key))

        # Extract ISSN (electronic preferred, then print)
        issn = ""
        if "ISSN" in journal_data:
            issn_data = journal_data["ISSN"]
            if isinstance(issn_data, str):
                issn = issn_data
            elif hasattr(issn_data, "__str__"):
                issn = str(issn_data)

        # Format publication date
        pub_date_str = ""
        if year:
            pub_date_str = year
            if month:
                pub_date_str = f"{year}/{month}"
                if day:
                    pub_date_str = f"{year}/{month}/{day}"

        return {
            "journal": journal_data.get("Title", "Unknown Journal"),
            "journal_abbrev": journal_data.get("ISOAbbreviation", ""),
            "issn": issn,
            "year": year,
            "month": month,
            "day": day,
            "pub_date": pub_date_str,
            "issue_date": self._extract_issue_date(pub_date),
            "volume": journal_issue.get("Volume", ""),
            "issue": journal_issue.get("Issue", ""),
            "pages": pagination.get("MedlinePgn") or page_range,
        }

    @staticmethod
    def _extract_article_number(article_data: dict, pubmed_data: dict) -> str:
        """The publisher's item number, which PubMed prints in place of pages: ``21(10):3479``.

        Before an article has its place, and in the form ``S0140-6736(10)62288-5``, it is only an identifier.
        """
        if pubmed_data.get("PublicationStatus") == "aheadofprint":
            return ""
        numbers = [
            str(location)
            for location in article_data.get("ELocationID") or []
            if getattr(location, "attributes", {}).get("EIdType") == "pii"
        ]
        return next((number for number in numbers if _ARTICLE_NUMBER_RE.fullmatch(number)), "")

    @staticmethod
    def _databank_numbers(article_data: dict) -> list[tuple[str, str]]:
        """Databank and number of each entry; one without any digit is a scrap of text: ``NCTID to re``."""
        return [
            (str(bank.get("DataBankName") or ""), str(number))
            for bank in article_data.get("DataBankList") or []
            for number in bank.get("AccessionNumberList") or []
            if any(map(str.isdigit, str(number)))
        ]

    @classmethod
    def _extract_accession_numbers(cls, article_data: dict) -> list[str]:
        """Trial registrations (``NCT01234567``) and other databank entries the article is indexed with."""
        return list(dict.fromkeys(number for _bank, number in cls._databank_numbers(article_data)))

    @classmethod
    def _extract_databank_entries(cls, article_data: dict) -> list[str]:
        """The same entries, each after the name of its databank: ``NTR 1880``, ``ISRCTN ISRCTN13787486``.

        Some registrations are entered as digits only.
        """
        return list(dict.fromkeys(f"{bank} {number}".strip() for bank, number in cls._databank_numbers(article_data)))

    @staticmethod
    def _extract_grants(article_data: dict) -> list[dict[str, str | None]]:
        """Each grant as PubMed prints it; ``None`` for a part it does not have."""
        parts = (("id", "GrantID"), ("acronym", "Acronym"), ("agency", "Agency"), ("country", "Country"))
        return [
            {key: str(grant.get(name) or "") or None for key, name in parts}
            for grant in article_data.get("GrantList") or []
        ]

    @staticmethod
    def _extract_languages(article_data: dict) -> list[str]:
        """Every language PubMed gives; empty when it gives none."""
        languages = article_data.get("Language") or []
        return [str(languages)] if isinstance(languages, str) else [str(item) for item in languages]

    def _extract_language(self, article_data: dict) -> str:
        """Extract article language from article data."""
        language = article_data.get("Language", [])
        if isinstance(language, list) and language:
            return language[0]
        if isinstance(language, str):
            return language
        return "eng"

    def _extract_publication_types(self, article_data: dict) -> list[str]:
        """Extract publication types from article data."""
        pub_types = []
        pub_type_list = article_data.get("PublicationTypeList", [])
        for pt in pub_type_list:
            if hasattr(pt, "__str__"):
                pub_types.append(str(pt))
        return pub_types

    def _extract_comments_corrections(self, medline_citation: dict) -> list[dict[str, str]]:
        """Extract the CommentsCorrections links that say what a record is about or what became of it.

        Retraction, partial retraction, expression of concern, erratum, update and
        republication links are kept, and what a comment is on; the comments an
        article received are not integrity notices and would only cost tokens.
        """
        links: list[dict[str, str]] = []
        for item in medline_citation.get("CommentsCorrectionsList", []) or []:
            raw_attributes = getattr(item, "attributes", None)
            attributes = raw_attributes if isinstance(raw_attributes, dict) else {}
            ref_type = str(attributes.get("RefType") or "").strip()
            if ref_type.casefold() not in PUBMED_LINK_REFTYPES:
                continue
            link = {"ref_type": ref_type}
            if isinstance(item, dict):
                if pmid := str(item.get("PMID") or "").strip():
                    link["pmid"] = pmid
                if ref_source := str(item.get("RefSource") or "").strip():
                    link["ref_source"] = ref_source
            links.append(link)
        return links

    def _extract_identifiers(self, pubmed_data: dict) -> tuple:
        """Extract DOI and PMC ID from article identifiers."""
        doi = ""
        pmc_id = ""

        article_ids = pubmed_data.get("ArticleIdList", [])
        for aid in article_ids:
            if hasattr(aid, "attributes"):
                if aid.attributes.get("IdType") == "doi":
                    doi = str(aid)
                elif aid.attributes.get("IdType") == "pmc":
                    pmc_id = str(aid)

        return doi, pmc_id

    def _extract_keywords(self, medline_citation: dict) -> list[str]:
        """Extract keywords from MedlineCitation."""
        keywords = []
        if "KeywordList" in medline_citation:
            for kw_list in medline_citation["KeywordList"]:
                keywords.extend([str(kw) for kw in kw_list])
        return keywords

    def _extract_mesh_terms(self, medline_citation: dict) -> list[str]:
        """Extract MeSH terms from MedlineCitation."""
        mesh_terms = []
        if "MeshHeadingList" in medline_citation:
            for mesh in medline_citation["MeshHeadingList"]:
                if "DescriptorName" in mesh:
                    mesh_terms.append(str(mesh["DescriptorName"]))
        return mesh_terms

    @staticmethod
    def _extract_full_headings(medline_citation: dict) -> list[str]:
        """Each heading with its subheadings, a major topic behind ``*``: ``Midwifery/economics/*methods``."""
        return [
            "/".join(
                f"{'*' if getattr(name, 'attributes', {}).get('MajorTopicYN') == 'Y' else ''}{name}"
                for name in (mesh["DescriptorName"], *(mesh.get("QualifierName") or ()))
            )
            for mesh in medline_citation.get("MeshHeadingList") or ()
            if "DescriptorName" in mesh
        ]

    @staticmethod
    def _extract_substances(medline_citation: dict) -> list[str]:
        """Each substance with its registry number and MeSH ID, then the supplementary concepts that are none.

        ``Oxaliplatin [04ZR38536J; D000077150]``, ``Antihypertensive Agents [D000959]``, ``Folfox protocol [C410216]``;
        PubMed gives ``0`` where there is no registry number.
        """
        named = [
            (chemical["NameOfSubstance"], str(chemical.get("RegistryNumber") or "0"))
            for chemical in medline_citation.get("ChemicalList") or ()
            if "NameOfSubstance" in chemical
        ] + [(name, "0") for name in medline_citation.get("SupplMeshList") or ()]
        found = []
        for name, number in named:
            numbers = [number if number != "0" else "", getattr(name, "attributes", {}).get("UI", "")]
            brackets = "; ".join(filter(None, numbers))
            found.append(f"{name} [{brackets}]" if brackets else str(name))
        return list(dict.fromkeys(found))

    def filter_results(self, results: list[dict[str, Any]], min_sample_size: int | None = None) -> list[dict[str, Any]]:
        """
        Filter results based on abstract content.

        Args:
            results: List of paper details.
            min_sample_size: Minimum number of participants mentioned.

        Returns:
            Filtered list of papers meeting the criteria.
        """
        if not min_sample_size:
            return results

        filtered = []
        patterns = [
            r"n\s*=\s*(\d+)",
            r"(\d+)\s*patients",
            r"(\d+)\s*participants",
            r"(\d+)\s*subjects",
        ]

        for paper in results:
            abstract = paper.get("abstract", "").lower()
            max_n = 0

            for p in patterns:
                matches = re.findall(p, abstract)
                for m in matches:
                    try:
                        val = int(m)
                        max_n = max(max_n, val)
                    except ValueError:
                        pass

            if max_n >= min_sample_size:
                filtered.append(paper)

        return filtered
