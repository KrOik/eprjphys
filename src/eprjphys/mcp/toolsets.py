"""Toolset catalog, profile filtering, `--dynamic-toolsets`, and `McpAppBuilder`.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations on Pydantic discovery models stay concrete classes after
Cython `.pyd` compilation.
"""

import functools
import hashlib
import json
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Self

import anyio
import mcp.types as types
from mcp.server import InitializationOptions, NotificationOptions, Server, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from eprjphys import __version__
from eprjphys.mcp.constants import DISPATCH_NAMES
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    McpRuntimeContext,
    McpSessionState,
    session_scope,
)
from eprjphys.mcp.dispatch import dispatch_name, make_dispatch_tools
from eprjphys.mcp.middleware import apply_payload_budget_guardrail, get_correlation_id
from eprjphys.mcp.resources import (
    list_resource_templates,
    list_static_and_cached_resources,
    read_eprjphys_resource,
)
from eprjphys.mcp.router_base import PCB_PROBES_TOOL_NAMES, DomainRouter, RegisteredTool
from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_EN

KIT_TOOLS_NAME = "eprjphys_kit_tools"
KIT_ARTIFACT_NAME = "eprjphys_kit_artifact"

DEFAULT_RESOURCE_MAX_CONCURRENCY: int = 8
DEFAULT_RESOURCE_READ_TIMEOUT_S: float = 30.0

DYNAMIC_DISCOVERY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "eprjphys_kit_doctor",
        KIT_ARTIFACT_NAME,
        KIT_TOOLS_NAME,
        *DISPATCH_NAMES,
        "eprjphys_workbench_peers",
        "eprjphys_workbench_current",
        "eprjphys_board_validate",
    }
)

DEFAULT_MCP_INSTRUCTIONS: str = (
    "Keep recommendations read-only. Use one authorized writer per edit. "
    "Check uncertain writes before retrying. Refresh refs after edits. "
    "Call listed tools directly. For arguments see eprjphys://schemas/{tool}/input. "
    "Check summaries first. Read only needed eprjphys://artifacts/ slices or chunks. "
    + NON_CERTIFICATION_DISCLAIMER_EN
)

DYNAMIC_INSTRUCTIONS = (
    " Search eprjphys_kit_tools(query=task). Use the returned call_via with name alone for "
    "the schema or name and arguments to run. No enable or list refresh needed."
)


