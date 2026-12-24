"""Request normalization for unified search.

Design:
    This module converts raw tool parameters into a stable request object used
    by planning and execution stages. It is the boundary where parsing of
    filters and options becomes explicit state.

Maintenance:
    Keep parameter normalization here rather than scattering it across planner
    and executor modules. When adding new unified_search options, extend the
    request dataclass and normalization path together.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pubmed_search.application.pipeline.config_parser import MAX_PIPELINE_CONFIG_CHARS
from pubmed_search.application.search.pubmed_query import pubmed_query
from pubmed_search.application.search.query_validator import pubmed_field_tags
from pubmed_search.application.search.question_wording import has_search_operators
from pubmed_search.domain.value_objects.pubmed_filters import PUBMED_SCOPE_FILTER_KEYS
from pubmed_search.shared.credential_sanitizer import contains_credential_material
from pubmed_search.shared.exceptions import PublicRequestError

from .helpers import _parse_filters_detailed, _parse_options_detailed

MAX_UNIFIED_QUERY_CHARS = 4_096
MAX_UNIFIED_SOURCES_CHARS = 1_024
MAX_UNIFIED_FILTERS_CHARS = 4_096
MAX_UNIFIED_OPTIONS_CHARS = 2_048
MAX_UNIFIED_PIPELINE_CHARS = MAX_PIPELINE_CONFIG_CHARS
MAX_UNIFIED_STOP_AT_CHARS = 200

_INPUT_CHAR_LIMITS = {
    "query": MAX_UNIFIED_QUERY_CHARS,
    "sources": MAX_UNIFIED_SOURCES_CHARS,
    "filters": MAX_UNIFIED_FILTERS_CHARS,
    "options": MAX_UNIFIED_OPTIONS_CHARS,
    "pipeline": MAX_UNIFIED_PIPELINE_CHARS,
    "stop_at": MAX_UNIFIED_STOP_AT_CHARS,
}

RecordDetail = Literal["summary", "full", "compact", "list"]
#: Above this many requested records the default detail is one line per record:
#: a request that large is a scan, and native agents scan titles (R1 harness).
SCAN_LIMIT = 20


def validate_unified_search_input_envelope(
    *,
    query: str,
    limit: int = 10,
    sources: str | None = None,
    ranking: str = "balanced",
    output_format: str = "markdown",
    filters: str | None = None,
    options: str | None = None,
    pipeline: str | None = None,
    stop_at: str = "",
    fulltext: str = "off",
) -> None:
    """Reject unsafe or unbounded raw values before journaling and parsing.

    Normalization still owns semantic validation.  This preflight is the
    resource and credential boundary shared by normal and pipeline modes, so
    oversized YAML and credential-bearing composite parameters never reach a
    parser, provider, or durable replay record in raw form.
    """

    if isinstance(limit, bool) or not isinstance(limit, int):
        msg = "limit must be an integer from 1 to 100"
        raise ValueError(msg)  # noqa: TRY004 - stable tool-boundary validation contract
    if not 1 <= limit <= 100:
        msg = "limit must be between 1 and 100"
        raise ValueError(msg)

    values = {
        "query": query,
        "sources": sources,
        "ranking": ranking,
        "output_format": output_format,
        "filters": filters,
        "options": options,
        "pipeline": pipeline,
        "stop_at": stop_at,
        "fulltext": fulltext,
    }
    for field_name, value in values.items():
        if value is None:
            continue
        if not isinstance(value, str):
            msg = f"{field_name} must be a string"
            raise ValueError(msg)  # noqa: TRY004 - stable tool-boundary validation contract
        char_limit = _INPUT_CHAR_LIMITS.get(field_name, 64)
        if len(value) > char_limit:
            msg = f"{field_name} exceeds the maximum length of {char_limit} characters"
            raise ValueError(msg)
        if contains_credential_material(value):
            msg = (
                f"{field_name} appears to contain credential material; "
                "remove secrets and use server environment configuration"
            )
            raise ValueError(msg)

    if ranking not in {"balanced", "impact", "recency", "quality"}:
        msg = f"unsupported ranking mode: {ranking}"
        raise ValueError(msg)
    if output_format not in {"markdown", "json", "toon"}:
        msg = f"unsupported output format: {output_format}"
        raise ValueError(msg)
    if fulltext not in {"off", "prefetch"}:
        raise ValueError("fulltext must be 'off' or 'prefetch'")
    if pipeline and fulltext != "off":
        raise ValueError("fulltext='prefetch' is supported for normal searches; use fulltext='off' with a pipeline")
    if pipeline and options is not None and any(token.strip() == "exclude_seen" for token in options.split(",")):
        parsed_options, diagnostics = _parse_options_detailed(options)
        if parsed_options.get("exclude_seen"):
            diagnostics = (*diagnostics, "option 'exclude_seen' is not supported with pipeline")
        if diagnostics:
            raise ValueError("Invalid unified_search input: " + "; ".join(diagnostics))


@dataclass(frozen=True)
class UnifiedSearchRequest:
    """Normalized request parameters for the unified search tool."""

    query: str
    limit: int
    sources: str | None
    ranking: Literal["balanced", "impact", "recency", "quality"]
    output_format: Literal["markdown", "json", "toon"]
    pipeline: str | None
    min_year: int | None
    max_year: int | None
    age_group: str | None
    sex: str | None
    species: str | None
    language: str | None
    clinical_query: str | None
    include_oa_links: bool
    show_analysis: bool
    include_rank_scores: bool
    include_preprints: bool
    include_clinical_trials: bool
    counts_first: bool
    native_semantic: bool
    systematic_search: bool
    compact_output: bool
    include_next_tools: bool
    include_section_provenance: bool
    exclude_detected_preprints: bool
    auto_relax: bool
    deep_search: bool
    fulltext: Literal["off", "prefetch"] = "off"
    exclude_seen: bool = False
    # Automatic correction of MeSH clauses PubMed cannot resolve; independent of auto_relax.
    mesh_correction: bool = True
    seen_pmids: frozenset[str] = frozenset()
    seen_dois: frozenset[str] = frozenset()
    seen_search_count: int | None = None
    # Article detail in structured (JSON/TOON) responses: "summary" is the
    # agent-sized default, "full" (options="full_records") the complete record
    # and "compact" (options="compact") the minimal preview.
    record_detail: RecordDetail = "summary"
    # options="hybrid": fuse PubMed, full-text and semantic channels by provider rank.
    hybrid: bool = False
    # options="all": PubMed's complete result set for the query, persisted as an
    # exhaustive pipeline run and returned as pages of one-line records.
    all_records: bool = False
    # options="all,pmids": that set as PMIDs alone.
    pmids_only: bool = False
    # options="purpose:<name>": run the purpose's searches into an evidence ledger.
    purpose: str | None = None
    # What PubMed is given for ``query`` (see ``pubmed_query``); "" when it is given ``query`` itself.
    rewritten_query: str = ""
    # Hybrid only, opt-in: keep a share of slots for records PubMed did not
    # return. Off by default: the live pilot benchmark lost recall with it on.
    breadth_quota: bool = False

    @property
    def retrieval_mode(self) -> Literal["auto", "semantic", "systematic"]:
        """Return the provider-neutral retrieval policy for source adapters."""

        if self.native_semantic:
            return "semantic"
        if self.systematic_search:
            return "systematic"
        return "auto"

    @property
    def pubmed_query(self) -> str:
        """The caller's query in the form PubMed reads as it is meant."""
        return self.rewritten_query or self.query

    @property
    def runs_as_written(self) -> bool:
        """Whether the query itself (field tags, Boolean operators) is why nothing broadens it."""
        return not self.auto_relax and has_search_operators(self.query)

    @property
    def advanced_filters(self) -> dict[str, str]:
        """The PubMed scope filters this request sets, in vocabulary order."""
        return {key: value for key in PUBMED_SCOPE_FILTER_KEYS if (value := getattr(self, key)) is not None}


