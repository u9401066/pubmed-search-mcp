"""Shared agent-oriented JSON helpers for MCP tool responses.

Design:
    This module centralizes structured response building for agents and MCP
    clients, including source counts, next-tool suggestions, and output-format
    negotiation between markdown, JSON, and TOON.

Maintenance:
    Keep schema-like payload shaping here so individual tools do not drift in
    their structured output contracts. When adding a new shared field, update
    these helpers first and let formatters consume the new contract.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


class SourceCountRow(TypedDict):
    """Normalized source count row for agent-facing JSON responses."""

    source: str
    returned: int
    total_available: int | None
    has_more: bool | None


ProvenanceKind = Literal["direct", "indirect", "derived", "mixed", "supplied"]
OutputFormat = Literal["markdown", "json", "toon"]
StructuredOutputFormat = Literal["json", "toon"]


def normalize_output_format(value: str | None, default: OutputFormat = "markdown") -> OutputFormat:
    """Normalize output format to markdown/json/toon with a safe default."""
    if not isinstance(value, str):
        return default

    normalized = value.strip().lower()
    if normalized == "toon":
        return "toon"
    if normalized == "json":
        return "json"
    return default


def preferred_structured_output_format(
    value: OutputFormat | str | None,
    default: StructuredOutputFormat = "json",
) -> StructuredOutputFormat:
    """Resolve whether structured output should be emitted as JSON or TOON."""
    normalized = normalize_output_format(value, default=default)
    return "toon" if normalized == "toon" else "json"


def is_structured_output_format(value: OutputFormat | str | None) -> bool:
    """Return whether the requested format is one of the structured encodings."""
    return normalize_output_format(value, default="markdown") in {"json", "toon"}


def serialize_structured_payload(
    payload: Any,
    output_format: OutputFormat | StructuredOutputFormat | str = "json",
    *,
    compact: bool = False,
) -> str:
    """Serialize a structured payload as JSON or TOON; ``compact`` drops JSON indentation."""
    normalized = preferred_structured_output_format(output_format)
    if normalized == "toon":
        try:
            import toons
        except ImportError as exc:  # pragma: no cover - guarded by runtime dependency
            raise RuntimeError("TOON output requested but the 'toons' package is not installed") from exc
        return toons.dumps(payload)

    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def fit_record_list_to_budget(
    payload: dict[str, Any],
    *,
    key: str,
    output_format: OutputFormat | StructuredOutputFormat | str,
    budget_chars: int | None,
    remainder_call: Callable[[list[dict[str, Any]]], str],
    adjust: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
) -> str:
    """Serialize ``payload`` within ``budget_chars`` without degrading its records.

    ``adjust(candidate, shown)`` lets the caller rewrite fields that depend on
    how many records are shown (pagination offsets) before a candidate is sized.

    For tools whose records are the point (full abstracts): drop JSON
    indentation first, then keep the longest prefix of ``payload[key]`` that
    fits and name the call that returns the rest, so the agent reads every
    record inline across a few calls instead of a host-saved file it may not open.
    """
    text = serialize_structured_payload(payload, output_format)
    if not budget_chars or len(text) <= budget_chars:
        return text
    compact = preferred_structured_output_format(output_format) == "json"
    text = serialize_structured_payload(payload, output_format, compact=compact)
    if len(text) <= budget_chars:
        return text
    records = list(payload.get(key) or [])
    low, high, best = 1, len(records), None
    while low <= high:  # keep at least one record; the largest prefix that fits
        middle = (low + high) // 2
        # First, so that a reader of the head of a long reply sees that it was cut.
        candidate = {
            "response_budget": {
                "budget_chars": budget_chars,
                "shown": middle,
                "omitted": len(records) - middle,
                "rest": remainder_call(records[middle:]),
            },
            **payload,
            key: records[:middle],
        }
        if adjust is not None:
            candidate = adjust(candidate, middle)
        rendered = serialize_structured_payload(candidate, output_format, compact=compact)
        if len(rendered) <= budget_chars or middle == 1:
            best = rendered
            low = middle + 1
        else:
            high = middle - 1
    return best or text


def fit_markdown_records_to_budget(
    count: int,
    render: Callable[[int], str],
    *,
    budget_chars: int | None,
) -> str:
    """Render the longest prefix of ``count`` records that fits ``budget_chars``.

    ``render(shown)`` returns the whole reply with the first ``shown`` records,
    including :func:`markdown_budget_note` when ``shown < count``. At least one
    record is kept, as in :func:`fit_record_list_to_budget`.
    """
    text = render(count)
    if not budget_chars or len(text) <= budget_chars or count <= 1:
        return text
    low, high, best = 1, count - 1, None
    while low <= high:
        middle = (low + high) // 2
        rendered = render(middle)
        if len(rendered) <= budget_chars or middle == 1:
            best = rendered
            low = middle + 1
        else:
            high = middle - 1
    return best or text


def markdown_budget_note(shown: int, total: int, budget_chars: int | None, rest_call: str) -> str:
    """The Markdown line that names how many records a reply left out and the call that returns them."""
    if shown >= total:
        return ""
    return (
        f"\n\n> **Response budget:** {shown} of {total} records shown to stay within {budget_chars or 0:,} "
        f"characters. The rest: `{rest_call}`"
    )


#: PMIDs a next-tool command spells out. A command, its ``example`` copy and
#: ``next_commands`` each repeat it, so 1,000 PMIDs would crowd the records out
#: of the response budget; longer sets are named by the field that lists them.
MAX_HINT_PMIDS = 20


def hint_pmids(pmids: Sequence[object], *, listed_in: str) -> tuple[str, str]:
    """Comma-joined PMIDs for a next-tool command, and a note when some were left out.

    Returns at most :data:`MAX_HINT_PMIDS` PMIDs. The note, empty when none
    were left out, is a sentence for the suggestion's reason that names the
    response field (``listed_in``) holding the whole set.
    """
    ids = [str(pmid) for pmid in pmids if pmid]
    if len(ids) <= MAX_HINT_PMIDS:
        return ",".join(ids), ""
    return (
        ",".join(ids[:MAX_HINT_PMIDS]),
        f" The command names the first {MAX_HINT_PMIDS} of {len(ids)} PMIDs; `{listed_in}` lists them all.",
    )


def make_source_count_row(
    source: str,
    returned: int,
    total_available: int | None = None,
) -> SourceCountRow:
    """Build a standard source count row."""
    returned_count = int(returned or 0)
    total_count = int(total_available) if total_available is not None else None
    return {
        "source": source,
        "returned": returned_count,
        "total_available": total_count,
        "has_more": total_count > returned_count if total_count is not None else None,
    }


def sort_source_count_rows(rows: Sequence[SourceCountRow]) -> list[SourceCountRow]:
    """Sort source rows by signal strength for stable agent consumption."""
    return sorted(
        rows,
        key=lambda row: (
            int(row["total_available"] or row["returned"] or 0),
            int(row["returned"] or 0),
            str(row["source"]),
        ),
        reverse=True,
    )


def make_next_tool(tool: str, reason: str, command: str) -> dict[str, str]:
    """Build a standard tool-chaining suggestion."""
    return {
        "tool": tool,
        "reason": reason,
        "command": command,
        "example": command,
    }


_PUBLISHED_TOOLS: frozenset[str] | None = None
_UNPUBLISHED_TOOL: re.Pattern[str] | None = None


def tools_published(*names: str) -> bool:
    """Whether this server's tool profile publishes every named tool."""
    return _PUBLISHED_TOOLS is None or all(name in _PUBLISHED_TOOLS for name in names)


