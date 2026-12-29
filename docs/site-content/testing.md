<!-- Generated from docs/development/TESTING.md by scripts/build_docs_site.py -->
<!-- markdownlint-configure-file {"MD051": false} -->
<!-- markdownlint-disable MD051 -->

# Testing and release gates / 測試與發布分工

Checks grow with the change: one module while working, the changed modules
before a push, everything before a release. CI exercises only what a local Linux
checkout cannot prove; it is not the place to discover formatting, type,
documentation or ordinary regression failures.

## Commands

```bash
uv sync --frozen --dev
# The tests of one module, while working on it:
uv run --frozen python scripts/check_repo.py module references
# The pre-push hook: hooks, lint, types and the tests of the changed modules:
uv run --frozen python scripts/check_repo.py push
# Every offline test, before a release:
uv run --frozen python scripts/check_repo.py full
uv run --frozen python scripts/check_repo.py smoke
# Verify exactly the distributions that will be published:
uv build --no-sources --out-dir build/release-dist
uv run --frozen python scripts/check_repo.py smoke --release-dist build/release-dist
# Requires Docker; starts the default image command and checks real requests:
docker build --tag pubmed-search-mcp:local .
uv run --frozen python scripts/check_repo.py container --container-image pubmed-search-mcp:local
```

`tests/test_public_surface.py` runs with every change of the package. It compares
what the code offers now (tools, parameters and their fixed values, resources,
prompts, shell commands, options, columns, extras and settings) with
`scripts/public_surface.list`, which has everything that any release since 0.5.17
offered. A line that is gone fails unless `scripts/removed_features.yaml` says
since when and what does the same now. It compares names: whether a feature still
gives the right answer is for the tests of its module and the weekly check of the
providers.

Use a clean distribution directory: the artifact check requires exactly one
wheel and one sdist matching the source version; stale distributions fail before
installation. The wheel is installed once per pytest session into an empty
virtual environment with production dependencies only. The sdist is rebuilt and
its wheel entries are compared with the supplied wheel. The driver runs outside
the checkout, checks the actual import location, and clears inherited credentials,
proxies and `PYTHONPATH` from server subprocesses. Missing `uv`, failed builds and
invalid artifacts fail acceptance instead of silently skipping it.

## Modules and how tests are chosen

