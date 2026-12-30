"""Pydantic v2 request and response schemas for the `board` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Annotated, Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from eprjphys.core.topology import DEFAULT_DECAP_PROXIMITY_MM
from eprjphys.mcp.schemas.common import (
    PATH_KIND_ARTIFACT_OR_PATH,
    PATH_KIND_ARTIFACT_OR_PATH_LIST,
    BoardSourceMixin,
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    ResultDetailMixin,
    TargetRoutingMixin,
    path_extra,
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
    "labels",
]
FeatureKindLiteral = Literal["hull", "keepout", "pad", "via", "track", "fill"]
ProbeResponseDetail = Literal["compact", "standard", "changes", "full"]


class PadPairSpec(McpRequestModel):
    """Fixed `REF.PIN` endpoint pair for saved-board geometry or DC resistance probes."""

    from_pad: str = Field(min_length=1, description="Start pad REF.PIN.")
    to_pad: str = Field(min_length=1, description="End pad REF.PIN.")


class NeighborhoodMoveSpec(McpRequestModel):
    """Virtual trial placement move or target pose check on frozen saved copper."""

    refdes: str = Field(min_length=1, description="Component refdes (e.g. 'U1').")
    about: str | None = Field(
        default=None,
        min_length=1,
        description="Pivot refdes for CCW rotation.",
    )
    pose_mm: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Target [x_mm, y_mm, ccw_deg] (+Y up).",
    )
    pose_mil: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Target [x_mil, y_mil, ccw_deg] (+Y up).",
    )
    dx_mm: float | None = Field(
        default=None,
        ge=-1e5,
        le=1e5,
        description="Relative X shift (mm).",
    )
    dy_mm: float | None = Field(
        default=None,
        ge=-1e5,
        le=1e5,
        description="Relative Y shift (mm).",
    )
    rotate_deg: float | None = Field(
        default=None,
        ge=-360.0,
        le=360.0,
        description="Relative CCW rotation (deg).",
    )


class BoardSanityRequest(BoardSourceMixin, TargetRoutingMixin):
    """Input schema for `eprjphys_board_validate`."""

    board_source_alternatives = ("target_client_id", "target_document_uuid", "list_stackup_presets")

    include_image: bool = Field(
        default=True,
        description="Attach labeled PCB image (false for text only).",
    )
    layer_count: StrictInt | None = Field(
        default=None,
        ge=1,
        description="Copper layer count filter for presets.",
    )
    list_stackup_presets: bool = Field(
        default=False,
        description="List JLCPCB stackup presets without a board.",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="JLCPCB stackup preset ID.",
    )
    with_cli: bool = Field(
        default=False,
        description="Run lceda-pro CLI check on .epcb2.",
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
        json_schema_extra=path_extra(),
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
        json_schema_extra=path_extra(),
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
        description="Baseline PCB path.",
        json_schema_extra=path_extra(),
    )
    before_board_ref: str | None = Field(
        default=None,
        description="Baseline c_* handle.",
    )
    before_board_token: str | None = Field(
        default=None,
        description="Baseline workspace token.",
    )
    after_board_path: str | None = Field(
        default=None,
        description="Revised PCB path.",
        json_schema_extra=path_extra(),
    )
    after_board_ref: str | None = Field(
        default=None,
        description="Revised c_* handle.",
    )
    expected_whatif_ref: str | None = Field(
        default=None,
        description="Prior preview artifact ID or URI.",
    )
    expected_delta: ExpectedDeltaSpec | None = Field(
        default=None,
        description="Expected after-before drop delta (mV).",
    )
    intent_path: str | None = Field(
        default=None,
        description="Path to power-intent.yaml.",
        json_schema_extra=path_extra(),
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="FVM grid pitch (mm).",
    )
    coupled: bool = Field(
        default=False,
        description="Run coupled electro-thermal solve.",
    )
    ambient_temp_c: float | None = Field(
        default=None,
        description="Ambient temp (C).",
    )
    include_loop_gnd: bool = Field(
        default=False,
        description="Include Power+GND loop drop.",
    )
    include_return_path: bool = Field(
        default=True,
        description="Compare return-path crossings.",
    )
    include_impedance: bool = Field(
        default=True,
        description="Compare SE/diff impedance.",
    )
    max_rails: StrictInt = Field(
        default=20,
        ge=1,
        le=100,
        description="Max rails to compare.",
    )
    drop_regression_tol_mv: float = Field(
        default=1.0,
        ge=0.0,
        description="Drop regression tolerance (mV).",
    )
    temp_regression_tol_c: float = Field(
        default=1.0,
        ge=0.0,
        description="Temp rise regression tolerance (C).",
    )
    limit: StrictInt = Field(
        default=20,
        ge=1,
        le=200,
        description="Max inline rail rows.",
    )
    out_markdown: str | None = Field(
        default=None,
        description="New .md path for diff report.",
        json_schema_extra=path_extra(),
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
        description="Projected directory columns.",
    )
    domain: TopologyDomainLiteral | None = Field(
        default=None,
        description="Domain filter ('all', 'data', 'power', 'clock').",
    )
    view: TopologyViewLiteral | None = Field(
        default=None,
        description="Table view ('devices', 'rails', 'clocks', 'edges', 'paths').",
    )
    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    offset: StrictInt | None = Field(
        default=None,
        ge=0,
        description="0-based row offset.",
    )
    from_ref: str | None = Field(
        default=None,
        description="Start refdes for path walk.",
    )
    to_ref: str | None = Field(
        default=None,
        description="Target refdes for path walk.",
    )
    net_filter: str | None = Field(
        default=None,
        description="Net filter for path walk.",
    )
    max_hops: StrictInt = Field(
        default=6,
        ge=1,
        le=8,
        description="Max hops.",
    )
    limit: StrictInt = Field(
        default=20,
        ge=1,
        le=200,
        description="Max rows per page.",
    )
    include_power_in_query: bool = Field(
        default=False,
        description="Allow path walk across power rails.",
    )
    decap_proximity_mm: float = Field(
        default=DEFAULT_DECAP_PROXIMITY_MM,
        strict=True,
        ge=0.5,
        le=100,
        description="Local decoupling radius, mm between component centers.",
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
        description="Projected directory columns.",
    )
    designators: list[str] | None = Field(
        default=None,
        description="Refdes filter.",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Net filter.",
    )
    net_class: PinoutNetClassLiteral | None = Field(
        default=None,
        description="Net class filter.",
    )
    pages: list[str] | None = Field(
        default=None,
        description="Schematic page filter.",
    )
    view: PinoutViewLiteral | None = Field(
        default=None,
        description="Table view ('pages', 'parts', 'nets', 'pins').",
    )
    search: str | None = Field(
        default=None,
        min_length=1,
        description="Case-insensitive substring filter.",
    )
    format: PinoutFormatLiteral = Field(
        default="compact_json",
        description="Inline format.",
    )
    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    offset: StrictInt | None = Field(
        default=None,
        ge=0,
        description="0-based row offset.",
    )
    limit: StrictInt = Field(
        default=16,
        ge=1,
        le=2000,
        description="Max rows per page.",
    )
    include_unconnected: bool = Field(
        default=True,
        description="Include unconnected/NC pins.",
    )
    include_pcb_parity: bool = Field(
        default=True,
        description="Check schematic vs PCB pad net parity.",
    )
    out_path: str | None = Field(
        default=None,
        description="New .json or .csv export path.",
        json_schema_extra=path_extra(),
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
    "labels": _PAGE | {"search", "layer", "bbox_mm"},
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
        description="Detail tier ('changes' needs moves or after board).",
    )
    after_board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Second PCB path for comparison.",
        json_schema_extra=path_extra(),
    )
    after_board_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Second c_* handle for comparison.",
    )
    after_pcb_index: StrictInt | None = Field(
        default=None,
        ge=1,
        description="1-based PCB index on after_board_path.",
    )
    view: NeighborhoodViewLiteral | None = Field(
        default=None,
        description=(
            "Omit for local refs/pairs/moves. layout=PNG; boards/catalog/pads/nets/"
            "tiles/outline/space/features (features needs bbox_mm). labels=free silkscreen text."
        ),
    )
    columns: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Projected directory columns.",
    )
    pad_names: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Exact REF.PIN rows in view='pads'.",
    )
    nets: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Net filter or layout highlight.",
    )
    kinds: list[FeatureKindLiteral] | None = Field(
        default=None,
        min_length=1,
        max_length=6,
        description="Feature kinds inside bbox_mm.",
    )
    layer: str | None = Field(
        default=None,
        min_length=1,
        description="Layer or face filter.",
    )
    search: str | None = Field(
        default=None,
        min_length=1,
        description="Case-insensitive substring filter.",
    )
    bbox_mm: list[float] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Window [xmin, ymin, xmax, ymax] (mm).",
    )
    tile_mm: float | None = Field(
        default=None,
        ge=0.01,
        le=1e5,
        description="Tile pitch (mm) for view='tiles'.",
    )
    include_feature_counts: bool | None = Field(
        default=None,
        description="Return feature_counts for bbox_mm.",
    )
    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    offset: StrictInt | None = Field(
        default=None,
        ge=0,
        description="0-based row offset.",
    )
    refs: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Component refdes list.",
    )
    moves: list[NeighborhoodMoveSpec] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Local virtual moves/poses (omit view).",
    )
    pairs: list[PadPairSpec] | None = Field(
        default=None,
        max_length=MAX_PAIRS,
        description="Local REF.PIN pairs (omit view).",
    )
    radius_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=1000.0,
        description="Local obstacle radius (mm).",
    )
    clearance_mm: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Local clearance threshold (mm).",
    )
    limit: StrictInt | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Max rows per page or category.",
    )
    include_routes: bool | None = Field(
        default=None,
        description="Trace copper paths for local pairs.",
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


NonEmptyToken = Annotated[str, Field(min_length=1)]


class BoardAmpacityRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_board_ampacity`."""

    sheet: str | None = Field(
        default=None,
        min_length=1,
        description="Adjacent schematic basename for part ratings.",
    )
    ratings: dict[str, PositiveFloat] | None = Field(
        default=None,
        description="Source current ratings in A by refdes.",
    )
    loads: dict[str, PositiveFloat] | None = Field(
        default=None,
        description="Load currents in A by refdes.",
    )
    paths: list[tuple[NonEmptyToken, NonEmptyToken, PositiveFloat]] | None = Field(
        default=None,
        description="Explicit [from_pad, to_pad, amps] paths.",
    )
    rise_c: PositiveFloat = Field(
        default=10.0,
        description="Allowed temperature rise in C.",
    )
    copper_um: PositiveFloat | None = Field(
        default=None,
        description="Global copper thickness in um.",
    )
    layer_um: dict[str, PositiveFloat] | None = Field(
        default=None,
        description="Copper thickness in um by layer.",
    )
    plating_um: PositiveFloat | None = Field(
        default=None,
        description="Via wall thickness in um.",
    )
    local_heating: StrictBool = Field(
        default=False,
        description="Add two-mesh DC copper heating check.",
    )
    strict: StrictBool = Field(
        default=False,
        description="Set non-zero exit_code on fail or unknown.",
    )


