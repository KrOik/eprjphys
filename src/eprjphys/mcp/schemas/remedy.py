"""Pydantic v2 request and response schemas for the `remedy` MCP domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from eprjphys.mcp.schemas.common import (
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    ResultDetailMixin,
    TargetRoutingMixin,
)
from eprjphys.mcp.schemas.remedy_inputs import (
    CandidatePatch,
    CandidateVia,
    CapacitorModel,
    ExpectedDelta,
    Name,
    PatchStatus,
    PdnOptions,
)
from eprjphys.mcp.schemas.routing_inputs import (
    AnchorNodeModel,
    AnchorOptions,
    MeanderOptions,
    SpanConstraintModel,
    SpanSpecModel,
)

RoiBcMode = Literal["flux_matched", "dirichlet", "schur"]
StitchScope = Literal["all_non_ground", "high_speed_only"]
StitchStep = Literal["pad", "power", "return", "ground"]


class SolverOptions(McpRequestModel):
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
        gt=0,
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
    limit: StrictInt = Field(
        default=10,
        ge=1,
        le=200,
        description="Maximum number of top hotspots/patches returned inline (1..200).",
    )


class RemedyPhysicsMixin(IndexedBoardSourceMixin, SolverOptions):
    """Saved board and solver options."""


class RemedyProposeRequest(RemedyPhysicsMixin):
    """Input schema for `eprjphys_patch_propose`."""

    board_source_alternatives = ("patch_ref",)

    dry_run: StrictBool = Field(
        default=True,
        json_schema_extra={"const": True},
        description="Preview only. For authorized writes use eprjphys_patch_apply_proposal.",
    )
    patch_ref: str | None = Field(
        default=None,
        description="Optional existing `p_*` patch handle for scoped re-evaluation.",
    )

    @field_validator("dry_run")
    @classmethod
    def preview_only(cls, value: bool) -> bool:
        if not value:
            raise ValueError(
                "Preview only. Enable patch_write and use eprjphys_patch_apply_proposal "
                "with dry_run=false for authorized edits."
            )
        return value


class RemedyApplyProposalRequest(RemedyPhysicsMixin):
    """Recompute and apply the requested rail proposal to an explicitly selected board."""

    limit: StrictInt = Field(
        default=10,
        ge=1,
        le=200,
        description="Maximum number of regenerated patches to apply. Match the preview limit.",
    )

    dry_run: StrictBool = Field(
        json_schema_extra={"const": False},
        description="Explicitly set false to authorize applying the regenerated proposal.",
    )

    @field_validator("dry_run")
    @classmethod
    def confirm_write(cls, value: bool) -> bool:
        if value:
            raise ValueError("Use eprjphys_patch_propose for a read-only preview.")
        return value


class RemedyApplyProposalResponse(McpOutputModel):
    """Native rail patch receipt. Read the board again for a fresh snapshot."""

    ok: bool = False
    dry_run: bool = False
    applied: bool = False
    apply_status: str | None = None
    applied_count: int = 0
    rolled_back_count: int = 0
    failed_count: int = 0
    retry_safe: bool = False


class RemedyProposeResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_propose`."""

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


class StitchOptions(IndexedBoardSourceMixin):
    """Shared options for previewing and applying stitching vias."""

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
    intent_path: str | None = Field(
        default=None,
        description="Optional path to `power-intent.yaml`.",
    )


class RemedyStitchRequest(StitchOptions):
    """Preview fanout and stitching without changing the board."""

    apply: StrictBool = Field(
        default=False,
        json_schema_extra={"const": False},
        description="Preview only. For authorized writes use eprjphys_patch_apply_stitch.",
    )

    @field_validator("apply")
    @classmethod
    def preview_only(cls, value: bool) -> bool:
        if value:
            raise ValueError(
                "Preview only. Enable patch_write and use eprjphys_patch_apply_stitch "
                "with apply=true for authorized edits."
            )
        return value


