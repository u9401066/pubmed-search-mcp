"""
NCBI Extended API Integration

Provides access to additional NCBI Entrez databases beyond PubMed:
- Gene: Gene records with functions, pathways, interactions
- PubChem: Chemical compound information
- ClinVar: Clinical variant records

All use the same Entrez E-utilities infrastructure.
API Documentation: https://www.ncbi.nlm.nih.gov/books/NBK25497/
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Any

from pubmed_search.infrastructure.provider_payload import is_provider_error_envelope
from pubmed_search.infrastructure.sources.base_client import (
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
)
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import InvalidParameterError

logger = logging.getLogger(__name__)

# NCBI Entrez base URL
ENTREZ_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
#: The budget of every client of this host (see infrastructure/ncbi/base.py): NCBI counts their requests together.
NCBI_EUTILS_RATE_LIMIT = "ncbi-entrez"
SECONDS_BETWEEN_REQUESTS = 0.34
SECONDS_BETWEEN_REQUESTS_WITH_KEY = 0.1

# Default values
DEFAULT_EMAIL = "pubmed-search-mcp@example.com"

# Gene ESummary "status" codes; a live record sends an empty string.
_GENE_RECORD_STATUS = {"": "live", "0": "live", "1": "replaced", "2": "discontinued"}


def _require_payload(payload: object) -> dict[str, Any]:
    """Require one error-free NCBI JSON object."""
    if not isinstance(payload, dict) or is_provider_error_envelope(payload):
        raise_provider_schema_error("NCBI")
    return payload


def _normalize_provider_ids(value: object) -> list[str]:
    """Validate and normalize one NCBI identifier array."""
    if not isinstance(value, list):
        raise_provider_schema_error("NCBI")

    normalized: list[str] = []
    for raw_id in value:
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            raise_provider_schema_error("NCBI")
        identifier = str(raw_id)
        if not identifier.isascii() or not identifier.isdigit() or int(identifier) <= 0:
            raise_provider_schema_error("NCBI")
        normalized.append(identifier)
    if len(normalized) != len(set(normalized)):
        raise_provider_schema_error("NCBI")
    return normalized


def _require_esearch_ids(payload: object) -> list[str]:
    """Return IDs from a structurally valid ESearch response."""
    root = _require_payload(payload)
    envelope = root.get("esearchresult")
    if not isinstance(envelope, dict) or is_provider_error_envelope(envelope) or "idlist" not in envelope:
        raise_provider_schema_error("NCBI")
    return _normalize_provider_ids(envelope["idlist"])


def _require_summary_result(payload: object) -> tuple[dict[str, Any], list[str]]:
    """Return the ESummary result map and its explicit UID coverage."""
    root = _require_payload(payload)
    result = root.get("result")
    if not isinstance(result, dict) or is_provider_error_envelope(result) or "uids" not in result:
        raise_provider_schema_error("NCBI")
    return result, _normalize_provider_ids(result["uids"])


def _require_summary_rows(payload: object, requested_ids: list[str]) -> list[dict[str, Any]]:
    """Require one valid ESummary row for every ID returned by ESearch."""
    result, returned_ids = _require_summary_result(payload)
    if len(returned_ids) != len(requested_ids) or set(returned_ids) != set(requested_ids):
        raise_provider_schema_error("NCBI")

    rows: list[dict[str, Any]] = []
    for identifier in requested_ids:
        row = result.get(identifier)
        if not isinstance(row, dict) or is_provider_error_envelope(row) or str(row.get("uid", "")) != identifier:
            raise_provider_schema_error("NCBI")
        rows.append(row)
    return rows


def _require_summary_item(payload: object, requested_id: str) -> dict[str, Any] | None:
    """Return a direct ESummary record, preserving only explicit not-found."""
    result, returned_ids = _require_summary_result(payload)
    if not returned_ids:
        if set(result) != {"uids"}:
            raise_provider_schema_error("NCBI")
        return None
    if returned_ids != [requested_id]:
        raise_provider_schema_error("NCBI")
    row = result.get(requested_id)
    if not isinstance(row, dict) or str(row.get("uid", "")) != requested_id:
        raise_provider_schema_error("NCBI")
    if is_provider_error_envelope(row):
        error = row.get("error", row.get("ERROR"))
        if isinstance(error, str) and error.strip().casefold() == "cannot get document summary":
            return None
        raise_provider_schema_error("NCBI")
    return row


def _require_pubmed_links(payload: object, *, requested_id: str, source_db: str) -> list[str]:
    """Parse a structurally valid ELink response into PubMed IDs."""
    root = _require_payload(payload)
    linksets = root.get("linksets")
    if not isinstance(linksets, list):
        raise_provider_schema_error("NCBI")

    pmids: list[str] = []
    for linkset in linksets:
        if not isinstance(linkset, dict) or is_provider_error_envelope(linkset):
            raise_provider_schema_error("NCBI")
        if linkset.get("dbfrom") != source_db or _normalize_provider_ids(linkset.get("ids")) != [requested_id]:
            raise_provider_schema_error("NCBI")
        if "linksetdbs" not in linkset:
            continue
        linksetdbs = linkset["linksetdbs"]
        if not isinstance(linksetdbs, list):
            raise_provider_schema_error("NCBI")
        for linksetdb in linksetdbs:
            if not isinstance(linksetdb, dict) or is_provider_error_envelope(linksetdb):
                raise_provider_schema_error("NCBI")
            if linksetdb.get("dbto") != "pubmed":
                continue
            if "links" not in linksetdb:
                raise_provider_schema_error("NCBI")
            pmids.extend(_normalize_provider_ids(linksetdb["links"]))
    # Link sets overlap: the general set repeats the RIF and OMIM citations.
    return list(dict.fromkeys(pmids))


def _organism_clause(organism: str) -> str:
    """Build the Entrez organism filter.

    Entrez reads ``(human)[Organism]`` as free text plus the word "Organism",
    so the name must be a quoted phrase directly before its field tag. Entrez
    drops non-ASCII letters, which would leave the search without its filter.
    """
    name = re.sub(r"(?<=\S)\s*\[[^\]]*\]\s*$", "", organism)
    name = " ".join(re.sub(r'["\[\]]', " ", name).split())
    if not name.isascii() or not re.search(r"[A-Za-z0-9]", name):
        raise InvalidParameterError("organism", organism, "an English or Latin name, or an NCBI taxonomy ID")
    if name.isdigit():
        name = f"txid{name}"
    return f'"{name}"[Organism]'


def _optional_int(value: object) -> int | None:
    """Convert an ESummary integer, which may arrive as a numeric string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
        return int(value)
    return None