class ToolsetCatalog:
    """Registry of `RegisteredTool` entries with profile and fixed catalog filtering."""

    def __init__(self, tools: Iterable[RegisteredTool] = ()) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._dispatch_by_target: dict[str, str] = {}
        self.dispatch_tools: dict[str, types.Tool] = {}
        self._cached_hash: str | None = None
        for tool in tools:
            self.register(tool)

    def register(self, tool: RegisteredTool) -> None:
        if tool.name in self._tools or tool.name in DISPATCH_NAMES:
            raise ValueError(f"Duplicate tool registered in catalog: {tool.name}")
        self._tools[tool.name] = tool
        self._cached_hash = None

    def register_router(self, router: DomainRouter) -> None:
        for tool in router.tools:
            self.register(tool)

    @property
    def all_tools(self) -> tuple[RegisteredTool, ...]:
        return tuple(self._tools.values())

    def get(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def get_input_schema(self, name: str) -> dict[str, Any] | None:
        if name in self.dispatch_tools:
            return self.dispatch_tools[name].input_schema
        tool = self._tools.get(name)
        return tool.input_schema if tool is not None else None

    def configure_dispatch(self, runtime: McpRuntimeContext) -> None:
        # Transport adapters are not domain commands or executable macro steps.
        self._dispatch_by_target = {
            tool.name: dispatch_name(tool)
            for tool in self._tools.values()
            if self.is_permitted_by_runtime(tool, runtime)
            and tool.name not in DYNAMIC_DISCOVERY_TOOL_NAMES
        }
        self.dispatch_tools = make_dispatch_tools(self._dispatch_by_target)

    def call_via(self, tool: RegisteredTool) -> str | None:
        """Only route names advertised by the adapter, in this catalog."""
        return self._dispatch_by_target.get(tool.name)

    def listed_tools(self, runtime: McpRuntimeContext) -> list[types.Tool]:
        tools = [
            tool.to_mcp_tool(runtime.profile, documented=True)
            for tool in self.visible_tools(runtime)
        ]
        if runtime.dynamic_toolsets:
            for tool in tools:
                if tool.name == KIT_TOOLS_NAME:
                    # Keep the optional catalog report schema off the compact wire.
                    tool.output_schema = None
            tools.extend(self.dispatch_tools.values())
        return tools

    def is_permitted_by_runtime(self, tool: RegisteredTool, runtime: McpRuntimeContext) -> bool:
        """Check static server-level gates (`--profile` and `--enable-unsafe`)."""
        if tool.meta.unsafe and not runtime.enable_unsafe:
            return False
        if runtime.profile == PCB_PROBES_PROFILE:
            return PCB_PROBES_PROFILE in tool.meta.profiles or tool.name in PCB_PROBES_TOOL_NAMES
        return runtime.profile in tool.meta.profiles

    def visible_tools(self, runtime: McpRuntimeContext) -> list[RegisteredTool]:
        """The listing depends only on the configured profile and catalog mode."""
        return [
            tool
            for tool in self._tools.values()
            if self.is_permitted_by_runtime(tool, runtime)
            and (not runtime.dynamic_toolsets or tool.name in DYNAMIC_DISCOVERY_TOOL_NAMES)
        ]

    def permitted_toolsets(self, runtime: McpRuntimeContext) -> dict[str, list[RegisteredTool]]:
        """Group all runtime-permitted tools by toolset name."""
        grouped: dict[str, list[RegisteredTool]] = {}
        for tool in self._tools.values():
            if not self.is_permitted_by_runtime(tool, runtime):
                continue
            grouped.setdefault(tool.meta.toolset, []).append(tool)
        return grouped

    def tool_catalog_hash(self) -> str:
        """Compute deterministic SHA-256 over all registered tool schemas and annotations."""
        if self._cached_hash is not None:
            return self._cached_hash

        hasher = hashlib.sha256()
        for name in sorted(self._tools.keys()):
            reg = self._tools[name]
            entry = {
                "name": reg.name,
                "toolset": reg.meta.toolset,
                "description": reg.description,
                "lane": reg.meta.lane,
                "unsafe": reg.meta.unsafe,
                "requires_live_eda": reg.meta.requires_live_eda,
                "offline_if_present": list(reg.meta.offline_if_present),
                "profiles": list(reg.meta.profiles),
                "input_schema": reg.input_schema,
                "output_schema": reg.output_schema,
                "annotations": reg.meta.annotations.model_dump(by_alias=True, exclude_none=True),
            }
            encoded = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            hasher.update(encoded.encode("utf-8"))
            hasher.update(b"\n")

        self._cached_hash = hasher.hexdigest()
        return self._cached_hash


class EprjPhysMcpServer(Server[McpSessionState | None]):
    """Official `mcp.server.Server` subclass exposing runtime context and catalog metadata."""

    def __init__(
        self,
        *,
        runtime: McpRuntimeContext,
        catalog: ToolsetCatalog,
        resource_limiter: anyio.CapacityLimiter | None = None,
        **kwargs: Any,
    ) -> None:
        # Server.run owns a physical stream. HTTP managers own a shared lifespan
        # instead, and must never inherit a stream session from another client.
        self._stream: ContextVar[McpSessionState | None] = ContextVar("mcp_stream", default=None)

        @asynccontextmanager
        async def lifespan(_server: Any) -> AsyncIterator[McpSessionState | None]:
            yield self._stream.get()

        super().__init__(lifespan=lifespan, **kwargs)
        self.runtime: McpRuntimeContext = runtime
        self.catalog: ToolsetCatalog = catalog
        self.resource_limiter: anyio.CapacityLimiter | None = resource_limiter

    async def run(
        self,
        read_stream: Any,
        write_stream: Any,
        initialization_options: InitializationOptions,
        raise_exceptions: bool = False,
    ) -> None:
        """Bind modern envelope requests to one physical stdio stream, never the server."""
        state = McpSessionState()
        token = self._stream.set(state)
        try:
            await super().run(read_stream, write_stream, initialization_options, raise_exceptions)
        finally:
            self._stream.reset(token)

    def create_initialization_options(
        self,
        notification_options: NotificationOptions | None = None,
        experimental_capabilities: dict[str, dict[str, Any]] | None = None,
        extensions: dict[str, dict[str, Any]] | None = None,
    ) -> InitializationOptions:
        effective_notifications = notification_options or NotificationOptions(
            tools_changed=False,
            resources_changed=True,
        )
        return super().create_initialization_options(
            notification_options=effective_notifications,
            experimental_capabilities=experimental_capabilities,
            extensions=extensions,
        )


def _make_unavailable_tool_error(
    tool_name: str,
    *,
    error_code: str,
    message: str,
    recovery_hints: list[str],
    retry_safe: bool = False,
) -> types.CallToolResult:
    payload: dict[str, Any] = {
        "ok": False,
        "error_code": error_code,
        "tool": tool_name,
        "message": message,
        "recovery_hints": recovery_hints,
        "correlation_id": get_correlation_id(),
        "retry_safe": retry_safe,
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=payload,
        isError=True,
    )


class McpAppBuilder:
    """Composes `DomainRouter` instances and `eprjphys://` resources onto an `EprjPhysMcpServer`."""

    def __init__(
        self,
        *,
        name: str = "eprjphys",
        version: str = __version__,
        title: str = "EprjPhys",
        description: str = (
            "Deterministic PCB electro-thermal, PDN, return-path, impedance, and layout "
            "pre-check MCP server. "
            + NON_CERTIFICATION_DISCLAIMER_EN
        ),
        instructions: str = DEFAULT_MCP_INSTRUCTIONS,
    ) -> None:
        self.name = name
        self.version = version
        self.title = title
        self.description = description
        self.instructions = instructions
        self._routers: list[DomainRouter] = []

    def include_router(self, router: DomainRouter) -> Self:
        self._routers.append(router)
        return self

    def include_routers(self, routers: Sequence[DomainRouter]) -> Self:
        self._routers.extend(routers)
        return self

    def build(
        self,
        runtime: McpRuntimeContext,
        *,
        resource_limiter: anyio.CapacityLimiter | None = None,
        resource_timeout_s: float = DEFAULT_RESOURCE_READ_TIMEOUT_S,
    ) -> EprjPhysMcpServer:
        """Assemble a configured official `mcp.server.Server` (`EprjPhysMcpServer`) instance."""
        if resource_timeout_s <= 0:
            raise ValueError("resource_timeout_s must be > 0")
        limiter = (
            resource_limiter
            if resource_limiter is not None
            else anyio.CapacityLimiter(DEFAULT_RESOURCE_MAX_CONCURRENCY)
        )
        catalog = ToolsetCatalog()
        for router in self._routers:
            catalog.register_router(router)

        if runtime.dynamic_toolsets:
            # A selected-router server also needs discovery and a bounded spill reader.
            from eprjphys.mcp.routers.kit import router as kit_router

            for tool in kit_router.tools:
                if tool.name in {KIT_TOOLS_NAME, KIT_ARTIFACT_NAME} and not catalog.get(tool.name):
                    catalog.register(tool)
            catalog.configure_dispatch(runtime)
        runtime.catalog = catalog

        catalog_hash = catalog.tool_catalog_hash()

        async def _on_listen(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.SubscriptionsListenRequestParams,
        ) -> types.SubscriptionsListenResult:
            return await runtime.get_session_state(ctx).listen(ctx, params)

        async def _on_discover(
            ctx: ServerRequestContext[McpSessionState | None],
            _params: types.RequestParams,
        ) -> types.DiscoverResult:
            # The SDK infers listChanged from subscriptions/listen, which also
            # serves resources. Both tool catalogs are fixed.
            capabilities = server.get_capabilities(protocol_version=ctx.protocol_version)
            if capabilities.tools is not None:
                capabilities.tools.list_changed = False
            return types.DiscoverResult(
                supported_versions=list(MODERN_PROTOCOL_VERSIONS),
                capabilities=capabilities,
                instructions=server.instructions,
            )

        async def _on_list_tools(
            ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListToolsResult:
            return types.ListToolsResult(tools=catalog.listed_tools(runtime))

        async def _on_call_tool(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.CallToolRequestParams,
        ) -> types.CallToolResult:
            via = None
            if params.name in catalog.dispatch_tools and runtime.dynamic_toolsets:
                via = params.name
                envelope = params.arguments or {}
                name = envelope.get("name")
                if (
                    not isinstance(name, str)
                    or not name
                    or envelope.keys() - {"name", "arguments"}
                    or (
                        envelope.get("arguments") is not None
                        and not isinstance(envelope["arguments"], dict)
                    )
                ):
                    return _make_unavailable_tool_error(
                        via,
                        error_code="INVALID_ARGUMENT",
                        message="Provide an exact name and optionally an arguments object.",
                        recovery_hints=["Omit arguments to inspect. Pass {} for a no-input call."],
                    )
                # Keep the original MCP context. Validate and schedule only the
                # destination, never a second invocation inside a worker lane.
                params = params.model_copy(
                    update={"name": name, "arguments": envelope.get("arguments")}
                )
            tool = catalog.get(params.name)
            if tool is None:
                return _make_unavailable_tool_error(
                    params.name,
                    error_code="UNKNOWN_TOOL",
                    message=f"Unknown MCP tool {params.name!r}.",
                    recovery_hints=[
                        "Call `tools/list` to inspect canonical `eprjphys_<domain>_<action>` "
                        "tool names.",
                    ],
                )

            if tool.meta.unsafe and not runtime.enable_unsafe:
                return _make_unavailable_tool_error(
                    params.name,
                    error_code="UNSAFE_TOOLSET_DISABLED",
                    message=(
                        f"Tool {params.name!r} belongs to the gated 'unsafe' toolset and is "
                        "disabled."
                    ),
                    recovery_hints=[
                        "Use `--enable-unsafe` only for authorized low-level solver or "
                        "policy checks.",
                    ],
                )

            if not catalog.is_permitted_by_runtime(tool, runtime):
                return _make_unavailable_tool_error(
                    params.name,
                    error_code="TOOL_DISABLED_IN_PROFILE",
                    message=(
                        f"Tool {params.name!r} is not exposed under active profile "
                        f"{runtime.profile!r}."
                    ),
                    recovery_hints=[
                        "Connect to the standard `/mcp` profile (`--profile standard`) to access "
                        "the full analysis catalog.",
                    ],
                )

            if via:
                if via != catalog.call_via(tool):
                    return _make_unavailable_tool_error(
                        via,
                        error_code="INVALID_DISPATCH_TARGET",
                        message=f"{tool.name!r} is not a target of {via}.",
                        recovery_hints=[
                            "Check the target name and use the matching read or write entry."
                        ],
                    )
                if params.arguments is None:
                    session_id = runtime.get_session_state(ctx).session_id
                    with session_scope(session_id):
                        schema_result, _ = apply_payload_budget_guardrail(
                            runtime,
                            via,
                            {
                                "name": tool.name,
                                "description": tool.description,
                                "input_schema": tool.public_input_schema(runtime.profile),
                            },
                        )
                    return schema_result
            elif runtime.dynamic_toolsets and (adapter := catalog.call_via(tool)):
                return _make_unavailable_tool_error(
                    params.name,
                    error_code="TOOL_NOT_LISTED",
                    message=f"Use {adapter} to call {tool.name} in the compact catalog.",
                    recovery_hints=[f"Pass name={tool.name} and arguments to {adapter}."],
                )

            if runtime.profile == PCB_PROBES_PROFILE:
                blocked = sorted(
                    set(params.arguments or {})
                    & {"out_path", "target_client_id", "target_document_uuid"}
                )
                if blocked:
                    return _make_unavailable_tool_error(
                        params.name,
                        error_code="PROFILE_RESTRICTED",
                        message=f"Disabled in read-only pcb-probes: {', '.join(blocked)}.",
                        recovery_hints=["Omit export and live-target parameters."],
                    )
            return await tool.invoke(runtime, ctx, params.arguments)

        async def _on_list_resources(
            ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourcesResult:
            session_id = runtime.get_session_state(ctx).session_id
            try:
                with session_scope(session_id), anyio.fail_after(resource_timeout_s):
                    resources = await anyio.to_thread.run_sync(
                        list_static_and_cached_resources,
                        runtime,
                        abandon_on_cancel=True,
                        limiter=limiter,
                    )
            except TimeoutError as exc:
                raise MCPError(
                    code=types.REQUEST_TIMEOUT,
                    message=f"Timed out listing resources after {resource_timeout_s:g}s.",
                    data={
                        "error_code": "RESOURCE_LIST_TIMEOUT",
                        "timeout_s": resource_timeout_s,
                    },
                ) from exc
            return types.ListResourcesResult(resources=resources)

        async def _on_list_resource_templates(
            _ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourceTemplatesResult:
            return types.ListResourceTemplatesResult(resource_templates=list_resource_templates())

        async def _on_read_resource(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.ReadResourceRequestParams,
        ) -> types.ReadResourceResult:
            session_id = runtime.get_session_state(ctx).session_id
            try:
                with session_scope(session_id), anyio.fail_after(resource_timeout_s):
                    return await anyio.to_thread.run_sync(
                        functools.partial(
                            read_eprjphys_resource,
                            params.uri,
                            runtime=runtime,
                            tool_catalog_hash=catalog_hash,
                        ),
                        abandon_on_cancel=True,
                        limiter=limiter,
                    )
            except TimeoutError as exc:
                uri_str = str(params.uri).strip()
                raise MCPError(
                    code=types.REQUEST_TIMEOUT,
                    message=(
                        f"Timed out reading resource {uri_str!r} after "
                        f"{resource_timeout_s:g}s."
                    ),
                    data={
                        "uri": uri_str,
                        "error_code": "RESOURCE_READ_TIMEOUT",
                        "timeout_s": resource_timeout_s,
                    },
                ) from exc

        server = EprjPhysMcpServer(
            runtime=runtime,
            catalog=catalog,
            resource_limiter=limiter,
            name=self.name,
            version=self.version,
            title=self.title,
            description=self.description,
            instructions=self.instructions
            + (DYNAMIC_INSTRUCTIONS if runtime.dynamic_toolsets else ""),
            on_subscriptions_listen=_on_listen,
            get_tool_input_schema=catalog.get_input_schema,
            on_list_tools=_on_list_tools,
            on_call_tool=_on_call_tool,
            on_list_resources=_on_list_resources,
            on_list_resource_templates=_on_list_resource_templates,
            on_read_resource=_on_read_resource,
        )
        server.add_request_handler("server/discover", types.RequestParams, _on_discover)
        return server


__all__ = [
    "DEFAULT_MCP_INSTRUCTIONS",
    "DEFAULT_RESOURCE_MAX_CONCURRENCY",
    "DEFAULT_RESOURCE_READ_TIMEOUT_S",
    "DYNAMIC_DISCOVERY_TOOL_NAMES",
    "EprjPhysMcpServer",
    "McpAppBuilder",
    "KIT_ARTIFACT_NAME",
    "KIT_TOOLS_NAME",
    "ToolsetCatalog",
]
