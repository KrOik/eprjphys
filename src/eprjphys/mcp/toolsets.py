"""Toolset catalog, profile filtering, `--dynamic-toolsets`, and `McpAppBuilder`.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations on Pydantic discovery models stay concrete classes after
Cython `.pyd` compilation.
"""

import contextlib
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Self

import mcp.types as types
from mcp.server import InitializationOptions, NotificationOptions, Server, ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ToolsListChanged
from pydantic import Field

from eprjphys import __version__
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpRuntimeContext,
)
from eprjphys.mcp.middleware import McpToolError, ToolCallContext, get_correlation_id
from eprjphys.mcp.resources import (
    list_resource_templates,
    list_static_and_cached_resources,
    read_eprjphys_resource,
)
from eprjphys.mcp.router_base import PCB_PROBES_TOOL_NAMES, DomainRouter, RegisteredTool
from eprjphys.mcp.schemas.common import EmptyToolRequest, McpOutputModel, McpRequestModel

TOOLSETS_LIST_TOOL_NAME: str = "eprjphys_toolsets_list"
TOOLSETS_ENABLE_TOOL_NAME: str = "eprjphys_toolsets_enable"

CANONICAL_TOOLSETS: Mapping[str, str] = MappingProxyType(
    {
        "core": "Core discovery, environment preflight, and dynamic toolset activation tools.",
        "workbench": "Live JLC EDA Pro panels, mirror sync, canvas zoom, and workspace state.",
        "board": "PCB stackup sanity, readiness, copper hazards, pinout, and neighborhood probes.",
        "power": "DC IR-drop, coupled electro-thermal, PDN impedance, voltage margins, and vias.",
        "signal": "Impedance fabband, return-path coverage, crosstalk, exposure, and waveforms.",
        "gate": "Hardware CI signoff, padcheck, DFM, 3D collision, assertions, and regressions.",
        "remedy": "Additive copper/via proposals, length-matching meanders, anchors, and what-if.",
        "intent": "power-intent.yaml drafting, BOM hydration, glance summaries, and edits.",
        "chronicle": "Content-addressed hardware VCS snapshots, timeline, diffs, and locks.",
        "hallmark": "Implicit blind watermark weaving and verification.",
        "kit": "Solver stack preflight and analytical-vs-FVM self-calibration.",
        "macro": "Declarative multi-step DAG design plans with crash-safe resume.",
        "engine": "Local daemon health and runtime metrics.",
        "telemetry": "Zero-PII local usage telemetry summaries and privacy controls.",
        "unsafe": "Gated raw live-EDA escape hatches (requires --enable-unsafe).",
    }
)

DYNAMIC_DISCOVERY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        TOOLSETS_LIST_TOOL_NAME,
        TOOLSETS_ENABLE_TOOL_NAME,
        "eprjphys_kit_preflight",
        "eprjphys_kit_tools",
        "eprjphys_workbench_peers",
        "eprjphys_workbench_current",
        "eprjphys_board_sanity",
    }
)

DEFAULT_MCP_INSTRUCTIONS: str = (
    "Use canonical `eprjphys_<domain>_<action>` tools and read oversized outputs or cached "
    "board digests via `resources/read` on `eprjphys://...` URIs (`eprjphys://system/status`, "
    "`eprjphys://peers/online`, `eprjphys://boards/{board_ref}/summary`, "
    "`eprjphys://artifacts/{artifact_id}`, `eprjphys://artifacts/{artifact_id}/slice/{pointer}`). "
    "When `--dynamic-toolsets` is active, inspect domain groups with `eprjphys_toolsets_list` "
    "and unlock needed toolsets per session with `eprjphys_toolsets_enable`."
)


class ToolsetsEnableRequest(McpRequestModel):
    """Input schema for `eprjphys_toolsets_enable`."""

    toolsets: list[str] = Field(
        default_factory=list,
        description=(
            "Domain toolset names to unlock for the current MCP session (e.g. ['power', 'signal'])."
        ),
    )
    enable_all: bool = Field(
        default=False,
        description=(
            "When true, unlock all toolsets permitted by the server profile and safety flags."
        ),
    )


class ToolsetSummaryItem(McpOutputModel):
    """Per-toolset status entry returned by `eprjphys_toolsets_list`."""

    toolset: str
    description: str
    enabled: bool
    tool_count: int
    tools: list[str]


class ToolsetsListResponse(McpOutputModel):
    """Structured output for `eprjphys_toolsets_list`."""

    ok: bool = True
    profile: str
    dynamic_toolsets: bool
    enable_unsafe: bool
    enabled_toolsets: list[str]
    toolsets: list[ToolsetSummaryItem]


