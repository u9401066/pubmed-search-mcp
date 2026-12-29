#!/usr/bin/env python3
"""
MCP 工具統計腳本

統計並輸出所有已註冊的 MCP 工具（從 MCPServer runtime 取得）。
可用於：
1. 確認工具數量
2. 追蹤工具變化
3. 更新文檔（README.md, README.zh-TW.md, copilot-instructions.md, TOOLS_INDEX.md）

Usage:
    uv run python scripts/count_mcp_tools.py [--json] [--update-docs] [--verbose]

Notes:
    - 只統計透過 MCP 協議暴露的工具（等同 tools/list 響應）
    - 內部函數不會被計入
    - 工具描述從 MCPServer Tool.description 屬性取得
    - 建議在 git commit 前執行 --update-docs 確保文檔同步
"""

import argparse
import asyncio
import io
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp_types import Tool

# Fix Windows cp950 encoding for emoji output
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.pubmed_search.presentation.mcp_server.server import create_server
from src.pubmed_search.presentation.mcp_server.tool_registry import (
    TOOL_CATEGORIES,
)


async def _list_registered_tool_models(mcp: MCPServer[Any]) -> list[Tool]:
    """透過 MCP SDK v2 公開 facade 取得工具模型。"""
    return list(await mcp.list_tools())


def _registered_tool_models(mcp: MCPServer[Any]) -> list[Tool]:
    """Bridge the async MCP v2 facade for this synchronous CLI."""
    return asyncio.run(_list_registered_tool_models(mcp))


def get_registered_tools(mcp: MCPServer[Any]) -> list[str]:
    """取得所有已註冊的 MCP 工具名稱（透過 MCP 公開 tools/list facade）。"""
    return sorted(tool.name for tool in _registered_tool_models(mcp))


def get_tool_details(mcp: MCPServer[Any]) -> dict[str, dict[str, Any]]:
    """
    從 MCPServer runtime 取得每個工具的詳細資訊。

    Returns:
        dict: {tool_name: {"description": str, "parameters": list[str]}}
    """
    details = {}
    for tool in _registered_tool_models(mcp):
        name = tool.name
        # 取得描述（第一行或前 100 字元）
        desc = tool.description.strip() if tool.description else ""
        # 取得第一行作為簡短描述
        first_line = desc.split("\n")[0].strip()
        # 移除開頭的 emoji 和空格
        first_line = re.sub(r"^[^\w\s]+\s*", "", first_line)

        input_schema = tool.input_schema or {}
        properties = input_schema.get("properties", {})
        details[name] = {
            "description": first_line[:100] if len(first_line) > 100 else first_line,
            "full_description": desc,
            "parameters": list(properties) if isinstance(properties, dict) else [],
        }
    return details


def get_tools_by_category() -> dict[str, list[str]]:
    """取得按類別分組的工具"""
    return {cat: info["tools"] for cat, info in TOOL_CATEGORIES.items()}


def get_category_info() -> dict[str, dict]:
    """取得類別資訊"""
    return {cat: {"name": info["name"], "description": info["description"]} for cat, info in TOOL_CATEGORIES.items()}


def count_tools(include_details: bool = False) -> tuple[dict[str, Any], MCPServer[Any]]:
    """
    統計工具數量。

    Args:
        include_details: 是否包含工具描述
    """
    # Suppress logging during server creation
    import logging

    logging.disable(logging.INFO)

    mcp = create_server()

    logging.disable(logging.NOTSET)

    tools = get_registered_tools(mcp)
    categories = get_tools_by_category()
    category_info = get_category_info()
    declared_tools = {name for category in TOOL_CATEGORIES.values() for name in category["tools"]}
    registered_tools = set(tools)
    missing = sorted(declared_tools - registered_tools)
    extra = sorted(registered_tools - declared_tools)

    result = {
        "timestamp": datetime.now().isoformat(),
        "total_tools": len(tools),
        "total_categories": len(categories),
        "tools": tools,
        "categories": {
            cat: {
                "name": category_info[cat]["name"],
                "description": category_info[cat]["description"],
                "count": len(t),
                "tools": t,
            }
            for cat, t in categories.items()
        },
        "validation": {
            "valid": not missing and not extra,
            "missing": missing,
            "extra": extra,
        },
    }

    if include_details:
        result["tool_details"] = get_tool_details(mcp)

    return result, mcp


