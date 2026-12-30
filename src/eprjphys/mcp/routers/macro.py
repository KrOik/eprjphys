"""Declarative MCP v2 `DomainRouter` for `macro` (2 canonical `eprjphys_plan_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext, build_mcp_macro_execution_hooks
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.macro import MacroLaunchRequest, MacroRecoverRequest, MacroRunResponse
from eprjphys.services.macro_service import run_macro_launch, run_macro_recover

router = DomainRouter(domain="plan", default_toolset="plan")


@router.tool(
    "run",
    title="Launch Declarative DAG Design Plan",
    request_model=MacroLaunchRequest,
    response_model=MacroRunResponse,
    timeout_s=600.0,
    read_only=False,
    destructive=True,
    delegates_write_lane=True,
)
def handle_macro_launch(
    req: MacroLaunchRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_macro_launch(
        req.model_dump(mode="json", exclude_none=True, exclude_unset=True)["plan"],
        log_path=req.log_path,
        run_id=req.run_id,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
        runtime=runtime,
        call_ctx=call_ctx,
        hooks=build_mcp_macro_execution_hooks(),
    )


@router.tool(
    "resume",
    title="Recover & Resume DAG Design Plan",
    request_model=MacroRecoverRequest,
    response_model=MacroRunResponse,
    timeout_s=600.0,
    read_only=False,
    destructive=True,
    delegates_write_lane=True,
)
def handle_macro_recover(
    req: MacroRecoverRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_macro_recover(
        req.log_path,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
        runtime=runtime,
        call_ctx=call_ctx,
        hooks=build_mcp_macro_execution_hooks(),
    )


__all__ = ["router"]
