"""Toolset catalog, profile filtering, `--dynamic-toolsets`, and `McpAppBuilder`.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations on Pydantic discovery models stay concrete classes after
Cython `.pyd` compilation.
"""

import hashlib
import json
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Self

import mcp.types as types
from mcp.server import InitializationOptions, NotificationOptions, Server, ServerRequestContext

from eprjphys import __version__
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    McpRuntimeContext,
    McpSessionState,
)
from eprjphys.mcp.middleware import get_correlation_id
from eprjphys.mcp.resources import (
    list_resource_templates,
    list_static_and_cached_resources,
    read_eprjphys_resource,
)
from eprjphys.mcp.router_base import PCB_PROBES_TOOL_NAMES, DomainRouter, RegisteredTool

KIT_TOOLS_NAME = "eprjphys_kit_tools"
KIT_ARTIFACT_NAME = "eprjphys_kit_artifact"

DYNAMIC_DISCOVERY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "eprjphys_kit_doctor",
        KIT_ARTIFACT_NAME,
        KIT_TOOLS_NAME,
        "eprjphys_workbench_peers",
        "eprjphys_workbench_current",
        "eprjphys_board_validate",
    }
)

DEFAULT_MCP_INSTRUCTIONS: str = (
    "Keep recommendations read-only. Use one authorized writer per edit. "
    "Check uncertain writes before retrying. Refresh refs after edits. "
    "Use inline argument docs. For hidden tools read eprjphys://schemas/{tool}/input. "
    "Check summaries first. Read only needed eprjphys://artifacts/ slices or chunks."
)

DYNAMIC_INSTRUCTIONS = (
    " Search eprjphys_kit_tools(query=task), then action=enable with toolsets "
    "and refresh tools/list. Use eprjphys_kit_artifact if resources are unavailable."
)


