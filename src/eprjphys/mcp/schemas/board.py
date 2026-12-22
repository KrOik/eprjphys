"""Pydantic v2 request and response schemas for the `board` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import ConfigDict, Field, StrictInt, field_validator, model_validator

from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    ResultDetailMixin,
    TargetRoutingMixin,
)
from eprjphys.solvers.pad_probes import MAX_PAIRS, MAX_PARTS

from .remedy_inputs import ExpectedDelta as ExpectedDeltaSpec
from .study_inputs import HazardOptions, ReadinessOptions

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


class BoardSanityRequest(BoardSourceMixin, TargetRoutingMixin):
    """Input schema for `eprjphys_board_validate`."""

    board_source_alternatives = ("target_client_id", "target_document_uuid", "list_stackup_presets")

    include_image: bool = Field(
        default=True,
        description="Attach the plugin PCB image and mm positions. False for text only.",
    )
    layer_count: StrictInt | None = Field(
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
    """Structured output for `eprjphys_board_validate`."""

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
    config: ReadinessOptions | None = Field(
        default=None,
        description="Readiness filters and layout checks.",
    )


class BoardHazardsRequest(BoardSourceMixin):
    """Input schema for `eprjphys_board_hazards`."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )
    config: HazardOptions | None = Field(
        default=None,
        description="Width threshold and confirmed internal links.",
    )


class BoardStudyResponse(McpOutputModel):
    """Structured output for board study tools (`readiness`, `hazards`)."""

    ok: bool = True
    board: str | None = None
    study: str | None = None
    board_ref: str | None = None