def update_copilot_instructions(stats: dict, mcp: MCPServer[Any]) -> bool:
    """更新 copilot-instructions.md 中的工具數量和列表"""
    instructions_path = Path(__file__).parent.parent / ".github" / "copilot-instructions.md"

    if not instructions_path.exists():
        print(f"Warning: {instructions_path} not found")
        return False

    content = instructions_path.read_text(encoding="utf-8")
    updated = False

    # 1. 更新工具數量 "34+ MCP Tools"
    patterns = [
        (r"\*\*(\d+)\+ MCP Tools\*\*", f"**{stats['total_tools']}+ MCP Tools**"),
        (r"\*\*(\d+) MCP Tools\*\*", f"**{stats['total_tools']} MCP Tools**"),
        (r"(\d+)\+ MCP Tools", f"{stats['total_tools']}+ MCP Tools"),
        (r"(\d+) MCP Tools", f"{stats['total_tools']} MCP Tools"),
    ]

    for pattern, replacement in patterns:
        if re.search(pattern, content):
            new_content = re.sub(pattern, replacement, content)
            if new_content != content:
                content = new_content
                updated = True

    # 2. 生成工具列表區塊（按類別）
    tool_details = get_tool_details(mcp)

    # 生成 "## 📚 Tool Categories" 區塊的新內容
    tool_categories_section = generate_tool_categories_markdown(stats, tool_details)

    # 尋找並替換 Tool Categories 區塊
    # 從 "## 📚 Tool Categories" 到下一個 "## " 或 "---"
    pattern = r"(## 📚 Tool Categories\n)(.*?)((?=\n## )|(?=\n---)|$)"
    match = re.search(pattern, content, re.DOTALL)

    if match:
        new_section = match.group(1) + tool_categories_section
        new_content = content[: match.start()] + new_section + content[match.end() :]
        if new_content != content:
            content = new_content
            updated = True

    if updated:
        instructions_path.write_text(content, encoding="utf-8")
        print(f"✅ Updated {instructions_path}")
    else:
        print(f"ℹ️  No updates needed in {instructions_path}")

    return updated


def _get_category_order(stats: dict) -> list[str]:
    """動態取得類別順序。

    優先使用預定義的順序，自動附加新增的類別到尾端。
    這樣新增類別時不需要手動更新此列表。
    """
    preferred_order = [
        "search",
        "query_intelligence",
        "discovery",
        "fulltext",
        "ncbi_extended",
        "citation_network",
        "export",
        "session",
        "institutional",
        "vision",
        "icd",
        "timeline",
    ]
    # Append any categories not in the preferred order
    all_cats = list(stats["categories"].keys())
    for cat in all_cats:
        if cat not in preferred_order:
            preferred_order.append(cat)
    return preferred_order


def generate_tool_categories_markdown(stats: dict, tool_details: dict) -> str:
    """生成工具類別的 Markdown 內容"""
    lines = []

    # 動態取得類別順序（自動包含新增類別）
    category_order = _get_category_order(stats)

    for cat_key in category_order:
        if cat_key not in stats["categories"]:
            continue

        cat = stats["categories"][cat_key]
        lines.append(f"\n### {cat['name']}")
        lines.append(f"*{cat['description']}*\n")
        lines.append("| Tool | Purpose |")
        lines.append("|------|---------|")

        for tool_name in cat["tools"]:
            desc = tool_details.get(tool_name, {}).get("description", "")
            lines.append(f"| `{tool_name}` | {desc} |")
        lines.append("")

    return "\n".join(lines)


def update_tools_index(stats: dict, mcp: MCPServer[Any]) -> bool:
    """更新 TOOLS_INDEX.md 中的工具數量和列表"""
    index_path = (
        Path(__file__).parent.parent / "src" / "pubmed_search" / "presentation" / "mcp_server" / "TOOLS_INDEX.md"
    )

    if not index_path.exists():
        print(f"Warning: {index_path} not found")
        return False

    tool_details = get_tool_details(mcp)

    # 生成完整的 TOOLS_INDEX.md 內容
    content = generate_tools_index_markdown(stats, tool_details)

    old_content = index_path.read_text(encoding="utf-8")
    if content != old_content:
        index_path.write_text(content, encoding="utf-8")
        print(f"✅ Updated {index_path}")
        return True

    print(f"ℹ️  No updates needed in {index_path}")
    return False


