"""MCP v2 `DomainRouter` for the `hallmark` implicit watermark domain (2 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.vcs import (
    HallmarkExtractRequest,
    HallmarkExtractResponse,
    HallmarkWeaveRequest,
    HallmarkWeaveResponse,
)
from eprjphys.services.vcs_service import run_hallmark_extract, run_hallmark_weave

router = DomainRouter(domain="hallmark", default_toolset="hallmark")


@router.tool(
    "weave",
    description="Embed an implicit EPWM v1 watermark into an image, report, text, or archive.",
    request_model=HallmarkWeaveRequest,
    response_model=HallmarkWeaveResponse,
    lane="write",
    read_only=False,
)
def handle_hallmark_weave(req: HallmarkWeaveRequest) -> dict[str, Any]:
    return run_hallmark_weave(
        src_path=req.src_path,
        dst_path=req.dst_path,
        text=req.text,
        surface=req.surface,
        mode=req.mode,
        channel=req.channel or "",
        install_fp=req.install_fp,
        key=req.key,
        validate_dst=req.src_path is not None,
    )


@router.tool(
    "extract",
    description="Blindly detect, decode, and verify an EPWM v1 implicit watermark.",
    request_model=HallmarkExtractRequest,
    response_model=HallmarkExtractResponse,
    lane="normal",
    read_only=True,
)
def handle_hallmark_extract(req: HallmarkExtractRequest) -> dict[str, Any]:
    return run_hallmark_extract(
        path=req.path,
        text=req.text,
        require_valid_mac=req.require_valid_mac,
        key=req.key,
    )


__all__ = ["router"]
