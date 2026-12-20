"""Pydantic v2 request and response schemas for the `board` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field, field_validator

from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    TargetRoutingMixin,
)
from eprjphys.solvers.pad_probes import MAX_PAIRS, MAX_PARTS

TopologyDomainLiteral = Literal["all", "data", "power", "clock"]
TopologyViewLiteral = Literal["devices", "rails", "clocks", "edges", "paths"]
PinoutViewLiteral = Literal["pages", "parts", "nets", "pins"]
PinoutNetClassLiteral = Literal[
    "ground",
    "power",
    "diff_pair",
    "bus_signal",
    "signal",
    "auto_net",
    "unconnected",
]
PinoutFormatLiteral = Literal["compact_json", "csv"]
NeighborhoodViewLiteral = Literal[
    "layout",
    "boards",
    "catalog",
    "pads",
    "nets",
    "tiles",
    "outline",
    "space",
    "features",
]
FeatureKindLiteral = Literal["hull", "keepout", "pad", "via", "track", "fill"]
ProbeResponseDetail = Literal["compact", "standard", "changes", "full"]


class PadPairSpec(McpRequestModel):
    """Fixed `REF.PIN` endpoint pair for saved-board geometry or DC resistance probes."""

    from_pad: str = Field(min_length=1, description="Starting pad label in REF.PIN format.")
    to_pad: str = Field(min_length=1, description="Ending pad label in REF.PIN format.")


class NeighborhoodMoveSpec(McpRequestModel):
    """Virtual trial placement move or target pose check on frozen saved copper."""

    refdes: str = Field(min_length=1, description="Component reference designator (e.g. 'U1').")
    about: str | None = Field(
        default=None,
        min_length=1,
        description="Optional pivot component reference designator for CCW rotation.",
    )
    pose_mm: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Absolute target pose [x_mm, y_mm, ccw_deg] with +Y up.",
    )
    pose_mil: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Absolute target pose [x_mil, y_mil, ccw_deg] with +Y up.",
    )
    dx_mm: float | None = Field(
        default=None,
        ge=-1e5,
        le=1e5,
        description="Relative X shift in mm applied after rotation.",
    )
    dy_mm: float | None = Field(
        default=None,
        ge=-1e5,
        le=1e5,
        description="Relative Y shift in mm applied after rotation.",
    )
    rotate_deg: float | None = Field(
        default=None,
        ge=-360.0,
        le=360.0,
        description="Relative counter-clockwise rotation in degrees.",
    )


class ExpectedDeltaSpec(McpRequestModel):
    """Expected after-minus-before metric delta for `eprjphys_board_contrast`."""

    max_drop_mv: float | None = Field(
        default=None,
        description="Expected change in maximum IR drop (after minus before) in mV.",
    )
    net: str | None = Field(
        default=None,
        description="Power rail net name associated with the expected drop delta.",
    )


class BoardSanityRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_sanity`."""

    include_image: bool = Field(
        default=True,
        description="Attach the plugin PCB image and mm positions. False for text only.",
    )
    layer_count: int | None = Field(
        default=None,
        ge=1,
        description="Optional copper layer count filter when listing JLCPCB stackup presets.",
    )
    list_stackup_presets: bool = Field(
        default=False,
        description="When true, list built-in JLCPCB stackup presets without parsing a board.",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="Optional JLCPCB stackup preset ID (e.g. 'JLC04161H-7628').",
    )
    with_cli: bool = Field(
        default=False,
        description="Run additional lceda-pro CLI format validation on .epcb2 inputs.",
    )


class BoardSanityResponse(McpOutputModel):
    """Structured output for `eprjphys_board_sanity`."""

    ok: bool = True
    board_name: str | None = None
    valid_parse: bool | None = None
    copper_layers: int | None = None
    total_stackup_layers: int | None = None
    nets: int | None = None
    board_ref: str | None = None
    count: int | None = None
    presets: list[dict[str, Any]] | None = None


class BoardReadinessRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_readiness`."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Optional subset of net names to audit.",
    )
    config: dict[str, Any] | None = Field(
        default=None,
        description="Readiness study options (e.g. category, include_layout, top_n).",
    )


class BoardHazardsRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_hazards`."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Optional subset of net names to inspect for copper hazards.",
    )
    config: dict[str, Any] | None = Field(
        default=None,
        description="Hazard options (width_mm, internal_links [{ref,pins,evidence}], top_n).",
    )


class BoardStudyResponse(McpOutputModel):
    """Structured output for board study tools (`readiness`, `hazards`)."""

    ok: bool = True
    board: str | None = None
    study: str | None = None
    board_ref: str | None = None


class BoardContrastRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_board_contrast`."""

    before_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the baseline saved PCB revision.",
    )
    board_ref: str | None = Field(
        default=None,
        description="Cached board_ref (c_*) for the baseline PCB revision.",
    )
    board_token: str | None = Field(
        default=None,
        description="Synchronized vault board token for the baseline PCB revision.",
    )
    after_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the revised saved PCB revision.",
    )
    after_board_ref: str | None = Field(
        default=None,
        description="Cached board_ref (c_*) for the revised PCB revision.",
    )
    expected_whatif_ref: str | None = Field(
        default=None,
        description=(
            "Optional artifact ID or eprjphys://artifacts/<id> URI from a prior virtual preview "
            "on the baseline board."
        ),
    )
    expected_delta: ExpectedDeltaSpec | None = Field(
        default=None,
        description="Alternative explicit expected after-minus-before drop delta.",
    )
    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="FVM discretization grid spacing in mm.",
    )
    coupled: bool = Field(
        default=False,
        description="Run bidirectional 2.5D electro-thermal coupling on both revisions.",
    )
    ambient_temp_c: float | None = Field(
        default=None,
        description="Ambient temperature in Celsius (defaults to intent or 25 C).",
    )
    include_loop_gnd: bool = Field(
        default=False,
        description="Include joint Power + GND loop IR-drop comparison.",
    )
    include_return_path: bool = Field(
        default=True,
        description="Compare high-speed return-path crossings between revisions.",
    )
    include_impedance: bool = Field(
        default=True,
        description="Compare single-ended and differential impedance violations.",
    )
    max_rails: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of candidate power rails to compare (1..100).",
    )
    drop_regression_tol_mv: float = Field(
        default=1.0,
        ge=0.0,
        description="IR-drop increase threshold in mV above which a rail is flagged regressed.",
    )
    temp_regression_tol_c: float = Field(
        default=1.0,
        ge=0.0,
        description="Peak temperature rise threshold in Celsius for regression flagging.",
    )
    top_n: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum per-rail diff rows to include inline (1..200).",
    )
    out_markdown: str | None = Field(
        default=None,
        description="Optional Markdown file path (.md) to write a human-readable diff report.",
    )


class BoardContrastResponse(McpOutputModel):
    """Structured output for `eprjphys_board_contrast`."""

    ok: bool = True
    mode: str = "board_comparison"
    verdict: str | None = None
    regressed: bool | None = None


class BoardTopologyRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_topology`."""

    columns: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Named columns to project in order when querying a topology directory view.",
    )
    domain: TopologyDomainLiteral | None = Field(
        default=None,
        description="Filter graph pathways by functional domain ('all', 'data', 'power', 'clock').",
    )
    view: TopologyViewLiteral | None = Field(
        default=None,
        description="Directory table to page ('devices', 'rails', 'clocks', 'edges', 'paths').",
    )
    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous response's nextCursor.",
    )
    offset: int | None = Field(
        default=None,
        ge=0,
        description="0-based row offset when paging a topology directory view.",
    )
    from_ref: str | None = Field(
        default=None,
        description="Source component designator for multi-hop pathway queries.",
    )
    to_ref: str | None = Field(
        default=None,
        description="Destination component designator for multi-hop pathway queries.",
    )
    net_filter: str | None = Field(
        default=None,
        description="Substring or exact net filter for pathway extraction.",
    )
    max_hops: int = Field(
        default=6,
        ge=1,
        le=8,
        description="Maximum component hops for pathway walks (1..8).",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum items or rows to return per page (1..200).",
    )
    include_power_in_query: bool = Field(
        default=False,
        description="Allow multi-hop queries between components to traverse power rails.",
    )


class BoardTopologyResponse(McpOutputModel):
    """Structured output for `eprjphys_board_topology`."""

    ok: bool = True
    board_ref: str | None = None
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class BoardPinoutRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_pinout`."""

    columns: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Named columns to return in order for the selected pinout directory view.",
    )
    designators: list[str] | None = Field(
        default=None,
        description="Component designators to filter (e.g. ['U1', 'LDO1']).",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Net names to filter.",
    )
    net_class: PinoutNetClassLiteral | None = Field(
        default=None,
        description="Semantic net class filter.",
    )
    pages: list[str] | None = Field(
        default=None,
        description="Schematic sheet/page titles to filter.",
    )
    view: PinoutViewLiteral | None = Field(
        default=None,
        description="Directory table to read ('pages', 'parts', 'nets', 'pins').",
    )
    search: str | None = Field(
        default=None,
        min_length=1,
        description="Case-insensitive substring search filter.",
    )
    format: PinoutFormatLiteral = Field(
        default="compact_json",
        description="Inline table representation ('compact_json' or 'csv').",
    )
    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous response's nextCursor.",
    )
    offset: int | None = Field(
        default=None,
        ge=0,
        description="0-based row offset for pagination.",
    )
    limit: int = Field(
        default=16,
        ge=1,
        le=2000,
        description="Maximum rows to return in this page (1..2000).",
    )
    include_unconnected: bool = Field(
        default=True,
        description="Include unconnected / NC pins in pinout results.",
    )
    include_pcb_parity: bool = Field(
        default=True,
        description="Cross-check schematic pin nets against physical PCB pad nets.",
    )
    out_path: str | None = Field(
        default=None,
        description="Optional .json or .csv output file path to export the full project netlist.",
    )