class ToolsetsEnableResponse(McpOutputModel):
    """Structured output for `eprjphys_toolsets_enable`."""

    ok: bool = True
    newly_enabled: list[str]
    enabled_toolsets: list[str]
    visible_tool_count: int
    list_changed_notified: bool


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
        if not runtime.dynamic_toolsets:
            return True
        if tool.meta.toolset == "core" or tool.name in DYNAMIC_DISCOVERY_TOOL_NAMES:
            return True
        session_state = runtime.get_session_state(request_ctx)
        return session_state.is_toolset_enabled(tool.meta.toolset)

    def visible_tools(
        self,
        runtime: McpRuntimeContext,
        request_ctx: Any = None,
    ) -> list[RegisteredTool]:
        return [
            tool
            for tool in self._tools.values()
            if self.is_visible_in_session(tool, runtime, request_ctx)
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
        session_state = runtime.get_session_state(request_ctx)
        enabled = set(session_state.enabled_toolsets)
        for tool in self._tools.values():
            if self.is_permitted_by_runtime(tool, runtime) and (
                tool.meta.toolset == "core" or tool.name in DYNAMIC_DISCOVERY_TOOL_NAMES
            ):
                enabled.add("core")
        return sorted(ts for ts in enabled if ts in permitted or ts == "core")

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
                "lane": reg.meta.lane,
                "unsafe": reg.meta.unsafe,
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


class EprjPhysMcpServer(Server[McpRuntimeContext]):
    """Official `mcp.server.Server` subclass exposing runtime context and catalog metadata."""

    def __init__(
        self,
        *,
        runtime: McpRuntimeContext,
        catalog: ToolsetCatalog,
        subscription_bus: InMemorySubscriptionBus,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.runtime: McpRuntimeContext = runtime
        self.catalog: ToolsetCatalog = catalog
        self.subscription_bus: InMemorySubscriptionBus = subscription_bus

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


def _build_dynamic_toolsets_router(
    catalog: ToolsetCatalog,
    subscription_bus: InMemorySubscriptionBus,
) -> DomainRouter:
    """Create the built-in `toolsets` discovery & activation router for `--dynamic-toolsets`."""
    router = DomainRouter(domain="toolsets", default_toolset="core")

    @router.tool(
        "list",
        description=(
            "List available EprjPhys domain toolsets, tool counts, and which toolsets are "
            "currently enabled in this MCP session."
        ),
        request_model=EmptyToolRequest,
        response_model=ToolsetsListResponse,
        toolset="core",
        lane="normal",
        read_only=True,
        idempotent=True,
        profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
    )
    def handle_toolsets_list(
        _req: EmptyToolRequest,
        runtime: McpRuntimeContext,
        call_ctx: ToolCallContext,
    ) -> dict[str, Any]:
        grouped = catalog.permitted_toolsets(runtime)
        session_state = runtime.get_session_state(call_ctx.request_context)
        enabled_set = set(session_state.enabled_toolsets) | {"core"}

        items: list[dict[str, Any]] = []
        for ts_name in sorted(grouped.keys()):
            ts_tools = grouped[ts_name]
            is_enabled = (not runtime.dynamic_toolsets) or (ts_name in enabled_set)
            items.append(
                {
                    "toolset": ts_name,
                    "description": CANONICAL_TOOLSETS.get(
                        ts_name,
                        f"Tools in the '{ts_name}' domain toolset.",
                    ),
                    "enabled": is_enabled,
                    "tool_count": len(ts_tools),
                    "tools": [t.name for t in ts_tools],
                }
            )

        return {
            "ok": True,
            "profile": runtime.profile,
            "dynamic_toolsets": runtime.dynamic_toolsets,
            "enable_unsafe": runtime.enable_unsafe,
            "enabled_toolsets": sorted(ts for ts in enabled_set if ts in grouped or ts == "core"),
            "toolsets": items,
        }

    @router.tool(
        "enable",
        description=(
            "Unlock one or more EprjPhys domain toolsets for the current MCP session and emit "
            "notifications/tools/list_changed."
        ),
        request_model=ToolsetsEnableRequest,
        response_model=ToolsetsEnableResponse,
        toolset="core",
        lane="normal",
        read_only=False,
        destructive=False,
        idempotent=True,
        profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
    )
    async def handle_toolsets_enable(
        req: ToolsetsEnableRequest,
        runtime: McpRuntimeContext,
        call_ctx: ToolCallContext,
    ) -> dict[str, Any]:
        grouped = catalog.permitted_toolsets(runtime)
        requested = [str(t).strip().lower() for t in req.toolsets if str(t).strip()]

        if req.enable_all:
            targets = sorted(grouped.keys())
        else:
            if not requested:
                raise McpToolError(
                    "Specify at least one toolset name in `toolsets` or set `enable_all=true`.",
                    error_code="INVALID_ARGUMENT",
                    recovery_hints=[
                        "Call `eprjphys_toolsets_list` to inspect available toolset names.",
                    ],
                )
            if "unsafe" in requested and not runtime.enable_unsafe:
                raise McpToolError(
                    "Toolset 'unsafe' cannot be enabled unless the server was started with "
                    "`--enable-unsafe`.",
                    error_code="UNSAFE_TOOLSET_DISABLED",
                    recovery_hints=[
                        "Restart the MCP server with `--enable-unsafe` if raw live-EDA access is "
                        "explicitly authorized.",
                    ],
                )
            unknown = [ts for ts in requested if ts not in grouped]
            if unknown:
                raise McpToolError(
                    f"Unknown or unavailable toolset(s): {', '.join(unknown)}.",
                    error_code="UNKNOWN_TOOLSET",
                    recovery_hints=[
                        f"Available toolsets for profile '{runtime.profile}': "
                        f"{', '.join(sorted(grouped.keys()))}.",
                    ],
                    details={
                        "unknown_toolsets": unknown,
                        "available_toolsets": sorted(grouped.keys()),
                    },
                )
            targets = requested

        session_state = runtime.get_session_state(call_ctx.request_context)
        newly_enabled = session_state.enable_toolsets(targets)

        notified = False
        if newly_enabled:
            req_ctx = call_ctx.request_context
            session = getattr(req_ctx, "session", None)
            if session is not None and hasattr(session, "send_tool_list_changed"):
                with contextlib.suppress(Exception):
                    await session.send_tool_list_changed()
                    notified = True
            with contextlib.suppress(Exception):
                await subscription_bus.publish(ToolsListChanged())
                notified = True

        visible_now = catalog.visible_tools(runtime, call_ctx.request_context)
        enabled_now = sorted(
            ts
            for ts in (set(session_state.enabled_toolsets) | {"core"})
            if ts in grouped or ts == "core"
        )
        return {
            "ok": True,
            "newly_enabled": newly_enabled,
            "enabled_toolsets": enabled_now,
            "visible_tool_count": len(visible_now),
            "list_changed_notified": notified,
        }

    return router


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
        subscription_bus = InMemorySubscriptionBus()
        catalog = ToolsetCatalog()
        for router in self._routers:
            catalog.register_router(router)

        if runtime.dynamic_toolsets:
            dyn_router = _build_dynamic_toolsets_router(catalog, subscription_bus)
            catalog.register_router(dyn_router)

        catalog_hash = catalog.tool_catalog_hash()

        async def _on_list_tools(
            ctx: ServerRequestContext[McpRuntimeContext],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListToolsResult:
            visible = catalog.visible_tools(runtime, ctx)
            return types.ListToolsResult(tools=[reg.to_mcp_tool() for reg in visible])

        async def _on_call_tool(
            ctx: ServerRequestContext[McpRuntimeContext],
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
                        "Start the server with `--enable-unsafe` only when raw live-EDA calls are "
                        "explicitly authorized.",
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
                        f"Call `{TOOLSETS_ENABLE_TOOL_NAME}` with "
                        f"`toolsets=['{tool.meta.toolset}']` first.",
                    ],
                )

            return await tool.invoke(runtime, ctx, params.arguments)

        async def _on_list_resources(
            _ctx: ServerRequestContext[McpRuntimeContext],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourcesResult:
            return types.ListResourcesResult(resources=list_static_and_cached_resources(runtime))

        async def _on_list_resource_templates(
            _ctx: ServerRequestContext[McpRuntimeContext],
            _params: types.PaginatedRequestParams | None,
        ) -> types.ListResourceTemplatesResult:
            return types.ListResourceTemplatesResult(resource_templates=list_resource_templates())

        async def _on_read_resource(
            ctx: ServerRequestContext[McpRuntimeContext],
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
            subscription_bus=subscription_bus,
            name=self.name,
            version=self.version,
            title=self.title,
            description=self.description,
            instructions=self.instructions,
            get_tool_input_schema=catalog.get_input_schema,
            on_list_tools=_on_list_tools,
            on_call_tool=_on_call_tool,
            on_list_resources=_on_list_resources,
            on_list_resource_templates=_on_list_resource_templates,
            on_read_resource=_on_read_resource,
            on_subscriptions_listen=ListenHandler(subscription_bus),
        )


__all__ = [
    "CANONICAL_TOOLSETS",
    "DEFAULT_MCP_INSTRUCTIONS",
    "DYNAMIC_DISCOVERY_TOOL_NAMES",
    "EprjPhysMcpServer",
    "McpAppBuilder",
    "TOOLSETS_ENABLE_TOOL_NAME",
    "TOOLSETS_LIST_TOOL_NAME",
    "ToolsetCatalog",
    "ToolsetSummaryItem",
    "ToolsetsEnableRequest",
    "ToolsetsEnableResponse",
    "ToolsetsListResponse",
]
