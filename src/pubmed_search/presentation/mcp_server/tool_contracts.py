"""Machine-readable safety contracts for PubMed MCP tools."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import replace
from functools import wraps
from typing import TYPE_CHECKING, Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, GetPromptResult, Icon, InputRequiredResult, TextContent, ToolAnnotations
from pydantic import ValidationError

from .input_contract import (
    InputNormalizationError,
    InvalidToolArgumentsError,
    accepted_input_schema,
    example_arguments,
    invalid_arguments_result,
    normalization_events,
    normalize_tool_arguments,
    record_field_normalizations,
    validation_issues,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from mcp.server.lowlevel.helper_types import ReadResourceContents
    from mcp.server.mcpserver import Context
    from mcp.types import ContentBlock
    from pydantic import AnyUrl

    from .tools.tool_session import ToolSessionRuntime

_CallableT = TypeVar("_CallableT", bound=Callable[..., Any])

_INVALID_ARGUMENTS_MESSAGE = (
    "Invalid tool arguments. Consult tools/list inputSchema and retry with exact field names and JSON value types."
)
_UNKNOWN_TOOL_MESSAGE = "Unknown tool: this server does not publish a tool with that name. See tools/list."
_TOOL_EXECUTION_ERROR_MESSAGE = "Tool execution failed. Retry later or use a narrower request."
MAX_MCP_TEXT_RESPONSE_CHARS = 500_000
_RESPONSE_BUDGET_MESSAGE = (
    "Tool response exceeded the 500000-character transport budget. Narrow the request, request fewer records, "
    "or use the tool's artifact/session output when available."
)

# Writing means leaving something that a later call or a person finds and uses under its own name: a saved plan, a
# note, a ledger entry, an exported file. Articles in the cache and the evidence files behind one reply do not count:
# they change no other answer. Hosts run read-only tools side by side, and repeat a lost call of an idempotent one.
_WRITE_TOOLS = {
    "build_research_chronicle",
    "configure_institutional_access",
    "delete_pipeline",
    "evidence_ledger",
    "pipeline_screening",
    "prepare_export",
    "register_fulltext",
    "research_workspace",
    "save_literature_notes",
    "save_pipeline",
    "schedule_pipeline",
    "unified_search",  # options="all" saves a named pipeline
    "unschedule_pipeline",
}
_DESTRUCTIVE_TOOLS = {
    "configure_institutional_access",
    "delete_pipeline",
    # Replaces the text served for an article and evicts the oldest records.
    "register_fulltext",
    "save_literature_notes",
    "save_pipeline",
    "schedule_pipeline",
    "unschedule_pipeline",
}
_NON_IDEMPOTENT_TOOLS = {
    "build_research_chronicle",
    "prepare_export",
    "register_fulltext",
    "save_literature_notes",
    "save_pipeline",
    "schedule_pipeline",
}
_LOCAL_ONLY_TOOLS = {
    "configure_institutional_access",
    "convert_icd_mesh",
    "delete_pipeline",
    "get_pipeline_history",
    "list_pipelines",
    "list_resolver_presets",
    "load_pipeline",
    "pipeline_screening",
    "validate_pico_plan",
    "read_research_chronicle",
    "read_session",
    "register_fulltext",
    "research_workspace",
    "save_pipeline",
    "unschedule_pipeline",
}

logger = logging.getLogger(__name__)


def _is_error_payload(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("success") is False or value.get("status") in ("error", "failed"):
        return True
    search_status = value.get("search_status")
    return (
        value.get("tool") == "unified_search"
        and isinstance(search_status, dict)
        and search_status.get("state") == "failed"
    )


def _looks_like_tool_error(value: Any) -> bool:
    """Recognize canonical public error envelopes without treating no-results as failure."""
    if isinstance(value, CallToolResult):
        if value.is_error:
            return True
        structured = value.structured_content
        if _is_error_payload(structured):
            return True
        return bool(value.content) and _looks_like_tool_error(value.content)
    if isinstance(value, str):
        text = value.lstrip()
        if text.startswith(("❌", "Error:", "Error ", "success: false\n")):
            return True
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except (TypeError, ValueError):
                return False
            return _is_error_payload(payload)
        if text.startswith(("tool:", "type:", "status:", "success:")):
            import toons

            try:
                return _is_error_payload(toons.loads(text))
            except (TypeError, ValueError):
                return False
        return False
    if isinstance(value, list) and value:
        first = value[0]
        return isinstance(first, TextContent) and _looks_like_tool_error(first.text)
    return False


def _note_unpublished_tools(blocks: Sequence[ContentBlock], output_format: Any = None) -> list[ContentBlock]:
    """The content blocks of a reply, each text noted by :func:`note_unpublished_tools`."""
    from .tools.agent_output import note_unpublished_tools

    return [
        block.model_copy(update={"text": note_unpublished_tools(block.text, output_format)})
        if isinstance(block, TextContent)
        else block
        for block in blocks
    ]


def _text_response_size(value: CallToolResult) -> int:
    """Return total Unicode characters carried by textual MCP content blocks."""
    return sum(len(block.text) for block in value.content if isinstance(block, TextContent))


def _category_for(tool_name: str) -> str:
    from .tool_registry import TOOL_CATEGORIES

    for category, metadata in TOOL_CATEGORIES.items():
        if tool_name in metadata["tools"]:
            return category
    raise ValueError(f"Unknown canonical MCP tool: {tool_name}")


def tool_annotations(tool_name: str) -> ToolAnnotations:
    """Return explicit MCP safety hints for one tool."""
    read_only = tool_name not in _WRITE_TOOLS
    return ToolAnnotations(
        title=tool_name.replace("_", " ").title(),
        read_only_hint=read_only,
        destructive_hint=tool_name in _DESTRUCTIVE_TOOLS,
        idempotent_hint=tool_name not in _NON_IDEMPOTENT_TOOLS,
        open_world_hint=tool_name not in _LOCAL_ONLY_TOOLS,
    )


def tool_meta(tool_name: str) -> dict[str, Any]:
    """Return namespaced contract metadata consumed by agent clients."""
    annotations = tool_annotations(tool_name)
    side_effect = "none"
    if annotations.destructive_hint:
        side_effect = "destructive"
    elif not annotations.read_only_hint:
        side_effect = "write"
    return {
        "pubmed-search": {
            "contractVersion": 4,
            "category": _category_for(tool_name),
            "sideEffect": side_effect,
            "inputNormalization": "schema-declared JSON containers, decimal numeric strings, explicit boolean text, enum spelling and shared identifier formats",
            "inputErrors": {"version": 1, "paths": "JSON Pointer", "preExecution": True},
        }
    }


class PubMedMCPServer(MCPServer[Any]):
    """MCP server that makes safety and side-effect contracts mandatory."""

    _pubmed_tool_session_runtime: ToolSessionRuntime | None = None

    def install_tool_session_runtime(self, runtime: ToolSessionRuntime) -> None:
        """Install dependencies owned exclusively by this server instance.

        Registration calls this before adding tools. The tool decorator reads
        the installed value at invocation time so direct calls through the SDK
        tool manager receive the same isolation as protocol calls.
        """
        from .tools.tool_session import ToolSessionRuntime

        if not isinstance(runtime, ToolSessionRuntime):
            raise TypeError("runtime must be a ToolSessionRuntime")
        self._pubmed_tool_session_runtime = runtime

    def get_tool_session_runtime(self) -> ToolSessionRuntime:
        """Return this server's installed runtime or fail closed."""
        runtime = getattr(self, "_pubmed_tool_session_runtime", None)
        if runtime is None:
            raise RuntimeError("Tool session runtime is not installed")
        return runtime

    def _scope_tool_callable(self, fn: _CallableT) -> _CallableT:
        """Wrap a registered callable in this server's context-local runtime."""
        from .tools.tool_session import bind_tool_session_runtime

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_scoped(*args: Any, **kwargs: Any) -> Any:
                runtime = getattr(self, "_pubmed_tool_session_runtime", None)
                if runtime is None:
                    return await fn(*args, **kwargs)
                with bind_tool_session_runtime(runtime):
                    return await fn(*args, **kwargs)

            return async_scoped  # type: ignore[return-value]

        @wraps(fn)
        def sync_scoped(*args: Any, **kwargs: Any) -> Any:
            runtime = getattr(self, "_pubmed_tool_session_runtime", None)
            if runtime is None:
                return fn(*args, **kwargs)
            with bind_tool_session_runtime(runtime):
                return fn(*args, **kwargs)

        return sync_scoped  # type: ignore[return-value]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        """Execute a tool without exposing rejected values or exception details.

        Pydantic includes ``input_value`` in validation messages. Those values
        can contain credentials or other sensitive user input, so validation
        failures are replaced at the server boundary before the MCP transport
        can render or log the SDK's ``ToolError`` text. Unexpected tool
        failures use the same fail-closed policy because exception messages can
        carry upstream URLs, response bodies, credentials, or local paths.
        """
        if self._tool_manager.get_tool(name) is None:
            return CallToolResult(content=[TextContent(type="text", text=_UNKNOWN_TOOL_MESSAGE)], is_error=True)
        events: list[dict[str, str]] = []
        token = normalization_events.set(events)
        try:
            result = await super().call_tool(name, arguments, context)
        except ToolError as exc:
            cause = exc.__cause__
            if not isinstance(cause, InvalidToolArgumentsError):
                logger.warning(
                    "MCP tool execution failed (%s)",
                    type(cause).__name__ if cause is not None else "ToolError",
                )
                return CallToolResult(
                    content=[TextContent(type="text", text=_TOOL_EXECUTION_ERROR_MESSAGE)],
                    is_error=True,
                )
            payload = invalid_arguments_result(cause.errors, cause.example)
            details = "; ".join(f"{item['path'] or '/'}: {item['message']}" for item in payload["errors"])
            if cause.example:
                details += f" Example: {name} {json.dumps(cause.example)}"
            return CallToolResult(
                content=[
                    TextContent(type="text", text=f"{_INVALID_ARGUMENTS_MESSAGE} {details}\n{json.dumps(payload)}")
                ],
                structured_content=payload,
                is_error=True,
            )
        finally:
            normalization_events.reset(token)
        if isinstance(result, CallToolResult):
            if events:
                meta = dict(result.meta or {})
                meta["pubmed-search"] = {**meta.get("pubmed-search", {}), "normalizations": events}
                result = result.model_copy(update={"meta": meta})
            if _text_response_size(result) > MAX_MCP_TEXT_RESPONSE_CHARS:
                return CallToolResult(
                    content=[TextContent(type="text", text=_RESPONSE_BUDGET_MESSAGE)],
                    is_error=True,
                )
            if not result.is_error and _looks_like_tool_error(result):
                result = result.model_copy(update={"is_error": True})
            result = result.model_copy(
                update={"content": _note_unpublished_tools(result.content, arguments.get("output_format"))}
            )
        return result

    async def get_prompt(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        context: Context[Any, Any] | None = None,
    ) -> GetPromptResult | InputRequiredResult:
        """Render a prompt; it says which profile the tools it names and this server hides need."""
        result = await super().get_prompt(name, arguments, context)
        if isinstance(result, GetPromptResult):
            for message in result.messages:
                message.content = _note_unpublished_tools([message.content])[0]
        return result

    async def read_resource(
        self, uri: AnyUrl | str, context: Context[Any, Any] | None = None
    ) -> Iterable[ReadResourceContents] | InputRequiredResult:
        """Read a resource; it says which profile the tools it names and this server hides need."""
        from .tools.agent_output import note_unpublished_tools

        result = await super().read_resource(uri, context)
        if isinstance(result, InputRequiredResult):
            return result
        return [
            replace(item, content=note_unpublished_tools(item.content)) if isinstance(item.content, str) else item
            for item in result
        ]

    def tool(
        self,
        name: str | None = None,
        title: str | None = None,
        description: str | None = None,
        annotations: ToolAnnotations | None = None,
        icons: list[Icon] | None = None,
        meta: dict[str, Any] | None = None,
        structured_output: bool | None = None,
    ) -> Callable[[_CallableT], _CallableT]:
        if callable(name):
            raise TypeError("Use @tool() rather than @tool")

        def decorator(fn: _CallableT) -> _CallableT:
            tool_name = name or fn.__name__
            resolved_meta = tool_meta(tool_name)
            if meta:
                resolved_meta.update(meta)
            scoped_fn = self._scope_tool_callable(fn)
            registered = super(PubMedMCPServer, self).tool(
                name=name,
                title=title,
                # Before Python 3.13 a docstring keeps the indentation of its source, on every line.
                description=description or inspect.getdoc(fn),
                annotations=annotations or tool_annotations(tool_name),
                icons=icons,
                meta=resolved_meta,
                # Canonical tools currently return Markdown or encoded JSON/
                # TOON strings (and one multimodal Content list), not typed
                # Python payloads. Do not advertise the SDK's misleading
                # auto-generated ``{result: string}`` output schema.
                structured_output=False if structured_output is None else structured_output,
            )(scoped_fn)

            # MCP SDK 2.x argument models otherwise use Pydantic's default
            # ``extra="ignore"`` behavior: misspelled fields disappear and a
            # call can appear to succeed with different intent. Apply one
            # server-wide fail-closed contract and publish it in JSON Schema.
            tool = self._tool_manager.get_tool(tool_name)
            if tool is None:  # pragma: no cover - registration invariant
                raise RuntimeError(f"Registered tool {tool_name!r} is unavailable")
            argument_model = tool.fn_metadata.arg_model
            argument_model.model_config["extra"] = "forbid"
            argument_model.model_config["strict"] = True
            argument_model.model_rebuild(force=True)
            schema = argument_model.model_json_schema(by_alias=True)
            tool.parameters = accepted_input_schema(schema)
            # Decode only containers declared by this tool's schema, including
            # nested discriminated requests. Keep strict validation afterwards.
            # The SDK's generic pre-parser can otherwise alter free-text JSON.
            object.__setattr__(tool.fn_metadata, "pre_parse_json", lambda data: normalize_tool_arguments(data, schema))

            def rejected(issues: list[dict[str, Any]], data: dict[str, Any]) -> InvalidToolArgumentsError:
                example = example_arguments(issues, schema, data)
                try:
                    argument_model.model_validate(normalize_tool_arguments(example or {}, schema))
                except (ValidationError, InputNormalizationError):
                    example = None  # a rule the schema does not state; no example is better than one that fails
                return InvalidToolArgumentsError(issues, example)

            # Mark errors at the validation call itself. A ValidationError
            # raised inside a tool must never imply that nothing executed.
            def validate_arguments(data: dict[str, Any]) -> dict[str, Any]:
                failures: list[InputNormalizationError] = []
                try:
                    normalized = normalize_tool_arguments(data, schema, failures)
                    issues = [issue for failure in failures for issue in validation_issues(failure, schema)]
                    try:
                        validated = argument_model.model_validate(normalized)
                    except ValidationError as exc:
                        failed_paths = [issue["path"] for issue in issues]
                        issues.extend(
                            issue
                            for issue in validation_issues(exc, schema)
                            if not any(
                                issue["path"] == path or issue["path"].startswith(path + "/") for path in failed_paths
                            )
                        )
                        raise rejected(issues, data) from None
                    if issues:
                        raise rejected(issues, data)
                    record_field_normalizations(normalized, validated.model_dump(), schema, schema)
                    return validated.model_dump_one_level()
                except (ValidationError, InputNormalizationError) as exc:
                    raise rejected(validation_issues(exc, schema), data) from None

            object.__setattr__(tool.fn_metadata, "validate_arguments", validate_arguments)
            del registered
            return fn

        return decorator


__all__ = ["MAX_MCP_TEXT_RESPONSE_CHARS", "PubMedMCPServer", "tool_annotations", "tool_meta"]
