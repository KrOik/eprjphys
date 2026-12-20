"""MCP v2 `DomainRouter` for the gated `unsafe` domain (2 opt-in escape-hatch tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.unsafe import (
    UnsafeEdaApiRequest,
    UnsafeEdaApiResponse,
    UnsafeKernelRequest,
    UnsafeKernelResponse,
)
from eprjphys.services.unsafe_service import (
    resolve_runtime_api_policy,
    run_unsafe_edaapi,
    run_unsafe_kernel,
)

router = DomainRouter(domain="unsafe", default_toolset="unsafe")


@router.tool(
    "kernel",
    description=(
        "Opt-in raw escape hatch: invoke a registered solver plugin action directly "
        "(hidden unless `--enable-unsafe`; guarded by `ApiInvokePolicy`)."
    ),
    request_model=UnsafeKernelRequest,
    response_model=UnsafeKernelResponse,
    lane="write",
    unsafe=True,
    read_only=False,
    destructive=True,
)
def handle_unsafe_kernel(
    req: UnsafeKernelRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    policy = resolve_runtime_api_policy(runtime)
    return run_unsafe_kernel(
        req.plugin_id,
        req.action,
        payload=req.payload,
        isolated=req.isolated,
        timeout_ms=req.timeout_ms,
        include_fields=req.include_fields,
        policy=policy,
    )


@router.tool(
    "edaapi",
    description=(
        "Opt-in raw escape hatch: evaluate and invoke a policy-checked raw EDA API call "
        "(blocks protected copper/placement/rule/layer mutations; hidden unless `--enable-unsafe`)."
    ),
    request_model=UnsafeEdaApiRequest,
    response_model=UnsafeEdaApiResponse,
    lane="write",
    unsafe=True,
    read_only=False,
    destructive=True,
)
def handle_unsafe_edaapi(
    req: UnsafeEdaApiRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    policy = resolve_runtime_api_policy(runtime)
    return run_unsafe_edaapi(
        req.api_path,
        args=req.args,
        kwargs=req.kwargs,
        policy=policy,
    )


__all__ = ["router"]