def _compound_count(compound: dict[str, Any], key: str) -> int | None:
    """Read one computed PubChem property; ESummary reports a zero as ``""``.

    ``""`` counts as zero only when the row carries computed properties at all,
    which a heavy-atom count shows.
    """
    value = compound.get(key)
    if value == "" and _optional_int(compound.get("heavyatomcount")) is not None:
        return 0
    return _optional_int(value)


def _trait_names(trait_set: object) -> list[str]:
    """Return the distinct condition names of one ClinVar trait set."""
    traits = trait_set if isinstance(trait_set, list) else []
    return list(dict.fromkeys(t["trait_name"] for t in traits if isinstance(t, dict) and t.get("trait_name")))


def _clinvar_classification(value: object) -> dict[str, Any] | None:
    """Return one ClinVar classification block, or ``None`` when it is unused."""
    if not isinstance(value, dict) or not value.get("description"):
        return None
    return {
        "description": value["description"],
        "review_status": value.get("review_status") or "",
        "conditions": _trait_names(value.get("trait_set")),
    }


def _clinvar_location(variant: dict[str, Any]) -> dict[str, Any]:
    """Return the single genomic location of a ClinVar record, with its assembly.

    Haplotypes and diplotypes hold several variants, and a pseudoautosomal
    variant has an X and a Y location; no single position describes those, so
    they stay empty.
    """
    measures = variant.get("variation_set")
    if not isinstance(measures, list):
        # Retired flat shape.
        locations = [variant]
    elif len(measures) == 1 and isinstance(measures[0], dict):
        locations = [loc for loc in measures[0].get("variation_loc") or [] if isinstance(loc, dict)]
    else:
        locations = []
    current = [loc for loc in locations if loc.get("status") == "current"]
    # Older records are placed on superseded assemblies only.
    candidates = current or [loc for loc in locations if loc.get("assembly_name") == locations[0].get("assembly_name")]
    positions = {(loc.get("chr"), loc.get("start"), loc.get("stop")) for loc in candidates}
    location = candidates[0] if len(positions) == 1 else {}
    return {
        "chromosome": location.get("chr") or "",
        "start": _optional_int(location.get("start")),
        "stop": _optional_int(location.get("stop")),
        "assembly": location.get("assembly_name") or "",
    }