class RemedyApplyStitchRequest(StitchOptions):
    """Explicitly authorize native stitching edits."""

    apply: StrictBool = Field(
        json_schema_extra={"const": True},
        description="Explicitly set true to authorize applying the regenerated stitching plan.",
    )

    @field_validator("apply")
    @classmethod
    def confirm_write(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Use eprjphys_patch_stitch for a read-only preview.")
        return value


class RemedyApplyStitchResponse(McpOutputModel):
    """Native stitching transaction receipt."""

    ok: bool = False
    dry_run: bool = False
    applied: bool = False
    transaction: dict[str, Any] | None = None
    retry_safe: bool = False


class RemedyStitchResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_stitch`."""

    ok: bool = True
    board_ref: str | None = None


class RemedyWhatifRequest(RemedyPhysicsMixin):
    """Input schema for `eprjphys_patch_preview`."""

    board_source_alternatives = ("patch_refs",)

    skip_return_path: bool = Field(
        default=True,
        description="Skip full-board return-path scan during fast virtual DC preview.",
    )
    patch_refs: list[Name] | None = Field(
        None, max_length=128, description="Replay snapshot-bound handles from patch_propose."
    )
    candidate_patches: list[CandidatePatch] | None = Field(
        None,
        max_length=128,
        description="Checked edits in mm. For fit_mlcc supply refdes and mpn.",
    )
    candidate_vias: list[CandidateVia] | None = Field(
        None,
        description="Unchecked vias in mm. Use candidate_patches for checked vias.",
    )
    catalog: dict[Name, CapacitorModel] | None = Field(
        max_length=128,
        default=None,
        description="Optional capacitor model catalog keyed by MPN for `fit_mlcc` trials.",
    )
    include_pdn_preview: bool = Field(
        default=False,
        description="Include before/after PDN impedance sweep comparison.",
    )
    pdn: PdnOptions | None = Field(
        default=None,
        description="PDN sweep and source model. Supplying this enables preview.",
    )

    @model_validator(mode="before")
    @classmethod
    def reject_patch_alias(cls, value):
        if isinstance(value, dict) and "patches" in value:
            raise PydanticCustomError(
                "renamed_argument",
                "Replace patches with candidate_patches or replay patch_refs.",
            )
        return value

    @model_validator(mode="after")
    def check_candidates(self):
        count = len(self.patch_refs or ()) + len(self.candidate_patches or ())
        if count > 128:
            raise ValueError("Provide at most 128 combined patch_refs and candidate_patches.")
        if not count and not self.candidate_vias:
            raise ValueError("Provide patch_refs, candidate_patches or candidate_vias.")
        return self


class RemedyWhatifResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_preview`."""

    ok: bool = True
    mode: str = "virtual_preview"
    board_ref: str | None = None
    whatif_artifact_id: str | None = None
    resource_uri: str | None = None


class RemedyOutcomeRequest(ResultDetailMixin, SolverOptions):
    """Input schema for `eprjphys_patch_compare`."""

    before_board_path: str | None = Field(
        default=None,
        description="Filesystem path to the baseline (before-edit) PCB.",
    )
    before_board_ref: str | None = Field(
        default=None,
        description="Cached `c_*` board handle for the baseline PCB.",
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
            "`eprjphys_patch_preview`."
        ),
    )
    expected_delta: ExpectedDelta | None = Field(
        default=None,
        description="Expected after-minus-before rail drop in mV.",
    )
    output_html: str | None = Field(
        default=None,
        description="Optional new file for an interactive before/after HTML report.",
    )
    applied_patches: list[PatchStatus] | None = Field(
        default=None,
        description="Optional list of applied patch status summaries for HTML report annotation.",
    )

    @model_validator(mode="before")
    @classmethod
    def reject_board_alias(cls, value):
        if isinstance(value, dict) and "board_ref" in value:
            raise PydanticCustomError(
                "renamed_argument",
                "Use before_board_ref and after_board_ref for PCB handles.",
            )
        return value


class RemedyOutcomeResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_compare`."""

    ok: bool = True
    mode: str = "board_comparison"
    board_name: str | None = None
    target_net: str | None = None


class RemedyMeanderRequest(IndexedBoardSourceMixin, TargetRoutingMixin, MeanderOptions):
    """Input schema for `eprjphys_patch_plan_length_match`."""

    board_source_alternatives = ("target_client_id", "target_document_uuid")


class RemedyMeanderResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_plan_length_match`."""

    ok: bool = True
    board_ref: str | None = None
    patch_refs: list[str] = Field(default_factory=list)


class RemedyAnchorsRequest(IndexedBoardSourceMixin, TargetRoutingMixin, AnchorOptions):
    """Input schema for `eprjphys_patch_plan_route`."""

    board_source_alternatives = ("target_client_id", "target_document_uuid")

    writer: Literal["panel", "gateway"] = Field(
        default="panel",
        description=(
            "Select one authorized writer for the preview. For Gateway-only edits choose "
            "gateway. It accepts additive outer-layer lines and through vias, defaults to "
            "45-degree unlocked tracks and never changes rules. Planning never writes the PCB."
        ),
    )


class RemedyAnchorsResponse(McpOutputModel):
    """Structured output for `eprjphys_patch_plan_route`."""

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
    "RemedyApplyProposalRequest",
    "RemedyApplyProposalResponse",
    "RemedyApplyStitchRequest",
    "RemedyApplyStitchResponse",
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
