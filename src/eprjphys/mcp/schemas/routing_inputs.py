"""Route planning parameters shared by preview and live writers."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, model_validator

from eprjphys.mcp.schemas.common import McpRequestModel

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
        description="Expected live JLC EDA project UUID.",
    )
    pair: str | None = Field(
        default=None,
        min_length=1,
        description="Differential pair name or prefix (e.g. 'USB_D').",
    )
    nets: list[Name] | None = Field(
        default=None,
        description="Explicit net names to length-match.",
    )
    style: CornerStyle | None = Field(
        default=None,
        description="Route corner geometry.",
    )
    spacing_ratio: StrictFloat = Field(
        default=3.5,
        gt=0.0,
        description="Leg pitch as a multiple of trace width.",
    )
    min_amplitude_mm: StrictFloat = Field(
        default=0.127,
        gt=0.0,
        description="Minimum meander amplitude in mm.",
    )
    acceptable_tolerance_mm: StrictFloat = Field(
        default=0.254,
        ge=0.0,
        description="Allowed residual mismatch in mm.",
    )
    relocate_gnd_vias: StrictBool = Field(
        default=True,
        description="Allow moving obstructing stitching GND vias safely.",
    )
    allow_via_between_pads: StrictBool = Field(
        default=True,
        description="Allow stitching vias between pads when DRC permits.",
    )
    avoid_nodes_mm: list[Keepout] | None = Field(
        default=None,
        description="Circular keepouts [x, y, radius] in mm.",
    )
    waive_esd_unrouted: StrictBool = Field(
        default=True,
        description="Waive unrouted flow-through ESD pad warnings.",
    )
    include_esd_crystal_fixes: StrictBool = Field(
        default=False,
        description="Prepend flow-through ESD split and crystal dual-layer keepout fixes.",
    )


class MeanderOptions(RouteOptions):
    mode: MeanderMode | None = Field(
        default=None,
        description="Meander topology.",
    )
    coupled_topology: CoupledTopology | None = Field(
        default=None,
        description=(
            "Coupled differential serpentine topology ('auto', 'single_sided', or 'bidirectional')."
        ),
    )
    preferred_side: Literal[1, -1] | None = Field(
        default=None,
        description=(
            "Preferred lateral protrusion side (+1 or -1) for single-sided or initial coupled wave."
        ),
    )
    spacing_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Override meander pitch in mm.",
    )
    max_amplitude_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Maximum meander amplitude in mm.",
    )
    preferred_amplitude_mm: StrictFloat | None = Field(
        default=None,
        gt=0.0,
        description="Preferred meander amplitude in mm.",
    )
    arc_angle_deg: StrictFloat | None = Field(
        default=None,
        gt=0.001,
        lt=360.0,
        description="Arc turn angle in degrees.",
    )
    arc_segments: StrictInt | None = Field(
        default=None,
        ge=2,
        le=64,
        description="Line segments per arc.",
    )
    target_skew_ps: StrictFloat | None = Field(
        default=None,
        ge=0.0,
        description="Target intra-pair skew in ps.",
    )
    target_delta_mm: StrictFloat | None = Field(
        default=None,
        ge=0.0,
        description="Length to add in mm.",
    )
    preferred_region_mm: list[StrictFloat] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Preferred `[xmin, ymin, xmax, ymax]` bounding box in millimeters.",
    )
    max_edits_per_net: StrictInt = Field(
        default=1,
        ge=1,
        description="Maximum meanders per net.",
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

    node_id: str = Field(..., min_length=1, description="Unique anchor ID used by spans.")
    x_mm: StrictFloat = Field(description="Anchor X in board millimeters.")
    y_mm: StrictFloat = Field(description="Anchor Y in board millimeters.")
    layer: str = Field(..., min_length=1, description="Copper layer at the anchor.")
    kind: AnchorKind | None = Field(None, description="Junction, paired via or routing portal.")
    heading_deg: StrictFloat | None = Field(
        None, description="Preferred routing heading in degrees."
    )
    via_to_layer: str | None = Field(
        default=None, min_length=1, description="Destination layer for paired vias."
    )


class SpanConstraintModel(McpRequestModel):
    """Impedance, geometry, and tuning constraints for an anchor-to-anchor span."""

    model_config = ConfigDict(allow_inf_nan=False)

    target_impedance_ohm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Target span impedance in ohms."
    )
    width_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Fixed width. Omit for automatic search."
    )
    gap_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Fixed P/N edge spacing. Omit for automatic search."
    )
    coplanar_gap_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Assumed lateral ground spacing for CPWG estimation only."
    )
    clearance_mm: StrictFloat | None = Field(
        default=None, gt=0.0, description="Minimum copper clearance in mm."
    )
    corner_style: CornerStyle | None = Field(None, description="Override the route corner style.")
    tune_allowed: StrictBool | None = Field(None, description="Permit meanders on this span.")
    lock: StrictBool | None = Field(None, description="Lock routed copper after placement.")
    profile: str | None = Field(default=None, min_length=1, description="Routing profile name.")


class SpanSpecModel(McpRequestModel):
    """Declarative trunk/branch/fanout span connecting two endpoints or anchors."""

    span_id: str = Field(..., min_length=1, description="Unique span identifier.")
    role: SpanRole | None = Field(None, description="Topology role of this span.")
    start_endpoint: str = Field(
        min_length=1,
        description="Anchor ID, REF, or pair REF.P,REF.N (e.g. USBC1.B6,USBC1.B7).",
    )
    end_endpoint: str = Field(
        min_length=1, description="Anchor ID, component REF, or explicit pair REF.P,REF.N."
    )
    via_anchors: list[Name] | None = Field(None, description="Ordered intermediate anchor IDs.")
    pair: str | None = Field(
        default=None, min_length=1, description="Differential pair name or prefix."
    )
    nets: list[Name] | None = Field(None, description="Signal nets for this span.")
    constraints: SpanConstraintModel | None = Field(
        None, description="Span geometry and tuning overrides."
    )


class AnchorOptions(RouteOptions):
    avoid_nodes_mm: list[AnchorKeepout] | None = Field(
        default=None, description="Circular keepouts [x, y, positive radius] in mm."
    )
    search_budget: StrictInt = Field(
        default=8,
        ge=1,
        le=24,
        description="Maximum candidate previews per plan.",
    )
    impedance_tolerance_pct: StrictFloat = Field(
        default=10.0,
        gt=0,
        lt=100,
        description="Allowed differential impedance error in percent.",
    )
    anchors: list[AnchorNodeModel] | None = Field(
        default=None,
        description="Route waypoints and layer transitions.",
    )
    spans: list[SpanSpecModel] | None = Field(
        default=None,
        description="Constrained trunk/branch/fanout spans between pads and anchors.",
    )
    match_scope: AnchorMatchScope | None = Field(
        None, description="Match cumulative path length or each span independently."
    )
    dsn_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="Source Specctra DSN for controlled routing.",
    )
    dsn_output_path: str | None = Field(
        default=None,
        min_length=1,
        description="Compiled DSN output path.",
    )
    ses_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="SES file to import, or output destination when running Freerouting.",
    )
    run_freerouting: StrictBool = Field(
        default=False,
        description="Invoke headless Freerouting CLI on the compiled controlled DSN.",
    )
