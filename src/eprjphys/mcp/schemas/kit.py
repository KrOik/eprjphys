"""Pydantic v2 request and response schemas for `kit` (4), `engine` (1), and `telemetry` (2).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.artifacts import (
    ARTIFACT_ID_PATTERN,
    DEFAULT_CHUNK_CHARS,
    MAX_CHUNK_CHARS,
    MAX_POINTER_LENGTH,
)
from eprjphys.mcp.schemas.common import McpOutputModel, McpRequestModel, ResponseDetail

KitToolsAction = Literal["list", "enable", "disable", "reset"]
TelemetryProviderName = Literal["none", "otlp", "posthog", "umami", "webhook"]


class KitPreflightRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_doctor`."""

    response_detail: ResponseDetail = Field(
        default="compact",
        description="Result detail.",
    )


class KitPreflightResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_doctor`."""

    ok: bool = True
    version: str | None = None
    packages: dict[str, bool] = Field(default_factory=dict)
    lceda_cli: dict[str, Any] = Field(default_factory=dict)


class KitCalibrateRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_benchmark`."""

    reference_json: str | None = Field(
        default=None,
        description="Optional path to an external calibration reference bundle JSON file.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Result detail.",
    )


class KitCalibrateResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_benchmark`."""

    ok: bool = True


class KitArtifactRequest(McpRequestModel):
    """Read a bounded part of the original serialized JSON."""

    artifact_id: str = Field(pattern=ARTIFACT_ID_PATTERN, description="Stored result ID (a_*).")
    pointer: str = Field(
        default="",
        max_length=MAX_POINTER_LENGTH,
        description="JSON Pointer, e.g. /findings/0. Reuse with next_offset for this subtree.",
    )
    offset: int = Field(default=0, ge=0, strict=True, description="Unicode character offset.")
    limit: int = Field(
        default=DEFAULT_CHUNK_CHARS,
        ge=1,
        le=MAX_CHUNK_CHARS,
        strict=True,
        description="Maximum characters. Continue at next_offset.",
    )


class KitArtifactResponse(McpOutputModel):
    ok: bool
    artifact_id: str
    offset: int
    limit: int
    full_char_count: int
    text: str
    next_offset: int | None
    next_uri: str | None


class KitToolsRequest(McpRequestModel):
    """Input schema for `eprjphys_kit_tools`."""

    action: KitToolsAction = Field(
        default="list",
        description="List permitted toolsets or change this dynamic session's selection.",
    )
    query: str | None = Field(
        default=None,
        max_length=512,
        description="Optional task or keyword for list, e.g. 'IR drop'. Returns up to 8 matches.",
    )
    toolsets: list[str] = Field(
        default_factory=list,
        description="Toolset names for enable or disable, e.g. ['power', 'signal'].",
    )


class ToolsetSummary(McpOutputModel):
    toolset: str
    description: str
    enabled: bool
    tools: list[str]
    always_visible: list[str]


class ToolMatch(McpOutputModel):
    name: str
    toolset: str
    enabled: bool
    visible: bool
    description: str
    read_only: bool
    destructive: bool
    input_schema_uri: str


class KitToolsResponse(McpOutputModel):
    """Structured output for `eprjphys_kit_tools`."""

    ok: bool = True
    action: KitToolsAction
    profile: str
    dynamic_toolsets: bool
    enable_unsafe: bool
    toolsets: list[ToolsetSummary] | None = None
    matches: list[ToolMatch] | None = None
    enabled_toolsets: list[str] | None = None
    newly_enabled: list[str]
    newly_disabled: list[str]
    visible_tool_count: int
    list_changed: bool
    list_changed_notified: bool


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
        description="Result detail.",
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
        description="Result detail.",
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
        description="Result detail.",
    )


class TelemetryPrivacyResponse(McpOutputModel):
    """Structured output for `eprjphys_telemetry_privacy`."""

    ok: bool = True
    updated: bool = False
    privacy: dict[str, Any] = Field(default_factory=dict)


__all__ = [
    "EngineMetricsRequest",
    "EngineMetricsResponse",
    "KitArtifactRequest",
    "KitArtifactResponse",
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
