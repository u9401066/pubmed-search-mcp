# Maintenance script map

Run Python scripts with `uv run` from the repository root. Canonical validation
policy is in [CONTRIBUTING](../CONTRIBUTING.md) and [AGENTS](../AGENTS.md).

| Purpose | Entry points |
| --- | --- |
| Required local gates | `check_repo.py module NAME` while working, `push` before a push (the hook; `affected_tests.py` chooses the tests), `full` before a release; `smoke` checks real artifacts/transports; `container --container-image IMAGE` verifies Docker |
| Documentation generation | `build_docs_site.py`, `build_github_wiki.py`, `count_mcp_tools.py --update-docs`, `build_external_services.py` |
| File ownership and placement | `check_repository_layout.py --output build/repository-layout.json`; rejects unclassified new files locally |
| Publication artifacts | `build_publication.py`; validates frozen evidence, builds tables/PDF and an arXiv source bundle under `build/publication/` |
| Semantic review inventory | `perf/symbol_inventory.py --require-reviewed src/` checks existing authored reviews against current files |
| Background fulltext cost | `perf/fulltext_prefetch.py --output build/fulltext-prefetch.json`; offline XML wait and unused-request comparison |
| Structural inspection | `perf/complexity_scan.py`, `perf/import_surface_audit.py`; findings require human/agent review |
| Offline execution latency | `perf/search_execution.py --output scripts/_tmp/latency.json`; compare with `--baseline <prior.json>` |
| Offline unified_search latency, session growth and context size | `perf/unified_search_latency.py --output scripts/_tmp/unified-latency.json`; stand-in upstreams with `--latency` seconds, CPU per Nth search, `tools/list` bytes |
| Retrieval quality and harness evaluation | `benchmark_retrieval.py`, `benchmark_product_harness.py`, `benchmark_agent_harness.py`; agent runs require an explicit execution budget |
| Claude Code agent harness | `benchmark_claude_code_harness.py --output scripts/_tmp/cc --dry-run`; native vs MCP arms graded live against E-utilities/iCite; real runs need `--max-cost-usd` and spend model usage |
| Benchmark transport support | `benchmark_agent_server.py` and `benchmark_tool_profile.py` (description-ablation profiles; `--report` prints `tools/list` sizes) are evaluation launchers, not product servers |
| Targeted checks | `check_async_tests.py`, `check_cline_skills.py`, `check_mermaid_rendering.mjs`, `hooks/` |
| Install research skills | `install_research_skills.py` preserves existing entire user-owned skill folders |
| Agent plugin and MCP Registry metadata | `build_agent_plugin.py` (`--check`) syncs `plugins/pubmed-search/` skills and versions in `server.json` |
| Development and deployment helpers | `start-*`, `setup-*`, `run_https_local.py`, `generate-ssl-certs.sh`; see deployment docs before use |

`perf/` contains inspection and performance experiments; `hooks/` contains
repository validation and tool-specific hook adapters. Keep their established
paths because pre-commit, contributor docs and integrations invoke them.
Use ignored `build/` for generated publication/Wiki/inventory output. Keep one-off
executable inspection scripts outside the repo (for example `/tmp/`) so recursive
Python checks do not mistake them for maintained scripts. Use `scripts/_tmp/`
for disposable data/logs and [docs/reports](../docs/reports/README.md)
for reviewed evidence. Avoid a new cloud job for a benchmark that can run locally.
