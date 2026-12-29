"""Policy registry for selecting fulltext retrieval strategies.

Design:
    This registry is the application-layer source of truth for fulltext source
    metadata and policy ordering. It converts identifier availability and
    requested discovery breadth into a stable retrieval plan.

Maintenance:
    Update policy precedence and source metadata here when retrieval behavior
    changes. Infrastructure modules should consume this registry rather than
    embedding their own policy branching.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

FulltextPolicyKey = Literal["structured_first", "standard_discovery", "expanded_discovery"]


@dataclass(frozen=True)
class FulltextSourceDefinition:
    """Registry metadata for one fulltext-capable source."""

    key: str
    label: str
    priority: int
    identifier_support: tuple[str, ...]
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class FulltextPolicyDefinition:
    """Ordered source policy used by fulltext orchestration."""

    key: FulltextPolicyKey
    label: str
    sources: tuple[str, ...]


DEFAULT_SOURCES: tuple[FulltextSourceDefinition, ...] = (
    FulltextSourceDefinition(
        key="pmc_open_access",
        label="PMC Open Access files",
        priority=1,
        identifier_support=("pmcid",),
        capabilities=("structured", "official_host"),
    ),
    FulltextSourceDefinition(
        key="ncbi_pmc",
        label="NCBI PMC (E-utilities)",
        priority=2,
        identifier_support=("pmcid",),
        capabilities=("structured", "official_host"),
    ),
    FulltextSourceDefinition(
        key="europe_pmc",
        label="Europe PMC",
        priority=3,
        identifier_support=("pmcid",),
        capabilities=("structured", "pdf"),
    ),
    FulltextSourceDefinition(
        key="pmc_html",
        label="PMC article page (HTML)",
        priority=4,
        identifier_support=("pmcid",),
        # Individual reading only: started for explicit single-article requests,
        # never by search prefetch or batch paths (NCBI forbids bulk download).
        capabilities=("structured", "official_host", "single_article_only"),
    ),
    FulltextSourceDefinition(
        key="unpaywall",
        label="Unpaywall",
        priority=5,
        identifier_support=("doi",),
        capabilities=("pdf", "landing_page_resolution"),
    ),
    FulltextSourceDefinition(
        key="core",
        label="CORE",
        priority=6,
        identifier_support=("doi",),
        capabilities=("pdf", "landing_page_resolution", "fulltext_text"),
    ),
    FulltextSourceDefinition(
        key="institutional",
        label="Institutional (direct/EZproxy)",
        priority=7,
        identifier_support=("doi",),
        capabilities=("fulltext_text", "landing_page_resolution"),
    ),
    FulltextSourceDefinition(
        key="extended",
        label="Extended sources",
        priority=8,
        identifier_support=("pmid", "pmcid", "doi"),
        capabilities=("pdf", "landing_page_resolution", "fulltext_text"),
    ),
    FulltextSourceDefinition(
        key="pdf_retrieval_fallback",
        label="PDF retrieval fallback",
        priority=9,
        identifier_support=("pmid", "pmcid", "doi"),
        capabilities=("pdf", "landing_page_resolution", "fulltext_text"),
    ),
)

DEFAULT_POLICIES: tuple[FulltextPolicyDefinition, ...] = (
    FulltextPolicyDefinition(
        key="structured_first",
        label="Structured first",
        # NCBI is PMC's own host and answers within a second: its Open Access files
        # first, then E-utilities for author manuscripts and what else is not among
        # them. Europe PMC is hedged in when both fail, have no body, or are slow.
        # The PMC article page joins the same race only for explicit single-article
        # reads, and only after an XML source failed, had no body or was front
        # matter only (see FulltextService._collect_structured).
        sources=(
            "pmc_open_access",
            "ncbi_pmc",
            "europe_pmc",
            "pmc_html",
            "unpaywall",
            "institutional",
            "core",
            "extended",
            "pdf_retrieval_fallback",
        ),
    ),
    FulltextPolicyDefinition(
        key="standard_discovery",
        label="Standard discovery",
        sources=("unpaywall", "institutional", "core", "pdf_retrieval_fallback"),
    ),
    FulltextPolicyDefinition(
        key="expanded_discovery",
        label="Expanded discovery",
        sources=("unpaywall", "institutional", "core", "extended", "pdf_retrieval_fallback"),
    ),
)


class FulltextRegistry:
    """Metadata registry for fulltext orchestration policies and sources."""

    def __init__(
        self,
        *,
        sources: tuple[FulltextSourceDefinition, ...] = DEFAULT_SOURCES,
        policies: tuple[FulltextPolicyDefinition, ...] = DEFAULT_POLICIES,
    ) -> None:
        self._sources = {source.key: source for source in sources}
        self._policies = {policy.key: policy for policy in policies}

    def get_source_definition(self, key: str) -> FulltextSourceDefinition:
        return self._sources[key]

    def get_policy_definition(self, key: FulltextPolicyKey) -> FulltextPolicyDefinition:
        return self._policies[key]

    def label_for(self, key: str) -> str:
        return self.get_source_definition(key).label

    def resolve_policy(
        self,
        *,
        pmcid: str | None,
        pmid: str | None,
        doi: str | None,
        extended_sources: bool,
    ) -> FulltextPolicyDefinition:
        """Resolve a retrieval policy from identifiers and requested discovery breadth."""
        if not any((pmcid, pmid, doi)):
            msg = "At least one identifier is required to resolve a fulltext policy"
            raise ValueError(msg)

        if pmcid:
            policy_key: FulltextPolicyKey = "structured_first"
        elif extended_sources:
            policy_key = "expanded_discovery"
        else:
            policy_key = "standard_discovery"
        return self.get_policy_definition(policy_key)


@lru_cache(maxsize=1)
def get_fulltext_registry() -> FulltextRegistry:
    """Return the singleton fulltext registry."""
    return FulltextRegistry()
