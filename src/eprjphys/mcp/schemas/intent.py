"""Pydantic v2 request and response schemas for the `intent` MCP domain (4 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import Field

from eprjphys.mcp.schemas.common import BoardSourceMixin, McpOutputModel, TargetRoutingMixin


class IntentDraftRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_draft`."""

    input_path: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Filesystem path to a PCB project (`.epro2`/`.eprj3`/`.kicad_pcb`) or netlist JSON. "
            "May be omitted when `board_path` or `board_ref` is supplied."
        ),
    )
    output_yaml: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Destination `.yaml`/`.yml` path for the drafted power-intent file. When omitted, "
            "returns the drafted intent inline without writing to disk."
        ),
    )


class IntentDraftResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_draft`."""

    ok: bool = True
    source_kind: str | None = None
    output: str | None = None
    rails_drafted: int = 0
    unconfirmed_count: int = 0


class IntentHydrateRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_intent_hydrate`."""

    inputs: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "One or more passive model, Touchstone, SPICE, BOM, or power-tree input paths to "
            "import."
        ),
    )
    output: str | None = Field(
        default=None,
        min_length=1,
        description="Optional output `.yaml`/`.yml` path to persist the hydrated power intent.",
    )
    intent_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional existing base `power-intent.yaml` file to merge into.",
    )
    trust_imported: bool = Field(
        default=False,
        description="Mark imported rail parameters and passive models as confirmed.",
    )


class IntentHydrateResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_hydrate`."""

    ok: bool = True
    intent: dict[str, Any] = Field(default_factory=dict)


class IntentGlanceRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_glance`."""

    intent_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional path to `power-intent.yaml`.",
    )
    net: str | None = Field(
        default=None,
        min_length=1,
        description="Optional power rail net name to inspect resolved source/sink/decap roles.",
    )


class IntentGlanceResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_glance`."""

    ok: bool = True
    source: str | None = None
    intent_path: str | None = None
    intent: dict[str, Any] = Field(default_factory=dict)
    unconfirmed_count: int = 0
    active_rail_roles: dict[str, Any] | None = None
    board_ref: str | None = None


class IntentAmendRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_amend`."""

    output_yaml: str = Field(
        ...,
        min_length=1,
        description="Destination `.yaml`/`.yml` file path to validate and write.",
    )
    intent: dict[str, Any] = Field(
        ...,
        description=(
            "Power intent specification object (`rails`, `ground_nets`, `ambient_temp_c`, "
            "`devices`)."
        ),
    )
    include_notes: bool = Field(
        default=False,
        description="Include heuristic/inference notes in the written YAML and returned summary.",
    )


class IntentAmendResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_amend`."""

    ok: bool = True
    saved_path: str | None = None
    intent: dict[str, Any] = Field(default_factory=dict)
    rails_count: int = 0
    devices_count: int = 0
    unconfirmed_count: int = 0
    board_ref: str | None = None


__all__ = [
    "IntentAmendRequest",
    "IntentAmendResponse",
    "IntentDraftRequest",
    "IntentDraftResponse",
    "IntentGlanceRequest",
    "IntentGlanceResponse",
    "IntentHydrateRequest",
    "IntentHydrateResponse",
]