def _render_markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    """Render a compact markdown table for generated docs."""
    rendered = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        rendered.append("| " + " | ".join(row) + " |")
    return rendered


def _generate_mcp_server_file_tree() -> list[str]:
    """Render the current MCP presentation files without a stale hand list."""
    mcp_root = Path(__file__).parent.parent / "src" / "pubmed_search" / "presentation" / "mcp_server"
    root_files = sorted(
        path.name
        for path in mcp_root.iterdir()
        if path.is_file() and (path.suffix == ".py" or path.name == "TOOLS_INDEX.md")
    )
    tool_files = sorted(path.name for path in (mcp_root / "tools").glob("*.py"))

    lines = ["mcp_server/"]
    lines.extend(f"├── {name}" for name in root_files)
    lines.append("└── tools/")
    for index, name in enumerate(tool_files):
        branch = "└──" if index == len(tool_files) - 1 else "├──"
        lines.append(f"    {branch} {name}")
    return lines


def generate_tools_index_markdown(stats: dict, tool_details: dict) -> str:
    """生成完整的 TOOLS_INDEX.md 內容"""
    lines = [
        "# PubMed Search MCP - Tools Index",
        "",
        f"Quick reference for all {stats['total_tools']} available MCP tools. Auto-generated from `tool_registry.py`.",
        "",
        "Use `docs/guides/TOOLS_USAGE_GUIDE.md` for the capability-first usage manual, not just the raw inventory.",
        "Automatic input correction, published schemas and structured repair errors: `docs/guides/TOOLS_USAGE_GUIDE.md#input-formats-and-validation`.",
        "",
        "---",
        "",
        "## Capability Compression",
        "",
        f"The current surface is {stats['total_tools']} tools, but the practical comprehension model is 8 capability families.",
        "",
        "- Theoretical lower bound without removing capability: 6 multiplexed meta-tools",
        "- Practical minimum for human/agent understanding: 8 capability families",
        "- Recommended reading order: capability guide first, inventory second",
    ]

    # 動態取得類別順序（自動包含新增類別）
    category_order = _get_category_order(stats)

    for cat_key in category_order:
        if cat_key not in stats["categories"]:
            continue

        cat = stats["categories"][cat_key]
        lines.extend(["", f"## {cat['name']}", "", cat["description"], ""])
        rows: list[list[str]] = []

        for tool_name in cat["tools"]:
            desc = tool_details.get(tool_name, {}).get("description", "")
            rows.append([f"`{tool_name}`", desc])

        lines.extend(_render_markdown_table(["Tool", "Description"], rows))

    # 檔案結構
    lines.extend(
        [
            "",
            "---",
            "",
            "## 檔案結構",
            "",
            "```text",
            *_generate_mcp_server_file_tree(),
            "```",
            "",
            "---",
            "",
            f"*Total: {stats['total_tools']} tools in {stats['total_categories']} categories*",
            "*Auto-generated by `scripts/count_mcp_tools.py --update-docs`*",
        ]
    )

    return "\n".join(lines) + "\n"


def update_readme(stats: dict, readme_path: Path, is_chinese: bool = False) -> bool:
    """
    更新 README.md 或 README.zh-TW.md 中的工具數量。

    Args:
        stats: 工具統計資訊
        readme_path: README 檔案路徑
        is_chinese: 是否為中文版
    """
    if not readme_path.exists():
        print(f"Warning: {readme_path} not found")
        return False

    content = readme_path.read_text(encoding="utf-8")
    updated = False
    tool_count = stats["total_tools"]

    # 更新工具數量的各種模式
    patterns = [
        # English: "21 MCP Tools" or "**21 MCP Tools**"
        (r"\*\*(\d+) MCP Tools\*\*", f"**{tool_count} MCP Tools**"),
        (r"(\d+) MCP Tools", f"{tool_count} MCP Tools"),
        # Chinese: "21 個 MCP 工具" or "**21 個 MCP 工具**"
        (r"\*\*(\d+) 個 MCP 工具\*\*", f"**{tool_count} 個 MCP 工具**"),
        (r"(\d+) 個 MCP 工具", f"{tool_count} 個 MCP 工具"),
    ]

    for pattern, replacement in patterns:
        if re.search(pattern, content):
            new_content = re.sub(pattern, replacement, content)
            if new_content != content:
                content = new_content
                updated = True

    if updated:
        readme_path.write_text(content, encoding="utf-8")
        print(f"✅ Updated {readme_path.name}: {tool_count} tools")
    else:
        print(f"ℹ️  No updates needed in {readme_path.name}")

    return updated


