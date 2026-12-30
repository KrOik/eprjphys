"""Route planning parameters shared by preview and live writers."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, model_validator

from eprjphys.mcp.schemas.common import McpRequestModel, path_extra

Name = Annotated[str, Field(min_length=1)]
Keepout = tuple[StrictFloat, StrictFloat, Annotated[StrictFloat, Field(ge=0)]]
AnchorKeepout = tuple[StrictFloat, StrictFloat, Annotated[StrictFloat, Field(gt=0)]]
MeanderMode = Literal["intra_pair_bump", "coupled_meander", "single_net"]
CoupledTopology = Literal["auto", "single_sided", "bidirectional"]
CornerStyle = Literal["arc", "45deg"]
AnchorKind = Literal["portal", "junction", "via_pair"]
SpanRole = Literal["trunk", "branch", "fanout"]
AnchorMatchScope = Literal["path_cumulative", "per_span"]


class RouteOptions(McpRequestModel):
    model_config = ConfigDict(allow_inf_nan=False)

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Expected JLC project UUID.",
    )
    pair: str | None = Field(
        default=None,
        min_length=1,
        description="Diff pair name or prefix.",
    )
    nets: list[Name] | None = Field(
        default=None,
        description="Target net names.",
    )
    style: CornerStyle | None = Field(
        default=None,
        description="Corner style.",
    )
    spacing_ratio: StrictFloat = Field(
        default=3.5,
        gt=0.0,
        description="Leg pitch / trace width ratio.",
    )
    min_amplitude_mm: StrictFloat = Field(
        default=0.127,
        gt=0.0,
        description="Min amplitude (mm).",
    )
    acceptable_tolerance_mm: StrictFloat = Field(
        default=0.254,
        ge=0.0,
        description="Allowed length mismatch (mm).",
    )
    relocate_gnd_vias: StrictBool = Field(
        default=True,
        description="Move blocking stitching GND vias.",
    )
    allow_via_between_pads: StrictBool = Field(
        default=True,
        description="Allow DRC-safe vias between pads.",
    )
    avoid_nodes_mm: list[Keepout] | None = Field(
        default=None,
        description="Keepouts [x, y, r] (mm).",
    )
    waive_esd_unrouted: StrictBool = Field(
        default=True,
        description="Waive flow-through ESD unrouted warnings.",
    )
    include_esd_crystal_fixes: StrictBool = Field(
        default=False,
        description="Prepend ESD split and crystal keepout fixes.",
    )


class MeanderOptions(RouteOptions):
    mode: MeanderMode | None = Field(
        default=None,
        description="Meander mode.",
    )
    coupled_topology: CoupledTopology | None = Field(
        default=None,
        description="Coupled serpentine topology.",
    )
    preferred_side: Literal[1, -1] | None = Field(
        default=None,
        description="Protrusion side (+1 or -1).",
    )
    spacing_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Meander pitch override (mm).",
    )
    max_amplitude_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Max amplitude (mm).",
    )
    preferred_amplitude_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Preferred amplitude (mm).",
    )
    arc_angle_deg: StrictFloat | None = Field(
        default=None,
        gt=0.001,
        lt=360.0,
        description="Arc angle (deg).",
    )
    arc_segments: StrictInt | None = Field(
        default=None,
        ge=2,
        le=64,
        description="Segments per arc.",
    )
    target_skew_ps: StrictFloat | None = Field(
        default=None,
        ge=0.0,
        description="Target skew (ps).",
    )
    target_delta_mm: StrictFloat | None = Field(
        default=None,
        ge=0.0,
        description="Added length (mm).",
    )
    preferred_region_mm: list[StrictFloat] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Preferred [xmin, ymin, xmax, ymax] (mm).",
    )
    max_edits_per_net: StrictInt = Field(
        default=1,
        ge=1,
        description="Max meanders per net.",
    )

    @model_validator(mode="after")
    def check_amplitudes(self):
        low, high = self.min_amplitude_mm, self.max_amplitude_mm
        if high is not None and high < low:
            raise ValueError("max_amplitude_mm must be at least min_amplitude_mm.")
        preferred = self.preferred_amplitude_mm
        if preferred is not None and (preferred < low or (high is not None and preferred > high)):
            raise ValueError("preferred_amplitude_mm must be within the amplitude limits.")
        return self


class AnchorNodeModel(McpRequestModel):
    """Waypoint / portal / via-pair anchor node specification in millimeters."""

    model_config = ConfigDict(allow_inf_nan=False)

    node_id: str = Field(..., min_length=1, description="Anchor ID.")
    x_mm: StrictFloat = Field(description="X (mm).")
    y_mm: StrictFloat = Field(description="Y (mm).")
    layer: str = Field(..., min_length=1, description="Copper layer.")
    kind: AnchorKind | None = Field(None, description="Anchor kind.")
    heading_deg: StrictFloat | None = Field(
        None, description="Heading (deg)."
    )
    via_to_layer: str | None = Field(
        default=None, min_length=1, description="Target layer for via_pair."
    )


class SpanConstraintModel(McpRequestModel):
    """Impedance, geometry, and tuning constraints for an anchor-to-anchor span."""

    model_config = ConfigDict(allow_inf_nan=False)

    target_impedance_ohm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Target Z (ohm)."
    )
    width_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Fixed width (mm)."
    )
    gap_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Fixed P/N gap (mm)."
    )
    coplanar_gap_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="CPWG ground gap (mm)."
    )
    clearance_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Min clearance (mm)."
    )
    corner_style: CornerStyle | None = Field(None, description="Corner style.")
    tune_allowed: StrictBool | None = Field(None, description="Allow meanders.")
    lock: StrictBool | None = Field(None, description="Lock routed copper.")
    profile: str | None = Field(default=None, min_length=1, description="Profile ID.")


class SpanSpecModel(McpRequestModel):
    """Declarative trunk/branch/fanout span connecting two endpoints or anchors."""

    span_id: str = Field(..., min_length=1, description="Span ID.")
    role: SpanRole | None = Field(None, description="Span role.")
    start_endpoint: str = Field(
        min_length=1,
        description="Start anchor, REF, or REF.P,REF.N.",
    )
    end_endpoint: str = Field(
        min_length=1, description="End anchor, REF, or REF.P,REF.N."
    )
    via_anchors: list[Name] | None = Field(None, description="Ordered waypoint IDs.")
    pair: str | None = Field(
        default=None, min_length=1, description="Diff pair name/prefix."
    )
    nets: list[Name] | None = Field(None, description="Span nets.")
    constraints: SpanConstraintModel | None = Field(
        None, description="Span constraints."
    )


class AnchorOptions(RouteOptions):
    avoid_nodes_mm: list[AnchorKeepout] | None = Field(
        default=None, description="Keepouts [x, y, r>0] (mm)."
    )
    search_budget: StrictInt = Field(
        default=8,
        ge=1,
        le=24,
        description="Max candidate plans.",
    )
    impedance_tolerance_pct: StrictFloat = Field(
        default=10.0,
        gt=0,
        lt=100,
        description="Zdiff tolerance (%).",
    )
    anchors: list[AnchorNodeModel] | None = Field(
        default=None,
        description="Route anchors.",
    )
    spans: list[SpanSpecModel] | None = Field(
        default=None,
        description="Constrained route spans.",
    )
    match_scope: AnchorMatchScope | None = Field(
        None, description="Length match scope."
    )
    dsn_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="Source DSN path.",
        json_schema_extra=path_extra(),
    )
    dsn_output_path: str | None = Field(
        default=None,
        min_length=1,
        description="Compiled DSN output path.",
        json_schema_extra=path_extra(),
    )
    ses_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="SES import/output path.",
        json_schema_extra=path_extra(),
    )
    run_freerouting: StrictBool = Field(
        default=False,
        description="Run headless Freerouting.",
    )