def set_published_tools(names: frozenset[str] | None, unpublished: frozenset[str] = frozenset()) -> None:
    """Restrict next-tool suggestions to the published tool profile (``None`` = all).

    ``unpublished`` are the tools the profile leaves out; see :func:`note_unpublished_tools`.
    """
    global _PUBLISHED_TOOLS, _UNPUBLISHED_TOOL  # one profile per server process
    _PUBLISHED_TOOLS = names
    _UNPUBLISHED_TOOL = re.compile(rf"\b(?:{'|'.join(sorted(unpublished))})\b") if unpublished else None


def note_unpublished_tools(reply: str, output_format: str | None = None) -> str:
    """``reply`` with the profile that the tools it names and this server does not publish need.

    The server passes every tool reply, prompt and resource through here, so
    advice written for the full tool set needs no profile check of its own. A
    JSON or TOON reply gets a field, so that it still parses; text gets a last line.
    """
    if _UNPUBLISHED_TOOL is None or "PUBMED_TOOL_PROFILE" in reply:
        return reply
    names = sorted(set(_UNPUBLISHED_TOOL.findall(reply)))
    if not names:
        return reply
    note = f"Not published by this server: {', '.join(names)} (needs PUBMED_TOOL_PROFILE=full)."
    text = reply.rstrip()
    if _is_json_object(text):
        head = text[:-1].rstrip()
        gap = "\n  " if "\n" in text else ""
        return f'{head},{gap}"unpublished_tools": {json.dumps(note)}{gap[:1]}}}'
    if normalize_output_format(output_format) == "toon":
        return f"{text}\nunpublished_tools: {json.dumps(note)}"
    return f"{text}\n\n{note}"


def _is_json_object(text: str) -> bool:
    if not text.startswith("{"):
        return False
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def finalize_next_tools(
    suggestions: Sequence[Mapping[str, str]],
    *,
    max_items: int = 4,
) -> tuple[list[dict[str, str]], list[str]]:
    """Deduplicate next-tool suggestions and return both rich and flat command views."""
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 0:
        raise ValueError("max_items must be a nonnegative integer")
    if max_items == 0:
        return [], []
    seen_tools: set[str] = set()
    next_tools: list[dict[str, str]] = []

    for suggestion in suggestions:
        tool = str(suggestion.get("tool", "")).strip()
        command = str(suggestion.get("command") or suggestion.get("example") or "").strip()
        reason = str(suggestion.get("reason", "")).strip()
        if not tool or not command or tool in seen_tools:
            continue
        if _PUBLISHED_TOOLS is not None and tool not in _PUBLISHED_TOOLS:
            continue
        next_tools.append(make_next_tool(tool, reason, command))
        seen_tools.add(tool)
        if len(next_tools) >= max_items:
            break

    return next_tools, [suggestion["command"] for suggestion in next_tools]


def make_section_provenance(
    *,
    surfacing_source: str,
    canonical_host: str | None,
    provenance: ProvenanceKind,
    note: str,
    upstream_sources: Sequence[str] | None = None,
    fields: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a standard section-level provenance descriptor."""
    entry: dict[str, Any] = {
        "surfacing_source": surfacing_source,
        "canonical_host": canonical_host,
        "provenance": provenance,
        "note": note,
    }
    if upstream_sources:
        entry["upstream_sources"] = list(dict.fromkeys(upstream_sources))
    if fields:
        entry["fields"] = list(fields)
    return entry