class BoardAmpacityResponse(McpOutputModel):
    """Structured output for `eprjphys_board_ampacity`."""

    ok: bool = True
    schema_id: str | None = Field(default=None, alias="schema")
    status: str | None = None
    passed: bool | None = None
    exit_code: int = 0
    board_sha256: str | None = None
    board_ref: str | None = None


class BoardLayoutCopyRequest(McpRequestModel):
    board_path: str = Field(
        min_length=1,
        description="Saved single-board .epro2.",
        json_schema_extra=path_extra(),
    )
    plan_path: str = Field(
        min_length=1,
        description="JSON plan with source_sha256 or a complete board patterns candidate.",
        json_schema_extra=path_extra(),
    )
    output_path: str = Field(
        min_length=1,
        description="New .epro2 in an allowed output root.",
        json_schema_extra=path_extra(),
    )


class BoardLayoutCopyResponse(McpOutputModel):
    ok: bool
    output: str
    output_sha256: str
    verified: bool = Field(description="Format and readback only. Check local_review separately.")


class BoardPatternsRequest(IndexedBoardSourceMixin):
    before_board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Earlier single board. Requires recipe_path.",
        json_schema_extra=path_extra(),
    )
    recipe_path: str | None = Field(
        default=None,
        min_length=1,
        description="JSON recipe. Omit to find patterns.",
        json_schema_extra=path_extra(),
    )
    limit: StrictInt = Field(default=30, ge=1, le=200, description="Discovery rows.")