class BoardContrastRequest(ResultDetailMixin):
    """Input schema for `eprjphys_board_diff`."""

    before_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the baseline saved PCB revision.",
    )
    before_board_ref: str | None = Field(
        default=None,
        description="Cached c_* handle for the baseline PCB revision.",
    )
    before_board_token: str | None = Field(
        default=None,
        description="Synchronized vault board token for the baseline PCB revision.",
    )
    after_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the revised saved PCB revision.",
    )
    after_board_ref: str | None = Field(
        default=None,
        description="Cached c_* handle for the revised PCB revision.",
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
        description="Alternative explicit expected after-minus-before drop delta in mV.",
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
    max_rails: StrictInt = Field(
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
    limit: StrictInt = Field(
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
    """Structured output for `eprjphys_board_diff`."""

    ok: bool = True
    mode: str = "board_comparison"
    verdict: str | None = None
    regressed: bool | None = None


class BoardTopologyRequest(IndexedBoardSourceMixin):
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
    offset: StrictInt | None = Field(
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
    max_hops: StrictInt = Field(
        default=6,
        ge=1,
        le=8,
        description="Maximum component hops for pathway walks (1..8).",
    )
    limit: StrictInt = Field(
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


class BoardPinoutRequest(IndexedBoardSourceMixin):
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
    offset: StrictInt | None = Field(
        default=None,
        ge=0,
        description="0-based row offset for pagination.",
    )
    limit: StrictInt = Field(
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


# The flat wire format also supports inferred views. Explicit views restrict
# optional fields without requiring a discriminator on older local probes.
_PAGE = {"columns", "cursor", "offset", "limit"}
_FILTERS = {"refs", "nets", "layer", "bbox_mm"}
_DIRECTORY = _PAGE | _FILTERS | {"search"}
_LOCAL = {
    "moves",
    "pairs",
    "radius_mm",
    "clearance_mm",
    "include_routes",
    "after_board_path",
    "after_board_ref",
    "after_pcb_index",
}
_VIEW_FIELDS = {
    "layout": _FILTERS,
    "boards": _PAGE | {"search"},
    "catalog": _DIRECTORY,
    "pads": _DIRECTORY | {"pad_names"},
    "nets": _DIRECTORY,
    "tiles": _DIRECTORY | {"tile_mm"},
    "outline": _PAGE,
    "space": _PAGE | {"bbox_mm", "layer", "include_feature_counts"},
    "features": _DIRECTORY | {"kinds"},
}
_INDEX_FIELDS = set().union(*_VIEW_FIELDS.values()) - {"refs", "limit"}


def _inspect_schema(schema: dict[str, Any]) -> None:
    """Publish view restrictions without duplicating the nested probe definitions."""
    fields = _INDEX_FIELDS | {"refs", "limit"}
    variants: list[dict[str, Any]] = []
    window = {"required": ["bbox_mm"], "properties": {"bbox_mm": {"type": "array"}}}
    for view, allowed in _VIEW_FIELDS.items():
        props: dict[str, Any] = {name: {"type": "null"} for name in sorted(fields - allowed)}
        props["view"] = {"const": view}
        variant: dict[str, Any] = {"properties": props}
        if view == "features":
            variant["required"] = ["bbox_mm"]
            props["bbox_mm"] = {"type": "array"}
        if view not in ("boards", "layout", "space"):
            # Legacy directory queries may explicitly disable this option.
            props["include_feature_counts"] = {"enum": [False, None]}
        variants.append(variant)
    no_filters = {"properties": {name: {"type": "null"} for name in sorted(_INDEX_FIELDS)}}
    schema["dependentSchemas"] = {
        "pairs": {"if": {"properties": {"pairs": {"type": "array"}}}, "then": no_filters},
        "moves": {"if": {"properties": {"moves": {"type": "array"}}}, "then": no_filters},
        "view": {
            "if": {"properties": {"view": {"type": "string"}}},
            "then": {
                "properties": {name: {"type": "null"} for name in sorted(_LOCAL)},
                "anyOf": variants,
            },
        },
        "include_feature_counts": {
            "if": {"properties": {"include_feature_counts": {"const": True}}},
            "then": window,
        },
        "kinds": {
            "if": {"properties": {"kinds": {"type": "array"}}},
            "then": window,
        },
    }


class BoardNeighborhoodRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_board_inspect`."""

    model_config = ConfigDict(json_schema_extra=_inspect_schema)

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
    after_pcb_index: StrictInt | None = Field(
        default=None,
        ge=1,
        description="1-based PCB document index on after_board_path.",
    )
    view: NeighborhoodViewLiteral | None = Field(
        default=None,
        description=(
            "Omit view and directory filters for local refs, pairs or moves. Use layout "
            "for a PNG crop. Browse boards (documents), catalog (parts), pads (REF.PIN), "
            "nets, tiles (density), outline or space (free area). features needs bbox_mm. "
            "Default listing is catalog or boards for an unselected multi-board project."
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
        description="Exact net names for directory filters or layout highlights.",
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
    offset: StrictInt | None = Field(
        default=None,
        ge=0,
        description="0-based directory row offset.",
    )
    refs: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description='Local parts, layout crop or directory filter, e.g. ["U1"].',
    )
    moves: list[NeighborhoodMoveSpec] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description=("Local only. Omit view to preview moves or verify poses on frozen copper."),
    )
    pairs: list[PadPairSpec] | None = Field(
        default=None,
        max_length=MAX_PAIRS,
        description="Local only. Omit view to measure REF.PIN distances, obstacles and routes.",
    )
    radius_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=1000.0,
        description="Local only. Obstacle search radius in mm.",
    )
    clearance_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Local only. Screening clearance threshold in mm.",
    )
    limit: StrictInt | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Rows per directory page (default 16) or per local part/category (default 8).",
    )
    include_routes: bool | None = Field(
        default=None,
        description="Local only. Trace saved copper connectivity for pairs.",
    )

    @model_validator(mode="after")
    def validate_view(self):
        given = {key for key in self.model_fields_set if getattr(self, key) is not None}
        filters = given & _INDEX_FIELDS
        local = given & _LOCAL
        if local and (self.view or filters):
            conflict = ", ".join(sorted(filters | ({"view"} if self.view else set())))
            raise ValueError(
                f"Local options {sorted(local)} require omitting view and directory filters. "
                f"Remove {conflict} for local measurements."
            )
        if local and not (self.refs or self.moves or self.pairs):
            raise ValueError("Local measurements need refs, pairs or moves.")
        if self.view is None and not filters:
            return self
        view = self.view
        if view is None:
            if self.pad_names is not None:
                view = "pads"
            elif self.kinds is not None:
                view = "features"
            elif self.include_feature_counts:
                view = "space"
            else:
                view = "catalog"
        unsupported = (given & (_INDEX_FIELDS | {"refs", "limit"})) - _VIEW_FIELDS[view]
        if self.include_feature_counts is False and view not in ("boards", "layout"):
            unsupported.discard("include_feature_counts")
        if unsupported:
            raise ValueError(f"Remove {sorted(unsupported)} for view={view}.")
        if (view == "features" or self.include_feature_counts) and self.bbox_mm is None:
            raise ValueError(f"view={view} needs bbox_mm [xmin, ymin, xmax, ymax] in mm.")
        return self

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
    """Structured output for `eprjphys_board_inspect`."""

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