[`scripts/test_modules.yaml`](https://github.com/u9401066/pubmed-search-mcp/blob/master/scripts/test_modules.yaml) divides the package into parts.
Every source file and every test file has one owner, and a test fails for a file
without one. `scripts/affected_tests.py` compares the push with what the remote
already has and selects:

- the tests of each module with a changed file;
- every test file that names a changed module, by import or by a patched path,
  wherever it is listed;
- for a change of the package, the `edge` tests: architecture layers, imports
  and small end-to-end calls across modules.

Nothing is tested when the remote already has the same files, as after merging
master back. The whole suite runs when the version, `uv.lock` or
`tests/conftest.py` changes, and when there is no commit to compare with.

The selection can miss a failure in a module that uses the changed code only
indirectly. The full run before a release finds it, so a failure there that the
push check passed is a reason to correct the owner or the `edge` list.

## Which checks run where?

| Boundary | Local | Pull request CI | Tag publication |
| --- | --- | --- | --- |
| Pre-commit hooks (all files), lint, format, async tests, types | Required | Already local | Already local |
| File ownership, publication evidence, symbol inventory, generated docs | Required | Pages/Wiki deployment retains its own checks | Already local |
| All non-live regressions, including security/concurrency/input contracts | Changed modules before a push, all before a release | Explicit extended matrix only | Already local |
| Production stdio/HTTP, all-tool wire contract, provider HTTP workflow | With the server module, and before a release | Windows, Python 3.13; also Ubuntu for forks | Ubuntu, exact uploaded distributions |
| PowerShell hook process/UTF-8/privacy/recovery contracts | Runs when PowerShell is installed | 13 real wrapper cases on Windows | Already in the pull request |
| Fresh installation and sdist/wheel parity | With the server module, and before a release | Independent clean environments | Exact files promoted to PyPI/GitHub |
| Non-root container, health/readiness, MCP calls and persisted writes | Explicit when Docker is available | Manual extended checks | Required before upload |
| Actual provider availability/credentials and payload formats | Explicit opt-in | Weekly `provider-contracts.yml` and manual live integrations | Not a publication dependency |
| Trusted publishing and public Pages/Wiki deployment | Cannot prove locally | Actual hosted deployment | Actual registry publication |

`build/validation/<profile>.json` records the commit, dirty state, interpreter,
platform, child exit codes and elapsed times. `--report PATH` changes the location.
A failure replaces earlier successful evidence. A dry run only prints commands.
Reports are **not a success cache**, not an attestation, and never bypass checks;
Git hooks are local and can be bypassed. CI therefore retains independent runtime
acceptance for a pull request that changes shipped code. A merge starts no CI: a
version change on master starts `release-tag.yml`, and `publish.yml` tests the
exact files before it uploads them. Full compatibility and Mermaid
rendering remain available through `run_extended_checks`.

## What the smoke tests actually prove

- `test_release_transport_smoke.py` starts production console/module entrypoints,
  validates all public tool schemas, performs real MCP calls, checks HTTP health
  and Host/Origin protection, rejects an invalid write with `/tags/0`, and repairs
  it with one retry. Saved pipelines survive a process restart; a different data
  root cannot see them, and deletion survives another restart. The installed
  browser broker fails closed before Chromium startup when its token is absent.
- `test_e2e_workflows.py` serves synthetic Europe PMC JSON/JATS and NCBI XML over
  a real loopback HTTP socket. Only endpoint addresses are redirected. Production
  HTTP handling, E-utilities XML parsing, article normalization, search, fulltext
  prefetch/read reuse, Markdown/CSL export and session cache are exercised. One
  search, one XML download and one metadata fetch complete the workflow. Invalid
  provider JSON and HTTP 401 must remain failures, not successful empty results.
- `test_all_tools_mcp_acceptance.py` covers all public tools through stdio, HTTP
  and an installed wheel, including encoded containers and one-retry repair.
  The current checkout expects 46 tools in 16 categories and 71 successful
  semantic calls per transport.
  Its injected provider doubles intentionally isolate **wire/tool contracts**;
  they do not claim to test provider parsing or live availability.
- `test_research_workspace.py` reopens a research workspace from a fresh
  service instance and checks older open actions independently of recent
  history. Two OS processes append to the same local database. Other cases
  exercise idempotent retries, rollback on invalid resolutions and isolation
  between tenant roots.
- `test_container_smoke.py` starts the image's default command, confirms the
  effective UID is nonzero, then runs the same HTTP/MCP/write contract. `--help`
  alone is not a service smoke test.

Local fixture traffic is real HTTP with synthetic data. It does not measure WAN
latency, provider uptime, research relevance, agent tokens or browser downloads.
The optional browser-backed institutional flow still needs Chromium and a valid
operator session. To probe actual providers explicitly:

```bash
PUBMED_RUN_LIVE_TESTS=1 uv run --frozen pytest -q -m integration -rs
```

## Keep tests that detect failures

Prefer a test that fails when a user-visible contract breaks: rejected input
must not perform work; cancelled downloads must not leak capacity; missing body
sections must not become abstracts; exported files must parse and preserve
identifiers; authorization must prevent cross-tenant access.

Before removing a test, identify stronger retained coverage and record the
reason. Avoid empty `pass` placeholders, permanent skips for retired APIs,
`x is None or x is not None`, import-only checks already exercised by startup,
and “E2E” tests that merely verify their own `AsyncMock.return_value`. Do not
remove exception, cancellation, malformed-input or security tests merely because
they are small or use mocks. Mocking the external boundary is useful; mocking the
behavior being claimed is not evidence that it works.

The [v0.7.7 removal ledger](reports/test_renovation_removals_v077.json) records
64 reviewed removals and their retained coverage. This is a bounded cleanup,
not a claim that every remaining test has undergone semantic review.

## 維護重點

開發時跑 `module 名稱`，push 時 hook 自動跑受影響的模組，發版前才跑 `full`。CI 只保留
本機無法代表的 Windows、容器與實際發布邊界；不要把 CI 當成反覆試錯的地方，修正集中
成一次 push。離線 smoke 使用合成資料，與外部
provider 即時測試分開。刪測試必須有理由及替代保護，不能以降低數量或提高 coverage
百分比為目標。測試報告不會自動豁免下一次檢查。

Build/install isolation follows the [uv packaging guide](https://docs.astral.sh/uv/guides/package/).
The event split uses [GitHub's workflow triggers](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#on).
