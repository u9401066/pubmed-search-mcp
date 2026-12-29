# Contributing to PubMed Search MCP

You can contribute a reproducible search case, a correction to a historical reading, a source adapter, an agent skill, or a translation. For a first contribution, start with an issue or a small pull request. [Good first issues](https://github.com/u9401066/pubmed-search-mcp/labels/good%20first%20issue) · [All issues](https://github.com/u9401066/pubmed-search-mcp/issues)

歡迎用繁體中文或英文提案。漏檢回報可附查詢式與已知 PMID，Chronicle 修正可附兩篇原文、出版年與支持另一種解讀的段落。維護者會協助分類。

## 📋 Table of Contents

- [Contributing to PubMed Search MCP](#contributing-to-pubmed-search-mcp)
  - [📋 Table of Contents](#-table-of-contents)
  - [Code of Conduct](#code-of-conduct)
  - [Getting Started](#getting-started)
  - [Development Setup](#development-setup)
    - [Prerequisites](#prerequisites)
    - [Installation](#installation)
    - [Pre-commit Hooks (Recommended)](#pre-commit-hooks-recommended)
      - [What the hooks check](#what-the-hooks-check)
      - [Auto-evolution (keeping hooks updated)](#auto-evolution-keeping-hooks-updated)
    - [Environment Variables (Optional)](#environment-variables-optional)
  - [Project Architecture](#project-architecture)
    - [Key Principles](#key-principles)
  - [Making Changes](#making-changes)
    - [Branch Naming](#branch-naming)
    - [Commit Messages](#commit-messages)
  - [Code Style](#code-style)
    - [Formatting](#formatting)
    - [Type Hints](#type-hints)
    - [Docstrings](#docstrings)
  - [Testing](#testing)
    - [Running Tests](#running-tests)
    - [Writing Tests](#writing-tests)
    - [Test Coverage](#test-coverage)
  - [Pull Request Process](#pull-request-process)
    - [PR Review Checklist](#pr-review-checklist)
  - [Reporting Issues](#reporting-issues)
    - [Bug Reports](#bug-reports)
    - [Feature Requests](#feature-requests)
  - [Questions?](#questions)

## Code of Conduct

By participating in this project, you agree to maintain a respectful and inclusive environment. Please be kind to other contributors and maintain professional communication.

## Getting Started

1. **Fork** the repository on GitHub
2. **Clone** your fork locally:
   ```bash
   git clone https://github.com/YOUR_USERNAME/pubmed-search-mcp.git
   cd pubmed-search-mcp
   ```
3. **Add upstream** remote:
   ```bash
   git remote add upstream https://github.com/u9401066/pubmed-search-mcp.git
   ```

## Development Setup

### Prerequisites

- Python 3.10+ (3.12+ recommended for local development)
- Git
- (Optional) NCBI API Key for higher rate limits

### Installation

This project uses [UV](https://github.com/astral-sh/uv) for dependency management.
**All commands (including tests, lint, type check) must go through `uv run`** to ensure the correct virtual environment and dependency versions.

```bash
# Install all dependencies (including dev tools)
uv sync --frozen

# Run commands through uv (ALWAYS use uv run prefix)
uv run pytest              # Run tests (--timeout=60 from project addopts)
uv run ruff check .        # Lint
uv run ruff check . --fix  # Lint auto-fix
uv run ruff format .       # Format
uv run mypy src/ tests/    # Type check (including tests)
uv run pytest --cov        # Run with coverage
```

> ⚠️ **NEVER** call `pytest`, `ruff`, or `mypy` directly. Always use the `uv run` prefix.
> **Do NOT** use `pip install`. All dependencies are managed via `uv` and defined in `pyproject.toml` with `[dependency-groups]`.

### Pre-commit Hooks (Recommended)

This project uses [pre-commit](https://pre-commit.com/) to enforce code quality automatically on every commit. **Strongly recommended** for all contributors.

```bash
# One-time setup (after uv sync)
uv run pre-commit install                          # installs BOTH commit and push hooks

# Verify setup
uv run pre-commit run --all-files                  # test all hooks manually
```

#### What the hooks check

| Stage | Hook | Auto-fix? | What it does |
|-------|------|-----------|-------------|
| **commit** | trailing-whitespace | ✅ | Removes trailing spaces |
| **commit** | end-of-file-fixer | ✅ | Ensures files end with newline |
| **commit** | check-yaml / check-toml / check-json | — | Validates config file syntax |
| **commit** | check-added-large-files | — | Blocks files > 500KB |
| **commit** | check-merge-conflict | — | Detects leftover conflict markers |
| **commit** | debug-statements | — | Catches `breakpoint()` / `pdb` |
| **commit** | detect-private-key | — | Prevents accidental key commits |
| **commit** | check-ast | — | Validates Python AST syntax |
| **commit** | fix-byte-order-marker | ✅ | Removes UTF-8 BOM |
| **commit** | check-builtin-literals | — | Detects `dict()` → `{}`, `list()` → `[]` |
| **commit** | check-case-conflict | — | Detects case-only filename conflicts |
| **commit** | check-docstring-first | — | Code before module docstring |
| **commit** | check-executables-have-shebangs | — | Scripts with +x need shebang |
| **commit** | check-shebang-scripts-are-executable | — | Scripts with #! need +x |
| **commit** | check-symlinks / destroyed-symlinks | — | Broken/destroyed symlink detection |
| **commit** | check-vcs-permalinks | — | Non-permanent GitHub links |
| **commit** | check-illegal-windows-names | — | Windows-illegal filenames (CON, PRN) |
| **commit** | mixed-line-ending | ✅ | Normalizes to LF |
| **commit** | no-commit-to-branch | — | Protects main/master branches |
| **commit** | name-tests-test | — | Enforces `test_*.py` naming |
| **commit** | ruff lint | ✅ | Lints & auto-fixes Python code |
| **commit** | ruff format | ✅ | Formats Python code |
| **commit** | bandit | — | Security scan (medium+ severity) |
| **commit** | vulture | — | Dead code detection |
| **commit** | deptry | — | Dependency hygiene check |
| **commit** | async-test-checker | — | Validates async/sync consistency in tests |
| **commit** | file-hygiene | — | Blocks forbidden temp files among *newly added* paths (files already at HEAD are not re-judged) |
| **commit** | commit-size-guard | — | Limits commits to ≤30 files |
| **commit** | tool-count-sync | ✅ | Syncs MCP tool documentation |
| **commit** | external-services-sync | — | `docs/providers/EXTERNAL_SERVICES*.md` match the service catalog |
| **commit** | skills-frontmatter | — | Validates `.claude/skills/*/SKILL.md` YAML frontmatter |
| **commit** | future-annotations | ✅ | Ensures `from __future__ import annotations` |
| **commit** | no-print-in-src | — | Bans `print()` in `src/` (use logging) |
| **commit** | ddd-layer-imports | — | Enforces DDD layer dependency direction |
| **commit** | no-type-ignore-bare | — | Requires error codes on `# type: ignore` |
| **commit** | docstring-tools | — | MCP `@tool` functions must have docstrings |
| **commit** | no-env-inner-layers | — | Bans `os.environ` in domain/application layers |
| **commit** | tenant-scoped-storage | — | Presentation-layer storage roots must use `tenant_data_dir()` |
| **commit** | source-counts-guard | — | Ensures per-source API return counts are displayed |
| **commit** | todo-scanner | — | Scans TODO/FIXME markers (warning only) |
| **commit** | instruction-drift | — | Warns when tool docstrings change (review agent_guide.py) |
| **commit** | evolution-cycle | — | Validates instruction/skill/hook consistency |
| **push** | local-validation | — | `check_repo.py push`: every commit-stage hook above on all files (except `no-commit-to-branch` and `commit-size-guard`), lint, format, async checks, mypy, and the tests of the changed modules; all non-live tests when the version or the locked packages change |
| **manual** | semgrep | — | Network-dependent upstream SAST rules; invoke explicitly when needed |

Run validation **before uploading**:

```bash
# While working: the tests of one module or several (scripts/test_modules.yaml)
uv run --frozen python scripts/check_repo.py module fulltext
# What the pre-push hook runs: hooks, lint, types, tests of the changed modules
uv run --frozen python scripts/check_repo.py push
# Everything; the push check does this by itself when the version changes
uv run --frozen python scripts/check_repo.py full
uv run --frozen python scripts/check_repo.py smoke
# Preview only; does not validate or write successful evidence:
uv run --frozen python scripts/check_repo.py push --dry-run
# Optional upstream security rules; Bandit still runs at commit time:
uv run pre-commit run semgrep --all-files --hook-stage manual
```

The push check first runs every commit-stage pre-commit hook on all files
(only the commit-time branch and size guards are skipped, and an inherited
`SKIP` is ignored), so a clone without installed hooks is still checked. It sets
`PUBMED_HOOK_SCOPE=all`: hooks that read the staged diff themselves
(`pass_filenames: false`) then judge every tracked file, because
`--all-files` alone gives them nothing to check on a clean checkout. A new hook
of that kind selects its files through `scripts/hooks/hook_scope.py`. It then
runs lint, formatting, async consistency, mypy and the selected tests, in up to
four pytest processes depending on memory. It also
checks [file ownership](docs/repository-layout.json), validates the
[publication evidence](docs/publication/README.md), regenerates the Python symbol
inventory and rejects parse gaps. Symbol accounting is not semantic review.

The pre-push hook fails at the first unsuccessful check. Every invocation runs
against current files; JSON reports in `build/validation/` are evidence, never a
success cache. Hooks are local to each clone and can be bypassed. Package
installation may access dependency indexes; non-live does not mean air-gapped.

CI runs for a pull request only when shipped code changes, and then on
**Windows**, which a Linux clone cannot stand for, with 13 real PowerShell hook
cases. A pull request from a fork also runs on Ubuntu, because its author may
have no hooks installed. Draft pull requests and merges start no CI. It verifies production entrypoints, all-tool MCP contracts, provider HTTP
workflows and one fresh installation shared across tests. Lint, types, generated
docs and the regression suite belong to the local check. Gather fixes into one
push: each push to a pull request that touches shipped code starts a run.

Releases start from a merge. A pull request that bumps the version in
`pyproject.toml` and `src/pubmed_search/__init__.py`, with its CHANGELOG entry,
releases that version once it is merged:
`release-tag.yml` tags the merged commit and starts `publish.yml` on the tag.
A maintainer can still push `vX.Y.Z` by hand; the workflow then skips that
version. Require a reviewer on the `pypi` environment to approve each upload.

Tag verification tests the **exact wheel/sdist pair uploaded to PyPI**, including
sdist rebuild parity, installed stdio/HTTP calls, process restart and data
isolation. It also starts the non-root container and exercises health, MCP and
writes. It does not rerun the entire unit suite. Manual `run_extended_checks`
retains the full compatibility matrix, Mermaid rendering and container checks;
manual `run_live_integrations` covers actual providers, and
`provider-contracts.yml` runs the same probes every Monday.

See [Testing and release gates](docs/development/TESTING.md) for exact commands,
smoke boundaries, limitations and test-removal rules. New current docs belong in
their [document category](docs/README.md); disposable output belongs in ignored
`build/` or `scripts/_tmp/`. New top-level files need an ownership rule.

Run the renderer locally when changing graph output or Mermaid documentation:

```bash
npm install --prefix /tmp/pubmed-mermaid-validator --no-save --no-package-lock --ignore-scripts --no-audit --fund=false mermaid@11.16.1 jsdom@26.1.0
uv run python scripts/export_mermaid_smoke_fixtures.py /tmp/pubmed-mermaid-fixtures
MERMAID_NODE_MODULES=/tmp/pubmed-mermaid-validator/node_modules node scripts/check_mermaid_rendering.mjs docs ARCHITECTURE.md CHANGELOG.md DEPLOYMENT.md ROADMAP.md copilot-studio/README.md /tmp/pubmed-mermaid-fixtures
MCP_ACCEPTANCE_REQUIRE_MERMAID_RENDER=1 MERMAID_NODE_MODULES=/tmp/pubmed-mermaid-validator/node_modules uv run pytest -q tests/test_all_tools_mcp_acceptance.py::test_all_tools_through_real_stdio_mcp
```

The paths and environment syntax above are POSIX examples; use equivalent
explicit temporary paths/environment variables on Windows. Container changes
also require the build and HTTP/MCP smoke from `.github/workflows/ci.yml`
on a machine with Docker. These environment-specific checks complement the
full Python gate; a Python-only pass does not claim they were exercised.

Live-provider probes require `PUBMED_RUN_LIVE_TESTS=1 uv run pytest -m integration`.
CI runs them weekly (`provider-contracts.yml`) and via manual
`run_live_integrations`. When a provider changes its format, fix the adapter and
add today's payload to the offline fixture; do not loosen the live assertion.

For repository review coverage:

```bash
uv run python scripts/perf/symbol_inventory.py
# Explicit completion assertion; currently expected to fail for the whole source tree:
uv run python scripts/perf/symbol_inventory.py --require-reviewed src/
```

The generated `scripts/_tmp/review/symbols.json` includes every Git-visible
Python class, function, method, and nested definition with its file hash.
Non-Python code and parse gaps are listed separately. Record actual decisions
and evidence in `docs/reports/code_review_ledger.json`; changing a file expires
its reviews. Do not bulk-mark definitions reviewed after lint or pytest succeeds.
See the [renovation plan and measured audit](docs/reports/renovation_plan_2026-09-15.md)
for counting rules, completed changes, and the remaining review queue.

The ongoing [complete core review](docs/reports/core_review_2026-09-15.md) assigns
every source file to one of ten phases. Its per-phase completion gates are
separate from ordinary test success and do not bypass the final whole-source gate.

`unicode-mojibake` is a commit-stage hook that scans newly staged diff lines for corrupted emoji/UTF-8 artifacts. Valid emoji are allowed; restore garbled text as UTF-8 before committing.

#### Auto-evolution (keeping hooks updated)

```bash
uv run pre-commit autoupdate    # update all hook versions to latest
uv run pre-commit run --all-files  # verify after update
```

Run `autoupdate` periodically (e.g., monthly) to pick up new ruff rules, security checks, and bug fixes.

### Environment Variables (Optional)

```bash
export NCBI_API_KEY="your_api_key"  # Get from: https://www.ncbi.nlm.nih.gov/account/settings/
```

## Project Architecture

This project follows **Domain-Driven Design (DDD)** with an Onion Architecture:

```text
src/pubmed_search/
├── domain/                 # Core business logic
│   └── entities/           # UnifiedArticle, TimelineEvent
├── application/            # Use cases
│   ├── search/             # QueryAnalyzer, ResultAggregator
│   ├── export/             # Citation export (RIS, BibTeX...)
│   ├── session/            # SessionManager
│   └── timeline/           # TimelineBuilder, MilestoneDetector
├── infrastructure/         # External systems
│   ├── ncbi/               # Entrez, iCite, Citation Exporter
│   ├── sources/            # Europe PMC, CORE, CrossRef...
│   └── http/               # HTTP clients
├── presentation/           # User interfaces
│   ├── mcp_server/         # MCP tools, prompts, resources
│   └── api/                # REST API (Copilot Studio)
└── shared/                 # Cross-cutting concerns
    ├── exceptions.py       # Unified error handling
    └── async_utils.py      # Rate limiter, retry, circuit breaker
```

### Key Principles

1. **Dependency flows inward** - Outer layers depend on inner layers
2. **Domain models are pure** - No external dependencies in `models/`
3. **Sources are isolated** - Each external API has its own adapter
4. **Tools are thin** - MCP tools delegate to domain/application services

## Making Changes

### AI Workflow Files

- `AGENTS.md` is the shared cross-tool baseline for workspace agents. Put only common rules there.
- `.clinerules/*.md` and `.clinerules/workflows/*.md` are the Cline-specific overlay. Keep them concise and avoid copying shared guidance from `AGENTS.md`.
- Repository skills are maintained only under `.claude/skills/*/SKILL.md`.
- Do not create or mirror repo skills under `.github/skills/`.
- Repository skills are project-scoped customizations and must stay in git so the team shares the same workflow behavior.
- Personal skills belong in a user home directory such as `~/.copilot/skills/`, `~/.claude/skills/`, or `~/.agents/skills/` and should not be committed to this repository.
- If you need to update the generated tools reference skill, edit `scripts/count_mcp_tools.py` and run `uv run python scripts/count_mcp_tools.py --update-docs`.
- Follow the official `create-skills` frontmatter rules: skill folder name must match `name`, `description` must be present and YAML-safe, and `allowed-tools` / `license` are optional fields that should only be added when they convey real behavior or licensing information.

### Branch Naming

```text
feature/description-of-feature
fix/description-of-bug
docs/description-of-docs-change
refactor/description-of-refactor
```

### Commit Messages

Follow [Conventional Commits](https://www.conventionalcommits.org/):

```text
feat: add citation export to BibTeX format
fix: handle rate limit errors in Europe PMC client
docs: update installation instructions
refactor: extract search logic to dedicated service
test: add unit tests for PICO parser
```

## Code Style

### Formatting

We use **ruff** for linting and formatting:

```bash
# Check for issues
uv run ruff check src/

# Auto-fix issues
uv run ruff check src/ --fix

# Format code
uv run ruff format src/
```

### Type Hints

All public functions must have type hints:

```python
def search_articles(
    query: str,
    limit: int = 10,
    *,
    include_abstract: bool = True,
) -> list[Article]:
    """Search for articles matching the query."""
    ...
```

### Docstrings

Use Google-style docstrings:

```python
def get_citation_tree(
    pmid: str,
    max_depth: int = 2,
) -> CitationTree:
    """Build a citation tree from a seed article.

    Args:
        pmid: The PubMed ID of the seed article.
        max_depth: Maximum depth to traverse (default: 2).

    Returns:
        A CitationTree containing related articles.

    Raises:
        ArticleNotFoundError: If the PMID doesn't exist.
    """
    ...
```

## Testing

### Running Tests

```bash
# Run all tests (single process by default)
uv run pytest

# Run with coverage
uv run pytest --cov=src/pubmed_search --cov-report=html

# Opt into local parallel execution when appropriate
uv run pytest -n auto

# Run specific test file
uv run pytest tests/test_client.py

# Run tests matching pattern
uv run pytest -k "test_search"

# Call every public tool through real MCP stdio, Streamable HTTP, and a fresh wheel
uv run pytest -q tests/test_all_tools_mcp_acceptance.py
```

The complete MCP acceptance suite is a protocol-level regression gate: it uses
an MCP client and real server processes rather than importing tool functions.
It replaces external-provider boundaries with deterministic child-process
doubles, while keeping registration, schemas, application services, durable
stores, artifacts, note exports, Chronicle revisions, pipelines, and scheduling
real.
The opt-in extended Mermaid CI job additionally renders the exact Chronicle and citation graph
sources returned by the MCP acceptance process with pinned Mermaid 11.16.1.
A separate real-stdio rejection test protects the breaking no-compatibility
boundary for retired tools, flat action bags, wrong scalar types, and malformed
containers. A second all-tool stdio pass verifies schema-declared JSON array/object
strings, including nested requests; the reported nine-PMID batch has its own regression.
Use `-m "not slow"` to omit only the fresh-wheel path during a focused local
iteration. Live provider probes remain separately opt-in with
`PUBMED_RUN_LIVE_TESTS=1 uv run pytest -m integration`.

### Writing Tests

Test observable contracts and regressions, not a coverage target. Before adding
a case, identify the incorrect result or failure that it would catch. Prefer
existing parameterized cases and provider fixtures over another coverage-only
module. Keep tests for cancellation, isolation, source failures, malformed
payloads, budgets, and durable artifacts even when they take more setup.

Remove a test when its behavior is already checked more strongly elsewhere or
it cannot detect the claimed defect (for example, `assert len(result) >= 0`,
catch-and-ignore exceptions, or testing only that a mock registration ran).
Do not remove meaningful boundary cases just to lower the count. Check retained
contracts and run the full local gate after consolidation. Coverage is diagnostic;
use targeted fault injection for critical behavior instead of manufacturing
assertions to reach a percentage. Do not generate extra CI stages for every
new unit test.


- Place tests in `tests/` directory
- Name test files as `test_*.py`
- Use `pytest` fixtures from `conftest.py`
- Mock external API calls to avoid network dependencies
- For MCP surface changes, test through `Client.call_tool`; patch provider
  boundaries in the child server rather than bypassing the protocol or tool
  adapter

For a worked example, the search comparison tests supply controlled PubMed counts and assert which concept relaxation appears in the response. [Comparison tests](tests/test_query_comparison.py)

### Test Coverage

Use the coverage report to locate untested behavior:

```bash
uv run pytest --cov=src/pubmed_search --cov-report=term-missing
```

> 💡 The project defaults to one pytest process for deterministic resource and
> subprocess behavior. Local parallel execution is explicitly opt-in with
> `-n auto`; `pytest-cov` and `pytest-xdist` remain compatible when selected.

## Pull Request Process

1. Fetch upstream and create your branch from `upstream/master`. The research workspace and MeSH concept comparisons have shipped in v0.10.0 and follow the same contribution process as the other tools.

   ```bash
   git fetch upstream
   git switch -c feature/your-feature upstream/master
   ```

2. Make the change, run the tests of the module you change, then the pre-push check.

   ```bash
   uv run --frozen python scripts/check_repo.py push
   git push -u origin feature/your-feature
   ```

3. Open a pull request against `master`. Describe the change, how to reproduce or verify it, and any effect on clients, documents or provider behavior.

After merging a release that combines several branches, maintainers can run `git fetch --prune upstream` and `git branch -r --no-merged upstream/master --list 'upstream/*'` to see which upstream branches still contain commits outside the release line.

Contributions intentionally submitted for inclusion follow section 5 of Apache License 2.0 unless explicitly stated otherwise or covered by a separate agreement. For third-party material, identify its source and license. A public PMID or DOI is usually enough to reproduce a research case. [Project license](LICENSE) · [Project history](docs/publication/README.md#project-history)

### PR Review Checklist

- [ ] Code follows project architecture (DDD/Onion)
- [ ] All tests pass
- [ ] New code has test coverage
- [ ] Documentation updated (if needed)
- [ ] No breaking changes (or documented)
- [ ] Commit messages follow convention

## Reporting Issues

Use the [issue tracker](https://github.com/u9401066/pubmed-search-mcp/issues) for questions, bugs and proposals. Include the release or commit and a small example using public identifiers. A maintainer can apply the labels.

| Area | What helps a reviewer reproduce it |
| --- | --- |
| `area:search` or `area:research-evaluation` | Query or pipeline, source, search date, and a known eligible or unexpected PMID. For a benchmark, explain how the reference set was selected. |
| `area:chronicle` | Topic, dated documents, proposed historical connection and passages supporting your reading. |
| `area:fulltext` | PMID or DOI, expected access route and what was actually readable. Omit credentials and licensed full text. |
| `area:agent-plugin` or `area:deployment` | Host, version, transport, and the minimal steps needed to reproduce an installation, handoff or service issue. |
| `area:docs-i18n` | Page, language, misleading instruction and proposed correction. |

### Bug Reports

Include:

- Python version
- OS and version
- Steps to reproduce
- Expected vs actual behavior
- Error messages/stack traces

### Feature Requests

Include:

- Use case description
- Proposed solution
- Alternatives considered

## Questions?

- Ask in [Issues](https://github.com/u9401066/pubmed-search-mcp/issues) with the workflow or document you are trying to use.

---

Thank you for contributing! 🎉
