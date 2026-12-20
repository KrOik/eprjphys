"""Pydantic v2 request and response schemas for the `macro` MCP domain (2 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import Field

from eprjphys.mcp.schemas.common import McpOutputModel, TargetRoutingMixin


class MacroLaunchRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_macro_launch`."""

    plan: dict[str, Any] | list[dict[str, Any]] = Field(
        ...,
        description=(
            "Declarative DAG plan object (`{'plan_id': ..., 'steps': [...]}`) or list of step "
            "objects (`{'id': ..., 'tool': ..., 'arguments': {...}, 'depends_on': [...]}`)."
        ),
    )
    log_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional `.jsonl` write-ahead journal path for crash-safe recovery.",
    )
    run_id: str | None = Field(
        default=None,
        min_length=1,
        description="Optional explicit run identifier.",
    )


class MacroRecoverRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_macro_recover`."""

    log_path: str = Field(
        ...,
        min_length=1,
        description="Path to an existing `.jsonl` plan run journal to safely resume.",
    )


class MacroRunResponse(McpOutputModel):
    """Structured output for `eprjphys_macro_launch` and `eprjphys_macro_recover`."""

    ok: bool = True
    run_id: str | None = None
    plan_id: str | None = None
    plan_hash: str | None = None
    status: str | None = None
    waves: list[list[str]] = Field(default_factory=list)
    order: list[str] = Field(default_factory=list)
    log_path: str | None = None
    steps: dict[str, dict[str, Any]] = Field(default_factory=dict)


__all__ = [
    "MacroLaunchRequest",
    "MacroRecoverRequest",
    "MacroRunResponse",
]
