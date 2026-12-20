"""MCP v2 `DomainRouter` for the `telemetry` zero-PII usage domain (2 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.kit import (
    TelemetryPrivacyRequest,
    TelemetryPrivacyResponse,
    TelemetrySummaryRequest,
    TelemetrySummaryResponse,
)
from eprjphys.services.kit_service import run_telemetry_privacy, run_telemetry_summary

router = DomainRouter(domain="telemetry", default_toolset="telemetry")


@router.tool(
    "summary",
    description="Inspect local zero-PII telemetry rollup and spool status.",
    request_model=TelemetrySummaryRequest,
    response_model=TelemetrySummaryResponse,
    lane="normal",
    read_only=True,
)
def handle_telemetry_summary(
    _req: TelemetrySummaryRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_telemetry_summary(runtime)


@router.tool(
    "privacy",
    description="Inspect or update telemetry consent and remote exporter configuration.",
    request_model=TelemetryPrivacyRequest,
    response_model=TelemetryPrivacyResponse,
    lane="write",
    read_only=False,
)
def handle_telemetry_privacy(
    req: TelemetryPrivacyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_telemetry_privacy(
        enabled=req.enabled,
        provider=req.provider,
        endpoint=req.endpoint,
        api_key=req.api_key,
        flush_interval_s=req.flush_interval_s,
        batch_size=req.batch_size,
        runtime=runtime,
    )


__all__ = ["router"]
