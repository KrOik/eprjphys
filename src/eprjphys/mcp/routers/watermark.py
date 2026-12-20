"""MCP v2 `DomainRouter` for the `watermark` implicit watermark domain (2 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.vcs import (
    WatermarkEmbedRequest,
    WatermarkEmbedResponse,
    WatermarkExtractRequest,
    WatermarkExtractResponse,
)
from eprjphys.services.vcs_service import run_watermark_embed, run_watermark_extract

router = DomainRouter(domain="watermark", default_toolset="watermark")


@router.tool(
    "embed",
    request_model=WatermarkEmbedRequest,
    response_model=WatermarkEmbedResponse,
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_watermark_embed(req: WatermarkEmbedRequest) -> dict[str, Any]:
    return run_watermark_embed(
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
    request_model=WatermarkExtractRequest,
    response_model=WatermarkExtractResponse,
    lane="normal",
    read_only=True,
)
def handle_watermark_extract(req: WatermarkExtractRequest) -> dict[str, Any]:
    return run_watermark_extract(
        path=req.src_path,
        text=req.text,
        require_valid_mac=req.require_valid_mac,
        key=req.key,
    )


__all__ = ["router"]
