"""
Entrez Utils Module - Utility Functions

Provides various utility functions for Entrez operations including:
- Quick summary fetch
- Spell checking
- Database info
- MeSH validation
- Citation matching
"""

from __future__ import annotations

import asyncio
from typing import Any

from Bio import Entrez

from pubmed_search.domain.value_objects.article_identifiers import try_normalize_pmid

from .base import (
    DEFAULT_ENTREZ_TOOL,
    NCBIProviderSchemaError,
    execute_entrez_operation,
    raise_ncbi_infrastructure_error,
    run_entrez_callable,
)

#: Citations sent to ECitMatch in one request.
_CITATION_BATCH = 100


def _citation_line(journal: str, year: str, volume: str, first_page: str, author: str, *, key: str = "") -> str:
    """One citation as ECitMatch reads it.

    Raises:
        ValueError: A field holds a character that separates fields or citations.
    """
    fields = (journal, year, volume, first_page, author)
    if any(char in value for value in fields for char in "|\r\n\t"):
        raise ValueError("Citation fields cannot contain record delimiters")
    return "|".join((*fields, key, ""))


class UtilsMixin:
    """
    Mixin providing utility functions for Entrez operations.

    Methods:
        quick_fetch_summary: Fast metadata fetch using ESummary
        spell_check_query: Check and correct query spelling
        validate_mesh_terms: Validate MeSH terms
        find_by_citation: Find article by citation details
        get_database_info: Get database statistics
    """

    async def _execute_entrez(self, operation, *, service_name: str, timeout: float = 45.0):
        """Execute one utility operation through the shared transport kernel."""
        if hasattr(self, "_execute_entrez_call"):
            return await self._execute_entrez_call(operation, service_name=service_name, timeout=timeout)
        return await execute_entrez_operation(
            operation,
            api_key=getattr(self, "_api_key", None),
            service_name=service_name,
            timeout=timeout,
        )

    def _entrez_runtime_kwargs(self) -> dict[str, Any]:
        """Return consistent Bio.Entrez runtime metadata for this caller."""
        return {
            "email": getattr(self, "_email", None),
            "api_key": getattr(self, "_api_key", None),
            "tool": getattr(self, "_tool", DEFAULT_ENTREZ_TOOL),
        }

    async def quick_fetch_summary(self, id_list: list[str]) -> list[dict[str, Any]]:
        """
        Fetch article summaries using ESummary (faster than EFetch for metadata only).

        Args:
            id_list: List of PubMed IDs.

        Returns:
            List of article summaries with basic metadata.
        """
        if not id_list:
            return []

        try:

            async def _do_summary() -> Any:
                handle = await asyncio.to_thread(
                    run_entrez_callable,
                    Entrez,
                    Entrez.esummary,
                    db="pubmed",
                    id=",".join(id_list),
                    **self._entrez_runtime_kwargs(),
                )
                try:
                    return await asyncio.to_thread(Entrez.read, handle)
                finally:
                    handle.close()

            summaries = await self._execute_entrez(_do_summary, service_name="ncbi-utils:esummary")

            if not isinstance(summaries, list):
                raise_ncbi_infrastructure_error("summary_fetch", NCBIProviderSchemaError("summary_fetch"))
            results = []
            for summary in summaries:
                # ESummary returns DictionaryElement but hasattr check is safer
                if hasattr(summary, "get") or hasattr(summary, "__getitem__"):
                    # AuthorList contains StringElements, not dicts
                    author_list = summary.get("AuthorList", [])
                    authors = [str(author) for author in author_list]

                    pub_date = summary.get("PubDate", "")
                    year = pub_date.split()[0] if pub_date else ""

                    results.append(
                        {
                            "pmid": str(summary.get("Id", "")),
                            "title": str(summary.get("Title", "")),
                            "authors": authors,
                            "journal": str(summary.get("Source", "")),
                            "year": year,
                            "doi": str(summary.get("DOI", "")),
                            "pmc_id": str((summary.get("ArticleIds") or {}).get("pmc") or ""),
                        }
                    )

            by_pmid = {row["pmid"]: row for row in results}
            if len(by_pmid) != len(summaries) or any(
                try_normalize_pmid(pmid) is None or pmid not in id_list for pmid in by_pmid
            ):
                raise_ncbi_infrastructure_error("summary_fetch", NCBIProviderSchemaError("summary_fetch"))
            return [by_pmid[pmid] for pmid in dict.fromkeys(id_list) if pmid in by_pmid]
        except Exception as exc:
            raise_ncbi_infrastructure_error("summary_fetch", exc)

    async def spell_check_query(self, query: str) -> str:
        """
        Get spelling suggestions for search queries using ESpell.

        Args:
            query: The search query to check.

        Returns:
            Corrected query string if suggestions found, original query otherwise.
        """
        try:

            async def _do_spell_check() -> dict[str, Any]:
                handle = await asyncio.to_thread(
                    run_entrez_callable,
                    Entrez,
                    Entrez.espell,
                    db="pubmed",
                    term=query,
                    **self._entrez_runtime_kwargs(),
                )
                try:
                    return await asyncio.to_thread(Entrez.read, handle)
                finally:
                    handle.close()

            result = await self._execute_entrez(_do_spell_check, service_name="ncbi-utils:espell")

            corrected = result.get("CorrectedQuery", "")
            return corrected if corrected else query
        except Exception:
            return query

    async def validate_mesh_terms(self, terms: list[str]) -> dict[str, Any]:
        """
        Validate MeSH terms and get their IDs using MeSH database.

        Args:
            terms: List of potential MeSH terms to validate.

        Returns:
            Dictionary with valid terms and their IDs.
        """
        try:
            query = " OR ".join([f'"{term}"[MeSH Terms]' for term in terms])

            async def _do_mesh_search() -> dict[str, Any]:
                handle = await asyncio.to_thread(
                    run_entrez_callable,
                    Entrez,
                    Entrez.esearch,
                    db="mesh",
                    term=query,
                    retmax=len(terms),
                    **self._entrez_runtime_kwargs(),
                )
                try:
                    return await asyncio.to_thread(Entrez.read, handle)
                finally:
                    handle.close()

            result = await self._execute_entrez(_do_mesh_search, service_name="ncbi-utils:mesh-esearch")

            mesh_ids = result.get("IdList", [])

            if mesh_ids:

                async def _do_mesh_summary() -> Any:
                    handle = await asyncio.to_thread(
                        run_entrez_callable,
                        Entrez,
                        Entrez.esummary,
                        db="mesh",
                        id=",".join(mesh_ids),
                        **self._entrez_runtime_kwargs(),
                    )
                    try:
                        return await asyncio.to_thread(Entrez.read, handle)
                    finally:
                        handle.close()

                summaries = await self._execute_entrez(
                    _do_mesh_summary,
                    service_name="ncbi-utils:mesh-esummary",
                )

                validated_terms = []
                for summary in summaries:
                    if isinstance(summary, dict):
                        validated_terms.append(
                            {
                                "mesh_id": summary.get("Id", ""),
                                "term": summary.get("DS_MeshTerms", [""])[0] if summary.get("DS_MeshTerms") else "",
                                "tree_numbers": summary.get("DS_IdxLinks", []),
                            }
                        )

                return {"valid_count": len(validated_terms), "terms": validated_terms}

            return {"valid_count": 0, "terms": []}
        except Exception as exc:
            raise_ncbi_infrastructure_error("mesh_validation", exc)

    async def find_by_citation(
        self,
        journal: str,
        year: str,
        volume: str = "",
        first_page: str = "",
        author: str = "",
        title: str = "",
    ) -> str | None:
        """
        Find article by citation details using ECitMatch.

        Args:
            journal: Journal name or abbreviation.
            year: Publication year.
            volume: Volume number (optional).
            first_page: First page number (optional).
            author: First author last name (optional).
            title: Article title (optional).

        Returns:
            PMID if found, None otherwise.
        """
        try:
            rows = await self._match_citations([_citation_line(journal, year, volume, first_page, author)])
            # Several rows must never resolve to a guessed article.
            return rows[0][1] if len(rows) == 1 else None
        except ValueError:
            raise
        except Exception as exc:
            raise_ncbi_infrastructure_error("citation_match", exc)

    async def _match_citations(self, lines: list[str]) -> list[tuple[str, str | None]]:
        """Send citations to ECitMatch in one request and read each answered row as its key and its PMID.

        ECitMatch appends the PMID to the pipe-delimited citation, or why there is none
        (``NOT_FOUND``, ``AMBIGUOUS (12 citations)``), which is no PMID here.
        """

        async def _do_citation_match() -> str:
            handle = await asyncio.to_thread(
                run_entrez_callable,
                Entrez,
                Entrez.ecitmatch,
                db="pubmed",
                bdata="\r".join(lines),
                **self._entrez_runtime_kwargs(),
            )
            try:
                return str((await asyncio.to_thread(handle.read)).strip())
            finally:
                handle.close()

        result = await self._execute_entrez(_do_citation_match, service_name="ncbi-utils:ecitmatch")
        rows = [line.split("|") for line in result.splitlines()]
        return [(row[5], try_normalize_pmid(row[6].strip())) if len(row) == 7 else ("", None) for row in rows]

    async def verify_references(
        self,
        citations: list[dict[str, str]],
    ) -> list[dict[str, Any]]:
        """
        Verify a batch of reference citations against PubMed via ECitMatch.

        The citations go out together, a hundred in a request, and are told apart
        by their number. The result contains the original citation fields plus the
        resolved PMID (or None when not found) and a ``verified`` flag.

        Args:
            citations: List of citation dicts, each may contain any subset of:
                - ``journal``: Journal name or abbreviation.
                - ``year``: Publication year.
                - ``volume``: Volume number.
                - ``first_page``: First page number.
                - ``author``: First author last name.
                Unrecognised keys are passed through unchanged in the result.

        Returns:
            List of result dicts with the original citation fields plus:
            - ``pmid``: Resolved PubMed identifier, or ``None`` when not found.
            - ``verified``: ``True`` when a PMID was found, ``False`` otherwise.
        """

        fields = ("journal", "year", "volume", "first_page", "author")
        lines = [
            _citation_line(*(citation.get(name, "") for name in fields), key=str(number))
            for number, citation in enumerate(citations)
        ]
        found: dict[str, str | None] = {}
        try:
            for start in range(0, len(lines), _CITATION_BATCH):
                found.update(await self._match_citations(lines[start : start + _CITATION_BATCH]))
        except Exception as exc:
            raise_ncbi_infrastructure_error("citation_match", exc)
        pmids = [found.get(str(number)) for number in range(len(citations))]
        return [
            {**citation, "pmid": pmid, "verified": pmid is not None}
            for citation, pmid in zip(citations, pmids, strict=True)
        ]

    async def get_database_info(self, db: str = "pubmed") -> dict[str, Any]:
        """
        Get database statistics and field information using EInfo.

        Args:
            db: Database name (default: pubmed).

        Returns:
            Dictionary with database information including:
            - name, description, count, last_update
            - available search fields
        """
        try:

            async def _do_einfo() -> dict[str, Any]:
                handle = await asyncio.to_thread(
                    run_entrez_callable,
                    Entrez,
                    Entrez.einfo,
                    db=db,
                    **self._entrez_runtime_kwargs(),
                )
                try:
                    return await asyncio.to_thread(Entrez.read, handle)
                finally:
                    handle.close()

            result = await self._execute_entrez(_do_einfo, service_name="ncbi-utils:einfo")

            db_info = result.get("DbInfo", {})
            if isinstance(db_info, list):  # the 2019 EInfo DTD allows repeated DbInfo
                db_info = db_info[0] if db_info else {}

            return {
                "name": db_info.get("DbName", ""),
                "menu_name": db_info.get("MenuName", ""),
                "description": db_info.get("Description", ""),
                "count": db_info.get("Count", "0"),
                "last_update": db_info.get("LastUpdate", ""),
                "fields": [
                    {
                        "name": field.get("Name", ""),
                        "full_name": field.get("FullName", ""),
                        "description": field.get("Description", ""),
                    }
                    for field in db_info.get("FieldList", [])
                ],
            }
        except Exception as exc:
            raise_ncbi_infrastructure_error("database_info", exc)
