"""MCP v2 `DomainRouter` for the `kit` self-inspection domain (4 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

import contextlib
from typing import Any

from mcp.server.subscriptions import ToolsListChanged
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from eprjphys.mcp.context import McpRuntimeContext, McpSessionState
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.kit import (
    KitArtifactRequest,
    KitArtifactResponse,
    KitCalibrateRequest,
    KitCalibrateResponse,
    KitPreflightRequest,
    KitPreflightResponse,
    KitToolsRequest,
    KitToolsResponse,
)
from eprjphys.mcp.session_binding import current_session_binding
from eprjphys.services.kit_service import (
    apply_session_toolset_action,
    run_kit_calibrate,
    run_kit_preflight,
)

router = DomainRouter(domain="kit", default_toolset="kit")


@router.tool(
    "doctor",
    request_model=KitPreflightRequest,
    response_model=KitPreflightResponse,
    lane="normal",
    read_only=True,
)
def handle_kit_preflight(_req: KitPreflightRequest) -> dict[str, Any]:
    return run_kit_preflight()


@router.tool(
    "benchmark",
    request_model=KitCalibrateRequest,
    response_model=KitCalibrateResponse,
    lane="normal",
    read_only=True,
)
def handle_kit_calibrate(req: KitCalibrateRequest) -> dict[str, Any]:
    return run_kit_calibrate(reference_json=req.reference_json)


@router.tool(
    "artifact",
    request_model=KitArtifactRequest,
    response_model=KitArtifactResponse,
    toolset="core",
    lane="normal",
    read_only=True,
)
def handle_kit_artifact(req: KitArtifactRequest, runtime: McpRuntimeContext) -> dict[str, Any]:
    return runtime.artifacts.get_chunk(
        req.artifact_id, req.offset, req.limit, budget=runtime.max_inline_chars, pointer=req.pointer
    )


@router.tool(
    "tools",
    request_model=KitToolsRequest,
    response_model=KitToolsResponse,
    toolset="core",
    lane="normal",
    read_only=False,
)
async def handle_kit_tools(
    req: KitToolsRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    ctx = call_ctx.request_context
    modern = getattr(ctx, "protocol_version", None) in MODERN_PROTOCOL_VERSIONS
    if (
        req.action != "list"
        and runtime.dynamic_toolsets
        and modern
        and not isinstance(getattr(ctx, "lifespan_context", None), McpSessionState)
        and not current_session_binding.get()
    ):
        raise McpToolError(
            "This HTTP request has no persistent toolset session.",
            error_code="TOOLSET_SESSION_REQUIRED",
            recovery_hints=[
                "Use mcp stdio --dynamic-toolsets or the 2025-11-25 handshake.",
                "For stateless HTTP provide one private random 64-hex X-EprjPhys-Mcp-Session "
                "header per client on every request.",
            ],
        )
    result = apply_session_toolset_action(
        runtime,
        call_ctx.request_context,
        action=req.action,
        query=req.query,
        toolsets=req.toolsets,
    )
    notified = False
    if result["list_changed"]:
        if modern:
            await runtime.get_session_state(ctx).subscription_bus.publish(ToolsListChanged())
            notified = True
        else:
            with contextlib.suppress(Exception):
                await ctx.session.send_tool_list_changed()
                notified = True
    result["list_changed_notified"] = notified
    return result


__all__ = ["router"]
