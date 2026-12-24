"""Helpers for persisting MCP tool output artifacts."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, cast

from pubmed_search.shared.settings import load_settings

from ._common import get_session_manager
from .agent_output import tools_published

logger = logging.getLogger(__name__)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def artifact_read_chars(budget_chars: int | None = None) -> int | None:
    """``max_chars`` for an emitted artifact read, sized to the response budget.

    ``read_session`` returns up to 200,000 characters per read by default,
    several times the response budget. Emitted read commands name a page that
    fits the budget (three quarters of it, leaving room for the envelope and
    JSON escaping); the reply's ``next_offset`` continues. ``None`` when the
    budget is off, so the command keeps the default. Pass ``budget_chars``
    when settings were already loaded, so this does not read them again.
    """
    from pubmed_search.presentation.mcp_server.session_tools import DEFAULT_ARTIFACT_READ_MAX_CHARS

    budget = load_settings().response_budget_chars if budget_chars is None else budget_chars
    if not budget:
        return None
    return max(1_000, min(DEFAULT_ARTIFACT_READ_MAX_CHARS, budget * 3 // 4))


def artifact_read_command(
    kind: str,
    value: str,
    file_name: str | None = None,
    *,
    budget_chars: int | None = None,
) -> str:
    """The read_session call that reads one artifact file in a budget-sized page."""
    parts = [f'"action":"artifact","locator":{{"kind":"{kind}","value":"{value}"}}']
    if file_name:
        parts.append(f'"artifact_file":"{file_name}"')
    max_chars = artifact_read_chars(budget_chars)
    if max_chars is not None:
        parts.append(f'"max_chars":{max_chars}')
    return "read_session(request={" + ",".join(parts) + "})"


def artifact_persistence_enabled() -> bool:
    """Return whether a session manager is available for artifact persistence."""
    return get_session_manager() is not None


def artifact_locator(
    manifest: dict[str, Any] | None,
    *,
    include_local_paths: bool = False,
    budget_chars: int | None = None,
) -> dict[str, Any] | None:
    """Return the compact artifact locator suitable for tool responses.

    ``budget_chars`` sizes the emitted read commands; when omitted, the
    response budget is read from settings once. Without a published
    ``read_session`` the locator carries no read commands.
    """
    if not manifest:
        return None

    primary_file = str(manifest.get("primary_file") or "")
    artifact_id = str(manifest.get("artifact_id") or "")
    artifact_uri = str(manifest.get("artifact_uri") or "")
    raw_files = manifest.get("files")
    if not (artifact_id or artifact_uri) or not primary_file or not isinstance(raw_files, dict):
        logger.warning("Ignoring malformed artifact manifest without identity, primary file, or file index")
        return None
    if primary_file not in raw_files:
        logger.warning("Ignoring malformed artifact manifest whose primary file is not indexed")
        return None
    for file_name, raw_info in raw_files.items():
        if not isinstance(file_name, str) or not file_name or not isinstance(raw_info, dict):
            logger.warning("Ignoring malformed artifact manifest with an invalid file record")
            return None
        checksum = raw_info.get("sha256")
        if not isinstance(checksum, str) or _SHA256_RE.fullmatch(checksum) is None:
            logger.warning("Ignoring malformed artifact manifest with a missing or invalid checksum")
            return None
    primary_checksum = manifest.get("sha256")
    if (
        not isinstance(primary_checksum, str)
        or _SHA256_RE.fullmatch(primary_checksum) is None
        or primary_checksum != raw_files[primary_file].get("sha256")
    ):
        logger.warning("Ignoring malformed artifact manifest with an unverifiable primary checksum")
        return None
    summary = cast("dict[str, Any]", manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {})
    metadata = cast("dict[str, Any]", manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else {})
    files = sorted(raw_files)
    read_order = [file for file in summary.get("read_order", []) if file in files]
    for file in files:
        if file not in read_order:
            read_order.append(file)

    if budget_chars is None:
        budget_chars = load_settings().response_budget_chars

    readable = tools_published("read_session")

    def _read_command(file_name: str) -> str:
        if not artifact_id or not readable:
            return ""
        return artifact_read_command("artifact_id", artifact_id, file_name, budget_chars=budget_chars)

    def _read_uri_command(file_name: str) -> str:
        if not artifact_uri or not readable:
            return ""
        return artifact_read_command("artifact_uri", artifact_uri, file_name, budget_chars=budget_chars)

    read_files = {file_name: _read_command(file_name) for file_name in read_order if _read_command(file_name)}
    read_files_by_uri = {
        file_name: _read_uri_command(file_name) for file_name in read_order if _read_uri_command(file_name)
    }
    audit_summary = cast("dict[str, Any]", summary.get("audit") if isinstance(summary.get("audit"), dict) else {})
    locator: dict[str, Any] = {
        "artifact_id": artifact_id,
        "session_id": manifest.get("session_id"),
        "artifact_uri": artifact_uri,
        "tool": manifest.get("tool"),
        "kind": manifest.get("kind"),
        "primary_file": primary_file,
        "size_bytes": manifest.get("size_bytes"),
        "schema_version": metadata.get("schema_version") or summary.get("schema_version"),
        "audit_status": summary.get("audit_status") or audit_summary.get("status"),
        "summary": summary,
        "files": files,
        "read_order": read_order,
        "read_files": read_files,
        "read_files_by_uri": read_files_by_uri,
        "remote_retrieval": {
            "artifact_uri": artifact_uri,
            "file_parameter": "artifact_file",
            "offset_parameter": "offset",
            "max_chars_parameter": "max_chars",
            "supports_paging": True,
            "read_via": _read_uri_command(primary_file) if primary_file else "",
        }
        if readable
        else None,
        "read_via_uri": _read_uri_command(primary_file) if primary_file else "",
        "read_via": _read_command(primary_file) if primary_file else "",
    }
    if include_local_paths:
        locator["local_path"] = manifest.get("local_path")
        locator["manifest_path"] = manifest.get("manifest_path")
    return {key: value for key, value in locator.items() if value not in (None, "", [], {})}


async def persist_tool_artifact(
    *,
    tool: str,
    kind: str,
    files: dict[str, Any],
    primary_file: str,
    summary: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Persist a tool artifact without blocking the MCP event loop."""
    session_manager = get_session_manager()
    if session_manager is None:
        return None

    try:
        manifest = await asyncio.to_thread(
            session_manager.save_artifact,
            tool=tool,
            kind=kind,
            files=files,
            primary_file=primary_file,
            summary=summary,
            metadata=metadata,
        )
        settings = await asyncio.to_thread(load_settings)
        return artifact_locator(
            manifest,
            include_local_paths=settings.artifact_include_local_paths,
            budget_chars=settings.response_budget_chars,
        )
    except Exception as exc:
        logger.warning("Failed to persist %s artifact (%s)", tool, type(exc).__name__)
        return None


