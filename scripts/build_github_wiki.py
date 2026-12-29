"""Build GitHub Wiki Markdown pages from canonical repository docs.

The GitHub Wiki is a separate git repository. This script renders a curated
subset of canonical docs into wiki-friendly filenames and rewrites repository
relative links so the wiki remains useful outside the static docs site.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_ROOT = REPO_ROOT / "docs"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "build" / "github-wiki"
SOURCE_REF = json.loads((DOCS_ROOT / "repository-layout.json").read_text(encoding="utf-8"))["documentation_source_ref"]
REPO_URL = "https://github.com/u9401066/pubmed-search-mcp"
REPO_BLOB_BASE = f"{REPO_URL}/blob/{SOURCE_REF}"
REPO_RAW_BASE = f"https://raw.githubusercontent.com/u9401066/pubmed-search-mcp/{SOURCE_REF}"
DOCS_SITE_URL = "https://u9401066.github.io/pubmed-search-mcp/"

LINK_PATTERN = re.compile(r"(!?)\[([^\]]+)\]\(([^)]+)\)")


@dataclass(frozen=True)
class WikiPage:
    """Canonical source rendered as one GitHub Wiki page."""

    slug: str
    title: str
    source: Path


PAGES: tuple[WikiPage, ...] = (
    WikiPage("Documentation-Map", "Capabilities, evidence and document sources", DOCS_ROOT / "README.md"),
    WikiPage("Testing", "Testing and Release Gates", DOCS_ROOT / "development/TESTING.md"),
    WikiPage("Publication", "Publication and Citation", DOCS_ROOT / "publication/README.md"),
    WikiPage("MeSH-Preflight", "Blinded MeSH search decisions", DOCS_ROOT / "reports/mesh-preflight-2017/README.md"),
    WikiPage("User-Guide", "User Guide", DOCS_ROOT / "guides/USER_GUIDE.md"),
    WikiPage("User-Guide.zh-TW", "使用者指南", DOCS_ROOT / "guides/USER_GUIDE.zh-TW.md"),
    WikiPage(
        "Advanced-Research-Workflows",
        "Advanced Research Workflows",
        DOCS_ROOT / "guides/ADVANCED_RESEARCH_WORKFLOWS.md",
    ),
    WikiPage(
        "Advanced-Research-Workflows.zh-TW",
        "進階研究工作流",
        DOCS_ROOT / "guides/ADVANCED_RESEARCH_WORKFLOWS.zh-TW.md",
    ),
    WikiPage(
        "Research-Chronicle-Rebuild-Spec",
        "Research Chronicle Rebuild Spec",
        DOCS_ROOT / "design/RESEARCH_CHRONICLE_REFACTOR_SPEC.md",
    ),
    WikiPage("Developer-Guide", "Developer Guide", DOCS_ROOT / "development/DEVELOPER_GUIDE.md"),
    WikiPage("Developer-Guide.zh-TW", "開發者指南", DOCS_ROOT / "development/DEVELOPER_GUIDE.zh-TW.md"),
    WikiPage("Tools-Usage-Guide", "Tools Usage Guide", DOCS_ROOT / "guides/TOOLS_USAGE_GUIDE.md"),
    WikiPage("Tools-Usage-Guide.zh-TW", "工具使用指南", DOCS_ROOT / "guides/TOOLS_USAGE_GUIDE.zh-TW.md"),
    WikiPage("Pipeline-Tutorial", "Pipeline Tutorial", DOCS_ROOT / "guides/PIPELINE_MODE_TUTORIAL.en.md"),
    WikiPage("Pipeline-Tutorial.zh-TW", "Pipeline 教學", DOCS_ROOT / "guides/PIPELINE_MODE_TUTORIAL.md"),
    WikiPage(
        "Unified-Search-Architecture",
        "Unified Search Architecture",
        DOCS_ROOT / "architecture/UNIFIED_SEARCH_ARCHITECTURE.md",
    ),
    WikiPage(
        "Unified-Search-Architecture.zh-TW",
        "Unified Search 架構",
        DOCS_ROOT / "architecture/UNIFIED_SEARCH_ARCHITECTURE.zh-TW.md",
    ),
    WikiPage("Tool-Quality-Audit", "Tool Quality Audit", DOCS_ROOT / "research/TOOL_QUALITY_AUDIT.md"),
    WikiPage("Tool-Quality-Audit.zh-TW", "工具品質稽核", DOCS_ROOT / "research/TOOL_QUALITY_AUDIT.zh-TW.md"),
    WikiPage("Architecture", "Architecture", REPO_ROOT / "ARCHITECTURE.md"),
    WikiPage(
        "Academic-Retrieval-Benchmarks",
        "Academic Retrieval Benchmarks",
        DOCS_ROOT / "research/ACADEMIC_RETRIEVAL_BENCHMARKS.md",
    ),
    WikiPage(
        "Repository-Reliability-Audit",
        "Repository Reliability Audit",
        DOCS_ROOT / "research/REPOSITORY_RELIABILITY_AUDIT.md",
    ),
    WikiPage(
        "Quick-Reference", "Quick Reference", REPO_ROOT / "src/pubmed_search/presentation/mcp_server/TOOLS_INDEX.md"
    ),
    WikiPage("Source-Contracts", "Source Contracts", DOCS_ROOT / "architecture/SOURCE_CONTRACTS.md"),
    WikiPage("External-Services", "External Services", DOCS_ROOT / "providers/EXTERNAL_SERVICES.md"),
    WikiPage("External-Services.zh-TW", "外部服務清單", DOCS_ROOT / "providers/EXTERNAL_SERVICES.zh-TW.md"),
    WikiPage(
        "Semantic-Scholar-Data-Plane", "Semantic Scholar Data Plane", DOCS_ROOT / "providers/SEMANTIC_SCHOLAR_API.md"
    ),
    WikiPage(
        "OpenAlex-Search-And-Data-Plane", "OpenAlex Search And Data Plane", DOCS_ROOT / "providers/OPENALEX_API.md"
    ),
    WikiPage(
        "ClinicalKey-AI-Boundary", "ClinicalKey AI Boundary", DOCS_ROOT / "providers/CLINICALKEY_AI_INTEGRATION.md"
    ),
    WikiPage(
        "BioMCP-Architecture-Analysis",
        "BioMCP Architecture Analysis",
        DOCS_ROOT / "research/BIOMCP_ARCHITECTURE_ANALYSIS.md",
    ),
    WikiPage("Troubleshooting", "Troubleshooting", DOCS_ROOT / "guides/INTEGRATIONS.md"),
    WikiPage("Deployment", "Deployment", REPO_ROOT / "DEPLOYMENT.md"),
)


def _source_route_map() -> dict[str, str]:
    routes = {page.source.relative_to(REPO_ROOT).as_posix(): page.slug for page in PAGES}
    routes.update(
        {
            "README.md": f"{REPO_BLOB_BASE}/README.md",
            "README.zh-TW.md": f"{REPO_BLOB_BASE}/README.zh-TW.md",
            "docs/index.html": DOCS_SITE_URL,
        },
    )
    return routes


def _split_target(target: str) -> tuple[str, str]:
    if "#" not in target:
        return target, ""
    path, anchor = target.split("#", 1)
    return path, f"#{anchor}"


def _is_external_target(target: str) -> bool:
    return target.startswith(("http://", "https://", "mailto:", "#"))


def _rewrite_target(target: str, source_path: Path, route_map: dict[str, str], *, is_image: bool) -> str:
    if _is_external_target(target):
        return target

    clean_target, anchor = _split_target(target.strip())
    if not clean_target:
        return target

    resolved = (source_path.parent / clean_target).resolve()

    try:
        relative = resolved.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return target

    if relative in route_map:
        return route_map[relative] + anchor

    base_url = REPO_RAW_BASE if is_image else REPO_BLOB_BASE
    return f"{base_url}/{relative}{anchor}"


def _rewrite_links(markdown: str, source_path: Path, route_map: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        bang, label, target = match.groups()
        rewritten = _rewrite_target(target, source_path, route_map, is_image=bool(bang))
        return f"{bang}[{label}]({rewritten})"

    return LINK_PATTERN.sub(replace, markdown)


def _render_source_page(page: WikiPage, route_map: dict[str, str]) -> str:
    markdown = page.source.read_text(encoding="utf-8")
    rendered = _rewrite_links(markdown, page.source, route_map)
    header = (
        f"<!-- Generated from {page.source.relative_to(REPO_ROOT).as_posix()} by scripts/build_github_wiki.py -->\n"
        "<!-- Edit the canonical source doc, then regenerate this wiki page. -->\n\n"
    )
    return header + rendered


def _render_home() -> str:
    return f"""# PubMed Search MCP Wiki

