"""Pydantic v2 request and response schemas for `kit` (3), `engine` (1), and `telemetry` (2).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.schemas.common import McpOutputModel, McpRequestModel, ResponseDetail

KitToolsAction = Literal["list_domains", "list", "enable", "disable", "reset"]
TelemetryProviderName = Literal["none", "otlp", "posthog", "umami", "webhook"]


class KitPreflightRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_preflight`."""

    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class KitPreflightResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_preflight`."""

    ok: bool = True
    version: str | None = None
    packages: dict[str, bool] = Field(default_factory=dict)
    lceda_cli: dict[str, Any] = Field(default_factory=dict)


class KitCalibrateRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_calibrate`."""

    reference_json: str | None = Field(
        default=None,
        description="Optional path to an external calibration reference bundle JSON file.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class KitCalibrateResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_calibrate`."""

    ok: bool = True


class KitToolsRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_tools`."""

    action: KitToolsAction = Field(
        default="list_domains",
        description="Session toolset operation ('list_domains', 'enable', 'disable', or 'reset').",
    )
    domains: list[str] = Field(
        default_factory=list,
        description="Domain toolset names to enable or disable for this MCP session.",
    )
    toolsets: list[str] = Field(
        default_factory=list,
        description="Alias for `domains`: toolset names to enable or disable.",
    )


class KitToolsResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_tools`."""

    ok: bool = True
    action: str = "list_domains"
    session_id: str | None = None
    profile: str | None = None
    dynamic_toolsets: bool = False
    enable_unsafe: bool = False
    available_domains: dict[str, Any] = Field(default_factory=dict)
    enabled_domains: list[str] = Field(default_factory=list)
    enabled_toolsets: list[str] = Field(default_factory=list)
    newly_enabled: list[str] = Field(default_factory=list)
    newly_disabled: list[str] = Field(default_factory=list)
    list_changed: bool = False
    list_changed_notified: bool = False


class EngineMetricsRequest(McpRequestModel):
    """Input schema for `eprjphys_engine_metrics`."""

    session_id: str | None = Field(
        default=None,
        description="Optional session identifier to inspect.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of per-tool RED metric entries to return (1..100).",
    )
    include_timings: bool = Field(
        default=True,
        description="Include latency histograms and cumulative timing sums.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class EngineMetricsResponse(McpOutputModel):
    """Structured output for `eprjphys_engine_metrics`."""

    ok: bool = True
    session_id: str | None = None
    profile: str | None = None
    dynamic_toolsets: bool = False
    enable_unsafe: bool = False
    build: dict[str, Any] = Field(default_factory=dict)
    abi_fingerprint: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    artifact_store: dict[str, Any] = Field(default_factory=dict)
    handle_store: dict[str, Any] = Field(default_factory=dict)
    project_cache: dict[str, Any] = Field(default_factory=dict)
    bridge_attached: bool = False
    bridge: dict[str, Any] | None = None


class TelemetrySummaryRequest(McpRequestModel):
    """Input schema for `eprjphys_telemetry_summary`."""

    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class TelemetrySummaryResponse(McpOutputModel):
    """Structured output for `eprjphys_telemetry_summary`."""

    ok: bool = True


class TelemetryPrivacyRequest(McpRequestModel):
    """Input schema for `eprjphys_telemetry_privacy`."""

    enabled: bool | None = Field(
        default=None,
        description="Enable or disable local/remote zero-PII telemetry collection.",
    )
    provider: TelemetryProviderName | None = Field(
        default=None,
        description=(
            "Remote telemetry exporter provider ('none', 'otlp', 'posthog', 'umami', 'webhook')."
        ),
    )
    endpoint: str | None = Field(
        default=None,
        description="HTTPS remote telemetry endpoint URL (or loopback HTTP for local testing).",
    )
    api_key: str | None = Field(
        default=None,
        description="Optional API key or ingestion token for the remote telemetry provider.",
    )
    flush_interval_s: float | None = Field(
        default=None,
        ge=0.1,
        le=86400.0,
        description="Background flush interval in seconds (0.1..86400).",
    )
    batch_size: int | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Maximum number of events per export batch (1..200).",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class TelemetryPrivacyResponse(McpOutputModel):
    """Structured output for `eprjphys_telemetry_privacy`."""

    ok: bool = True
    updated: bool = False
    privacy: dict[str, Any] = Field(default_factory=dict)


__all__ = [
    "EngineMetricsRequest",
    "EngineMetricsResponse",
    "KitCalibrateRequest",
    "KitCalibrateResponse",
    "KitPreflightRequest",
    "KitPreflightResponse",
    "KitToolsAction",
    "KitToolsRequest",
    "KitToolsResponse",
    "TelemetryPrivacyRequest",
    "TelemetryPrivacyResponse",
    "TelemetryProviderName",
    "TelemetrySummaryRequest",
    "TelemetrySummaryResponse",
]
