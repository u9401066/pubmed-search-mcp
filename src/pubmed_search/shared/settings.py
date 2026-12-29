"""Centralized runtime configuration parsed with Pydantic Settings."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WorkspaceDirSource = Literal["PUBMED_WORKSPACE_DIR", "CLAUDE_PROJECT_DIR"]

DEFAULT_EMAIL = "pubmed-search@example.com"
DEFAULT_DATA_DIR = str(Path.home() / ".pubmed-search-mcp")
DEFAULT_FULLTEXT_DEADLINE_SECONDS = 60.0
DEFAULT_TENANT_MAX_CONCURRENCY = 8
DEFAULT_PIPELINE_RUN_TIMEOUT_SECONDS = 120.0
DEFAULT_PIPELINE_MAX_EXTERNAL_CALLS = 40


class AppSettings(BaseSettings):
    """Normalized settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    ncbi_email: str = Field(default=DEFAULT_EMAIL, alias="NCBI_EMAIL")
    ncbi_api_key: str | None = Field(default=None, alias="NCBI_API_KEY")

    data_dir: str = Field(default=DEFAULT_DATA_DIR, alias="PUBMED_DATA_DIR")
    # Effective workspace root: PUBMED_WORKSPACE_DIR, else the project directory
    # Claude Code exports to the MCP servers it launches. Empty values count as unset.
    workspace_dir: str | None = Field(default=None, alias="PUBMED_WORKSPACE_DIR")
    claude_project_dir: str | None = Field(default=None, alias="CLAUDE_PROJECT_DIR")
    notes_dir: str | None = Field(default=None, alias="PUBMED_NOTES_DIR")
    local_allow_container_bind: bool = Field(default=False, alias="PUBMED_LOCAL_ALLOW_CONTAINER_BIND")
    disabled_sources_raw: str = Field(default="", alias="PUBMED_SEARCH_DISABLED_SOURCES")
    artifact_include_local_paths: bool = Field(default=False, alias="PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS")
    fulltext_prefetch_limit: int = Field(
        default=3,
        alias="PUBMED_FULLTEXT_PREFETCH_LIMIT",
        ge=0,
        le=3,
    )
    # Overall get_fulltext budget; sources not started in time are reported as skipped.
    fulltext_deadline_seconds: float = Field(
        default=DEFAULT_FULLTEXT_DEADLINE_SECONDS,
        alias="PUBMED_FULLTEXT_DEADLINE_SECONDS",
        ge=10,
        le=600,
    )
    # NCBI's copies of PMC full text (Open Access files, efetch db=pmc), read before Europe PMC's, and its
    # esummary identifier lookup. Off means Europe PMC only; the name is from when NCBI was asked second.
    fulltext_ncbi_pmc_fallback: bool = Field(default=True, alias="PUBMED_FULLTEXT_NCBI_PMC_FALLBACK")
    # Public PMC article page, read only for explicit single-article get_fulltext requests
    # (never by search prefetch or batch paths) when the XML sources yield no body.
    fulltext_pmc_html: bool = Field(default=True, alias="PUBMED_FULLTEXT_PMC_HTML")
    # Rolling hourly caps on PMC article-page fetches (cache hits do not count).
    fulltext_pmc_html_hourly_limit: int = Field(
        default=60, alias="PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT", ge=1, le=3_600
    )
    fulltext_pmc_html_tenant_hourly_limit: int = Field(
        default=20, alias="PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT", ge=1, le=3_600
    )
    # Extra local roots (os.pathsep-separated) from which register_fulltext may read files,
    # in addition to the workspace, notes directory and tenant data directory.
    fulltext_intake_roots_raw: str = Field(default="", alias="PUBMED_FULLTEXT_INTAKE_ROOTS")
    pipeline_run_timeout_seconds: float = Field(
        default=DEFAULT_PIPELINE_RUN_TIMEOUT_SECONDS,
        alias="PUBMED_PIPELINE_RUN_TIMEOUT_SECONDS",
        gt=0,
        le=3_600,
    )
    pipeline_max_external_calls: int = Field(
        default=DEFAULT_PIPELINE_MAX_EXTERNAL_CALLS,
        alias="PUBMED_PIPELINE_MAX_EXTERNAL_CALLS",
        ge=1,
        le=1_000,
    )

    # Public tool surface: "full" (every tool) or "core" (agent research core).
    # Unset leaves the choice to the launcher: core for stdio, full for HTTP.
    tool_profile: Literal["full", "core"] | None = Field(default=None, alias="PUBMED_TOOL_PROFILE")

    # Multi-agent deployment: auth, tenant isolation, and per-tenant fairness.
    auth_tokens_raw: str = Field(default="", alias="PUBMED_AUTH_TOKENS")
    auth_required: bool = Field(default=False, alias="PUBMED_AUTH_REQUIRED")
    auth_issuer_url: str = Field(default="", alias="PUBMED_AUTH_ISSUER_URL")
    auth_resource_server_url: str = Field(default="", alias="PUBMED_AUTH_RESOURCE_SERVER_URL")
    server_mode: Literal["local", "service"] = Field(default="local", alias="PUBMED_SERVER_MODE")
    allowed_hosts_raw: str = Field(default="", alias="PUBMED_ALLOWED_HOSTS")
    allowed_origins_raw: str = Field(default="", alias="PUBMED_ALLOWED_ORIGINS")
    trusted_proxy_ips_raw: str = Field(default="", alias="PUBMED_TRUSTED_PROXY_IPS")
    # Off: user-influenced URLs are connected to by checked address, which most forward proxies refuse.
    trust_outbound_proxy: bool = Field(default=False, alias="PUBMED_TRUST_OUTBOUND_PROXY")
    tenant_isolation: bool = Field(default=True, alias="PUBMED_TENANT_ISOLATION")
    tenant_max_concurrency: int = Field(
        default=DEFAULT_TENANT_MAX_CONCURRENCY,
        alias="PUBMED_TENANT_MAX_CONCURRENCY",
    )

    crossref_email: str | None = Field(default=None, alias="CROSSREF_EMAIL")
    unpaywall_email: str | None = Field(default=None, alias="UNPAYWALL_EMAIL")
    openalex_api_key: SecretStr | None = Field(default=None, alias="OPENALEX_API_KEY")
    semantic_scholar_api_key: SecretStr | None = Field(default=None, alias="SEMANTIC_SCHOLAR_API_KEY")
    core_api_key: str | None = Field(default=None, alias="CORE_API_KEY")

    openurl_enabled: bool = Field(default=True, alias="OPENURL_ENABLED")
    openurl_resolver: str = Field(default="", alias="OPENURL_RESOLVER")
    openurl_preset: str = Field(default="", alias="OPENURL_PRESET")

    # Institutional direct/EZproxy fulltext access (Phase 1 + Phase 2)
    institutional_direct_fetch: bool = Field(default=True, alias="INSTITUTIONAL_DIRECT_FETCH")
    ezproxy_enabled: bool = Field(default=False, alias="EZPROXY_ENABLED")
    ezproxy_host: str = Field(default="", alias="EZPROXY_HOST")
    ezproxy_cookie_file: str = Field(default="", alias="EZPROXY_COOKIE_FILE")
    ezproxy_cookie: str = Field(default="", alias="EZPROXY_COOKIE")

    scopus_enabled: bool = Field(default=False, alias="SCOPUS_ENABLED")
    scopus_api_key: str | None = Field(default=None, alias="SCOPUS_API_KEY")
    scopus_insttoken: str | None = Field(default=None, alias="SCOPUS_INSTTOKEN")

    web_of_science_enabled: bool = Field(default=False, alias="WEB_OF_SCIENCE_ENABLED")
    web_of_science_api_key: str | None = Field(default=None, alias="WEB_OF_SCIENCE_API_KEY")

    # ClinicalKey AI is an entitlement- and contract-gated application data plane.
    # It is deliberately separate from unified-search source configuration.
    clinicalkey_ai_enabled: bool = Field(default=False, alias="CLINICALKEY_AI_ENABLED")
    clinicalkey_ai_entitlement_confirmed: bool = Field(
        default=False,
        alias="CLINICALKEY_AI_ENTITLEMENT_CONFIRMED",
    )
    clinicalkey_ai_contract_acknowledged: bool = Field(
        default=False,
        alias="CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED",
    )
    clinicalkey_ai_client_id: str | None = Field(default=None, alias="CLINICALKEY_AI_CLIENT_ID")
    clinicalkey_ai_client_secret: SecretStr | None = Field(
        default=None,
        alias="CLINICALKEY_AI_CLIENT_SECRET",
    )

    # Local MeSH vocabulary. "hybrid" uses the local copy when it is installed
    # and fresh, otherwise NCBI E-utilities; "local" never queries NCBI for
    # MeSH; "network" keeps every MeSH lookup on E-utilities.
    mesh_resolver: Literal["local", "hybrid", "network"] = Field(default="hybrid", alias="PUBMED_MESH_RESOLVER")
    mesh_dir: str | None = Field(default=None, alias="PUBMED_MESH_DIR")
    mesh_auto_update: bool = Field(default=True, alias="PUBMED_MESH_AUTO_UPDATE")
    mesh_update_interval_hours: float = Field(default=24.0, alias="PUBMED_MESH_UPDATE_INTERVAL_HOURS", ge=1, le=24 * 31)
    mesh_max_age_days: int = Field(default=45, alias="PUBMED_MESH_MAX_AGE_DAYS", ge=1, le=400)
    mesh_year: int | None = Field(default=None, alias="PUBMED_MESH_YEAR", ge=2000, le=2100)

    # Largest search response, in characters, that a host shows inline. Above it
    # unified_search steps record detail down (full -> summary -> compact -> list)
    # and then omits the lowest-ranked records, saying so; 0 disables the budget.
    # Claude Code shows about 25,000 tokens per tool result. Dense JSON runs
    # 2.5-3 characters per token: in the R1 harness a 41,000-character result
    # was shown and a 63,000-character one was saved to a file instead.
    response_budget_chars: int = Field(default=45_000, alias="PUBMED_RESPONSE_BUDGET_CHARS", ge=0, le=2_000_000)
    # Shared cache of public PubMed records (fetch_details) under
    # <data dir>/public/records.sqlite, with in-flight coalescing; "off" reads
    # PubMed every time. Retraction-sensitive checks always read fresh records.
    record_cache: bool = Field(default=True, alias="PUBMED_RECORD_CACHE")
    record_cache_ttl_hours: float = Field(default=24.0, alias="PUBMED_RECORD_CACHE_TTL_HOURS", ge=0, le=8760)

    # Optional decision model: a laya-serve compatible endpoint answering typed
    # questions (screening priority, study design of unindexed records). Unset
    # means off and every caller behaves as without a model. Loopback only
    # unless PUBMED_DECISION_MODEL_ALLOW_REMOTE is set, since record text is sent.
    decision_model_url: str | None = Field(default=None, alias="PUBMED_DECISION_MODEL_URL")
    decision_model_name: str = Field(default="english", alias="PUBMED_DECISION_MODEL_NAME", min_length=1)
    # study_design is opt-in: zero-shot answers measured too inaccurate to fill designs by default.
    decision_model_points: str = Field(default="screening_priority", alias="PUBMED_DECISION_MODEL_POINTS")
    # Per request of 16 records; laya on a 4-vCPU CPU needs about 8-12 s for one.
    decision_model_timeout_seconds: float = Field(
        default=30.0, alias="PUBMED_DECISION_MODEL_TIMEOUT_SECONDS", gt=0, le=300
    )
    # A model-named study design is used only at or above this probability.
    decision_model_design_min_probability: float = Field(
        default=0.9, alias="PUBMED_DECISION_MODEL_DESIGN_MIN_PROBABILITY", gt=0, le=1
    )
    decision_model_allow_remote: bool = Field(default=False, alias="PUBMED_DECISION_MODEL_ALLOW_REMOTE")
    decision_model_api_key: SecretStr | None = Field(default=None, alias="PUBMED_DECISION_MODEL_API_KEY")
    # Local deciders that order the evidence-ledger screening queue (no service,
    # no download): "lexical" ranks by BM25 against the ledger question until the
    # ledger holds an include and an exclude, "learned" then retrains a classifier
    # on the ledger's own decisions. "off" keeps insertion order (or the decision
    # model's order alone when one is configured).
    screening_deciders: str = Field(default="lexical,learned", alias="PUBMED_SCREENING_DECIDERS")
    # Local study-design classifier for chronicle records PubMed has not indexed
    # yet, trained on the population's own indexed records; "off" disables it.
    design_classifier: bool = Field(default=True, alias="PUBMED_DESIGN_CLASSIFIER")

    scheduler_enabled: bool = Field(default=True, alias="PUBMED_SCHEDULER_ENABLED")
    scheduler_timezone: str = Field(default="UTC", alias="PUBMED_SCHEDULER_TIMEZONE")
    scheduler_coalesce: bool = Field(default=True, alias="PUBMED_SCHEDULER_COALESCE")
    scheduler_max_instances: int = Field(default=1, alias="PUBMED_SCHEDULER_MAX_INSTANCES")
    scheduler_misfire_grace_seconds: int = Field(
        default=3600,
        alias="PUBMED_SCHEDULER_MISFIRE_GRACE_SECONDS",
    )

    @field_validator(
        "ncbi_email",
        "data_dir",
        "disabled_sources_raw",
        "openurl_resolver",
        "openurl_preset",
        "ezproxy_host",
        "ezproxy_cookie_file",
        "ezproxy_cookie",
        "scheduler_timezone",
        "auth_tokens_raw",
        "auth_issuer_url",
        "auth_resource_server_url",
        "allowed_hosts_raw",
        "allowed_origins_raw",
        "trusted_proxy_ips_raw",
        mode="before",
    )
    @classmethod
    def _strip_strings(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator(
        "ncbi_api_key",
        "workspace_dir",
        "claude_project_dir",
        "notes_dir",
        "crossref_email",
        "unpaywall_email",
        "openalex_api_key",
        "semantic_scholar_api_key",
        "core_api_key",
        "scopus_api_key",
        "scopus_insttoken",
        "web_of_science_api_key",
        "clinicalkey_ai_client_id",
        "clinicalkey_ai_client_secret",
        "mesh_dir",
        mode="before",
    )
    @classmethod
    def _strip_optional_strings(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("server_mode", "tool_profile", mode="before")
    @classmethod
    def _normalize_server_mode(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    _workspace_dir_source: WorkspaceDirSource | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _resolve_workspace_dir(self) -> AppSettings:
        """Apply the workspace precedence: PUBMED_WORKSPACE_DIR, then CLAUDE_PROJECT_DIR."""
        if self.workspace_dir:
            self._workspace_dir_source = "PUBMED_WORKSPACE_DIR"
        elif self.claude_project_dir:
            self.workspace_dir = self.claude_project_dir
            self._workspace_dir_source = "CLAUDE_PROJECT_DIR"
        return self

    @property
    def workspace_dir_source(self) -> WorkspaceDirSource | None:
        """Environment variable that supplied ``workspace_dir``, or None when unset."""
        return self._workspace_dir_source

    @property
    def fulltext_intake_roots(self) -> tuple[str, ...]:
        """Extra local directories ``register_fulltext`` may read (os.pathsep-separated)."""
        return tuple(part.strip() for part in self.fulltext_intake_roots_raw.split(os.pathsep) if part.strip())

    @property
    def mesh_root(self) -> Path:
        """Directory of the local MeSH installation (public vocabulary, shared by all tenants)."""
        return Path(self.mesh_dir).expanduser() if self.mesh_dir else Path(self.data_dir).expanduser() / "mesh"

    @field_validator("screening_deciders", mode="before")
    @classmethod
    def _check_screening_deciders(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        names = {part.strip().lower() for part in value.split(",") if part.strip()}
        if names in ({"off"}, {"none"}, set()):
            return "off"
        unknown = names - {"lexical", "learned"}
        if unknown:
            msg = f"PUBMED_SCREENING_DECIDERS: unknown decider(s) {', '.join(sorted(unknown))}; use lexical, learned or off"
            raise ValueError(msg)
        return ",".join(name for name in ("lexical", "learned") if name in names)

    @field_validator("mesh_resolver", mode="before")
    @classmethod
    def _normalize_mesh_resolver(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def disabled_sources(self) -> tuple[str, ...]:
        """Exact canonical source keys from PUBMED_SEARCH_DISABLED_SOURCES."""
        return self._csv_values(self.disabled_sources_raw)

    @staticmethod
    def _csv_values(raw: str) -> tuple[str, ...]:
        """Return non-empty comma-separated configuration values."""
        return tuple(value.strip() for value in raw.split(",") if value.strip())

    @property
    def allowed_hosts(self) -> tuple[str, ...]:
        """Host-header allowlist for MCP HTTP transports."""
        return self._csv_values(self.allowed_hosts_raw)

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        """Origin-header allowlist for MCP HTTP transports."""
        return self._csv_values(self.allowed_origins_raw)

    @property
    def trusted_proxy_ips(self) -> tuple[str, ...]:
        """Proxy addresses allowed to supply forwarded headers."""
        return self._csv_values(self.trusted_proxy_ips_raw)


def load_settings() -> AppSettings:
    """Load settings from the current environment without caching."""
    return AppSettings()


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """Get cached application settings."""
    return load_settings()


def reset_settings_cache() -> None:
    """Clear the cached settings instance."""
    get_settings.cache_clear()