def artifact_reachable(artifact: dict[str, Any] | None) -> bool:
    """Whether the caller can open the artifact: a local path, or a published ``read_session``."""
    return bool(artifact and (artifact.get("local_path") or tools_published("read_session")))


def artifact_inline_reference(artifact: dict[str, Any]) -> dict[str, Any]:
    """Return the part of an artifact locator a JSON response embeds.

    The same facts as ``artifact_markdown_note``: identity, audit status, the
    files and the call that reads the first one. The manifest summary and the
    per-file read commands stay in the artifact (``read_session``), so a large
    rendering is not sent twice.
    """
    reference = {
        "artifact_id": artifact.get("artifact_id"),
        "artifact_uri": artifact.get("artifact_uri"),
        "audit_status": artifact.get("audit_status") or "unknown",
        "files": artifact.get("read_order") or artifact.get("files") or [],
        "start_with": (artifact.get("read_files_by_uri") or {}).get("audit.json") or artifact.get("read_via_uri"),
        "read_via": artifact.get("read_via"),
        "local_path": artifact.get("local_path"),
        "manifest_path": artifact.get("manifest_path"),
    }
    return {key: value for key, value in reference.items() if value not in (None, "", [])}


def artifact_markdown_note(artifact: dict[str, Any] | None) -> str:
    """Say where the persisted payload is; empty when this profile offers no way to read it."""
    if not artifact or not artifact_reachable(artifact):
        return ""

    lines = ["", "---", "## Persistent Artifact", ""]
    location = f"`{artifact.get('artifact_id', '')}` (audit: {artifact.get('audit_status') or 'unknown'})"
    if artifact.get("local_path"):
        location += f", local file `{artifact['local_path']}`"
    lines.append(f"Full payload and audit trail: {location}")
    read_call = (artifact.get("read_files_by_uri") or {}).get("audit.json") or artifact.get("read_via_uri")
    if read_call and tools_published("read_session"):
        lines.append(f"Read it with `{read_call}`")
    return "\n".join(lines)
