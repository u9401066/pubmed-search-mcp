<!-- Generated from docs/guides/INTEGRATIONS.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# Integrations & Operations Guide

The complete operator-facing extension of the README: choose a runtime contract,
connect an AI client, configure the multi-source and browser brokers, verify the
modern MCP SDK v2 protocol, and recover common failures.

> **Quick Start**: For minimal configuration snippets, see the main [README.md](#/overview#configuration).

---

## Table of Contents

- [Integrations & Operations Guide](#integrations--operations-guide)
  - [Table of Contents](#table-of-contents)
  - [Runtime and Transport Contracts](#runtime-and-transport-contracts)
    - [MCP SDK v2 Protocol Baseline](#mcp-sdk-v2-protocol-baseline)
    - [stdio (Default)](#stdio-default)
    - [Local Loopback Streamable HTTP](#local-loopback-streamable-http)
    - [Multi-User Service](#multi-user-service-auth-and-tenant-isolation)
    - [Auxiliary HTTP APIs](#auxiliary-http-apis)
    - [Python SDK Facade](#python-sdk-facade)
    - [Persistent Artifact Retrieval](#persistent-artifact-retrieval)
  - [Environment Variables](#environment-variables)
    - [Source Selection and Source Gating](#source-selection-and-source-gating)
    - [Commercial Connectors](#commercial-connectors)
    - [Getting API Keys](#getting-api-keys)
    - [Local MeSH vocabulary](#local-mesh-vocabulary)
  - [Client Configurations](#client-configurations)
    - [VS Code / Cursor](#vs-code--cursor)
    - [Claude Desktop](#claude-desktop)
    - [Claude Code](#claude-code)
    - [Zed AI](#zed-ai)
    - [OpenClaw 🦞](#openclaw-)
    - [Cline](#cline)
    - [Portable Agent Plugin and MCP Registry](#portable-agent-plugin-and-mcp-registry)
    - [Microsoft Copilot Studio](#microsoft-copilot-studio)
    - [Other MCP Clients](#other-mcp-clients)
  - [Verification \& Troubleshooting](#verification--troubleshooting)
    - [Quick Health Check](#quick-health-check)
    - [Common Issues](#common-issues)
    - [Debug Mode](#debug-mode)
  - [Advanced: Proxy \& Network](#advanced-proxy--network)
  - [Advanced: Docker Deployment](#advanced-docker-deployment)

---

## Runtime and Transport Contracts

Choose the trust boundary before choosing client-specific options:

![Client integration and deployment workflow](images/integration-deployment-workflow.svg)

| Contract | Entry point | State and network boundary |
| --- | --- | --- |
| **Local stdio** | `uvx pubmed-search-mcp` | One local OS user, durable local store, no MCP listening port |
| **Local loopback HTTP** | `pubmed-search-mcp-http --mode local --host 127.0.0.1` | Trusted single-user integration; MCP requests share the durable `default` tenant |
| **Multi-user service** | `pubmed-search-mcp-http --mode service` | Remote/team use behind HTTPS; bearer principal and Host/Origin allowlists are mandatory |

### MCP SDK v2 Protocol Baseline

This release uses `mcp>=2.2,<3` and the modern 2026-07-28 MCP request model.
A current HTTP client sends JSON-RPC `tools/list` and `tools/call` requests
directly; it does **not** begin with `initialize` and does not depend on
`Mcp-Session-Id`. Service clients must send their bearer credential on every
protected request. Legacy protocol compatibility, when used by an older client,
never becomes an identity, authorization, or persistence boundary.

Use Streamable HTTP for current remote clients. The legacy SSE transport remains
available only as a compatibility surface. See the
[MCP protocol update](https://blog.modelcontextprotocol.io/posts/2026-07-28/)
and the repository's [deployment smoke checklist](#/deployment#10-%E9%A9%97%E8%AD%89%E6%B8%85%E5%96%AE).

### stdio (Default)

The client spawns the server as a subprocess and communicates via stdin/stdout.
No networking configuration is needed. The stdio entry point always uses local
mode and never starts an HTTP listener. Use the separate canonical
`pubmed-search-mcp-http` entry point whenever an HTTP integration is required.

```bash
uvx pubmed-search-mcp
```

### Local Loopback Streamable HTTP

For a local connector or protocol smoke test:

```bash
# Local loopback HTTP
pubmed-search-mcp-http --mode local --transport streamable-http \
  --host 127.0.0.1 --port 8765

# Via run_copilot.py (canonical 46-tool Copilot Studio smoke)
uv run python run_copilot.py --port 8765
```

Both launchers expose the same strict registry. The Copilot smoke can therefore
validate complete discovery, `unified_search`, and canonical
`read_session(request={...})` recovery without maintaining a parallel tool set.

The MCP endpoint is available at `http://localhost:8765/mcp`. Do not change only
the bind address and treat this as a remote service. Explicit local mode is a
trusted single-user contract: its loopback MCP requests use the durable
`default` tenant, so `pmids="last"`, sessions, article cache, and exports survive
across requests and reconnects. The launcher-enforced loopback bind and
Host/Origin allowlists are the security boundary.

> **Note**: Legacy SSE (`--transport sse`) is retained for older integrations;
> new deployments should use Streamable HTTP.

### Multi-User Service (Auth and Tenant Isolation)

Service mode is fail closed. It refuses startup unless bearer credentials, the
public resource-server URL, and Host/Origin allowlists are all configured:

```bash
export PUBMED_SERVER_MODE=service
export PUBMED_AUTH_TOKENS="team-a:$(openssl rand -hex 32),team-b:$(openssl rand -hex 32)"
export PUBMED_AUTH_RESOURCE_SERVER_URL="https://mcp.example.org/mcp"
export PUBMED_AUTH_ISSUER_URL="https://mcp.example.org"  # optional; defaults to resource origin
export PUBMED_ALLOWED_HOSTS="mcp.example.org"
export PUBMED_ALLOWED_ORIGINS="https://mcp.example.org"
export PUBMED_TRUSTED_PROXY_IPS="127.0.0.1"  # only the actual TLS proxy
pubmed-search-mcp-http --mode service --transport streamable-http --host 0.0.0.0 --port 8765
```

Clients then present the token as a bearer credential:

```jsonc
{
  "servers": {
    "pubmed-search": {
      "type": "http",
      "url": "https://mcp.example.org/mcp",
      "headers": { "Authorization": "Bearer <your token>" }
    }
  }
}
```

Each authenticated principal gets its **own** session, article cache, search
history, `pmids="last"`, artifacts, exports, chronicles, pipelines and research workspaces. An MCP
transport session identifier is protocol lifecycle state, not tenant identity or
authorization, and never grants persistence.

Filesystem-facing capabilities are deliberately narrower for authenticated
service callers:

| Capability | Local stdio / loopback HTTP | Authenticated service |
| --- | --- | --- |
| Research workspaces | The source checkout stores records under the local data root | Workspaces and outstanding actions belong to the verified principal; reconnect with the same identity to resume |
| Saved pipelines | `workspace`, `global`, or `auto`; caller may load `file:path.yaml` | Tenant-derived store only; `auto` resolves below that principal's data root and `file:` reads are rejected |
| Literature notes | Caller may choose `output_dir` and `template_file` | Caller cannot choose host paths or read a template file; built-in formats write below `<tenant-root>/references/` |
| Scheduler | May be enabled for a trusted local process | Disabled by `docker-compose.service.yml`; future scheduling needs one leader/lease, not one scheduler per request worker |
| Institutional settings | Local user may configure the current server's access settings | Authenticated callers cannot mutate the server-owned, deployment-wide institutional configuration |
| Server-local paths | May be exposed explicitly to a trusted local client | Redacted by default; remote clients retrieve artifacts through `read_session` |

Institutional settings also reject mutations from anonymous HTTP and transport
session identities. Only the trusted default local operator may change the
deployment-wide resolver; remote callers may inspect its current configuration.

The word `workspace` never means a shared team directory in service mode. A
tenant-derived pipeline store intentionally drops the process-wide workspace
root so one principal cannot read another principal's repository files.
Authenticated service callers cannot read `file:` paths from the server
filesystem; save the pipeline in the current tenant store and load it by name.
They also cannot choose `output_dir` or `template_file` for notes; use a built-in
format in the principal-scoped `references/` directory.

For containers, use `docker-compose.yml` only as a single-user loopback demo and
`docker-compose.service.yml` for the authenticated, persistent, single-replica
service. See [DEPLOYMENT.md](#/deployment) for the complete contract.

### Auxiliary HTTP APIs

![Session cache and auxiliary HTTP API workflow](images/session-cache-and-http-api.svg)

Besides the primary MCP contract at `/mcp`, the packaged HTTP CLI exposes
auxiliary routes. Only liveness/readiness metadata is public in service mode;
tenant data and exports require the same bearer principal as MCP:

| Endpoint | Purpose |
| --- | --- |
| `/health` | Liveness probe (open) |
| `/ready` | Readiness probe: transport, whether auth is enforced, active tenant count (open) |
| `/api/cached_article/{pmid}` | Read one cached article, optionally fetch on miss |
| `/api/cached_articles?pmids=...` | Read multiple cached articles (at most 1,000 PMIDs; a malformed PMID or a larger batch returns 400) |
| `/api/session/summary` | Read current session summary |
| `/exports` | List opaque export ids belonging to the current local or authenticated tenant |
| `/download/{export_id}` | Download one opaque export id belonging to that tenant |

In service mode, `/api/*`, `/exports`, and `/download/*` require the same bearer
token as `/mcp` and return only that principal's data. `/health` and `/ready`
stay open for orchestrator probes. In explicit local mode these routes use the
same durable single-user `default` tenant as `/mcp`; in service mode an
anonymous request is always rejected and never falls back to local state.

This auxiliary API is a convenience for cache and session reads; it is **not** the
primary MCP tool contract. For agent tool discovery and normal runtime usage,
`/mcp` remains the canonical external interface.

### Python SDK Facade

For in-process Python integrations, use the SDK facade instead of importing MCP
tool modules or relying on auxiliary HTTP endpoints:

```python
from pubmed_search.api import PubMedSearchClient, PubMedSearchConfig

async with PubMedSearchClient(PubMedSearchConfig(email="your@email.com")) as client:
    result = await client.unified_search("remimazolam ICU sedation", limit=20)

    articles = result.articles
    source_counts = result.source_counts
    source_errors = result.source_errors
    filter_counts = result.result_filter_counts
```

Use `/mcp` for agent tool discovery and task-oriented MCP calls. Use
`pubmed_search.api` for Python package, notebook, or application code that wants
an in-process object contract.
The SDK composes the application use case directly and does not create MCP
session journals or artifacts. Use the MCP `unified_search` tool when durable
replay records and artifact locators are part of the workflow.
The async context closes the SDK-owned provider clients and HTTP pools; call
`await client.aclose()` during application shutdown when using a long-lived
client without `async with`.

### Persistent Artifact Retrieval

When session persistence is enabled, `unified_search` and `get_fulltext` write
complete reusable outputs to local artifact files and return a compact
`artifact` locator in the MCP response. Local path fields are redacted by
default; set `PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS=true` for local MCP clients
that should receive `local_path` and `manifest_path` directly. Remote clients
should use the MCP session facade:

```text
read_session(request={"action":"list_artifacts"})
read_session(request={"action":"artifact","locator":{"kind":"artifact_id","value":"..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_uri","value":"artifact://..."}})
read_session(request={"action":"artifact","locator":{"kind":"artifact_id","value":"..."},"artifact_file":"payload.json","offset":0,"max_chars":200000})
read_session(request={"action":"list_artifacts","include_local_paths":true})
```

`read_session(request={"action":"artifact",...})` reads existing artifact files only; it does
not repeat upstream source calls. Use `offset` and `max_chars` to page through a
large artifact from remote clients. `read_session` redacts local paths by
default; pass `include_local_paths=true` for local-server workflows.
The `local_path` and `manifest_path` fields are paths on the MCP server host,
not portable client paths. Full-text artifacts can contain copyrighted,
subscription, or institutionally accessed article text; keep redistribution and
retention aligned with the applicable publisher, license, and institutional
terms.
Large `get_fulltext` responses are capped inline when an artifact is available;
use `read_session(request={"action":"artifact","locator":{...}})` to retrieve the saved full content.

`unified_search` can also return partial source diagnostics without failing the
whole query. JSON responses use `source_errors`; markdown responses include a
`Source warnings` line. Semantic Scholar HTTP 429 warnings recommend setting
`SEMANTIC_SCHOLAR_API_KEY`, retrying later, or excluding the
source with `sources="auto,-semantic_scholar"` /
`PUBMED_SEARCH_DISABLED_SOURCES=semantic_scholar`. A `source_errors[]` entry with
`retryable: true` (also listed in `search_status.retryable_sources`) is a
transient network, timeout or HTTP 429/5xx failure; repeat the identical call
(`next_tools[0]`) before changing the query.

JSON/TOON `articles` are summary records by default (identifiers, title, year,
journal, first author and author count, publication types, a 400-character
abstract snippet, rank, source and open-access flags). Integrations that store
or import the article list, such as a reference manager, should request
`options="full_records"` or read the artifact `results.json` to get complete
records.

---

## Environment Variables

Semantic Scholar accepts the canonical `SEMANTIC_SCHOLAR_API_KEY` only.
If repeated 429 responses appear in Cline or other MCP clients, set a key or
temporarily disable the source with `PUBMED_SEARCH_DISABLED_SOURCES=semantic_scholar`.

Live provider queries and bulk datasets are intentionally separate. Semantic
Scholar release/manifest/diff inspection is an operator data-plane workflow;
it never downloads a dataset partition during `unified_search`. OpenAlex cursor
and native semantic modes are likewise bounded broker capabilities, while an
entire-corpus mirror must use the operator snapshot path. See
[Semantic Scholar data plane](#/semantic-scholar-api),
[OpenAlex search/data plane](#/openalex-api), and the
[ClinicalKey AI licensed boundary](#/clinicalkey-ai).

Provider-native execution stays behind the single literature-search facade:

```text
unified_search(query="treatment resistance",
               sources="openalex",
               options="native_semantic")

unified_search(query="melanoma AND immunotherapy",
               sources="openalex,semantic_scholar",
               options="systematic")
```

The flags are mutually exclusive and disable multi-strategy deep expansion.
Explicit unsupported source/mode pairs fail before I/O; automatic mode keeps
capable sources only. The per-source MCP `limit` stays at most 100. Inspect
`source_metadata` and the artifact's `query_strategy.json` for the actual
provider mode, compiled/canonical query, continuation, cost/rate fields, and
warnings. This bounded mode is not an exhaustive systematic-review claim.

| Variable | Required | Description | Default |
| --- | --- | --- | --- |
| `NCBI_EMAIL` | **Yes** | Email for NCBI API policy compliance | `pubmed-search@example.com` |
| `NCBI_API_KEY` | No | NCBI API key for higher rate limits (10 req/s vs 3 req/s) | — |
| `CORE_API_KEY` | No | [CORE API](https://core.ac.uk/services/api) key for open access search | — |
| `SEMANTIC_SCHOLAR_API_KEY` | No | Semantic Scholar `x-api-key`; improves live quota stability and is required to obtain dataset partition/diff URLs | — |
| `OPENALEX_API_KEY` | No | OpenAlex API key for a higher credit budget, and required for continuation cursors: without it a systematic OpenAlex search returns no cursor and reaches at most the first 10,000 records. Runtime decisions still use response rate/cost metadata | — |
| `CLINICALKEY_AI_ENABLED` | No | Enables only the default-off ClinicalKey application/data-plane adapter; it never adds an MCP tool/source | `false` |
| `CLINICALKEY_AI_ENTITLEMENT_CONFIRMED` | ClinicalKey adapter | Operator assertion that licensed API entitlement is active | `false` |
| `CLINICALKEY_AI_CONTRACT_ACKNOWLEDGED` | ClinicalKey adapter | Operator assertion that MCP/retention/use terms were reviewed for this deployment | `false` |
| `CLINICALKEY_AI_CLIENT_ID` | ClinicalKey adapter | OAuth client id held by the operator secret store | — |
| `CLINICALKEY_AI_CLIENT_SECRET` | ClinicalKey adapter | OAuth client secret; never logged or persisted | — |
| `CROSSREF_EMAIL` | No | Optional CrossRef polite-pool email override. Defaults to the runtime server contact email. | `NCBI_EMAIL`, CLI `--email`, or detected git email |
| `UNPAYWALL_EMAIL` | No | Optional Unpaywall email override. Defaults to the runtime server contact email. Unpaywall needs a real contact from one of these: the `pubmed-search@example.com` default and other placeholders are never sent, and the lookup then reports `configuration_required` instead of a result. | `NCBI_EMAIL`, CLI `--email`, or detected git email |
| `PUBMED_RESPONSE_BUDGET_CHARS` | No | Largest `unified_search` / `fetch_article_details` response, in characters, so hosts show it inline instead of saving it to a file. Above it the response drops JSON indentation, trims sections the search artifact keeps, steps record detail down (summary → compact → one-line list; an explicit `full_records` stays full) and only then omits the lowest-ranked records, all disclosed in `response_budget`. `get_fulltext` leaves out whole sections instead and names the call that returns them. `0` disables | `45000` |
| `PUBMED_RECORD_CACHE` | No | Shared cache of public PubMed records read by `fetch_details` (titles, abstracts, publication types) under `<PUBMED_DATA_DIR>/public/records.sqlite`, for every tenant and agent of the server, with `fetched_at` per record. Concurrent requests for one PMID share one upstream call. Only PMIDs and public record payloads are stored, never queries or tenants. `evidence_check` always reads fresh records. `off` reads PubMed every time | `on` |
| `PUBMED_RECORD_CACHE_TTL_HOURS` | No | Age after which a cached record is read from PubMed again (`0` keeps only request coalescing) | `24` |
| `PUBMED_DECISION_MODEL_URL` | No | Optional decision model: a [laya-serve](https://huggingface.co/convaiinnovations/laya) compatible endpoint (`/v1/systemone/batch`). Unset means off, and every tool behaves exactly as without it. It only orders `evidence_ledger` screening work (likely includes first, nothing excluded) and, when enabled, names designs PubMed has not indexed (`[model]`). Loopback only unless `PUBMED_DECISION_MODEL_ALLOW_REMOTE=true`, because record titles and abstracts are sent. Measured effect: [decision model report](reports/decision_model_difference_2026-12-09.md) | — |
| `PUBMED_DECISION_MODEL_POINTS` | No | Decision points the model answers: `screening_priority`, `study_design` (comma-separated). `study_design` is opt-in: zero-shot answers were too inaccurate on the records it would fill | `screening_priority` |
| `PUBMED_DECISION_MODEL_NAME` | No | Model name sent to the endpoint | `english` |
| `PUBMED_DECISION_MODEL_DESIGN_MIN_PROBABILITY` | No | Lowest answer probability at which a model-named study design is used; lower answers leave the design unknown | `0.9` |
| `PUBMED_DECISION_MODEL_TIMEOUT_SECONDS` | No | Timeout for one request of 16 records (at most 300); laya on a 4-vCPU CPU needs about 8–12 s. A model that fails on the first request is skipped and the caller proceeds without it; after a later failure the answers already received are kept | `30` |
| `PUBMED_DECISION_MODEL_ALLOW_REMOTE` | No | Allow a non-loopback endpoint | `false` |
| `PUBMED_DECISION_MODEL_API_KEY` | No | Bearer token for the endpoint; inject from a secret store | — |
| `PUBMED_SCREENING_DECIDERS` | No | Local deciders that order `evidence_ledger` screening batches, no service needed: `lexical` (BM25 against the ledger question until one include and one exclude exist), `learned` (a classifier retrained on the ledger's decisions from then on); `off` keeps insertion order, or the decision model's order alone when one is configured | `lexical,learned` |
| `PUBMED_DESIGN_CLASSIFIER` | No | Local study-design classifier for chronicle records that indexing and text patterns leave unclassified, trained on the population's indexed records and marked `[learned]` | `true` |
| `PUBMED_TOOL_PROFILE` | No | Which tools the server publishes. `core`: 14 research tools (`unified_search`, `generate_search_queries`, `analyze_search_query`, `fetch_article_details`, `find_related_articles`, `find_citing_articles`, `get_article_references`, `get_citation_metrics`, `get_fulltext`, `verify_reference_list`, `evidence_check`, `evidence_ledger`, `get_pipeline_history`, `pipeline_screening`) in about 60 KB of definitions. `full`: all 46 tools in about 170 KB. Both send instructions of at most 1,900 characters when a session starts. Next-tool suggestions never name an unpublished tool. Hosts that load tool definitions on demand lose little with `full`; hosts that put every definition in the context should keep `core` | `core` for the stdio command; `full` for the HTTP service, the Python SDK's `create_server()` and the Agent Plugin (its `mcp.json` sets it) |
| `PUBMED_SEARCH_DISABLED_SOURCES` | No | Comma-separated source keys to globally disable in unified_search and cross-search | — |
| `PUBMED_SERVER_MODE` | HTTP only | `local` for loopback development or `service` for fail-closed remote/team use | `local` |
| `PUBMED_LOCAL_ALLOW_CONTAINER_BIND` | No | Explicit local-container exception permitting an internal `0.0.0.0` bind; the host port must still publish only to loopback | `false` |
| `PUBMED_AUTH_TOKENS` | **Service: yes** | Comma-separated `principal:token` credentials; inject from a secret store | — |
| `PUBMED_AUTH_RESOURCE_SERVER_URL` | **Service: yes** | Public HTTPS MCP resource-server URL, including `/mcp` | — |
| `PUBMED_AUTH_ISSUER_URL` | No | Issuer advertised in auth metadata; defaults to the public resource URL origin | Resource URL origin |
| `PUBMED_ALLOWED_HOSTS` | **Service: yes** | Comma-separated public Host allowlist | Safe loopback defaults in local mode |
| `PUBMED_ALLOWED_ORIGINS` | **Service: yes** | Comma-separated HTTPS Origin allowlist | Safe loopback defaults in local mode |
| `PUBMED_TRUSTED_PROXY_IPS` | No | Exact reverse-proxy IP allowlist; empty means forwarded headers are not trusted | — |
| `PUBMED_TRUST_OUTBOUND_PROXY` | No | Read publisher pages, repository pages and PDFs through the proxy in `HTTPS_PROXY`. Off, the server connects to the address it has checked, which most forward proxies refuse, so these full-text routes fail behind one; after two hosts could not be reached this way, the other links are not tried for a minute, unless the proxy has opened a checked address before. The hosts this package calls by a fixed address (PMC pages and Open Access files, Crossref, DOAJ, Zenodo, NCBI) are read through the proxy either way. On, addresses are still checked first, but the proxy resolves the name and decides where the connection ends: set it only for a proxy that itself blocks internal hosts. Hosts in `NO_PROXY` are still reached directly, at the checked address. Reading PDFs also needs the [`pdf` extra](#advanced-proxy--network) | `false` |
| `PUBMED_TENANT_ISOLATION` | Service forces `true` | Keep authenticated principals in separate state/storage scopes | `true` |
| `PUBMED_TENANT_MAX_CONCURRENCY` | No | Maximum in-flight requests per authenticated principal | `8` |
| `PUBMED_NOTES_DIR` | No | Local wiki/Foam-compatible/Markdown/MedPaper-style note export directory used by `save_literature_notes` | `PUBMED_WORKSPACE_DIR/references`, `PUBMED_DATA_DIR/references`, then `~/.pubmed-search-mcp/references` |
| `PUBMED_WORKSPACE_DIR` | No | Workspace root used for pipeline persistence and note export fallback. Precedence: HTTP `--workspace-dir`, then this variable, then `CLAUDE_PROJECT_DIR`; blank values count as unset | `CLAUDE_PROJECT_DIR` when Claude Code launched the server, otherwise none |
| `PUBMED_DATA_DIR` | No | User-level data root used for cache/persistence and note export fallback | `~/.pubmed-search-mcp` |
| `PUBMED_ARTIFACT_INCLUDE_LOCAL_PATHS` | No | Include server-local artifact paths for trusted local clients | `false` |
| `PUBMED_FULLTEXT_PREFETCH_LIMIT` | No | Top-result window (0–3) for explicit `fulltext="prefetch"`; 0 disables background XML | `3` |
| `PUBMED_FULLTEXT_DEADLINE_SECONDS` | No | Overall `get_fulltext` budget (10–600 s) for a text that a source lists as open or that is arriving; an article nobody hands out is refused after about 15 s. Sources not started in time are reported in `sources_skipped` | `60` |
| `PUBMED_FULLTEXT_NCBI_PMC_FALLBACK` | No | Read PMC full text from NCBI first (Open Access files, then E-utilities `efetch db=pmc`) and look up PMCIDs with ESummary; `false` leaves only Europe PMC. E-utilities use the shared NCBI rate budget | `true` |
| `PUBMED_FULLTEXT_PMC_HTML` | No | Read the public PMC article page (`pmc_html`) when an XML source fails, has no body or is front matter only. Only explicit single-article `get_fulltext` requests use it (never search prefetch or batch paths); the request names this software with your `NCBI_EMAIL`, or without one with its version and public repository; one page per request, 1 request/s process-wide, hourly budgets, per-tenant cache, back-off on 429, 403 or a bot challenge | `true` |
| `PUBMED_FULLTEXT_PMC_HTML_HOURLY_LIMIT` | No | Rolling hourly cap on PMC article-page fetches for the whole process (1–3600; cache hits do not count); exhausted reads report `rate_limited` | `60` |
| `PUBMED_FULLTEXT_PMC_HTML_TENANT_HOURLY_LIMIT` | No | Rolling hourly cap on PMC article-page fetches per tenant (1–3600) | `20` |
| `PUBMED_FULLTEXT_INTAKE_ROOTS` | No | Extra local directories (OS path-separator list, e.g. Zotero storage) from which `register_fulltext` may read files, besides the workspace, the notes directory and the tenant fulltext intake folder (`<data>/fulltext/intake`); network shares and device paths are always refused, and remote authenticated callers can never register server files | empty |
| `PUBMED_PIPELINE_RUN_TIMEOUT_SECONDS` | No | End-to-end deadline shared by every step in one pipeline run (greater than 0, at most 3600 seconds) | `120` |
| `PUBMED_PIPELINE_MAX_EXTERNAL_CALLS` | No | Aggregate external-call quota shared by sequential and parallel steps in one pipeline run (1–1000) | `40` |
| `PUBMED_MESH_RESOLVER` | No | Where MeSH lookups and query-concept mapping come from: `hybrid` uses the local MeSH vocabulary when it is installed and checked within `PUBMED_MESH_MAX_AGE_DAYS`, otherwise NCBI E-utilities and PubTator3; `local` never contacts NCBI or PubTator3 for MeSH; `network` keeps the pre-0.13 behaviour. See [Local MeSH vocabulary](#local-mesh-vocabulary) | `hybrid` |
| `PUBMED_MESH_DIR` | No | Local MeSH installation directory (public NLM data shared by all tenants; about 190 MB per version, previous version kept) | `PUBMED_DATA_DIR/mesh` |
| `PUBMED_MESH_AUTO_UPDATE` | No | Install the local vocabulary in the background on first start and check NLM for changed files; independent of `PUBMED_SCHEDULER_ENABLED` | `true` |
| `PUBMED_MESH_UPDATE_INTERVAL_HOURS` | No | Hours between background checks (1–744); an unchanged vocabulary costs two `304` responses | `24` |
| `PUBMED_MESH_MAX_AGE_DAYS` | No | `hybrid` falls back to NCBI when the last successful check is older than this (1–400) | `45` |
| `PUBMED_MESH_YEAR` | No | Pin a MeSH production year (2000–2100) for reproducible runs; otherwise the UTC calendar year, or the previous year until NLM publishes it | current year |
| `PUBMED_SCHEDULER_ENABLED` | No | Enable the saved-pipeline scheduler for a trusted local process; the authenticated service Compose profile forces it off | `true` |
| `PUBMED_SCHEDULER_TIMEZONE` | No | Scheduler timezone | `UTC` |
| `PUBMED_SCHEDULER_MAX_INSTANCES` | No | Maximum scheduler instances per process; it does not provide distributed leader election | `1` |
| `SCOPUS_ENABLED` | No | Enable the default-off Scopus connector (`true/false`) | `false` |
| `SCOPUS_API_KEY` | No | Elsevier Scopus API key. Required when `SCOPUS_ENABLED=true` | — |
| `SCOPUS_INSTTOKEN` | No | Optional Elsevier institutional token for Scopus | — |
| `WEB_OF_SCIENCE_ENABLED` | No | Enable the default-off Web of Science connector (`true/false`) | `false` |
| `WEB_OF_SCIENCE_API_KEY` | No | Clarivate Web of Science API key. Required when `WEB_OF_SCIENCE_ENABLED=true` | — |
| `OPENURL_RESOLVER` | No | Institutional link resolver base URL | — |
| `OPENURL_PRESET` | No | Preset name for institutional resolver | — |
| `OPENURL_ENABLED` | No | Enable/disable OpenURL resolver | `true` |
| `INSTITUTIONAL_DIRECT_FETCH` | No | Try direct DOI / EZproxy fulltext retrieval inside `get_fulltext` before CORE fallback | `true` |
| `EZPROXY_ENABLED` | No | Enable EZproxy fulltext retrieval after setting host and cookie | `false` |
| `EZPROXY_HOST` | No | EZproxy hostname, e.g. `ezproxy.lib.example.edu` | — |
| `EZPROXY_COOKIE_FILE` | No | Browser-exported cookies JSON file for EZproxy requests | — |
| `EZPROXY_COOKIE` | No | Inline cookie header string for EZproxy requests | — |
| `BROWSER_FETCH_CONFIG` | No | Preferred single JSON setting for browser-session broker and auto mode | — |
| `BROWSER_FETCH_ENABLED` | No | Enable browser-session broker via per-field envs | `false` |
| `BROWSER_FETCH_AUTO` | No | Auto-use broker when tool call omits allow_browser_session | `false` |
| `BROWSER_FETCH_BROKER_URL` | No | Local broker endpoint, e.g. `http://127.0.0.1:8766/fetch` | — |
| `BROWSER_FETCH_TOKEN` | No | Shared bearer token for the local broker | — |
| `BROWSER_FETCH_ALLOWED_HOSTS` | No | Comma-separated host allow-list for broker targets | — |
| `BROWSER_FETCH_TIMEOUT` | No | Browser-session client and broker timeout in seconds | `45` |
| `BROWSER_FETCH_MAX_BYTES` | No | Maximum PDF payload accepted from the broker | `52428800` |
| `BROWSER_FETCH_REQUIRE_LOCAL` | No | Require the configured broker URL to be localhost | `true` |
| `BROWSER_FETCH_VERIFY_TLS` | No | Verify TLS when calling an HTTPS broker URL | `true` |
| `HTTP_PROXY` / `HTTPS_PROXY` | No | Proxy settings for outbound requests | — |
| `SSL_CERT_FILE` | No | Certificate file (PEM) for a network that inspects TLS with its own authority. Without it, PubMed searches may work through the certificates of the system while the other services fail with a certificate error | — |
| `BROWSER_FETCH_BROKER_TOKEN` | Required to start broker | Bearer token expected by the local broker server (minimum 32 characters) | Falls back to `BROWSER_FETCH_TOKEN`; missing/weak values fail closed |
| `BROWSER_FETCH_BROKER_HOST` | No | Broker bind host | `127.0.0.1` |
| `BROWSER_FETCH_BROKER_PORT` | No | Broker bind port | `8766` |
| `BROWSER_FETCH_BROKER_HEADLESS` | No | Run broker browser headless | `false` |
| `BROWSER_FETCH_BROKER_USER_DATA_DIR` | No | Persistent browser profile directory for broker login state | `~/.pubmed-search-mcp/browser-broker-profile` |
| `BROWSER_FETCH_BROKER_DOWNLOAD_DIR` | No | Temporary broker download directory | `~/.pubmed-search-mcp/browser-broker-downloads` |

### Source Selection and Source Gating

![PubMed cochlear implant example showing the additional records found by relaxing each MeSH condition](images/search-query-workflow.svg)

`unified_search` now supports source expressions such as:

```text
sources="pubmed,openalex"
sources="auto,-semantic_scholar"
sources="all,-crossref"
```

You can also globally disable sources without changing prompts or client config:

```bash
PUBMED_SEARCH_DISABLED_SOURCES=semantic_scholar,core
```

This applies to unified multi-source dispatch and internal alternate-source cross-search.

### Commercial Connectors

Commercial sources should be wired as **default-off** connectors.

Current status:

- `scopus`: connector skeleton is implemented, but it stays unavailable unless both
  `SCOPUS_ENABLED=true` and `SCOPUS_API_KEY` are present.
- `web_of_science`: connector skeleton is implemented, but it stays unavailable unless
  both `WEB_OF_SCIENCE_ENABLED=true` and `WEB_OF_SCIENCE_API_KEY` are present.

Recommended practice for future commercial sources:

- Keep the connector disabled by default.
- Gate it behind explicit env vars and credentials.
- Cover behavior with mocked unit tests in CI.
- Add opt-in live integration tests only in licensed environments.

### Getting API Keys

| Service | How to Get | Benefit |
| --- | --- | --- |
| [NCBI API Key](https://www.ncbi.nlm.nih.gov/account/settings/) | Create NCBI account → Settings → API Key | 10 req/s (vs 3 req/s) |
| [CORE API Key](https://core.ac.uk/services/api) | Register at core.ac.uk | Access 200M+ open access papers |
| [Semantic Scholar API Key](https://www.semanticscholar.org/product/api) | Request through the official API page | More stable live quota; dataset file/diff manifests require a key |
| [OpenAlex API Key](https://help.openalex.org/api/authentication/) | Follow the official authentication guide | Higher credit budget; actual rate/cost remains response-driven |
| Scopus API Key | Elsevier Developer Portal / licensed institutional access | Adds Scopus as an explicit or `all` source when enabled |
| Web of Science API Key | Clarivate Developer Portal / licensed institutional access | Adds Web of Science as an explicit or `all` source when enabled |

### Local MeSH vocabulary

Since v0.13.0 the server keeps a local copy of NLM's MeSH (descriptors and
supplementary concept records) and answers MeSH lookups from it: exact term
mapping in `generate_search_queries`, MeSH correction, and the concept mapping
`unified_search` uses for its semantic fill tier and ranking. A lookup takes
about 1 ms instead of about 650 ms through E-utilities, and no query text is
sent anywhere. Local and NCBI lookups apply the same exact-term rules; the
[evaluation](reports/mesh-vocabulary-2026/README.md) lists every difference
found on 110 review topics.

| Mode (`PUBMED_MESH_RESOLVER`) | MeSH lookups | Query-concept mapping |
| --- | --- | --- |
| `hybrid` (default) | Local store when installed and checked within `PUBMED_MESH_MAX_AGE_DAYS`, else NCBI | Local store, plus PubTator3 for gene-symbol leftovers (`BRCA1`); PubTator3 alone when the store is unavailable |
| `local` | Local store only; reports an unavailable vocabulary instead of contacting NCBI | Local store only; gene symbols are not resolved |
| `network` | NCBI E-utilities (pre-0.13 behaviour) | PubTator3 |

**Installation and updates.** With `PUBMED_MESH_AUTO_UPDATE=true` (default) the
server downloads `desc{year}.gz` and `supp{year}.gz` from
`nlmpubs.nlm.nih.gov` (about 65 MB) in the background on first start and builds
the store in about a minute; until then `hybrid` uses NCBI. Afterwards it sends
conditional requests every `PUBMED_MESH_UPDATE_INTERVAL_HOURS`: unchanged files
cost two `304` responses, a changed file is rebuilt incrementally (only added,
changed and removed records are written) and published atomically. The previous
version is kept. A store built by 0.23 or earlier still answers, without the year
a heading was introduced and its previous indexing; the next check or `update`
reads both files again and rebuilds it in full. The production year follows the UTC calendar year because
PubMed switches to next year's MeSH during December year-end processing. When
NLM moves that year's files to its archive directory, they are read from there;
`PUBMED_MESH_YEAR` pins a year.

To manage it yourself, for example on a machine without background downloads:

```sh
pubmed-search-mcp-mesh update      # install or apply changed NLM files
pubmed-search-mcp-mesh status      # version, record counts, last check
pubmed-search-mcp-mesh verify      # integrity, counts and known lookups; non-zero on failure
pubmed-search-mcp-mesh lookup "postoperative delirium" EEG
```

With `uvx`, run `uvx --from pubmed-search-mcp pubmed-search-mcp-mesh update`.

**Provenance.** `generate_search_queries` reports `coverage.mesh_vocabulary`
(mode, source, production year) and a `mesh_ui` (MeSH Unique ID such as
`D003693`) per mapped term. `unified_search` JSON adds
`source_metadata.pubmed.mesh_concept_agreement`: how the concepts it mapped
compare with PubMed's own automatic term mapping of the same search.

**Hosts and extensions.** Every option is an environment variable, so an editor
extension can expose it as a setting and pass it in the server `env`, for
example in VS Code `mcp.json`:

```json
"env": { "NCBI_EMAIL": "you@example.org", "PUBMED_MESH_RESOLVER": "hybrid" }
```

---

## Client Configurations

### VS Code / Cursor

**Config file**: `.vscode/mcp.json` (project-level) or User Settings

```json
{
  "servers": {
    "pubmed-search": {
      "type": "stdio",
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com",
        "NCBI_API_KEY": "your_api_key"
      }
    }
  }
}
```

**With all optional keys**:

```json
{
  "servers": {
    "pubmed-search": {
      "type": "stdio",
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com",
        "NCBI_API_KEY": "your_api_key",
        "CORE_API_KEY": "your_core_key",
        "SEMANTIC_SCHOLAR_API_KEY": "your_semantic_scholar_key",
        "OPENALEX_API_KEY": "your_openalex_key",
        "CROSSREF_EMAIL": "your@email.com",
        "UNPAYWALL_EMAIL": "your@email.com"
      }
    }
  }
}
```

**One-time browser-session auto mode**:

```json
{
  "servers": {
    "pubmed-search": {
      "type": "stdio",
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com",
        "BROWSER_FETCH_CONFIG": "{\"enabled\":true,\"auto_enabled\":true,\"broker_url\":\"http://127.0.0.1:8766/fetch\",\"token\":\"<random-32-byte-token>\",\"allowed_hosts\":[\"jamanetwork.com\",\"*.jamanetwork.com\"]}"
      }
    }
  }
}
```

This is the recommended VS Code / Cursor setup when you want a single setting that enables authenticated browser fallback automatically. If you prefer separate values, `BROWSER_FETCH_ENABLED`, `BROWSER_FETCH_AUTO`, `BROWSER_FETCH_BROKER_URL`, `BROWSER_FETCH_TOKEN`, and `BROWSER_FETCH_ALLOWED_HOSTS` still work and override the JSON setting.

### Running the local browser broker

The MCP server only contains the broker client. To eliminate manual browser download prompts, run the companion local broker that intercepts Playwright download events and streams PDF bytes back to MCP.

```bash
uv sync --extra browser-broker
uv run playwright install chromium
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
uv run pubmed-browser-fetch-broker --token "<same-random-32-byte-token>"
```

Use the generated value in both the broker command and MCP client config; do
not reuse a published example token. `--token`, `BROWSER_FETCH_BROKER_TOKEN`,
or the shared `BROWSER_FETCH_TOKEN` is required; the broker never generates or
logs a bearer secret. It always rejects missing/weak tokens, non-loopback binds,
Host headers, and browser Origins.

Recommended first run:

1. Start the broker in non-headless mode.
2. Let the broker open its persistent browser profile.
3. Sign in to the target publisher or institution once in that browser.
4. Keep the broker running while MCP issues `get_fulltext` requests.

Because downloads are intercepted inside the Playwright-controlled browser, publisher PDF flows no longer rely on the operating system's native Save As dialog.

**Verification**: Open Copilot Chat → type `@pubmed-search` → you should see the server listed.

---

### Claude Desktop

**Config file**: `claude_desktop_config.json`

| OS | Path |
| --- | --- |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

```json
{
  "mcpServers": {
    "pubmed-search": {
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com"
      }
    }
  }
}
```

**Verification**: Open Claude Desktop → Settings → Developer → you should see "pubmed-search" listed and running.

> **Tip**: If `uvx` is not found, use the full path (e.g., `/Users/you/.local/bin/uvx` or `C:\Users\you\.local\bin\uvx.exe`).

---

### Claude Code

**Plugin** (13 skills and all 46 tools, started with the version of the plugin):

```text
/plugin marketplace add u9401066/pubmed-search-mcp
/plugin install pubmed-search@pubmed-search-mcp
```

The plugins of releases up to 0.26.1 loaded the skills in Claude Code and
started no server. Do not add the server a second time with the command below.
A session with the plugin starts with about 2,100 tokens from it: the skill
list, the server's instructions and the names of the tools.

**Server only** (one command):

```bash
claude mcp add pubmed-search -e PUBMED_TOOL_PROFILE=full -- uvx pubmed-search-mcp
```

Claude Code loads tool definitions on demand, so publishing all 46 tools costs
little context. Leave the variable out for the 14 core tools.

A session starts with the server's instructions (at most 1,900 characters in
either profile, a longer local script path aside; Claude Code cuts longer ones at 4,096). They say when the
[`pubmed-search` command](#/tools-usage-guide#the-pubmed-search-shell-command)
replaces a script and when to call a tool. The long guide with worked examples
is the MCP resource `pubmed://guide`, which is read only on demand.

**Or via `.mcp.json`** in your project root:

```json
{
  "mcpServers": {
    "pubmed-search": {
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com"
      }
    }
  }
}
```

**Verification**: Run `claude mcp list` → should show `pubmed-search` as connected.

**Workspace root**: Claude Code exports `CLAUDE_PROJECT_DIR` to the MCP servers it
launches. When `PUBMED_WORKSPACE_DIR` is unset or blank, the server uses that project
directory as its workspace root, so `scope="auto"` pipelines are saved under
`<project>/.pubmed-search/` and literature notes default to `<project>/references`
unless `PUBMED_NOTES_DIR` is set. Set `PUBMED_WORKSPACE_DIR` to choose another root.

---

### Zed AI

[Zed](https://zed.dev) supports MCP servers natively via **Custom Server** configuration.

**Config file**: Zed `settings.json` (Command Palette → `zed: open settings`)

```json
{
  "context_servers": {
    "pubmed-search": {
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com"
      }
    }
  }
}
```

**Alternative setup**: Agent Panel → Settings icon → "Add Custom Server"

**Verification**: Open the Agent Panel → the server should appear in the context server list.

**Zed-specific notes**:

- Zed uses `context_servers` (not `mcpServers`)
- Supports stdio transport only
- MCP tools are available in Assistant Panel conversations
- See [Zed MCP docs](https://zed.dev/docs/ai/mcp) for more details

**Using profiles** for different research contexts:

```json
{
  "context_servers": {
    "pubmed-search": {
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com"
      }
    }
  },
  "assistant": {
    "profiles": {
      "literature-review": {
        "name": "Literature Review",
        "context_servers": {
          "pubmed-search": { "enabled": true }
        }
      },
      "coding": {
        "name": "Coding",
        "context_servers": {
          "pubmed-search": { "enabled": false }
        }
      }
    }
  }
}
```

---

### OpenClaw 🦞

[OpenClaw](https://docs.openclaw.ai/) uses MCP servers via the [mcp-adapter plugin](https://github.com/androidStern-personal/openclaw-mcp-adapter).

**Step 1**: Install the adapter

```bash
openclaw plugins install mcp-adapter
```

**Step 2**: Configure `~/.openclaw/openclaw.json`

```json
{
  "plugins": {
    "entries": {
      "mcp-adapter": {
        "enabled": true,
        "config": {
          "servers": [
            {
              "name": "pubmed-search",
              "transport": "stdio",
              "command": "uvx",
              "args": ["pubmed-search-mcp"],
              "env": {
                "NCBI_EMAIL": "your@email.com"
              }
            }
          ]
        }
      }
    }
  }
}
```

**Step 3**: Restart and verify

```bash
openclaw gateway restart
openclaw plugins list  # Should show: mcp-adapter | loaded
```

---

### Cline

PubMed Search MCP now ships a workspace-scoped Cline overlay so project users do not need to recreate rules by hand:

- `AGENTS.md`: shared baseline used to avoid duplicating common rules across agents
- `.clinerules/*.md`: Cline-only rules, mostly path-scoped to keep context lean
- `.clinerules/workflows/*.md`: reusable harness workflows for validation, MCP sync, and dual-agent setup
- `.vscode/extensions.json`: recommended VS Code extensions for Copilot + Cline + Python support
- `scripts/setup-vscode-ai-harness.sh`: installs the recommended extension set with one command

This split keeps shared behavior in one place while leaving Copilot-specific behavior in `.github/` and Cline-specific automation in `.clinerules/`.

**Config file**: `cline_mcp_settings.json`

```json
{
  "mcpServers": {
    "pubmed-search": {
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com",
        "SEMANTIC_SCHOLAR_API_KEY": "your_semantic_scholar_key",
        "PUBMED_SEARCH_DISABLED_SOURCES": ""
      },
      "alwaysAllow": [],
      "disabled": false
    }
  }
}
```

For repeated Semantic Scholar 429 responses, provide
`SEMANTIC_SCHOLAR_API_KEY` or set `PUBMED_SEARCH_DISABLED_SOURCES` to
`semantic_scholar`.

Recommended first-run sequence:

```bash
./scripts/setup-vscode-ai-harness.sh
```

Then restart VS Code, confirm Cline sees the workspace rules/workflows, and confirm Copilot Chat lists the `pubmed-search` MCP server from `.vscode/mcp.json`.

---

### Installing research skills without replacing user customizations

Installing/running the Python package does not install agent instructions.
`scripts/setup-vscode-ai-harness.sh` installs VS Code extensions only; it does
not copy or regenerate workspace config. In a source checkout, research skills
can be installed into an explicitly chosen client skills directory:

```bash
# Preview; no destination files/directories are created:
uv run python scripts/install_research_skills.py --skills-dir /path/to/project/.claude/skills --dry-run
# Install only missing research skills:
uv run python scripts/install_research_skills.py --skills-dir /path/to/project/.claude/skills
```

The installer selects `pubmed-*` and `pipeline-persistence`, including bundled
references. It excludes contributor skills and does not copy `AGENTS.md`,
Copilot/Cline rules, hooks, or MCP settings into another project. Choose a
skills directory supported by your client; the script does not configure MCP.

**Existing skill directories, files, and symlinks are preserved.** The entire
existing skill is skipped, even when incomplete or identical to an older
bundle, so references from different versions are never mixed automatically.
For upgrades, compare with the printed source path and merge intentionally;
there is no `--force`, automatic reset, deletion, or duplicate backup skill.
Destination paths through symlinks are rejected. If copying is interrupted,
an incomplete new skill is preserved on retry for manual review.

Downstream extension installers must adopt the same preserve-by-default
contract; using this helper here does not change a separately distributed VSIX.
Git updates to tracked repository assets remain normal version-control merges,
not installer operations. Keep personal cross-project rules in client user
configuration and review tracked project-rule updates normally.

---

### Portable Agent Plugin and MCP Registry

[`plugins/pubmed-search/`](https://github.com/u9401066/pubmed-search-mcp/blob/master/plugins/pubmed-search/plugin.json) is an
[Agent Plugins 1.0.0](https://agent-plugins.org/) package: `plugin.json`,
`mcp.json` (stdio `uvx`, pinned to the release), and the same research
skills selected by `install_research_skills.py`. For Claude Code, which reads other
names, `.claude-plugin/plugin.json` and `.mcp.json` hold the same content. Point
a compatible client at that directory; installation, enablement, and updates stay client-managed.
The package uses the default `~/.pubmed-search-mcp` data directory, so plugin
and standalone installs share sessions, pipelines, and chronicles.

For local development, build a development plugin from the
checkout and select the generated directory in a compatible client:

```bash
uv run --frozen python scripts/build_agent_plugin.py --dev-output build/pubmed-research-plugin
```

Its stdio command runs this checkout with `uv run --project <absolute checkout> --frozen pubmed-search-mcp`.
Keep the checkout available while using this plugin. An identical build can be
reused. Choose a fresh output directory after changing a skill or when the
previous copy contains local customizations. The registry installation launches
the published version; the checkout launcher includes `research_workspace`.

The proposed first plugin pilot pairs VS Code Copilot and Codex. It exercises the same research handoff with an explicit skill, then measures what a host-specific session hook adds. The roadmap lists the packaged baseline, official specifications, working plugin examples and acceptance criteria. [Agent plugin delivery plan](https://github.com/u9401066/pubmed-search-mcp/blob/master/ROADMAP.md#agent-plugin-delivery-plan)

The skill copies and version fields are generated. After editing a research
skill or bumping the release version, run:

```bash
uv run python scripts/build_agent_plugin.py          # write
uv run python scripts/build_agent_plugin.py --check  # report drift only
```

Root `server.json` is the official
[MCP Registry](https://registry.modelcontextprotocol.io/) entry
`io.github.u9401066/pubmed-search-mcp`; GitHub's MCP Registry is fed from
that registry. The tag release workflow publishes it after PyPI with GitHub
OIDC. PyPI ownership is proven by the `mcp-name:` comment in `README.md`, so
the first registry publication needs a PyPI release whose README contains it.
Once published, look up that exact server name in a registry-enabled client's
installer (including [GitHub MCP Registry](https://github.com/mcp)); configure
`NCBI_EMAIL` and optionally `NCBI_API_KEY`. Plugin installation additionally
requires an Agent Plugins 1.0.0-compatible client; use its directory installer,
not an assumed universal install command.

Before PyPI upload, the tag workflow checks plugin drift and runs
`mcp-publisher validate server.json` with a pinned, SHA-256-verified publisher.
Release smoke verifies that registry/plugin metadata names the exact wheel,
its METADATA contains the ownership marker, and its installed console script
serves all 46 tools with only registry-declared application environment variables.
These are release checks, not proof that a release has already been published.

---

### Microsoft Copilot Studio

![Copilot Studio deployment flow](images/copilot-studio-deployment-flow.svg)

Copilot Studio requires **Streamable HTTP** transport with a public URL.

**Architecture**:

```text
Copilot Studio ──HTTPS──▶ ngrok ──HTTP──▶ MCP Server (localhost:8765)
```

**Step 1**: Start the MCP server with HTTP transport

```bash
# Option A: Full 46-tool primary MCP surface with an assigned ngrok dev/custom domain
export PUBMED_AUTH_TOKENS="copilot:$(openssl rand -hex 32)"
export NGROK_DOMAIN="your-domain.ngrok.dev"
./scripts/start-copilot-studio.sh --with-ngrok

# Option B: the same authenticated service with an assigned ngrok domain
export PUBMED_AUTH_TOKENS="copilot:$(openssl rand -hex 32)"
export NGROK_DOMAIN="your-domain.ngrok.dev"
./scripts/start-copilot-ngrok.sh

# Option C: canonical 46-tool local schema smoke (never tunnel this mode)
uv run python run_copilot.py --port 8765

# Option D: manual service when the public URL is already known
export PUBMED_AUTH_TOKENS="copilot:$(openssl rand -hex 32)"
export PUBMED_AUTH_RESOURCE_SERVER_URL="https://your-domain.ngrok.dev/mcp"
export PUBMED_ALLOWED_HOSTS="your-domain.ngrok.dev"
export PUBMED_ALLOWED_ORIGINS="https://your-domain.ngrok.dev"
pubmed-search-mcp-http --mode service --transport streamable-http \
  --copilot-compatible --host 127.0.0.1 --port 8765
```

**Step 2**: Expose the already configured service via ngrok (if not using a
script)

```bash
ngrok http --url=your-domain.ngrok.dev 8765
```

**Step 3**: Configure in Copilot Studio

| Setting | Value |
| --- | --- |
| Server name | `PubMed Search` |
| Server URL | `https://your-domain.ngrok.dev/mcp` |
| Authentication | Bearer token for service mode; `None` only during an unpublished local smoke test |

**Environment variables** for the authenticated custom-domain ngrok wrapper:

```bash
export NGROK_DOMAIN="your-domain.ngrok.dev"
export COPILOT_PORT=8765
export PUBMED_AUTH_TOKENS="copilot:$(openssl rand -hex 32)"
./scripts/start-copilot-ngrok.sh
```

Both tunnel scripts converge on the same fail-closed `--mode service` launcher.
They require bearer credentials plus an assigned `NGROK_DOMAIN`, reject an
already occupied backend port, start the loopback service first, and verify
`/ready` plus unauthenticated `/mcp` rejection before ngrok is started. The
resource URL and Host/Origin allowlists are derived from that known HTTPS
domain. `run_copilot.py` remains loopback-only and must not be tunneled.

The local smoke exposes the same canonical registry as the service, including
the sole generic search `unified_search` and typed `read_session(request={...})`.
Schema issues must be fixed in that shared contract instead of hidden behind a
second primitive compatibility surface.

> See [copilot-studio/README.md](https://github.com/u9401066/pubmed-search-mcp/blob/master/copilot-studio/README.md) for the full OpenAPI schema and Copilot Studio setup walkthrough.

---

### Other MCP Clients

Any MCP-compatible client can use this server via stdio:

```bash
# Basic
uvx pubmed-search-mcp

# With environment variables
NCBI_EMAIL=your@email.com NCBI_API_KEY=your_key uvx pubmed-search-mcp

# From source (development, stdio)
cd pubmed-search-mcp
uv run python -m pubmed_search.presentation.mcp_server
```

---

## Verification & Troubleshooting

### Quick Health Check

After configuring any client, verify the server is working:

1. **Local stdio**: ask the AI to list PubMed tools; the stdio command publishes 14 core tools (v0.20.0 and later); with `PUBMED_TOOL_PROFILE=full` it should enumerate 46 tools in the primary MCP surface.
2. **HTTP probes**: confirm `/health`, `/ready`, and `/info`; a service-mode health probe must use an allowed `Host`.
3. **Modern MCP call**: send authenticated `tools/list` directly, without `initialize` or `Mcp-Session-Id`.
4. **Simple search**: ask for "CRISPR gene therapy" and confirm `unified_search` reports source counts or explicit source warnings.
5. **Isolation check**: in service mode, verify two bearer principals cannot read each other's research workspace, session, export, artifact, chronicle, note, or pipeline state.

### Common Issues

| Problem | Solution |
| --- | --- |
| `uvx` not found | Install uv: `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Server not connecting | Check the config file path and JSON syntax |
| `NCBI_EMAIL` warning | Set the `NCBI_EMAIL` environment variable in the config |
| Slow responses | Add `NCBI_API_KEY` for 10 req/s (vs 3 req/s default) |
| Tool output shows `Canceled: Canceled` during progress reporting | Update to a build with non-cancelling best-effort progress callbacks. If a specific broad search still exceeds your client's own tool timeout, retry with `options="shallow"` or specify narrower `sources`. |
| Source API uses placeholder email | Set `NCBI_EMAIL` or pass `--email`; CrossRef, Unpaywall, and OpenAlex reuse that runtime contact unless a source-specific override/API key is configured. Unpaywall rejects placeholder addresses, so without a real contact open-access links are not checked there (`configuration_required`) |
| CORE search fails | Set `CORE_API_KEY` — [get one free](https://core.ac.uk/services/api) |
| Behind proxy | Set `HTTP_PROXY` / `HTTPS_PROXY` environment variables |
| Modern client waits for an MCP session id | Remove the obsolete initialize/session-id handshake; send `tools/list` or `tools/call` directly |
| Service note export rejects `output_dir` or `template_file` | This is intentional; omit host paths and use a built-in note format in the tenant's isolated `references/` directory |
| Service pipeline rejects `file:` or `workspace` scope | Save the YAML into the authenticated tenant store and load it as `saved:<name>`; service callers cannot read process-wide workspace files |
| Scheduled service pipeline does not run | The service Compose profile disables the in-process scheduler; run manually or design a single external leader/lease before enabling schedules |

### Debug Mode

Run the server directly to see logs:

```bash
NCBI_EMAIL=your@email.com uvx pubmed-search-mcp 2>server.log
```

---

## Advanced: Proxy & Network

If you're behind a corporate proxy:

```json
{
  "servers": {
    "pubmed-search": {
      "type": "stdio",
      "command": "uvx",
      "args": ["pubmed-search-mcp"],
      "env": {
        "NCBI_EMAIL": "your@email.com",
        "HTTP_PROXY": "http://proxy.corp.com:8080",
        "HTTPS_PROXY": "http://proxy.corp.com:8080"
      }
    }
  }
}
```

PMC article pages and the PMC Open Access files are read through the proxy;
publisher pages, repository copies and other PDFs only with
`PUBMED_TRUST_OUTBOUND_PROXY=true`.

The standard installation reads PDFs with pypdfium2, for which there are builds for
Linux (glibc and musl), macOS 13 or later and Windows. On another system the server
runs without it: replies then say that a PDF was found and not read, with its link.

---

## Advanced: Docker Deployment

The default Compose file is a single-user loopback demo. Team/remote use has a
separate fail-closed service profile:

```bash
# Local loopback demo
docker compose up -d

# Local self-signed HTTPS smoke test
docker compose -f docker-compose.https.yml up -d

# Authenticated service (populate the ignored .env from the example first)
cp .env.service.example .env
docker compose --env-file .env -f docker-compose.service.yml up -d
```

The service profile uses a persistent volume, one replica/server process, a
disabled in-process scheduler, and a host-loopback application port intended for
a trusted same-host TLS proxy. Both Compose files list the container
environment explicitly, so only variables they name reach the server; the
service profile forwards every setting in `.env.service.example`, including
`PUBMED_MESH_RESOLVER` and `PUBMED_MESH_AUTO_UPDATE`. See
[DEPLOYMENT.md](#/deployment) for proxy, secret, backup, and readiness
requirements.
