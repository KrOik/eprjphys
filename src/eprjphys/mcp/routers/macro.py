"""Declarative MCP v2 `DomainRouter` for `macro` (2 canonical `eprjphys_macro_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.macro import MacroLaunchRequest, MacroRecoverRequest, MacroRunResponse
from eprjphys.services.macro_service import run_macro_launch, run_macro_recover

router = DomainRouter(domain="macro", default_toolset="macro")


@router.tool(
    "launch",
    title="Launch Declarative DAG Design Plan",
    description=(
        "Compile and execute a declarative multi-step DAG design plan with write-ahead JSONL "
        "journaling."
    ),
    request_model=MacroLaunchRequest,
    response_model=MacroRunResponse,
    lane="write",
    timeout_s=600.0,
    read_only=False,
    destructive=False,
)
def handle_macro_launch(
    req: MacroLaunchRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_macro_launch(
        req.plan,
        log_path=req.log_path,
        run_id=req.run_id,
        target_document_uuid=req.target_document_uuid,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "recover",
    title="Recover & Resume DAG Design Plan",
    description=(
        "Safely resume an incomplete DAG plan run from its JSONL journal (replays only "
        "retry_safe failed/blocked steps; never auto-replays uncertain writes)."
    ),
    request_model=MacroRecoverRequest,
    response_model=MacroRunResponse,
    lane="write",
    timeout_s=600.0,
    read_only=False,
    destructive=False,
)
def handle_macro_recover(
    req: MacroRecoverRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_macro_recover(
        req.log_path,
        runtime=runtime,
        call_ctx=call_ctx,
    )


__all__ = ["router"]
