"""Pydantic v2 request and response schemas for the `macro` MCP domain (2 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field, JsonValue

from eprjphys.mcp.schemas.common import McpOutputModel, TargetRoutingMixin

from .common import McpRequestModel


class MacroStep(McpRequestModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", description="Unique step ID.")
    tool: str = Field(min_length=1, description="Registered tool to run.")
    arguments: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="JSON arguments validated by the selected tool after resolving references.",
    )
    depends_on: list[str] = Field(default_factory=list, description="Prerequisite step IDs.")
    on_failure: Literal["abort", "continue"] = Field(
        "abort", description="Only read-only steps may continue on failure."
    )
    read_only: bool | None = Field(
        None, description="Only registered read-only tools may declare read_only=true."
    )
    retry_safe: bool | None = Field(
        None, description="Only registered read-only tools may request automatic retry."
    )


class MacroPlan(McpRequestModel):
    plan_id: str | None = Field(None, description="Plan identifier.")
    target_document_uuid: str | None = Field(
        None, description="PCB document expected by this plan."
    )
    steps: list[MacroStep] = Field(min_length=1, description="Steps and their dependencies.")


class MacroLaunchRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_plan_run`."""

    plan: MacroPlan | list[MacroStep] = Field(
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
    """Input schema for `eprjphys_plan_resume`."""

    log_path: str = Field(
        ...,
        min_length=1,
        description="Path to an existing `.jsonl` plan run journal to safely resume.",
    )


class MacroRunResponse(McpOutputModel):
    """Structured output for `eprjphys_plan_run` and `eprjphys_plan_resume`."""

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