class BoardPinoutResponse(McpOutputModel):
    """Structured output for `eprjphys_board_pinout`."""

    ok: bool = True
    board_ref: str | None = None
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class BoardNeighborhoodRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_neighborhood`."""

    response_detail: ProbeResponseDetail = Field(
        default="compact",
        description=(
            "Detail tier ('compact', 'standard', 'changes', or 'full'). 'changes' returns only "
            "deltas and requires moves or an after board."
        ),
    )
    after_board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Second saved PCB path to compare identical neighborhood probes against.",
    )
    after_board_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Second cached board_ref (c_*) for revision comparison.",
    )
    after_pcb_index: int | None = Field(
        default=None,
        ge=1,
        description="1-based PCB document index on after_board_path.",
    )
    view: NeighborhoodViewLiteral | None = Field(
        default=None,
        description=(
            "Use 'layout' for a PNG and coordinate key. Filter by layer, highlight nets, "
            "zoom to refs or bbox_mm. Directory view ('boards', 'catalog', 'pads', "
            "'nets', 'tiles', 'outline', 'space', "
            "'features'). Omit view for local refs, moves, or pairs measurements."
        ),
    )
    columns: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Named columns to return in order when querying a directory view.",
    )
    pad_names: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Exact REF.PIN rows in view='pads', plus all pads of any specified refs.",
    )
    nets: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Exact net names to filter directory rows.",
    )
    kinds: list[FeatureKindLiteral] | None = Field(
        default=None,
        min_length=1,
        max_length=6,
        description=(
            "Feature kinds to query inside bbox_mm "
            "('hull', 'keepout', 'pad', 'via', 'track', 'fill')."
        ),
    )
    layer: str | None = Field(
        default=None,
        min_length=1,
        description="Component face, pad layer, or feature layer filter.",
    )
    search: str | None = Field(
        default=None,
        min_length=1,
        description="Case-insensitive substring search in the selected directory view.",
    )
    bbox_mm: list[float] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="[xmin, ymin, xmax, ymax] window in mm (required closed window for features).",
    )
    tile_mm: float | None = Field(
        default=None,
        ge=0.01,
        le=1e5,
        description="Spatial tile pitch in mm for view='tiles'.",
    )
    include_feature_counts: bool | None = Field(
        default=None,
        description="With view='space' and bbox_mm, also return feature_counts for the window.",
    )
    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous response's nextCursor.",
    )
    offset: int | None = Field(
        default=None,
        ge=0,
        description="0-based directory row offset.",
    )
    page_size: int | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Directory rows per page (1..200).",
    )
    refs: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Component designators to inspect local part neighborhoods around.",
    )
    moves: list[NeighborhoodMoveSpec] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description=(
            "Virtual placement moves or target poses to preview or verify on frozen copper."
        ),
    )
    pairs: list[PadPairSpec] | None = Field(
        default=None,
        max_length=MAX_PAIRS,
        description="Fixed REF.PIN pad pairs to measure distance, obstacles, and routes between.",
    )
    radius_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=1000.0,
        description="Local obstacle search radius in mm around inspected parts.",
    )
    clearance_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Screening clearance threshold in mm.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Maximum rows per part/category, or alias for page_size in directory views.",
    )
    include_routes: bool | None = Field(
        default=None,
        description="Trace the saved copper connectivity graph for requested pad pairs.",
    )

    @field_validator("kinds")
    @classmethod
    def _validate_unique_kinds(
        cls,
        value: list[FeatureKindLiteral] | None,
    ) -> list[FeatureKindLiteral] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("kinds must not contain duplicate feature kinds.")
        return value


class BoardNeighborhoodResponse(McpOutputModel):
    """Structured output for `eprjphys_board_neighborhood`."""

    ok: bool = True
    board_name: str | None = None
    board_ref: str | None = None
    next_cursor: str | None = Field(default=None, alias="nextCursor")


__all__ = [
    "BoardContrastRequest",
    "BoardContrastResponse",
    "BoardHazardsRequest",
    "BoardNeighborhoodRequest",
    "BoardNeighborhoodResponse",
    "BoardPinoutRequest",
    "BoardPinoutResponse",
    "BoardReadinessRequest",
    "BoardSanityRequest",
    "BoardSanityResponse",
    "BoardStudyResponse",
    "BoardTopologyRequest",
    "BoardTopologyResponse",
    "ExpectedDeltaSpec",
    "FeatureKindLiteral",
    "NeighborhoodMoveSpec",
    "NeighborhoodViewLiteral",
    "PadPairSpec",
    "PinoutFormatLiteral",
    "PinoutNetClassLiteral",
    "PinoutViewLiteral",
    "ProbeResponseDetail",
    "TopologyDomainLiteral",
    "TopologyViewLiteral",
]