class BoardRouteStyleRequest(IndexedBoardSourceMixin):
    """Read-only style screening and optional same-circuit comparison."""

    limit: StrictInt = Field(default=50, ge=0, le=1000, description="Finding rows. 0 for totals.")
    fragment_mm: float = Field(default=0.5, gt=0, strict=True, description="Shorter LINEs, mm.")
    diagonal_mm: float = Field(default=3.0, gt=0, strict=True, description="Long 45° LINEs, mm.")
    before_board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Earlier saved board, same circuit. Adds DFM.",
        json_schema_extra=path_extra(),
    )
    before_pcb_index: int | None = Field(default=None, ge=1, description="Earlier PCB, 1-based.")


class BoardPlacementOptionsRequest(IndexedBoardSourceMixin):
    """Compare poses of a two-pad footprint with fixed copper."""

    ref: str = Field(min_length=1, description="Two-pad component refdes.")
    pairs: list[PadPairSpec] | None = Field(
        default=None, min_length=1, max_length=2, description="Same-net links from this part."
    )
    center_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Trial anchor [x,y] mm, Y up."
    )
    gap_mm: float = Field(default=0.0, ge=0, le=100, strict=True, description="Hull gap, mm.")


class BoardLayoutToolResponse(McpOutputModel):
    """Read-only geometry observations. Success does not imply board acceptance."""

    ok: bool
    board_ref: str
    board_revision: str
    schema_id: str = Field(alias="schema")