def _clinvar_names(variant: dict[str, Any]) -> dict[str, str]:
    """The dbSNP numbers and cDNA changes of a ClinVar record, and the other dbSNP numbers its aliases name, if any.

    The parts of a haplotype stand in the same order in ``rsid`` and ``cdna_change``, parted by ``; ``, with ``-``
    for one that has none.
    """
    measures = [item for item in variant.get("variation_set") or [] if isinstance(item, dict)]
    parts: dict[tuple[str, str], None] = {}
    aliased: list[str] = []
    for item in measures:
        numbers = [
            f"rs{str(ref.get('db_id')).removeprefix('rs')}"
            for ref in item.get("variation_xrefs") or []
            if isinstance(ref, dict) and ref.get("db_source") == "dbSNP" and ref.get("db_id")
        ]
        parts[", ".join(dict.fromkeys(numbers)), str(item.get("cdna_change") or "")] = None
        aliased += _rs_numbers(" ".join(map(str, item.get("aliases") or [])))
    rsid, cdna_change = (
        "; ".join(part[at] or "-" for part in parts) if any(part[at] for part in parts) else "" for at in (0, 1)
    )
    others = [number for number in dict.fromkeys(aliased) if number not in _rs_numbers(rsid)]
    return {"rsid": rsid, **({"alias_rsid": "; ".join(others)} if others else {}), "cdna_change": cdna_change}


def _rs_numbers(text: str) -> list[str]:
    return re.findall(r"\brs[0-9]+\b", text.casefold())