def update_all_readmes(stats: dict) -> int:
    """更新所有 README 檔案，返回更新數量"""
    root = Path(__file__).parent.parent
    updated_count = 0

    # README.md (English)
    if update_readme(stats, root / "README.md", is_chinese=False):
        updated_count += 1

    # README.zh-TW.md (Chinese)
    if update_readme(stats, root / "README.zh-TW.md", is_chinese=True):
        updated_count += 1

    # copilot-studio/README.md
    copilot_readme = root / "copilot-studio" / "README.md"
    if copilot_readme.exists():
        if update_readme(stats, copilot_readme, is_chinese=True):
            updated_count += 1

    return updated_count


def update_agent_guide(stats: dict, mcp: MCPServer[Any]) -> bool:
    """
    更新 agent_guide.py（資源 pubmed://guide）中的「所有可用工具」區塊。

    只替換最後的工具列表區塊，保留搜尋策略說明等手寫內容。
    """
    guide_path = (
        Path(__file__).parent.parent / "src" / "pubmed_search" / "presentation" / "mcp_server" / "agent_guide.py"
    )

    if not guide_path.exists():
        print(f"Warning: {guide_path} not found")
        return False

    content = guide_path.read_text(encoding="utf-8")
    tool_details = get_tool_details(mcp)

    # 生成新的工具列表區塊
    new_tool_section = _generate_guide_tool_list(stats, tool_details)

    # 尋找並替換 "所有可用工具" 區塊（從標題到 NOTE 結尾）
    pattern = (
        r"(═{10,}\n🔧 所有可用工具\n═{10,}\n)"
        r"(.*?)"
        r"(NOTE: 搜尋結果自動暫存.*?不需依賴 Agent 記憶。)"
    )
    match = re.search(pattern, content, re.DOTALL)

    if not match:
        print(f"Warning: Could not find '所有可用工具' section in {guide_path}")
        return False

    # 替換工具列表內容
    new_content = content[: match.start(2)] + new_tool_section + "\n" + match.group(3) + content[match.end() :]

    if new_content != content:
        guide_path.write_text(new_content, encoding="utf-8")
        print(f"✅ Updated {guide_path.name}: {stats['total_tools']} tools")
        return True

    print(f"ℹ️  No updates needed in {guide_path.name}")
    return False


def _generate_guide_tool_list(stats: dict, tool_details: dict) -> str:
    """生成 agent_guide.py 的工具列表內容"""
    lines = []

    # 動態取得類別順序（自動包含新增類別）
    category_order = _get_category_order(stats)

    for cat_key in category_order:
        if cat_key not in stats["categories"]:
            continue

        cat = stats["categories"][cat_key]
        lines.append(f"\n### {cat['name']}")

        for tool_name in cat["tools"]:
            desc = tool_details.get(tool_name, {}).get("description", "")
            lines.append(f"- {tool_name}: {desc}")

    lines.append("")
    return "\n".join(lines)


def update_skill_tools_reference(stats: dict, mcp: MCPServer[Any]) -> bool:
    """
    更新 .claude/skills/pubmed-mcp-tools-reference/SKILL.md。

    從 MCPServer runtime 自動生成完整的工具參考。
    """
    skill_path = Path(__file__).parent.parent / ".claude" / "skills" / "pubmed-mcp-tools-reference" / "SKILL.md"

    if not skill_path.exists():
        print(f"Warning: {skill_path} not found")
        return False

    tool_details = get_tool_details(mcp)
    new_content = _generate_skill_tools_reference(stats, tool_details)

    old_content = skill_path.read_text(encoding="utf-8")
    if new_content != old_content:
        skill_path.write_text(new_content, encoding="utf-8", newline="\n")
        print(f"✅ Updated {skill_path.name}: {stats['total_tools']} tools")
        return True

    print(f"ℹ️  No updates needed in {skill_path.name}")
    return False