class BoardLayoutAuditRequest(BoardAmpacityRequest):
    """Input schema for `eprjphys_board_layout_audit`."""

    drc_counts: list[Annotated[StrictInt, Field(ge=0)]] | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description="Native error totals, oldest first. Same repair target and rules. Advice only.",
    )

    baseline: str | None = Field(
        default=None,
        min_length=1,
        description="Baseline layout-audit JSON path or a_* ID.",
        json_schema_extra=path_extra(PATH_KIND_ARTIFACT_OR_PATH),
    )
    candidates: list[NonEmptyToken] | None = Field(
        default=None,
        max_length=32,
        description="Comparable layout-audit JSON paths or a_* IDs.",
        json_schema_extra=path_extra(PATH_KIND_ARTIFACT_OR_PATH_LIST),
    )
    functional_loops: list[NonEmptyToken] | None = Field(
        default=None,
        description="Closed loops as 'A.1,B.1,B.2,A.2'.",
    )
    balanced_vias: StrictBool = Field(
        default=False,
        description="Require equal physical vias on paired paths.",
    )
    pair_max_vias: NonNegativeInt | None = Field(
        default=None,
        description="Max physical vias per main path.",
    )
    pair_max_skew_mm: NonNegativeFloat | None = Field(
        default=None,
        description="Max paired main-path skew in mm.",
    )
    search_clearance_mm: PositiveFloat | None = Field(
        default=None,
        description="Exploration clearance in mm.",
    )
    keep_clear: list[tuple[NonEmptyToken, NonEmptyToken]] | None = Field(
        default=None,
        description="Keep-clear [ref_a, ref_b] corridors.",
    )
    isolate: list[tuple[NonEmptyToken, NonEmptyToken, PositiveFloat]] | None = Field(
        default=None,
        description="Isolation [net_a, net_b, min_mm] rules.",
    )
    isolation_mm: PositiveFloat | None = Field(
        default=None,
        description="Default shield/domain isolation in mm.",
    )
    loop_max_stretch: PositiveFloat | None = Field(
        default=None,
        description="Max loop copper-to-direct stretch ratio.",
    )
    loop_max_length_mm: PositiveFloat | None = Field(
        default=None,
        description="Max functional loop length in mm.",
    )
    loop_max_area_mm2: PositiveFloat | None = Field(
        default=None,
        description="Max functional loop area in mm^2.",
    )
    sensitive: list[NonEmptyToken] | None = Field(
        default=None,
        description="Explicit sensitive net names.",
    )
    emitters: list[NonEmptyToken] | None = Field(
        default=None,
        description="Explicit aggressor refdes.",
    )
    signal_pairs: list[tuple[NonEmptyToken, NonEmptyToken]] | None = Field(
        default=None,
        description="Differential [pos_net, neg_net] pairs.",
    )
    trunks: list[tuple[NonEmptyToken, NonEmptyToken]] | None = Field(
        default=None,
        description="Main trunk [from_pad, to_pad] endpoints.",
    )
    return_paths: list[tuple[NonEmptyToken, NonEmptyToken]] | None = Field(
        default=None,
        description="Return [signal_net, return_net] pairs.",
    )
    pair_gap_mm: PositiveFloat | None = Field(
        default=None,
        description="Target pair edge gap in mm.",
    )
    unpaired_mm: PositiveFloat | None = Field(
        default=None,
        description="Max continuous unpaired length in mm.",
    )
    stub_mm: PositiveFloat | None = Field(
        default=None,
        description="Max branch stub length in mm.",
    )
    return_gap_mm: PositiveFloat | None = Field(
        default=None,
        description="Max drive-to-return gap in mm.",
    )
    decap_escape_max_mm: PositiveFloat | None = Field(
        default=None,
        description="Max decap pad-edge-to-via escape in mm.",
    )
    fab_gap_mm: NonNegativeFloat = Field(
        default=0.0,
        description="Required Fab outline clearance in mm.",
    )
    courtyard_gap_mm: NonNegativeFloat = Field(
        default=0.0,
        description="Required Courtyard clearance in mm.",
    )
    gate: StrictBool = Field(
        default=False,
        description="Run handoff gate (fills, native/strict DRC, evidence).",
    )
    resolutions_path: str | None = Field(
        default=None,
        min_length=1,
        description="Review manifest JSON path (requires gate=true).",
        json_schema_extra=path_extra(),
    )

    @model_validator(mode="after")
    def _validate_layout_audit(self):
        if self.resolutions_path and not self.gate:
            raise ValueError("resolutions_path requires gate=true.")
        if (1 if self.baseline else 0) + len(self.candidates or ()) > 32:
            raise ValueError("Provide at most 32 combined baseline and candidates.")
        return self


class BoardLayoutAuditResponse(McpOutputModel):
    """Structured output for `eprjphys_board_layout_audit`."""

    ok: bool = True
    schema_id: str | None = Field(default=None, alias="schema")
    status: str | None = None
    passed: bool | None = None
    exit_code: int = 0
    board_sha256: str | None = None
    board_ref: str | None = None


__all__ = [
    "BoardAmpacityRequest",
    "BoardAmpacityResponse",
    "BoardContrastRequest",
    "BoardContrastResponse",
    "BoardHazardsRequest",
    "BoardLayoutAuditRequest",
    "BoardLayoutAuditResponse",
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