def normalize_unified_search_request(
    *,
    query: str,
    limit: int = 10,
    sources: str | None = None,
    ranking: Literal["balanced", "impact", "recency", "quality"] = "balanced",
    output_format: Literal["markdown", "json", "toon"] = "markdown",
    filters: str | None = None,
    options: str | None = None,
    pipeline: str | None = None,
    fulltext: Literal["off", "prefetch"] = "off",
) -> UnifiedSearchRequest:
    """Normalize raw tool parameters into a request object."""
    validate_unified_search_input_envelope(
        query=query,
        limit=limit,
        sources=sources,
        ranking=ranking,
        output_format=output_format,
        filters=filters,
        options=options,
        pipeline=pipeline,
        fulltext=fulltext,
    )
    normalized_query = (
        query.strip().replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    )
    if not normalized_query:
        msg = "Empty query"
        raise ValueError(msg)
    if contains_credential_material(normalized_query):
        msg = "query appears to contain credential material; remove secrets and use server environment configuration"
        raise ValueError(msg)

    parsed_filters, filter_diagnostics = _parse_filters_detailed(filters)
    parsed_options, option_diagnostics = _parse_options_detailed(options)
    diagnostics = (*filter_diagnostics, *option_diagnostics)
    if diagnostics:
        msg = "Invalid unified_search input: " + "; ".join(diagnostics)
        raise ValueError(msg)
    native_semantic = parsed_options.get("native_semantic", False)
    systematic_search = parsed_options.get("systematic_search", False)
    if native_semantic and systematic_search:
        msg = "options 'native_semantic' and 'systematic' are mutually exclusive"
        raise ValueError(msg)
    hybrid = parsed_options.get("hybrid", False)
    if hybrid and (native_semantic or systematic_search):
        msg = "option 'hybrid' cannot be combined with 'native_semantic' or 'systematic'"
        raise ValueError(msg)
    if hybrid and pipeline:
        msg = "option 'hybrid' is not supported with pipeline"
        raise ValueError(msg)
    compact_output = parsed_options.get("compact_output", False)
    full_records = parsed_options.get("full_records", False)
    if compact_output and full_records:
        msg = "options 'compact' and 'full_records' are mutually exclusive"
        raise ValueError(msg)
    list_records = parsed_options.get("list_records", False)
    summary_records = parsed_options.get("summary_records", False)
    explicit = [
        name
        for name, on in (
            ("compact", compact_output),
            ("full_records", full_records),
            ("list", list_records),
            ("summary", summary_records),
        )
        if on
    ]
    if len(explicit) > 1:
        msg = f"options {', '.join(repr(name) for name in explicit)} are mutually exclusive"
        raise ValueError(msg)
    record_detail: RecordDetail = (
        "compact"
        if compact_output
        else "full"
        if full_records
        else "list"
        if list_records or (not summary_records and isinstance(limit, int) and limit > SCAN_LIMIT)
        else "summary"
    )
    pmids_only = parsed_options.get("pmids_only", False)
    all_records = parsed_options.get("all_records", False) or pmids_only
    if all_records:
        conflicting = [
            name
            for name, present in (
                ("hybrid", hybrid),
                ("native_semantic", native_semantic),
                ("systematic", systematic_search),
                ("full_records", full_records),
                ("compact", compact_output),
            )
            if present
        ]
        if conflicting:
            msg = (
                f"option 'all' cannot be combined with {', '.join(conflicting)}. It lists every record with its types, "
                "integrity and citations; for abstracts and all fields run options='all' alone, then "
                "fetch_article_details(pmids=...) or prepare_export(pipeline_run=...)"
            )
            raise ValueError(msg)
        if pipeline:
            msg = "option 'all' is not supported with pipeline"
            raise ValueError(msg)
        if sources is not None and sources.strip() != "pubmed":
            msg = "option 'all' lists PubMed's complete result set: use sources='pubmed' or omit sources"
            raise ValueError(msg)

    scoped_filters = [name for name in PUBMED_SCOPE_FILTER_KEYS if parsed_filters.get(name)]
    if all_records and scoped_filters:
        msg = (
            f"option 'all' keeps only year filters; express {', '.join(scoped_filters)} in the query "
            "(for example humans[mh], english[la], aged[mh]) so the complete set matches the scope"
        )
        raise ValueError(msg)
    purposes = [
        name for name in ("counter", "conflict", "consensus", "evolution") if parsed_options.get(f"purpose_{name}")
    ]
    purpose = purposes[0] if purposes else None
    if len(purposes) > 1:
        msg = "choose one purpose option per search"
        raise ValueError(msg)
    if purpose is not None:
        others = [
            name
            for name, present in (
                ("all", all_records),
                ("hybrid", hybrid),
                ("native_semantic", native_semantic),
                ("systematic", systematic_search),
                ("pipeline", bool(pipeline)),
            )
            if present
        ]
        if others:
            msg = f"option 'purpose:{purpose}' cannot be combined with {', '.join(others)}"
            raise ValueError(msg)
        if sources is not None and sources.strip() != "pubmed":
            msg = f"option 'purpose:{purpose}' searches PubMed: use sources='pubmed' or omit sources"
            raise ValueError(msg)
        if scoped_filters:
            msg = (
                f"option 'purpose:{purpose}' keeps only year filters; express {', '.join(scoped_filters)} "
                "in the query (for example humans[mh], english[la])"
            )
            raise ValueError(msg)

    # Explicit provider-native retrieval is already a complete retrieval plan;
    # do not silently multiply it through semantic-expansion strategies.
    explicit_provider_mode = native_semantic or systematic_search

    include_preprints = parsed_options.get("include_preprints", False)
    source_tokens = () if sources is None else sources.split(",")
    explicit_sources = {token for token in source_tokens if token and not token.startswith("-")}
    rewritten_query = ""
    if not pipeline and "-pubmed" not in source_tokens and (explicit_sources or {"auto"}) & {"pubmed", "auto", "all"}:
        try:
            rewritten_query = pubmed_query(normalized_query)
        except PublicRequestError as exc:
            # Where another source or the trial registry can answer, PubMed's part reports this refusal itself.
            only_pubmed = explicit_sources == {"pubmed"} or all_records or pubmed_field_tags(normalized_query)
            if purpose or (only_pubmed and not parsed_options.get("include_clinical_trials")):
                raise PublicRequestError(f"query: {exc}") from None
    explicitly_selected_preprints = bool(explicit_sources & {"arxiv", "medrxiv", "biorxiv"})
    return UnifiedSearchRequest(
        query=normalized_query,
        rewritten_query=rewritten_query,
        limit=limit,
        sources=sources,
        ranking=ranking,
        output_format=output_format,
        pipeline=pipeline,
        min_year=parsed_filters.get("min_year"),
        max_year=parsed_filters.get("max_year"),
        age_group=parsed_filters.get("age_group"),
        sex=parsed_filters.get("sex"),
        species=parsed_filters.get("species"),
        language=parsed_filters.get("language"),
        clinical_query=parsed_filters.get("clinical_query"),
        include_oa_links=parsed_options.get("include_oa_links", True),
        show_analysis=parsed_options.get("show_analysis", True),
        include_rank_scores=parsed_options.get("include_rank_scores", True),
        include_preprints=include_preprints,
        include_clinical_trials=parsed_options.get("include_clinical_trials", False),
        counts_first=parsed_options.get("counts_first", False),
        native_semantic=native_semantic,
        systematic_search=systematic_search,
        compact_output=compact_output,
        include_next_tools=parsed_options.get("include_next_tools", True),
        include_section_provenance=parsed_options.get("include_section_provenance", True),
        exclude_detected_preprints=not (
            include_preprints
            or explicitly_selected_preprints
            or parsed_options.get("include_detected_preprints", False)
        ),
        # A systematic plan is a reproducibility contract.  Replacing an empty
        # Boolean federation with a broader PubMed-only query would silently
        # change both recall semantics and source provenance.
        # Field tags and Boolean operators state exactly what to match, so such a
        # query is broadened only with options="relax".
        auto_relax=False
        if systematic_search
        else parsed_options.get("auto_relax", not has_search_operators(normalized_query)),
        deep_search=False if explicit_provider_mode else parsed_options.get("deep_search", True),
        hybrid=hybrid,
        all_records=all_records,
        pmids_only=pmids_only,
        purpose=purpose,
        breadth_quota=parsed_options.get("breadth_quota", False),
        fulltext=fulltext,
        exclude_seen=parsed_options.get("exclude_seen", False),
        mesh_correction=parsed_options.get("mesh_correction", True),
        record_detail=record_detail,
    )


__all__ = [
    "MAX_UNIFIED_PIPELINE_CHARS",
    "MAX_UNIFIED_QUERY_CHARS",
    "SCAN_LIMIT",
    "RecordDetail",
    "UnifiedSearchRequest",
    "normalize_unified_search_request",
    "validate_unified_search_input_envelope",
]