class ToolsetCatalog:
    """Registry of `RegisteredTool` entries with profile and session-level toolset filtering."""

    def __init__(self, tools: Iterable[RegisteredTool] = ()) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._cached_hash: str | None = None
        for tool in tools:
            self.register(tool)

    def register(self, tool: RegisteredTool) -> None:
        if tool.name in self._tools:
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
        tool = self._tools.get(name)
        return tool.input_schema if tool is not None else None

    def is_permitted_by_runtime(self, tool: RegisteredTool, runtime: McpRuntimeContext) -> bool:
        """Check static server-level gates (`--profile` and `--enable-unsafe`)."""
        if tool.meta.unsafe and not runtime.enable_unsafe:
            return False
        if runtime.profile == PCB_PROBES_PROFILE:
            return PCB_PROBES_PROFILE in tool.meta.profiles or tool.name in PCB_PROBES_TOOL_NAMES
        return runtime.profile in tool.meta.profiles

    def is_visible_in_session(
        self,
        tool: RegisteredTool,
        runtime: McpRuntimeContext,
        request_ctx: Any = None,
    ) -> bool:
        """Check whether `tool` is currently visible to `request_ctx`."""
        if not self.is_permitted_by_runtime(tool, runtime):
            return False
        enabled = (
            runtime.get_session_state(request_ctx).enabled_toolsets
            if runtime.dynamic_toolsets
            else None
        )
        return self.is_active(tool, enabled)

    @staticmethod
    def is_active(tool: RegisteredTool, enabled: frozenset[str] | None) -> bool:
        """Apply a session snapshot to a runtime-permitted tool (None means static mode)."""
        return (
            enabled is None
            or tool.meta.toolset in enabled
            or tool.name in DYNAMIC_DISCOVERY_TOOL_NAMES
        )

    def visible_tools(
        self,
        runtime: McpRuntimeContext,
        request_ctx: Any = None,
    ) -> list[RegisteredTool]:
        enabled = (
            runtime.get_session_state(request_ctx).enabled_toolsets
            if runtime.dynamic_toolsets
            else None
        )
        return [
            tool
            for tool in self._tools.values()
            if self.is_permitted_by_runtime(tool, runtime) and self.is_active(tool, enabled)
        ]

    def permitted_toolsets(self, runtime: McpRuntimeContext) -> dict[str, list[RegisteredTool]]:
        """Group all runtime-permitted tools by toolset name."""
        grouped: dict[str, list[RegisteredTool]] = {}
        for tool in self._tools.values():
            if not self.is_permitted_by_runtime(tool, runtime):
                continue
            grouped.setdefault(tool.meta.toolset, []).append(tool)
        return grouped

    def active_toolset_names(
        self,
        runtime: McpRuntimeContext,
        request_ctx: Any = None,
    ) -> list[str]:
        permitted = self.permitted_toolsets(runtime)
        if not runtime.dynamic_toolsets:
            return sorted(permitted.keys())
        return sorted(
            runtime.get_session_state(request_ctx).enabled_toolsets.intersection(permitted)
        )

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

    async def run(
        self,
        read_stream: Any,
        write_stream: Any,
        initialization_options: InitializationOptions,
        raise_exceptions: bool = False,
    ) -> None:
        """Bind modern envelope requests to one physical stdio stream, never the server."""
        state = McpSessionState(initial_toolsets=self.runtime.initial_dynamic_toolsets)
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
            tools_changed=True,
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
) -> types.CallToolResult:
    payload: dict[str, Any] = {
        "ok": False,
        "error_code": error_code,
        "tool": tool_name,
        "message": message,
        "recovery_hints": recovery_hints,
        "correlation_id": get_correlation_id(),
        "retry_safe": True,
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
            "Deterministic PCB electro-thermal, PDN, return-path, impedance, and layout signoff "
            "MCP server."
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

    def build(self, runtime: McpRuntimeContext) -> EprjPhysMcpServer:
        """Assemble a configured official `mcp.server.Server` (`EprjPhysMcpServer`) instance."""
        catalog = ToolsetCatalog()
        for router in self._routers:
            catalog.register_router(router)

        if runtime.dynamic_toolsets:
            # A selected-router server also needs discovery and a bounded spill reader.
            from eprjphys.mcp.routers.kit import router as kit_router

            for tool in kit_router.tools:
                if tool.name in {KIT_TOOLS_NAME, KIT_ARTIFACT_NAME} and not catalog.get(tool.name):
                    catalog.register(tool)
        runtime.catalog = catalog

        catalog_hash = catalog.tool_catalog_hash()

        async def _on_listen(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.SubscriptionsListenRequestParams,
        ) -> types.SubscriptionsListenResult:
            return await runtime.get_session_state(ctx).listen(ctx, params)

        async def _on_list_tools(
            ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListToolsResult:
            visible = catalog.visible_tools(runtime, ctx)
            return types.ListToolsResult(
                tools=[reg.to_mcp_tool(runtime.profile, documented=True) for reg in visible]
            )

        async def _on_call_tool(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.CallToolRequestParams,
        ) -> types.CallToolResult:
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

            if not catalog.is_visible_in_session(tool, runtime, ctx):
                return _make_unavailable_tool_error(
                    params.name,
                    error_code="TOOLSET_NOT_ENABLED",
                    message=(
                        f"Tool {params.name!r} belongs to toolset {tool.meta.toolset!r}, which "
                        f"is not yet enabled in this session."
                    ),
                    recovery_hints=[
                        f"Call `{KIT_TOOLS_NAME}` with action=enable and "
                        f"`toolsets=['{tool.meta.toolset}']` first.",
                    ],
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
            _ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourcesResult:
            return types.ListResourcesResult(resources=list_static_and_cached_resources(runtime))

        async def _on_list_resource_templates(
            _ctx: ServerRequestContext[McpSessionState | None],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourceTemplatesResult:
            return types.ListResourceTemplatesResult(resource_templates=list_resource_templates())

        async def _on_read_resource(
            ctx: ServerRequestContext[McpSessionState | None],
            params: types.ReadResourceRequestParams,
        ) -> types.ReadResourceResult:
            return read_eprjphys_resource(
                params.uri,
                runtime=runtime,
                request_ctx=ctx,
                tool_catalog_hash=catalog_hash,
                active_toolsets_resolver=lambda rctx: catalog.active_toolset_names(runtime, rctx),
            )

        return EprjPhysMcpServer(
            runtime=runtime,
            catalog=catalog,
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


__all__ = [
    "DEFAULT_MCP_INSTRUCTIONS",
    "DYNAMIC_DISCOVERY_TOOL_NAMES",
    "EprjPhysMcpServer",
    "McpAppBuilder",
    "KIT_ARTIFACT_NAME",
    "KIT_TOOLS_NAME",
    "ToolsetCatalog",
]
