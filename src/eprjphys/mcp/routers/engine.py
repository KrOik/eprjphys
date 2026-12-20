"""MCP v2 `DomainRouter` for the `engine` runtime diagnostics domain (1 canonical tool).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.kit import EngineMetricsRequest, EngineMetricsResponse
from eprjphys.services.kit_service import run_engine_metrics

router = DomainRouter(domain="engine", default_toolset="engine")


@router.tool(
    "metrics",
    description=(
        "Return zero-PII per-tool RED metrics, latency histograms, ArtifactStore/HandleStore "
        "statistics, build/ABI fingerprint, and attached BridgeServer snapshot."
    ),
    request_model=EngineMetricsRequest,
    response_model=EngineMetricsResponse,
    lane="normal",
    read_only=True,
)
def handle_engine_metrics(
    req: EngineMetricsRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_engine_metrics(
        runtime,
        session_id=req.session_id,
        limit=req.limit,
        include_timings=req.include_timings,
        request_ctx=call_ctx.request_context,
    )


__all__ = ["router"]