This wiki is a GitHub-native mirror of the main documentation set. The full
interactive documentation site remains the preferred reading surface:

- **Docs Site**: {DOCS_SITE_URL}
- **Repository**: {REPO_URL}

## Start Here

- [Team preview capability inventory](Documentation-Map#capability-inventory)
- [User Guide](User-Guide): practical workflows for search, PICO, full text, exports, local notes, and pipelines
- [使用者指南](User-Guide.zh-TW): 繁體中文使用者工作流
- [Advanced Research Workflows](Advanced-Research-Workflows): research timeline/chronicle, Open-i image search, uploaded-image handoff, and persistent query memory
- [進階研究工作流](Advanced-Research-Workflows.zh-TW): 研究脈絡時間軸、Open-i 圖片搜尋、上傳圖片 handoff、持久化 query memory
- [Developer Guide](Developer-Guide): DDD boundaries, tool registration, docs generation, validation, and release hygiene
- [開發者指南](Developer-Guide.zh-TW): 繁體中文開發者指南

## Reference Pages

- [Publication and Citation](Publication): manuscript, evidence, bibliography and proposed evaluation
- [Tools Usage Guide](Tools-Usage-Guide) / [工具使用指南](Tools-Usage-Guide.zh-TW)
- [Pipeline Tutorial](Pipeline-Tutorial) / [Pipeline 教學](Pipeline-Tutorial.zh-TW)
- [Unified Search Architecture](Unified-Search-Architecture) / [Unified Search 架構](Unified-Search-Architecture.zh-TW)
- [Tool Quality Audit](Tool-Quality-Audit) / [工具品質稽核](Tool-Quality-Audit.zh-TW)
- [Architecture](Architecture)
- [Quick Reference](Quick-Reference)
- [Source Contracts](Source-Contracts)
- [Semantic Scholar Data Plane](Semantic-Scholar-Data-Plane)
- [OpenAlex Search And Data Plane](OpenAlex-Search-And-Data-Plane)
- [ClinicalKey AI Boundary](ClinicalKey-AI-Boundary)
- [BioMCP Architecture Analysis](BioMCP-Architecture-Analysis)
- [Troubleshooting](Troubleshooting)
- [Deployment](Deployment)

## Maintenance

These pages are generated from canonical Markdown files in the repository.
Update the source docs first, then run:

```bash
uv run python scripts/build_github_wiki.py --output /path/to/wiki
```
"""


def _render_sidebar() -> str:
    return f"""# PubMed Search MCP

- [Home](Home)
- [Capabilities and evidence](Documentation-Map#capability-inventory)
- [Docs Site]({DOCS_SITE_URL})

## Users

- [User Guide](User-Guide)
- [使用者指南](User-Guide.zh-TW)
- [Advanced Research Workflows](Advanced-Research-Workflows)
- [進階研究工作流](Advanced-Research-Workflows.zh-TW)
- [Tools Usage Guide](Tools-Usage-Guide)
- [工具使用指南](Tools-Usage-Guide.zh-TW)
- [Pipeline Tutorial](Pipeline-Tutorial)
- [Pipeline 教學](Pipeline-Tutorial.zh-TW)

## Developers

- [Publication and Citation](Publication)
- [Developer Guide](Developer-Guide)
- [開發者指南](Developer-Guide.zh-TW)
- [Unified Search Architecture](Unified-Search-Architecture)
- [Unified Search 架構](Unified-Search-Architecture.zh-TW)
- [Tool Quality Audit](Tool-Quality-Audit)
- [工具品質稽核](Tool-Quality-Audit.zh-TW)
- [Architecture](Architecture)
- [Source Contracts](Source-Contracts)
- [Semantic Scholar Data Plane](Semantic-Scholar-Data-Plane)
- [OpenAlex Search And Data Plane](OpenAlex-Search-And-Data-Plane)
- [ClinicalKey AI Boundary](ClinicalKey-AI-Boundary)
- [BioMCP Architecture Analysis](BioMCP-Architecture-Analysis)
- [Quick Reference](Quick-Reference)

## Operations

- [Troubleshooting](Troubleshooting)
- [Deployment](Deployment)
"""


def _write_text(path: Path, content: str) -> None:
    clean_lines = [line.rstrip() for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    normalized = "\n".join(clean_lines).rstrip("\n") + "\n"
    path.write_text(normalized, encoding="utf-8", newline="")


def build_wiki(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    route_map = _source_route_map()

    _write_text(output_dir / "Home.md", _render_home())
    _write_text(output_dir / "_Sidebar.md", _render_sidebar())

    for page in PAGES:
        _write_text(output_dir / f"{page.slug}.md", _render_source_page(page, route_map))


def main() -> None:
    parser = argparse.ArgumentParser(description="Build GitHub Wiki pages from canonical docs.")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT_DIR, help="Directory to write wiki markdown files."
    )
    args = parser.parse_args()

    build_wiki(args.output)
    print(f"Generated GitHub Wiki pages in {args.output}")


if __name__ == "__main__":
    main()
