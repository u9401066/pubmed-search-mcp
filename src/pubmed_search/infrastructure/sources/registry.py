"""Source registry and source-selection helpers.

The registry centralizes metadata about current integrations and provides
selection semantics for user-facing source expressions such as:

    auto,-semantic_scholar
    all,-crossref
    pubmed,openalex

It is intentionally metadata-driven so new APIs can be added by registering a
source definition first, then wiring the actual client and search adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal

from pubmed_search.application.unified.use_case import SourceSelectionError as _SourceSelectionError
from pubmed_search.shared.settings import load_settings

SourceCategory = Literal["search", "enrichment", "fulltext", "preprint", "image", "structured"]
# "tenant": data the tenant itself registered; searched locally, never sent out.
SourceAccessTier = Literal["open", "commercial", "institutional", "tenant"]
SourceSelectionMode = Literal["auto", "explicit", "all"]
SourceSearchMode = Literal["relevance", "keyword", "semantic", "systematic", "enrichment"]
SourcePagination = Literal["page", "offset", "cursor", "token", "none"]
SourceOperatorDataPlane = Literal["none", "metadata_only", "provider_available"]
SourceAutoDispatchProfile = Literal[
    "lookup_identifier",
    "lookup",
    "simple",
    "moderate",
    "complex_comparison",
    "complex_systematic",
    "complex_default",
    "ambiguous",
]

_DISABLED_SOURCES_ENV = "PUBMED_SEARCH_DISABLED_SOURCES"


@dataclass(frozen=True)
class SourceCapabilities:
    """Provider-neutral capabilities used by search planning and diagnostics.

    The model describes supported integration behavior, not credentials or
    deployment configuration. Tuples keep the frozen value deeply immutable.
    """

    search_modes: tuple[SourceSearchMode, ...] = ()
    pagination: tuple[SourcePagination, ...] = ("none",)
    max_page_size: int | None = None
    mode_limits: tuple[tuple[SourceSearchMode, int], ...] = ()
    batch_limit: int | None = None
    operator_data_plane: SourceOperatorDataPlane = "none"
    supports_counts: bool = False
    supports_provenance: bool = False

    def to_manifest(self) -> dict[str, object]:
        """Return a JSON-safe projection without configuration or secrets."""
        return {
            "search_modes": list(self.search_modes),
            "pagination": list(self.pagination),
            "max_page_size": self.max_page_size,
            "mode_limits": dict(self.mode_limits),
            "batch_limit": self.batch_limit,
            "operator_data_plane": self.operator_data_plane,
            "supports_counts": self.supports_counts,
            "supports_provenance": self.supports_provenance,
        }


@dataclass(frozen=True)
class SourceDefinition:
    """Metadata for one external source integration."""

    key: str
    label: str
    category: SourceCategory
    access_tier: SourceAccessTier = "open"
    selectable_in_unified: bool = False
    supports_primary_search: bool = False
    enabled_by_default: bool = True
    implemented: bool = True
    required_env_vars: tuple[str, ...] = ()
    enable_env_var: str | None = None
    alternate_search_runner: str | None = None
    auto_dispatch_profiles: tuple[SourceAutoDispatchProfile, ...] = ()
    capabilities: SourceCapabilities = field(default_factory=SourceCapabilities)
    description: str = ""


@dataclass(frozen=True)
class SourceSelection:
    """Resolved source selection after parsing a user expression."""

    mode: SourceSelectionMode
    sources: tuple[str, ...]
    requested: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    available_sources: tuple[str, ...] = ()


class SourceRegistry:
    """Central registry for source metadata and source-expression parsing."""

    def __init__(self, definitions: tuple[SourceDefinition, ...]) -> None:
        self._definitions = {definition.key: definition for definition in definitions}

    def resolve_key(self, value: str) -> str | None:
        """Resolve only an exact canonical registry key."""
        return value if value in self._definitions else None

    def get(self, value: str) -> SourceDefinition | None:
        key = self.resolve_key(value)
        if key is None:
            return None
        return self._definitions.get(key)

    def get_capabilities(self, value: str) -> SourceCapabilities | None:
        """Return immutable capabilities for an exact canonical source key."""
        definition = self.get(value)
        return definition.capabilities if definition is not None else None

    def capability_manifest(self) -> dict[str, dict[str, object]]:
        """Return a JSON-safe, credential-free manifest for all registered sources."""
        return {
            definition.key: {
                "label": definition.label,
                "category": definition.category,
                "access_tier": definition.access_tier,
                "selectable_in_unified": definition.selectable_in_unified,
                "supports_primary_search": definition.supports_primary_search,
                **definition.capabilities.to_manifest(),
            }
            for definition in self._definitions.values()
        }

    def list_unified_sources(self) -> list[str]:
        return [
            definition.key
            for definition in self._definitions.values()
            if definition.selectable_in_unified and self.is_enabled(definition.key)
        ]

    def filter_unified_sources(self, sources: list[str]) -> list[str]:
        filtered: list[str] = []
        seen: set[str] = set()
        for source in sources:
            definition = self.get(source)
            if definition is None or not definition.selectable_in_unified:
                continue
            if not self.is_enabled(definition.key) or definition.key in seen:
                continue
            filtered.append(definition.key)
            seen.add(definition.key)
        return filtered

    def list_auto_dispatch_sources(self, profile: SourceAutoDispatchProfile) -> list[str]:
        return [
            definition.key
            for definition in self._definitions.values()
            if definition.selectable_in_unified
            and profile in definition.auto_dispatch_profiles
            and self.is_enabled(definition.key)
        ]

    def is_enabled(self, value: str) -> bool:
        definition = self.get(value)
        if definition is None or not definition.implemented:
            return False

        settings = load_settings()

        if definition.key in self._disabled_sources_from_env(settings.disabled_sources):
            return False

        if definition.enabled_by_default:
            return True

        if definition.key == "scopus":
            return settings.scopus_enabled and bool(settings.scopus_api_key)

        if definition.key == "web_of_science":
            return settings.web_of_science_enabled and bool(settings.web_of_science_api_key)

        return False

    def resolve_unified_sources(
        self,
        expression: str,
        *,
        auto_sources: list[str],
    ) -> SourceSelection:
        """Resolve a unified-search source expression into concrete source keys."""
        tokens = expression.split(",")
        empty_tokens = sum(not token for token in tokens)
        whitespace_tokens = sum(token != token.strip() for token in tokens)
        duplicate_tokens: list[str] = []
        seen_tokens: set[str] = set()
        for token in tokens:
            if token in seen_tokens and token not in duplicate_tokens:
                duplicate_tokens.append(token)
            seen_tokens.add(token)
        if empty_tokens or whitespace_tokens or duplicate_tokens:
            problems: list[str] = []
            if empty_tokens:
                problems.append(f"{empty_tokens} empty token(s)")
            if whitespace_tokens:
                problems.append(f"{whitespace_tokens} token(s) with surrounding whitespace")
            if duplicate_tokens:
                problems.append(f"duplicate token(s): {', '.join(duplicate_tokens)}")
            raise _SourceSelectionError(
                "Invalid source expression: " + "; ".join(problems),
                available_sources=tuple(self.list_unified_sources()),
            )
        include_auto = False
        include_all = False
        include: list[str] = []
        exclude: list[str] = []
        invalid: list[str] = []
        unavailable: list[str] = []

        for token in tokens:
            is_exclusion = token.startswith("-")
            raw_name = token[1:] if is_exclusion else token
            if raw_name in {"auto", "all"}:
                if is_exclusion:
                    invalid.append(token)
                elif raw_name == "auto":
                    include_auto = True
                else:
                    include_all = True
                continue

            definition = self.get(raw_name)
            if definition is None or not definition.selectable_in_unified:
                invalid.append(raw_name)
                continue
            if not self.is_enabled(definition.key):
                unavailable.append(definition.key)
                continue

            if is_exclusion:
                exclude.append(definition.key)
            else:
                include.append(definition.key)

        available_sources = tuple(self.list_unified_sources())
        invalid = _dedupe(invalid)
        unavailable = _dedupe(unavailable)
        if invalid or unavailable:
            message_parts: list[str] = []
            if invalid:
                message_parts.append(f"Invalid source(s): {', '.join(invalid)}")
            if unavailable:
                message_parts.append(f"Unavailable source(s): {', '.join(unavailable)}")
            raise _SourceSelectionError(
                "; ".join(message_parts),
                invalid_sources=tuple(invalid),
                unavailable_sources=tuple(unavailable),
                available_sources=available_sources,
            )

        auto_base = self.filter_unified_sources(auto_sources)
        requested = _dedupe(include)
        excluded = _dedupe(exclude)

        if include_all:
            mode: SourceSelectionMode = "all"
            base = list(available_sources)
        elif include_auto or (not requested and excluded):
            mode = "auto"
            base = auto_base + requested
        elif requested:
            mode = "explicit"
            base = requested
        else:
            mode = "auto"
            base = auto_base

        resolved = [source for source in _dedupe(base) if source not in excluded]
        if not resolved:
            raise _SourceSelectionError(
                "No sources remain after applying exclusions",
                available_sources=available_sources,
            )

        primary_sources = [
            source
            for source in resolved
            if (definition := self.get(source)) is not None and definition.supports_primary_search
        ]
        if not primary_sources:
            raise _SourceSelectionError(
                "At least one primary search source is required; enrichment-only sources cannot run a search",
                available_sources=available_sources,
            )

        return SourceSelection(
            mode=mode,
            sources=tuple(resolved),
            requested=tuple(requested),
            excluded=tuple(excluded),
            available_sources=available_sources,
        )

    def _disabled_sources_from_env(self, disabled_sources: tuple[str, ...] | None = None) -> set[str]:
        disabled: set[str] = set()
        raw_values = disabled_sources or ()
        if not raw_values:
            return disabled
        for token in raw_values:
            candidate = token.strip()
            if not candidate:
                continue
            key = self.resolve_key(candidate)
            if key is not None:
                disabled.add(key)
        return disabled


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


_ALL_AUTO_DISPATCH_PROFILES: tuple[SourceAutoDispatchProfile, ...] = (
    "lookup_identifier",
    "lookup",
    "simple",
    "moderate",
    "complex_comparison",
    "complex_systematic",
    "complex_default",
    "ambiguous",
)

_OPENALEX_AUTO_DISPATCH_PROFILES: tuple[SourceAutoDispatchProfile, ...] = (
    "complex_comparison",
    "complex_systematic",
    "complex_default",
    "ambiguous",
)

_SEMANTIC_SCHOLAR_AUTO_DISPATCH_PROFILES: tuple[SourceAutoDispatchProfile, ...] = (
    "complex_comparison",
    "complex_systematic",
)

_EUROPE_PMC_AUTO_DISPATCH_PROFILES: tuple[SourceAutoDispatchProfile, ...] = ("complex_systematic",)

_CROSSREF_AUTO_DISPATCH_PROFILES: tuple[SourceAutoDispatchProfile, ...] = (
    "lookup",
    "moderate",
    "complex_default",
)


@lru_cache(maxsize=1)
def get_source_registry() -> SourceRegistry:
    """Return the singleton source registry."""
    return SourceRegistry(
        (
            SourceDefinition(
                key="pubmed",
                label="PubMed",
                category="search",
                selectable_in_unified=True,
                supports_primary_search=True,
                auto_dispatch_profiles=_ALL_AUTO_DISPATCH_PROFILES,
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    pagination=("offset",),
                    max_page_size=500,
                    batch_limit=500,
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="openalex",
                label="OpenAlex",
                category="search",
                selectable_in_unified=True,
                supports_primary_search=True,
                alternate_search_runner="openalex",
                auto_dispatch_profiles=_OPENALEX_AUTO_DISPATCH_PROFILES,
                capabilities=SourceCapabilities(
                    search_modes=("keyword", "semantic", "systematic"),
                    pagination=("page", "cursor"),
                    max_page_size=100,
                    mode_limits=(("keyword", 100), ("semantic", 50), ("systematic", 100)),
                    operator_data_plane="provider_available",
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="semantic_scholar",
                label="Semantic Scholar",
                category="search",
                selectable_in_unified=True,
                supports_primary_search=True,
                alternate_search_runner="semantic_scholar",
                auto_dispatch_profiles=_SEMANTIC_SCHOLAR_AUTO_DISPATCH_PROFILES,
                capabilities=SourceCapabilities(
                    search_modes=("relevance", "systematic"),
                    pagination=("offset", "token"),
                    max_page_size=1000,
                    mode_limits=(("relevance", 100), ("systematic", 1000)),
                    batch_limit=500,
                    operator_data_plane="metadata_only",
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="europe_pmc",
                label="Europe PMC",
                category="search",
                selectable_in_unified=True,
                supports_primary_search=True,
                alternate_search_runner="europe_pmc",
                auto_dispatch_profiles=_EUROPE_PMC_AUTO_DISPATCH_PROFILES,
                capabilities=SourceCapabilities(
                    # Europe PMC exposes a cursor, but this repository has not
                    # implemented bounded multi-page systematic traversal yet.
                    # Keep the broker declaration honest until that path and
                    # checkpoint contract exist.
                    search_modes=("keyword",),
                    pagination=("cursor",),
                    max_page_size=1000,
                    mode_limits=(("keyword", 1000),),
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="core",
                label="CORE",
                category="search",
                selectable_in_unified=True,
                supports_primary_search=True,
                alternate_search_runner="core",
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    pagination=("offset",),
                    max_page_size=100,
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="scopus",
                label="Scopus",
                category="search",
                access_tier="commercial",
                selectable_in_unified=True,
                supports_primary_search=True,
                enabled_by_default=False,
                required_env_vars=("SCOPUS_API_KEY",),
                enable_env_var="SCOPUS_ENABLED",
                alternate_search_runner="scopus",
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    pagination=("offset",),
                    max_page_size=25,
                    mode_limits=(("keyword", 25),),
                    supports_provenance=True,
                ),
                description="Elsevier Scopus connector. Default off until licensed credentials are configured.",
            ),
            SourceDefinition(
                key="web_of_science",
                label="Web of Science",
                category="search",
                access_tier="commercial",
                selectable_in_unified=True,
                supports_primary_search=True,
                enabled_by_default=False,
                required_env_vars=("WEB_OF_SCIENCE_API_KEY",),
                enable_env_var="WEB_OF_SCIENCE_ENABLED",
                alternate_search_runner="web_of_science",
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    pagination=("offset",),
                    max_page_size=25,
                    mode_limits=(("keyword", 25),),
                    supports_provenance=True,
                ),
                description="Clarivate Web of Science connector. Default off until licensed credentials are configured.",
            ),
            SourceDefinition(
                key="crossref",
                label="CrossRef",
                category="enrichment",
                selectable_in_unified=True,
                supports_primary_search=False,
                auto_dispatch_profiles=_CROSSREF_AUTO_DISPATCH_PROFILES,
                capabilities=SourceCapabilities(
                    search_modes=("enrichment",),
                    pagination=("offset",),
                    max_page_size=1000,
                    supports_counts=True,
                    supports_provenance=True,
                ),
            ),
            SourceDefinition(
                key="arxiv",
                label="arXiv",
                category="preprint",
                selectable_in_unified=True,
                supports_primary_search=True,
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    max_page_size=100,
                    supports_provenance=True,
                ),
                description='arXiv preprint server (physics, math, CS, q-bio, stats). Use sources="arxiv" or options="preprints".',
            ),
            SourceDefinition(
                key="medrxiv",
                label="medRxiv",
                category="preprint",
                selectable_in_unified=True,
                supports_primary_search=True,
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    max_page_size=100,
                    supports_provenance=True,
                ),
                description='medRxiv medical preprint server. Use sources="medrxiv" or options="preprints".',
            ),
            SourceDefinition(
                key="biorxiv",
                label="bioRxiv",
                category="preprint",
                selectable_in_unified=True,
                supports_primary_search=True,
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    max_page_size=100,
                    supports_provenance=True,
                ),
                description='bioRxiv biology preprint server. Use sources="biorxiv" or options="preprints".',
            ),
            SourceDefinition(
                key="library",
                label="Tenant library (registered full text)",
                category="search",
                access_tier="tenant",
                selectable_in_unified=True,
                supports_primary_search=True,
                # In no automatic profile: a search reaches it only when the caller names it.
                capabilities=SourceCapabilities(
                    search_modes=("keyword",),
                    supports_counts=True,
                    supports_provenance=True,
                ),
                description=(
                    "Full text the user or host agent registered with register_fulltext, searched locally. "
                    'Use sources="auto,library" or sources="pubmed,library".'
                ),
            ),
            SourceDefinition(key="unpaywall", label="Unpaywall", category="fulltext"),
            SourceDefinition(key="openurl", label="OpenURL", category="fulltext"),
            SourceDefinition(key="openi", label="Open-i", category="image"),
            SourceDefinition(key="clinical_trials", label="ClinicalTrials.gov", category="structured"),
            SourceDefinition(key="ncbi_extended", label="NCBI Extended", category="structured"),
        )
    )


__all__ = [
    "SourceAutoDispatchProfile",
    "SourceOperatorDataPlane",
    "SourceCapabilities",
    "SourceDefinition",
    "SourcePagination",
    "SourceRegistry",
    "SourceSearchMode",
    "SourceSelection",
    "get_source_registry",
]