def with_other_rsid(query: str, variants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The *variants* that have a dbSNP number, but not the bare number *query*, neither as their own nor in an alias.

    ClinVar's search also returns records that only mention the number. One without a dbSNP number stays unjudged.
    """
    asked = query.strip().casefold()
    if not re.fullmatch(r"rs[0-9]+", asked):
        return []
    return [
        item
        for item in variants
        if item.get("rsid") and asked not in _rs_numbers(f"{item['rsid']} {item.get('alias_rsid', '')}")
    ]


class NCBIExtendedClient(BaseAPIClient):
    """
    Client for extended NCBI Entrez databases.

    Provides access to Gene, PubChem, ClinVar, and other NCBI databases
    using the standard E-utilities API.

    Usage:
        client = NCBIExtendedClient(email="your@email.com")

        # Search genes
        genes = client.search_gene("BRCA1", limit=5)

        # Get compound info
        compound = client.get_compound_by_name("aspirin")

        # Search clinical variants
        variants = client.search_clinvar("BRCA1", limit=10)
    """

    _service_name = "NCBI"

    def __init__(
        self,
        email: str | None = None,
        api_key: str | None = None,
        timeout: float = 30.0,
    ):
        """
        Initialize NCBI extended client.

        Args:
            email: Contact email (required by NCBI policy)
            api_key: NCBI API key for higher rate limits
            timeout: Request timeout
        """
        self._email = email or DEFAULT_EMAIL
        self._api_key = api_key
        super().__init__(
            timeout=timeout,
            min_interval=SECONDS_BETWEEN_REQUESTS_WITH_KEY if api_key else SECONDS_BETWEEN_REQUESTS,
            headers={
                "User-Agent": f"pubmed-search-mcp/1.0 (mailto:{self._email})",
                "Accept": "application/json",
            },
        )
        self._rate_limiter_name = NCBI_EUTILS_RATE_LIMIT

    async def _execute_request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Add required NCBI parameters (email, tool, api_key) to URL."""
        separator = "&" if "?" in url else "?"
        url += f"{separator}email={urllib.parse.quote(self._email)}&tool=pubmed-search-mcp"
        if self._api_key:
            url += "&" + urllib.parse.urlencode({"api_key": self._api_key})
        return await super()._execute_request(url, method=method, data=data, params=params, headers=headers)

    # =========================================================================
    # Gene Database
    # =========================================================================

    async def search_gene(
        self,
        query: str,
        organism: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """
        Search NCBI Gene database.

        Args:
            query: Gene name, symbol, or description
            organism: Filter by organism (e.g., "human", "Homo sapiens")
            limit: Maximum results

        Returns:
            List of gene records

        Raises:
            InvalidParameterError: The organism has no name Entrez can filter by.
        """
        search_query = f"({query}) AND {_organism_clause(organism)}" if organism else query
        try:
            # Search
            search_url = (
                f"{ENTREZ_BASE}/esearch.fcgi?db=gene"
                f"&term={urllib.parse.quote(search_query)}"
                f"&retmax={limit}&retmode=json&sort=relevance"
            )

            search_result = await self._make_request(search_url, expect_json=True)
            ids = _require_esearch_ids(search_result)
            if not ids:
                return []

            # Fetch summaries
            ids_str = ",".join(ids)
            summary_url = f"{ENTREZ_BASE}/esummary.fcgi?db=gene&id={ids_str}&retmode=json"

            summary_result = await self._make_request(summary_url, expect_json=True)
            rows = _require_summary_rows(summary_result, ids)
            return [self._normalize_gene(row) for row in rows]

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Gene search failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    async def get_gene(self, gene_id: str | int) -> dict | None:
        """
        Get gene details by NCBI Gene ID.

        Args:
            gene_id: NCBI Gene ID

        Returns:
            Gene record or None
        """
        try:
            gene_id = _normalize_provider_ids([gene_id])[0]
            url = f"{ENTREZ_BASE}/esummary.fcgi?db=gene&id={gene_id}&retmode=json"
            result = await self._make_request(url, expect_json=True)
            gene_data = _require_summary_item(result, str(gene_id))
            return self._normalize_gene(gene_data) if gene_data is not None else None

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Get gene failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    async def get_gene_pubmed_links(self, gene_id: str | int, limit: int = 20) -> list[str]:
        """
        Get PubMed IDs linked to a gene.

        Args:
            gene_id: NCBI Gene ID
            limit: Maximum PubMed IDs to return

        Returns:
            List of PubMed IDs
        """
        try:
            gene_id = _normalize_provider_ids([gene_id])[0]
            url = f"{ENTREZ_BASE}/elink.fcgi?dbfrom=gene&db=pubmed&id={gene_id}&retmode=json"
            result = await self._make_request(url, expect_json=True)
            return _require_pubmed_links(result, requested_id=str(gene_id), source_db="gene")[:limit]

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Get gene PubMed links failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    def _normalize_gene(self, gene: dict) -> dict:
        """Normalize gene data to common format."""
        current_id = _optional_int(gene.get("currentid"))
        return {
            "gene_id": gene.get("uid"),
            "symbol": gene.get("name", ""),
            "name": gene.get("description", ""),
            "organism": (gene.get("organism") or {}).get("scientificname", ""),
            "tax_id": (gene.get("organism") or {}).get("taxid"),
            "chromosome": gene.get("chromosome", ""),
            "map_location": gene.get("maplocation", ""),
            "aliases": gene.get("otheraliases", "").split(", ") if gene.get("otheraliases") else [],
            "summary": gene.get("summary", ""),
            "genetic_source": gene.get("geneticsource", ""),
            "record_status": _GENE_RECORD_STATUS.get(str(gene.get("status"))),
            "replaced_by": str(current_id) if current_id and current_id > 0 else None,
            "_source": "ncbi_gene",
        }

    # =========================================================================
    # PubChem Database
    # =========================================================================

    async def search_compound(
        self,
        query: str,
        limit: int = 10,
    ) -> list[dict]:
        """
        Search PubChem for chemical compounds.

        Args:
            query: Compound name or description
            limit: Maximum results

        Returns:
            List of compound records
        """
        try:
            # Search PubChem Compound
            search_url = (
                f"{ENTREZ_BASE}/esearch.fcgi?db=pccompound&term={urllib.parse.quote(query)}"
                f"&retmax={limit}&retmode=json&sort=relevance"
            )

            search_result = await self._make_request(search_url, expect_json=True)
            ids = _require_esearch_ids(search_result)
            if not ids:
                return []

            # Fetch summaries
            ids_str = ",".join(ids)
            summary_url = f"{ENTREZ_BASE}/esummary.fcgi?db=pccompound&id={ids_str}&retmode=json"

            summary_result = await self._make_request(summary_url, expect_json=True)
            rows = _require_summary_rows(summary_result, ids)
            return [self._normalize_compound(row) for row in rows]

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Compound search failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    async def get_compound(self, cid: str | int) -> dict | None:
        """
        Get compound details by PubChem CID.

        Args:
            cid: PubChem Compound ID

        Returns:
            Compound record or None
        """
        try:
            cid = _normalize_provider_ids([cid])[0]
            url = f"{ENTREZ_BASE}/esummary.fcgi?db=pccompound&id={cid}&retmode=json"
            result = await self._make_request(url, expect_json=True)
            compound_data = _require_summary_item(result, str(cid))
            return self._normalize_compound(compound_data) if compound_data is not None else None

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Get compound failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    async def get_compound_pubmed_links(self, cid: str | int, limit: int = 20) -> list[str]:
        """
        Get PubMed IDs linked to a compound.

        Args:
            cid: PubChem Compound ID
            limit: Maximum PubMed IDs to return

        Returns:
            List of PubMed IDs
        """
        try:
            cid = _normalize_provider_ids([cid])[0]
            url = f"{ENTREZ_BASE}/elink.fcgi?dbfrom=pccompound&db=pubmed&id={cid}&retmode=json"
            result = await self._make_request(url, expect_json=True)
            return _require_pubmed_links(result, requested_id=str(cid), source_db="pccompound")[:limit]

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("Get compound PubMed links failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    def _normalize_compound(self, compound: dict) -> dict:
        """Normalize compound data to common format."""
        # Get synonyms
        synonyms = compound.get("synonymlist") or []
        if isinstance(synonyms, str):
            synonyms = [synonyms]

        return {
            "cid": compound.get("uid") or compound.get("cid"),
            "name": synonyms[0] if synonyms else "",
            "iupac_name": compound.get("iupacname", ""),
            "molecular_formula": compound.get("molecularformula", ""),
            "molecular_weight": compound.get("molecularweight"),
            "canonical_smiles": compound.get("canonicalsmiles", ""),
            "isomeric_smiles": compound.get("isomericsmiles", ""),
            "inchi": compound.get("inchi", ""),
            "inchikey": compound.get("inchikey", ""),
            "synonyms": synonyms[:10],  # Limit synonyms
            "charge": _compound_count(compound, "totalformalcharge" if "totalformalcharge" in compound else "charge"),
            "heavy_atom_count": _optional_int(compound.get("heavyatomcount")),
            "rotatable_bond_count": _compound_count(compound, "rotatablebondcount"),
            "hydrogen_bond_donor_count": _compound_count(compound, "hydrogenbonddonorcount"),
            "hydrogen_bond_acceptor_count": _compound_count(compound, "hydrogenbondacceptorcount"),
            "_source": "pubchem",
        }

    # =========================================================================
    # ClinVar Database
    # =========================================================================

    async def search_clinvar(
        self,
        query: str,
        limit: int = 10,
    ) -> list[dict]:
        """
        Search ClinVar for clinical variants.

        Args:
            query: Gene name, variant, or condition
            limit: Maximum results

        Returns:
            List of variant records
        """
        try:
            # Search ClinVar
            search_url = (
                f"{ENTREZ_BASE}/esearch.fcgi?db=clinvar&term={urllib.parse.quote(query)}"
                f"&retmax={limit}&retmode=json&sort=relevance"
            )

            search_result = await self._make_request(search_url, expect_json=True)
            ids = _require_esearch_ids(search_result)
            if not ids:
                return []

            # Fetch summaries
            ids_str = ",".join(ids)
            summary_url = f"{ENTREZ_BASE}/esummary.fcgi?db=clinvar&id={ids_str}&retmode=json"

            summary_result = await self._make_request(summary_url, expect_json=True)
            rows = _require_summary_rows(summary_result, ids)
            return [self._normalize_clinvar(row) for row in rows]

        except (APIRequestError, RetryableOperationError):
            raise
        except Exception as exc:
            logger.warning("ClinVar search failed (%s)", type(exc).__name__)
            raise APIRequestError("NCBI") from None

    def _normalize_clinvar(self, variant: dict) -> dict:
        """Normalize ClinVar data to common format."""
        # Germline classification; the retired shape kept it at the top level.
        germline = variant.get("germline_classification")
        if not isinstance(germline, dict):
            clinical_sig = variant.get("clinical_significance") or ""
            germline = {
                "description": clinical_sig.get("description") if isinstance(clinical_sig, dict) else str(clinical_sig),
                "review_status": variant.get("review_status"),
                "trait_set": variant.get("trait_set"),
            }
        # Somatic classifications are separate statements, never a fallback for
        # the germline one.
        somatic = {
            key: classification
            for key in ("clinical_impact_classification", "oncogenicity_classification")
            if (classification := _clinvar_classification(variant.get(key))) is not None
        }

        # Get genes
        genes = variant.get("genes") or []
        gene_symbols = []
        for gene in genes:
            if isinstance(gene, dict):
                gene_symbols.append(gene.get("symbol", ""))

        return {
            "clinvar_id": variant.get("uid"),
            "accession": variant.get("accession"),
            "title": variant.get("title", ""),
            "gene_symbols": gene_symbols,
            **_clinvar_names(variant),
            "clinical_significance": germline.get("description") or "",
            "review_status": germline.get("review_status") or "",
            "variation_type": variant.get("obj_type", ""),
            **_clinvar_location(variant),
            "conditions": _trait_names(germline.get("trait_set")),
            **somatic,
            "_source": "clinvar",
        }