def _generate_skill_tools_reference(stats: dict, tool_details: dict) -> str:
    """生成 pubmed-mcp-tools-reference SKILL.md 的完整內容"""
    total = stats["total_tools"]
    categories = stats["categories"]

    lines = [
        "---",
        "name: pubmed-mcp-tools-reference",
        f'description: "All {total} tools and the shell command: 工具列表, 有哪些工具, 完整功能, tool reference."',
        "---",
        "",
        "# PubMed Search MCP 工具完整參考",
        "",
        "有 shell，而且要存檔、過濾或串接整批結果時，用指令，不必自己寫 E-utilities 或 iCite 腳本（已安裝則直接用 `pubmed-search`）：",
        "",
        "```bash",
        "uvx -q --from pubmed-search-mcp pubmed-search search 'remimazolam[tiab] AND delirium[tiab]' --all -o hits.tsv",
        "```",
        "",
        "其他子指令：`count`、`fetch`、`citing`、`refs`、`similar`、`shared`、`expand`、`fulltext`、`trials`、`mesh`、`check-refs`、`check-quotes`、`fields`、`sources`（各有 `-h`）。`trials NCT...` 加 `--outcomes` 或 `--adverse` 列出已公布的結果或不良事件；`check-quotes` 也能找出引文的出處。與工具同一套服務，每筆一行、不截斷。",
        "",
        "## 描述",
        f"所有 {total} 個 MCP 工具的完整參考，包含參數說明和使用範例。",
        "",
        "能力導向使用請先看 `docs/guides/TOOLS_USAGE_GUIDE.zh-TW.md`。",
        "PMID 格式、JSON 容器字串與整批驗證，依該指南的「輸入格式與防呆」共用契約。",
        "",
        "> **⚠️ 注意**：此文件由 `scripts/count_mcp_tools.py --update-docs` 自動生成。",
        "> 手動修改會在下次執行時被覆蓋。",
        "",
        "---",
        "",
        "## 濃縮理解模型",
        "",
        f"目前對外是 {total} 個工具，但建議先用 8 個能力族來理解。",
        "",
        "- 理論最小下限：6 個 multiplexed meta-tools",
        "- 實務可理解下限：8 個能力族",
        "- 建議：先學能力族，再查完整工具表",
        "",
        "能力族如下：搜尋、查詢規劃、論文探索、全文與取得、視覺與脈絡、實體與術語、結果與記憶、自動化與保存。",
        "",
        "---",
        "",
        "## 工具分類總覽",
        "",
        "| 類別 | 工具數 | 主要用途 |",
        "|------|--------|----------|",
    ]

    # 動態取得類別順序（自動包含新增類別）
    category_order = _get_category_order(stats)

    for cat_key in category_order:
        if cat_key not in categories:
            continue
        cat = categories[cat_key]
        lines.append(f"| {cat['name']} | {cat['count']} | {cat['description']} |")

    lines.append("")
    lines.append("---")

    # 每個類別的工具詳情
    for cat_key in category_order:
        if cat_key not in categories:
            continue
        cat = categories[cat_key]
        lines.append("")
        lines.append(f"## {cat['name']}")
        lines.append(f"*{cat['description']}*")
        lines.append("")
        lines.append("| 工具 | 說明 |")
        lines.append("|------|------|")

        for tool_name in cat["tools"]:
            desc = tool_details.get(tool_name, {}).get("description", "")
            lines.append(f"| `{tool_name}` | {desc} |")

    # 常用工作流程
    lines.extend(
        [
            "",
            "---",
            "",
            "## 常用工作流程",
            "",
            "### 快速搜尋",
            "```",
            "unified_search → fetch_article_details → prepare_export",
            "```",
            "",
            "### 系統性搜尋",
            "```",
            "generate_search_queries → Boolean query → analyze_search_query → unified_search",
            "```",
            "",
            "### PICO 搜尋",
            "```",
            "Agent P/I/C/O -> validate_pico_plan handoff -> unified_search(template:pico) / expanded Boolean",
            "```",
            "",
            "### 論文探索",
            "```",
            "fetch_article_details → find_related_articles + find_citing_articles + build_citation_tree",
            "```",
            "",
            "### 全文取得",
            "```",
            "get_fulltext → get_article_figures / get_text_mined_terms / get_institutional_link",
            "```",
            "",
            "---",
            "",
            f"*Total: {total} tools in {len(categories)} categories*",
            "*Auto-generated by `scripts/count_mcp_tools.py --update-docs`*",
        ]
    )

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Count and document MCP tools (from MCPServer runtime)",
        epilog="Examples:\n"
        "  uv run python scripts/count_mcp_tools.py           # Basic stats\n"
        "  uv run python scripts/count_mcp_tools.py --json    # JSON output\n"
        "  uv run python scripts/count_mcp_tools.py --update-docs  # Update docs\n"
        "  uv run python scripts/count_mcp_tools.py --verbose # With descriptions",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--json", action="store_true", help="Output as JSON (includes tool details)")
    parser.add_argument("--update-docs", action="store_true", help="Update documentation files")
    parser.add_argument("--quiet", "-q", action="store_true", help="Minimal output (just count)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show tool descriptions")
    args = parser.parse_args()

    include_details = args.json or args.update_docs or args.verbose
    stats, mcp = count_tools(include_details=include_details)

    if args.json:
        print(json.dumps(stats, indent=2, ensure_ascii=False))
        return

    if args.quiet:
        print(stats["total_tools"])
        return

    # 標準輸出
    print("=" * 60)
    print("  PubMed Search MCP - Tool Statistics")
    print(f"  Generated: {stats['timestamp'][:19]}")
    print("  Source: MCPServer runtime (MCP tools/list equivalent)")
    print("=" * 60)
    print()
    print(f"  📊 Total MCP Tools: {stats['total_tools']}")
    print(f"  📁 Categories: {stats['total_categories']}")
    print()

    print("  By Category:")
    for cat_key, cat in stats["categories"].items():
        print(f"    - {cat['name']}: {cat['count']}")
    print()

    if stats["validation"]["valid"]:
        print("  ✅ Validation: PASSED (TOOL_CATEGORIES in sync)")
    else:
        print("  ❌ Validation: FAILED")
        if stats["validation"]["missing"]:
            print(f"     Missing: {stats['validation']['missing']}")
        if stats["validation"]["extra"]:
            print(f"     Extra: {stats['validation']['extra']}")
    print()

    if args.verbose and "tool_details" in stats:
        print("  All Tools (with descriptions):")
        for i, tool in enumerate(stats["tools"], 1):
            desc = stats["tool_details"].get(tool, {}).get("description", "")
            print(f"    {i:2}. {tool}")
            if desc:
                print(f"        └─ {desc[:60]}{'...' if len(desc) > 60 else ''}")
    else:
        print("  All Tools:")
        for i, tool in enumerate(stats["tools"], 1):
            print(f"    {i:2}. {tool}")

    print()
    print("=" * 60)

    if args.update_docs:
        print()
        print("Updating documentation...")
        print()

        # 統計更新
        updated_files = 0

        # 1. README 檔案（工具數量）
        print("📄 README files:")
        updated_files += update_all_readmes(stats)
        print()

        # 2. Copilot Instructions（工具數量 + 列表）
        print("📋 Copilot Instructions:")
        if update_copilot_instructions(stats, mcp):
            updated_files += 1
        print()

        # 3. TOOLS_INDEX.md（完整工具索引）
        print("📚 Tools Index:")
        if update_tools_index(stats, mcp):
            updated_files += 1
        print()

        # 4. agent_guide.py（資源 pubmed://guide 的工具列表）
        print("🤖 Agent Guide:")
        if update_agent_guide(stats, mcp):
            updated_files += 1
        print()

        # 5. Claude Skill: pubmed-mcp-tools-reference（完整工具參考）
        print("📖 Skill: pubmed-mcp-tools-reference:")
        if update_skill_tools_reference(stats, mcp):
            updated_files += 1

        print()
        print(f"📊 Summary: {updated_files} file(s) updated")
        print(f"   Total MCP Tools: {stats['total_tools']}")
        print(f"   Categories: {stats['total_categories']}")
        print()
        print("💡 Tip: Run 'git diff' to review changes")


if __name__ == "__main__":
    main()
