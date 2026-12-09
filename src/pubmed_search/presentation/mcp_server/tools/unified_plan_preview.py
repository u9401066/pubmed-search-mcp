"""Render a proposed unified_search plan (dry run) for the calling agent.

A dry run plans without searching.  The response lists every decision the
plan made, who made it and the argument that changes it, so the agent can
amend a decision and run the search with ordinary arguments.
"""

from __future__ import annotations

from typing import Any

from pubmed_search.application.unified.decisions import decisions_payload
from pubmed_search.application.unified.tiering import strategy_tier

from .agent_output import is_structured_output_format, serialize_structured_payload

MAX_PREVIEW_STRATEGIES = 12
NEXT_STEP = "Change a decision with its override argument, then call unified_search again without dry_run."


def plan_preview_payload(plan: Any, *, search_run: dict[str, Any] | None) -> dict[str, Any]:
    """Structured proposal: query, sources, decisions and planned strategies."""
    strategies = [
        {
            "source": str(getattr(strategy, "source", "")),
            "tier": strategy_tier(strategy),
            "query": str(getattr(strategy, "query", "")),
        }
        for strategy in list(getattr(plan, "deep_strategies", []) or [])
    ]
    payload: dict[str, Any] = {
        "dry_run": True,
        "searched": False,
        "query": plan.query,
    }
    if plan.provider_neutral_query and plan.provider_neutral_query != plan.query:
        payload["provider_neutral_query"] = plan.provider_neutral_query
    payload["sources"] = list(plan.dispatch_sources)
    payload["decisions"] = decisions_payload(getattr(plan, "decisions", ()))
    if strategies:
        payload["strategies"] = strategies[:MAX_PREVIEW_STRATEGIES]
        if len(strategies) > MAX_PREVIEW_STRATEGIES:
            payload["strategies_omitted"] = len(strategies) - MAX_PREVIEW_STRATEGIES
    payload["next"] = NEXT_STEP
    if search_run is not None:
        payload["search_run"] = search_run
    return payload


def _cell(value: Any) -> str:
    if isinstance(value, list | tuple):
        text = ", ".join(str(item) for item in value)
    elif isinstance(value, dict):
        text = ", ".join(f"{key}={item}" for key, item in value.items())
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def format_plan_preview(plan: Any, *, output_format: str, search_run: dict[str, Any] | None) -> str:
    """Return the dry-run proposal in the caller's output format."""
    payload = plan_preview_payload(plan, search_run=search_run)
    if is_structured_output_format(output_format):
        return serialize_structured_payload(payload, output_format)
    lines = [
        "## Search plan (dry run: nothing was searched)",
        "",
        f"**Query:** `{_cell(payload['query'])}`",
    ]
    if "provider_neutral_query" in payload:
        lines.append(f"**Other sources receive:** `{_cell(payload['provider_neutral_query'])}`")
    lines.extend(
        [
            f"**Sources:** {_cell(payload['sources'])}",
            "",
            "| Decision | Value | By | Basis | Change with |",
            "|---|---|---|---|---|",
        ]
    )
    for decision in payload["decisions"]:
        lines.append(
            f"| {decision['point']} | {_cell(decision['value'])} | {decision['decided_by']} | "
            f"{_cell(decision['basis'])} | {_cell(decision.get('override', '-'))} |"
        )
    strategies = payload.get("strategies", [])
    if strategies:
        lines.extend(["", f"**Planned strategies** ({len(strategies) + payload.get('strategies_omitted', 0)}):"])
        lines.extend(
            f"- {strategy['source']} · {strategy['tier']} · `{_cell(strategy['query'])}`" for strategy in strategies
        )
        if payload.get("strategies_omitted"):
            lines.append(f"- … {payload['strategies_omitted']} more")
    lines.extend(["", f"_{NEXT_STEP}_"])
    return "\n".join(lines)


__all__ = ["format_plan_preview", "plan_preview_payload"]
