"""Pydantic v2 request and response schemas for the gated `unsafe` domain (2 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import Field, JsonValue

from eprjphys.mcp.schemas.common import McpOutputModel, ResultDetailMixin


class UnsafeKernelRequest(ResultDetailMixin):
    """Input schema for `eprjphys_unsafe_run_solver`."""

    plugin_id: str = Field(
        min_length=1,
        description="Registered solver plugin identifier.",
    )
    action: str = Field(
        min_length=1,
        description="Solver plugin action name.",
    )
    payload: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="JSON fields defined by the selected plugin action.",
    )
    isolated: bool = Field(
        default=False,
        description="Execute inside an isolated worker subprocess with timeout supervision.",
    )
    timeout_ms: int | None = Field(
        default=None,
        ge=1,
        le=15000,
        description="Subprocess timeout in milliseconds when `isolated=True` (1..15000).",
    )
    include_fields: bool = Field(
        default=False,
        description="Include full solver field arrays in serialized output.",
    )


class UnsafeKernelResponse(McpOutputModel):
    """Structured output for `eprjphys_unsafe_run_solver`."""

    ok: bool = True
    plugin_id: str
    action: str
    isolated: bool = False
    result: Any = None


class UnsafeEdaApiRequest(ResultDetailMixin):
    """Input schema for `eprjphys_unsafe_check_eda_api`."""

    api_path: str = Field(
        min_length=1,
        description="Dotted JLC EDA Pro extension API path (subject to `ApiInvokePolicy`).",
    )
    args: list[JsonValue] = Field(
        default_factory=list,
        description="JSON arguments to check without invoking EDA.",
    )
    kwargs: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Keyword/options mapping evaluated against `ApiInvokePolicy`.",
    )


class UnsafeEdaApiResponse(McpOutputModel):
    """Structured output for `eprjphys_unsafe_check_eda_api`."""

    ok: bool = True
    policy_allowed: bool = True
    api_path: str
    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


__all__ = [
    "UnsafeEdaApiRequest",
    "UnsafeEdaApiResponse",
    "UnsafeKernelRequest",
    "UnsafeKernelResponse",
]
