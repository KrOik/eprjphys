"""Pydantic v2 request and response schemas for the `intent` MCP domain (4 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import Field, model_validator

from eprjphys.mcp.schemas.common import (
    PATH_KIND_PATH_LIST,
    BoardSourceMixin,
    McpOutputModel,
    ResultDetailMixin,
    path_extra,
)

from .gate_inputs import FullIntent


class IntentDraftRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_draft`."""

    board_source_alternatives = ("netlist_path",)

    netlist_path: str | None = Field(
        None,
        pattern=r"\.[jJ][sS][oO][nN]$",
        description="Netlist JSON file instead of a PCB source.",
        json_schema_extra=path_extra(),
    )
    output_yaml: str | None = Field(
        default=None,
        min_length=1,
        description="Output .yaml/.yml path (omit for inline draft).",
        json_schema_extra=path_extra(),
    )

    @model_validator(mode="after")
    def validate_netlist_source(self):
        if self.netlist_path and any((self.board_path, self.board_token, self.board_ref)):
            raise ValueError("Choose netlist_path or a PCB source.")
        return self


class IntentDraftResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_draft`."""

    ok: bool = True
    source_kind: str | None = None
    output: str | None = None
    rails_drafted: int = 0
    unconfirmed_count: int = 0


class IntentHydrateRequest(ResultDetailMixin):
    """Input schema for `eprjphys_intent_import`."""

    inputs: list[str] = Field(
        ...,
        min_length=1,
        description="Passive model, Touchstone, SPICE, BOM, or power-tree paths.",
        json_schema_extra=path_extra(PATH_KIND_PATH_LIST),
    )
    output: str | None = Field(
        default=None,
        min_length=1,
        description="Output .yaml/.yml path.",
        json_schema_extra=path_extra(),
    )
    intent_path: str | None = Field(
        default=None,
        min_length=1,
        description="Base power-intent.yaml to merge into.",
        json_schema_extra=path_extra(),
    )
    trust_imported: bool = Field(
        default=False,
        description="Mark imported items confirmed.",
    )


class IntentHydrateResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_import`."""

    ok: bool = True
    intent: dict[str, Any] = Field(default_factory=dict)


class IntentGlanceRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_read`."""

    board_source_alternatives = ("intent_path",)

    intent_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional path to `power-intent.yaml`.",
        json_schema_extra=path_extra(),
    )
    net: str | None = Field(
        default=None,
        min_length=1,
        description="Optional power rail net name to inspect resolved source/sink/decap roles.",
    )


class IntentGlanceResponse(McpOutputModel):
    """Structured output for `eprjphys_intent_read`."""

    ok: bool = True
    source: str | None = None
    intent_path: str | None = None
    intent: dict[str, Any] = Field(default_factory=dict)
    unconfirmed_count: int = 0
    active_rail_roles: dict[str, Any] | None = None
    board_ref: str | None = None


class IntentAmendRequest(BoardSourceMixin):
    """Input schema for `eprjphys_intent_update`."""

    board_source_alternatives = None

    output_yaml: str = Field(
        ...,
        min_length=1,
        description="Destination `.yaml`/`.yml` file path to validate and write.",
        json_schema_extra=path_extra(),
    )
    intent: FullIntent = Field(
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
    """Structured output for `eprjphys_intent_update`."""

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
