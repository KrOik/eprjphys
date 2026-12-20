"""Pydantic v2 request and response schemas for the `remedy` MCP domain (6 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    TargetRoutingMixin,
)

RoiBcMode = Literal["flux_matched", "dirichlet", "schur"]
StitchScope = Literal["all_non_ground", "high_speed_only"]
StitchStep = Literal["pad", "power", "return", "ground"]
MeanderMode = Literal["intra_pair_bump", "coupled_meander", "single_net"]
CornerStyle = Literal["arc", "45deg"]
AnchorKind = Literal["portal", "junction", "via_pair"]
SpanRole = Literal["trunk", "branch", "fanout"]
AnchorMatchScope = Literal["path_cumulative", "per_span"]


class RemedyPhysicsMixin(BoardSourceMixin):
    """Shared DC IR / electro-thermal rail solver parameters for `remedy` tools."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to `power-intent.yaml`.",
    )
    net: str | None = Field(
        default=None,
        description="Target power rail net name (auto-selected from intent if omitted).",
    )
    source_refs: list[str] | None = Field(
        default=None,
        description="Explicit source component designators overriding power-intent.",
    )
    sink_refs: list[str] | None = Field(
        default=None,
        description="Explicit load/sink component designators overriding power-intent.",
    )
    voltage_v: float | None = Field(
        default=None,
        description="Nominal rail source voltage in volts.",
    )
    current_a: float | None = Field(
        default=None,
        description="Total rail load current in amperes.",
    )
    sink_currents: dict[str, float] | None = Field(
        default=None,
        description="Explicit per-designator sink currents in amperes.",
    )
    sink_weights: dict[str, float] | None = Field(
        default=None,
        description="Relative current-sharing weights per sink designator.",
    )
    device_powers_w: dict[str, float] | None = Field(
        default=None,
        description="Per-component thermal dissipation in watts for coupled electro-thermal runs.",
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="2.5D FVM grid cell pitch in millimeters (default: 0.5).",
    )
    coupled: bool = Field(
        default=False,
        description="Enable coupled Joule-heating electro-thermal iteration.",
    )
    ambient_temp_c: float | None = Field(
        default=None,
        description="Ambient temperature in Celsius (defaults to intent or 25 C).",
    )
    skip_return_path: bool = Field(
        default=False,
        description="Skip return-path plane-split crossing scan.",
    )
    include_loop_gnd: bool = Field(
        default=False,
        description="Include coupled supply + GND return-loop DC drop.",
    )
    gnd_net: str | None = Field(
        default=None,
        description="Explicit reference ground net name.",
    )
    roi_zoom: bool = Field(
        default=False,
        description="Enable local ROI mesh refinement around peak hotspots.",
    )
    roi_bc_mode: RoiBcMode = Field(
        default="flux_matched",
        description="Boundary condition mode for ROI hotspot refinement.",
    )
    calibrate_vias: bool = Field(
        default=False,
        description="Enable analytical contact-resistance calibration on vias.",
    )
    port_radius_mm: float | None = Field(
        default=None,
        description="Positive DC electrode port radius in millimeters.",
    )
    roi_dx_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Refined ROI grid resolution in millimeters.",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="Optional JLCPCB stackup preset ID override.",
    )
    top_n: int = Field(
        default=10,
        ge=1,
        le=200,
        description="Maximum number of top hotspots/patches returned inline (1..200).",
    )


class RemedyProposeRequest(RemedyPhysicsMixin):
    """Input schema for `eprjphys_remedy_propose`."""

    dry_run: bool = Field(
        default=True,
        description="Keep `true` to propose `patch_refs` without modifying the board on disk.",
    )
    patch_ref: str | None = Field(
        default=None,
        description="Optional existing `p_*` patch handle for scoped re-evaluation.",
    )


class RemedyProposeResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_propose`."""

    ok: bool = True
    board_name: str | None = None
    target_net: str | None = None
    board_ref: str | None = None
    patch_refs: list[str] = Field(default_factory=list)
    patch_ref: str | None = None
    dry_run: bool = True
    applied: bool = False
    proposed_count: int = 0
    patches: list[dict[str, Any]] = Field(default_factory=list)


class RemedyStitchRequest(BoardSourceMixin):
    """Input schema for `eprjphys_remedy_stitch`."""

    scope: StitchScope | None = Field(
        default=None,
        description="Net selection scope ('all_non_ground' or 'high_speed_only').",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Explicit signal/power net names to evaluate for stitching.",
    )
    ground_nets: list[str] | None = Field(
        default=None,
        description="Explicit ground net names.",
    )
    pixel_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Coverage rasterization pixel size in millimeters.",
    )
    target_distance_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Maximum target return-via distance in millimeters.",
    )
    ground_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Target ground pour stitching spacing in millimeters.",
    )
    power_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Target power pour stitching spacing in millimeters.",
    )
    f_max_mhz: float | None = Field(
        default=None,
        gt=0.0,
        description="Highest signal knee frequency in MHz used to derive stitching spacing.",
    )
    rise_time_ns: float | None = Field(
        default=None,
        gt=0.0,
        description="Fastest edge rise time in nanoseconds used to derive stitching spacing.",
    )
    steps: list[StitchStep] | None = Field(
        default=None,
        description="Ordered subset of stitching stages ('pad', 'power', 'return', 'ground').",
    )
    with_physics: bool | None = Field(
        default=None,
        description="Run before/after return-loop and mounting inductance verification.",
    )
    apply: bool = Field(
        default=False,
        description="Apply generated stitching vias to the target board when supported.",
    )
    intent_path: str | None = Field(
        default=None,
        description="Optional path to `power-intent.yaml`.",
    )


class RemedyStitchResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_stitch`."""

    ok: bool = True
    board_ref: str | None = None


class RemedyWhatifRequest(RemedyPhysicsMixin):
    """Input schema for `eprjphys_remedy_whatif`."""

    skip_return_path: bool = Field(
        default=True,
        description="Skip full-board return-path scan during fast virtual DC preview.",
    )
    patch_refs: list[str] | None = Field(
        default=None,
        description="Opaque `p_*` patch handles minted by `eprjphys_remedy_propose`.",
    )
    patches: list[dict[str, Any]] | None = Field(
        default=None,
        description="Inline patch specifications or pre-compiled `AdditivePatch` dicts.",
    )
    candidate_patches: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "Semantic candidate geometry or MLCC requests (`widen_trace`, `fit_mlcc`, ...)."
        ),
    )
    candidate_vias: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "Candidate virtual vias (`x_mm`, `y_mm`, optional `drill_mm`, `pad_mm`, `net`)."
        ),
    )
    catalog: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="Optional capacitor model catalog keyed by MPN for `fit_mlcc` trials.",
    )
    include_pdn_preview: bool = Field(
        default=False,
        description="Include before/after PDN impedance sweep comparison.",
    )
    pdn: dict[str, Any] | None = Field(
        default=None,
        description="Optional PDN frequency band and VRM source R/L options.",
    )


class RemedyWhatifResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_whatif`."""

    ok: bool = True
    mode: str = "virtual_preview"
    board_ref: str | None = None
    whatif_artifact_id: str | None = None
    resource_uri: str | None = None


class RemedyOutcomeRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_remedy_outcome`."""

    before_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the baseline (before-edit) PCB.",
    )
    before_board_ref: str | None = Field(
        default=None,
        description="Cached `c_*` board handle for the baseline PCB.",
    )
    board_ref: str | None = Field(
        default=None,
        description="Alias for `before_board_ref` (`c_*` handle from prior analysis).",
    )
    after_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the updated (after-edit) PCB.",
    )
    after_board_ref: str | None = Field(
        default=None,
        description="Cached `c_*` board handle for the updated PCB.",
    )
    expected_whatif_ref: str | None = Field(
        default=None,
        description=(
            "Prior `whatif_artifact_id` (`a_*`) or `eprjphys://artifacts/a_*` URI returned by "
            "`eprjphys_remedy_whatif`."
        ),
    )
    expected_delta: dict[str, Any] | None = Field(
        default=None,
        description="Alternative expected delta dict (e.g. `{'max_drop_mv': -4.5, 'net': 'VCC'}`).",
    )
    output_html: str | None = Field(
        default=None,
        description="Optional path to save an interactive before/after HTML report.",
    )
    applied_patches: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional list of applied patch status summaries for HTML report annotation.",
    )
    stackup_preset: str | None = None
    intent_path: str | None = None
    net: str | None = None
    source_refs: list[str] | None = None
    sink_refs: list[str] | None = None
    voltage_v: float | None = None
    current_a: float | None = None
    sink_currents: dict[str, float] | None = None
    sink_weights: dict[str, float] | None = None
    device_powers_w: dict[str, float] | None = None
    dx_mm: float = Field(default=0.5, gt=0.0)
    coupled: bool = False
    ambient_temp_c: float | None = None
    skip_return_path: bool = False
    include_loop_gnd: bool = False
    gnd_net: str | None = None
    roi_zoom: bool = False
    roi_bc_mode: RoiBcMode = "flux_matched"
    calibrate_vias: bool = False
    port_radius_mm: float | None = None
    roi_dx_mm: float | None = Field(default=None, gt=0.0)
    top_n: int = Field(default=10, ge=1, le=200)


class RemedyOutcomeResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_outcome`."""

    ok: bool = True
    mode: str = "board_comparison"
    board_name: str | None = None
    target_net: str | None = None


class RemedyMeanderRequest(BoardSourceMixin):
    """Input schema for `eprjphys_remedy_meander`."""

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional JLC EDA project UUID when bound to a live panel.",
    )
    pair: str | None = Field(
        default=None,
        min_length=1,
        description="Differential pair name or prefix (e.g. 'USB_D').",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Explicit net names to length-match.",
    )
    mode: MeanderMode | None = Field(
        default=None,
        description="Meander topology ('intra_pair_bump', 'coupled_meander', or 'single_net').",
    )
    style: CornerStyle | None = Field(
        default=None,
        description="Corner geometry style ('arc' or '45deg').",
    )
    spacing_ratio: float = Field(
        default=3.5,
        gt=0.0,
        description="Center-to-center meander leg spacing multiple of trace width (default: 3.5).",
    )
    spacing_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Explicit meander pitch in millimeters.",
    )
    min_amplitude_mm: float = Field(
        default=0.127,
        gt=0.0,
        description="Minimum trombone amplitude in millimeters.",
    )
    max_amplitude_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Maximum trombone amplitude in millimeters.",
    )
    preferred_amplitude_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Preferred trombone amplitude in millimeters.",
    )
    arc_angle_deg: float | None = Field(
        default=None,
        gt=0.0,
        lt=360.0,
        description="Arc turn angle in degrees (0..360 exclusive).",
    )
    arc_segments: int | None = Field(
        default=None,
        ge=2,
        le=64,
        description="Polyline discretization count per arc when needed (2..64).",
    )
    target_skew_ps: float | None = Field(
        default=None,
        ge=0.0,
        description="Target residual intra-pair skew in picoseconds.",
    )
    target_delta_mm: float | None = Field(
        default=None,
        ge=0.0,
        description="Explicit additional length to insert in millimeters.",
    )
    acceptable_tolerance_mm: float = Field(
        default=0.254,
        ge=0.0,
        description="Acceptable length-match residual tolerance in millimeters.",
    )
    preferred_region_mm: list[float] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Preferred `[xmin, ymin, xmax, ymax]` bounding box in millimeters.",
    )
    max_edits_per_net: int = Field(
        default=1,
        ge=1,
        description="Maximum meander trombone insertions per net.",
    )
    relocate_gnd_vias: bool = Field(
        default=True,
        description="Allow moving obstructing stitching GND vias safely.",
    )
    allow_via_between_pads: bool = Field(
        default=True,
        description="Allow stitching vias between pads when DRC permits.",
    )
    avoid_nodes_mm: list[list[float]] | None = Field(
        default=None,
        description="List of `[x_mm, y_mm, radius_mm]` circular keepout zones.",
    )
    waive_esd_unrouted: bool = Field(
        default=True,
        description="Waive unrouted flow-through ESD pad pair warnings during planning.",
    )
    include_esd_crystal_fixes: bool = Field(
        default=False,
        description="Prepend flow-through ESD split and crystal dual-layer keepout fixes.",
    )


class RemedyMeanderResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_meander`."""

    ok: bool = True
    board_ref: str | None = None
    patch_refs: list[str] = Field(default_factory=list)


class AnchorNodeModel(McpRequestModel):
    """Waypoint / portal / via-pair anchor node specification in millimeters."""

    node_id: str = Field(..., min_length=1)
    x_mm: float
    y_mm: float
    layer: str = Field(..., min_length=1)
    kind: AnchorKind | None = None
    heading_deg: float | None = None
    via_to_layer: str | None = Field(default=None, min_length=1)


class SpanConstraintModel(McpRequestModel):
    """Impedance, geometry, and tuning constraints for an anchor-to-anchor span."""

    target_impedance_ohm: float | None = Field(default=None, gt=0.0)
    width_mm: float | None = Field(
        default=None, gt=0.0, description="Fixed width. Omit for automatic search."
    )
    gap_mm: float | None = Field(
        default=None, gt=0.0, description="Fixed P/N edge spacing. Omit for automatic search."
    )
    coplanar_gap_mm: float | None = Field(
        default=None, gt=0.0, description="Assumed lateral ground spacing for CPWG estimation only."
    )
    clearance_mm: float | None = Field(default=None, gt=0.0)
    corner_style: CornerStyle | None = None
    tune_allowed: bool | None = None
    lock: bool | None = None
    profile: str | None = Field(default=None, min_length=1)


class SpanSpecModel(McpRequestModel):
    """Declarative trunk/branch/fanout span connecting two endpoints or anchors."""

    span_id: str = Field(..., min_length=1)
    role: SpanRole | None = None
    start_endpoint: str = Field(
        min_length=1,
        description="Anchor ID, REF, or pair REF.P,REF.N (e.g. USBC1.B6,USBC1.B7).",
    )
    end_endpoint: str = Field(
        min_length=1, description="Anchor ID, component REF, or explicit pair REF.P,REF.N."
    )
    via_anchors: list[str] | None = None
    pair: str | None = Field(default=None, min_length=1)
    nets: list[str] | None = None
    constraints: SpanConstraintModel | None = None


class RemedyAnchorsRequest(BoardSourceMixin):
    """Input schema for `eprjphys_remedy_anchors`."""

    writer: Literal["panel", "gateway"] = Field(
        default="panel",
        description=(
            "Select one authorized writer for the preview. For Gateway-only edits choose "
            "gateway. It accepts additive outer-layer lines and through vias, defaults to "
            "45-degree unlocked tracks and never changes rules. Planning never writes the PCB."
        ),
    )
    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional JLC EDA project UUID when bound to a live panel.",
    )
    search_budget: int = Field(
        default=8,
        ge=1,
        le=24,
        description="Maximum internal candidate previews per plan. Do not loop externally.",
    )
    impedance_tolerance_pct: float = Field(
        default=10.0,
        gt=0,
        lt=100,
        description="Maximum differential impedance deviation from target, percent.",
    )
    anchors: list[AnchorNodeModel] | None = Field(
        default=None,
        description="Waypoint / portal / via-pair anchor nodes.",
    )
    spans: list[SpanSpecModel] | None = Field(
        default=None,
        description="Constrained trunk/branch/fanout spans between pads and anchors.",
    )
    pair: str | None = Field(default=None, min_length=1)
    nets: list[str] | None = None
    match_scope: AnchorMatchScope | None = None
    style: CornerStyle | None = None
    spacing_ratio: float = Field(default=3.5, gt=0.0)
    min_amplitude_mm: float = Field(default=0.127, gt=0.0)
    acceptable_tolerance_mm: float = Field(default=0.254, ge=0.0)
    relocate_gnd_vias: bool = True
    allow_via_between_pads: bool = True
    avoid_nodes_mm: list[list[float]] | None = None
    waive_esd_unrouted: bool = True
    include_esd_crystal_fixes: bool = False
    dsn_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional Specctra `.dsn` file to isolate locked high-speed copper into.",
    )
    dsn_output_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional destination `.dsn` path for the compiled controlled DSN.",
    )
    ses_input_path: str | None = Field(
        default=None,
        min_length=1,
        description="Optional Specctra `.ses` session file to import back as patches.",
    )
    run_freerouting: bool = Field(
        default=False,
        description="Invoke headless Freerouting CLI on the compiled controlled DSN.",
    )


class RemedyAnchorsResponse(McpOutputModel):
    """Structured output for `eprjphys_remedy_anchors`."""

    ok: bool = True
    board_ref: str | None = None
    execution: dict[str, Any] = Field(default_factory=dict)
    search: dict[str, Any] | None = None
    status: str | None = None
    rule_check_passed: bool | None = None
    blocked_reason: str | None = None
    patch_refs: list[str] = Field(default_factory=list)


__all__ = [
    "AnchorNodeModel",
    "RemedyAnchorsRequest",
    "RemedyAnchorsResponse",
    "RemedyMeanderRequest",
    "RemedyMeanderResponse",
    "RemedyOutcomeRequest",
    "RemedyOutcomeResponse",
    "RemedyPhysicsMixin",
    "RemedyProposeRequest",
    "RemedyProposeResponse",
    "RemedyStitchRequest",
    "RemedyStitchResponse",
    "RemedyWhatifRequest",
    "RemedyWhatifResponse",
    "SpanConstraintModel",
    "SpanSpecModel",
]
