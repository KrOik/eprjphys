"""MCP v2 `DomainRouter` for the `kit` self-inspection domain (3 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

import contextlib
from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.kit import (
    KitCalibrateRequest,
    KitCalibrateResponse,
    KitPreflightRequest,
    KitPreflightResponse,
    KitToolsRequest,
    KitToolsResponse,
)
from eprjphys.services.kit_service import (
    apply_session_toolset_action,
    run_kit_calibrate,
    run_kit_preflight,
)

router = DomainRouter(domain="kit", default_toolset="kit")


@router.tool(
    "preflight",
    description="Inspect solver stack and lceda-pro CLI availability.",
    request_model=KitPreflightRequest,
    response_model=KitPreflightResponse,
    lane="normal",
    read_only=True,
)
def handle_kit_preflight(_req: KitPreflightRequest) -> dict[str, Any]:
    return run_kit_preflight()


@router.tool(
    "calibrate",
    description="Run built-in analytical vs FVM, JLC impedance, and 2R junction self-calibration.",
    request_model=KitCalibrateRequest,
    response_model=KitCalibrateResponse,
    lane="normal",
    read_only=True,
)
def handle_kit_calibrate(req: KitCalibrateRequest) -> dict[str, Any]:
    return run_kit_calibrate(reference_json=req.reference_json)


@router.tool(
    "tools",
    description=(
        "Inspect available EprjPhys MCP tool domains/toolsets and dynamically enable, disable, "
        "or reset session toolsets (emits `notifications/tools/list_changed`)."
    ),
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
    result = apply_session_toolset_action(
        runtime,
        call_ctx.request_context,
        action=req.action,
        domains=req.domains,
        toolsets=req.toolsets,
    )
    notified = False
    if result["action"] in {"enable", "disable", "reset"}:
        req_ctx = call_ctx.request_context
        session = getattr(req_ctx, "session", None)
        if session is not None and hasattr(session, "send_tool_list_changed"):
            with contextlib.suppress(Exception):
                await session.send_tool_list_changed()
                notified = True
    result["list_changed_notified"] = notified
    return result


__all__ = ["router"]
