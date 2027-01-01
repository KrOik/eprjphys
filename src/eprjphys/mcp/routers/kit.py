"""MCP v2 `DomainRouter` for the `kit` self-inspection domain (4 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

import json
from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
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
from eprjphys.services.kit_service import (
    list_tools,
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
    read_only=True,
)
def handle_kit_tools(req: KitToolsRequest, runtime: McpRuntimeContext) -> dict[str, Any]:
    result = list_tools(runtime, query=req.query, limit=req.limit, offset=req.offset)
    # Keep the route inline even when the selected schema needs artifact paging.
    matches = result.get("matches", [])
    if len(matches) == 1 and "input_schema" in matches[0]:
        size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        if size > runtime.max_inline_chars:
            del matches[0]["input_schema"]
    return result


__all__ = ["router"]
