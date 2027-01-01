"""Pydantic v2 request and response schemas for the `power` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import Field, StrictFloat, NonNegativeFloat

from eprjphys.mcp.schemas.board import PadPairSpec, ProbeResponseDetail
from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
    path_extra,
)
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions, ThermalTrialDeviceSpec
from eprjphys.solvers.pad_probes import DEFAULT_GRID_CELLS, MAX_GRID_CELLS, MAX_PAIRS, MAX_PARTS

from .field_inputs import TrialOptions
from .gate_inputs import ThermalEnvironment
from .power_inputs import MarginOptions, NoiseOptions, ProfileOptions, TargetOptions

RoiBcModeLiteral = Literal["flux_matched", "dirichlet", "schur"]


class PadSinkSpec(McpRequestModel):
    """Current sink terminal specification (`REF.PIN` + Amps) for `eprjphys_power_resistance`."""

    pad: str = Field(min_length=1, description="REF.PIN pad.")
    current_a: float = Field(ge=1e-9, le=1e6, description="Sink I (A).")


class PowerScreeningMixin(BoardSourceMixin):
    """Optional DC IR-drop and thermal screening budget limits."""

    max_ir_drop_mv: float | None = Field(default=None, gt=0.0, description="Max drop (mV)")
    drop_pct: float | None = Field(default=None, gt=0.0, description="Max drop (%)")
    max_trace_rise_c: float | None = Field(default=None, gt=0.0, description="Trace dT (C)")
    max_via_rise_c: float | None = Field(default=None, gt=0.0, description="Via dT (C)")
    max_density_a_mm2: float | None = Field(default=None, gt=0.0, description="Max J (A/mm^2)")


class PowerAnalysisBaseRequest(BoardSourceMixin):
    """Shared 2.5D DC IR / coupled electro-thermal solver parameters."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )
    net: str | None = Field(default=None, description="Rail net.")
    source_refs: list[str] | None = Field(default=None, description="Source refs.")
    sink_refs: list[str] | None = Field(default=None, description="Load refs.")
    voltage_v: float | None = Field(default=None, description="Rail V.")
    current_a: float | None = Field(default=None, description="Load I (A).")
    sink_currents: dict[str, float] | None = Field(default=None, description="Sink I (A).")
    sink_weights: dict[str, float] | None = Field(default=None, description="Sink weights.")
    device_powers_w: dict[str, NonNegativeFloat] | None = Field(
        default=None, description="Dev P (W)"
    )
    dx_mm: float = Field(default=0.5, gt=0.0, description="dx (mm)")
    coupled: bool = Field(default=False, description="Coupled.")
    ambient_temp_c: float | None = Field(
        default=None, ge=-40.0, le=150.0, description="Amb (C)"
    )
    skip_return_path: bool = Field(default=False, description="Skip return.")
    include_loop_gnd: bool = Field(default=False, description="Loop GND.")
    gnd_net: str | None = Field(default=None, description="GND.")
    roi_zoom: bool = Field(default=False, description="ROI zoom.")
    roi_bc_mode: RoiBcModeLiteral = Field(default="flux_matched", description="ROI BC")
    refine_3d_rois: bool = Field(default=False, description="3D ROI FEM.")
    calibrate_vias: bool = Field(default=False, description="Cal vias.")
    port_radius_mm: float | None = Field(default=None, gt=0.0, description="Port R (mm)")
    roi_dx_mm: float | None = Field(default=None, gt=0.0, description="ROI dx (mm)")
    stackup_preset: str | None = Field(default=None, description="Stackup.")
    limit: int = Field(default=10, ge=1, le=200, description="Limit.")


class PowerSolveRequest(PowerAnalysisBaseRequest, PowerScreeningMixin):
    """Input schema for `eprjphys_power_solve`."""

    convection: Literal["horizontal", "vertical", "forced", "constant", "vacuum"] | None = Field(
        default=None, description="Convection mode."
    )
    airflow_m_per_s: float | None = Field(
        default=None, ge=0.0, le=50.0, description="Airflow (m/s)."
    )
    thermal_env: ThermalEnvironment | None = Field(
        default=None, description="Thermal BCs."
    )


class PowerSolveResponse(McpOutputModel):
    """Structured output for `eprjphys_power_solve`."""

    ok: bool = True
    board_ref: str | None = None


class PowerHeatmapRequest(PowerAnalysisBaseRequest):
    """Input schema for `eprjphys_power_heatmap`."""

    output_html: str = Field(
        min_length=1, description="Output .html path.", json_schema_extra=path_extra()
    )


class PowerHeatmapResponse(McpOutputModel):
    """Structured output for `eprjphys_power_heatmap`."""

    ok: bool = True
    board_ref: str | None = None


class PowerPdntargetRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_pdn_target`."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )
    config: TargetOptions | None = Field(default=None, description="Target options.")


class PowerIntegrityRequest(BoardSourceMixin):
    """Shared input schema for `zprofile`, `margins`, and `crosstalk` power integrity tools."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerZprofileRequest(PowerIntegrityRequest):
    config: ProfileOptions | None = Field(None, description="Impedance sweep.")


class PowerMarginsRequest(PowerIntegrityRequest):
    config: MarginOptions | None = Field(None, description="Margin options.")


class PowerCrosstalkRequest(PowerIntegrityRequest):
    config: NoiseOptions | None = Field(None, description="Noise options.")


class PowerIntegrityResponse(McpOutputModel):
    """Structured output for `pdntarget`, `zprofile`, `margins`, and `crosstalk`."""

    ok: bool = True
    board_ref: str | None = None


class PowerTriageRequest(PowerScreeningMixin):
    """Input schema for `eprjphys_power_scan`."""

    intent_path: str | None = Field(
        default=None, description="Power-intent YAML.", json_schema_extra=path_extra()
    )
    dx_mm: float = Field(default=0.5, gt=0.0, description="Mesh pitch (mm).")
    coupled: bool = Field(default=False, description="Coupled thermal solve.")
    ambient_temp_c: float = Field(default=25.0, description="Ambient temp (C).")
    include_loop_gnd: bool = Field(default=False, description="Include loop GND drop.")
    max_rails: int | None = Field(default=None, ge=1, le=100, description="Max rails (1..100).")


class PowerTriageResponse(McpOutputModel):
    """Structured output for `eprjphys_power_scan`."""

    ok: bool = True
    board_ref: str | None = None


class PowerViastudyRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_via_study`."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )
    config: TrialOptions | None = Field(None, description="Via/copper trial.")


class PowerFieldStudyResponse(McpOutputModel):
    """Structured output for `eprjphys_power_via_study`."""

    ok: bool = True
    board_ref: str | None = None


class PowerResistanceRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_power_resistance`."""

    response_detail: ProbeResponseDetail = Field(
        default="compact",
        description="Detail ('changes': 2nd PCB)",
    )
    after_board_path: str | None = Field(
        default=None, min_length=1, description="2nd PCB path.", json_schema_extra=path_extra()
    )
    after_board_ref: str | None = Field(default=None, min_length=1, description="2nd c_* ref.")
    after_pcb_index: int | None = Field(default=None, ge=1, description="2nd PCB index.")
    pairs: list[PadPairSpec] | None = Field(
        default=None, max_length=MAX_PAIRS, description="Pairs."
    )
    current_a: float | None = Field(default=None, ge=1e-9, le=1e6, description="I (A)")
    sources: list[str] | None = Field(
        default=None, max_length=MAX_PARTS, description="Sources."
    )
    sinks: list[PadSinkSpec] | None = Field(
        default=None, max_length=MAX_PARTS, description="Sinks."
    )
    dx_mm: float = Field(default=0.15, ge=0.001, le=10.0, description="dx (mm)")
    grid_origin_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Origin (mm)"
    )
    port_radius_mm: float | None = Field(default=None, gt=0.0, description="Port R (mm)")
    check_dx_mm: float | None = Field(
        default=None, ge=0.001, le=10.0, description="Check dx (mm)"
    )
    max_grid_cells: int = Field(
        default=DEFAULT_GRID_CELLS, ge=1, le=MAX_GRID_CELLS, description="Max cells."
    )
    temp_c: float = Field(default=25.0, ge=-100.0, le=250.0, description="Temp (C).")


class PowerResistanceResponse(McpOutputModel):
    """Structured output for `eprjphys_power_resistance`."""

    ok: bool = True
    board_ref: str | None = None


class PowerThermalCatalogRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_catalog`."""

    intent_path: str | None = Field(
        default=None, description="Power-intent YAML.", json_schema_extra=path_extra()
    )


class PowerThermalCatalogResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_catalog`."""

    ok: bool = True
    board_ref: str | None = None


class ThermalPulse(McpRequestModel):
    """All enabled device powers are applied together, then switched off."""

    heat_s: StrictFloat = Field(ge=0.001, le=86400, description="Heat (s).")
    cool_s: StrictFloat = Field(ge=0, le=86400, description="Cool (s).")
    dt_s: StrictFloat = Field(ge=0.001, le=86400, description="Step (s).")


class PowerThermalSolveRequest(ThermalSolveOptions, BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_solve`."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerThermalSolveResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_solve`."""

    ok: bool = True
    board_ref: str | None = None


class ConductorRectSpec(McpRequestModel):
    """Single 2D cross-section conductor rectangle/trapezoid for `eprjphys_power_ac_loss`."""

    x_min_mm: float = Field(description="Left X (mm).")
    x_max_mm: float = Field(description="Right X (mm).")
    z_min_mm: float = Field(description="Bottom Z (mm).")
    z_max_mm: float = Field(description="Top Z (mm).")
    name: str = Field(default="", description="Conductor label.")
    undercut_mm: float = Field(default=0.0, ge=0.0, description="Etch undercut (mm).")
    sigma_s_per_m: float | None = Field(default=None, gt=0.0, description="Conductivity (S/m).")
    current_a: float = Field(default=0.0, description="Excitation I (A).")


class PowerAcLossRequest(McpRequestModel):
    """Input schema for `eprjphys_power_ac_loss`."""

    width_mm: float | None = Field(default=None, gt=0.0, description="Trace width (mm).")
    thickness_mm: float = Field(default=0.035, gt=0.0, description="Copper thickness (mm).")
    gap_mm: float | None = Field(default=None, gt=0.0, description="Partner gap (mm).")
    partner_width_mm: float | None = Field(default=None, gt=0.0, description="Partner width (mm).")
    partner_thickness_mm: float | None = Field(
        default=None, gt=0.0, description="Partner thickness (mm)."
    )
    partner_z_mm: float = Field(default=0.0, description="Partner bottom Z (mm).")
    undercut_mm: float = Field(default=0.0, ge=0.0, description="Etch undercut (mm).")
    current_a: float = Field(default=1.0, description="Excitation current (A).")
    current_polarity: Literal["opposite", "same"] = Field(
        default="opposite", description="Pair current polarity."
    )
    conductors: list[ConductorRectSpec] | None = Field(
        default=None, max_length=32, description="Explicit multi-conductor stack."
    )
    frequencies_hz: list[float] | None = Field(
        default=None, min_length=1, max_length=64, description="Frequencies (Hz)."
    )
    temp_c: float = Field(default=25.0, ge=-100.0, le=250.0, description="Copper temp (C).")
    roughness: Literal["smooth", "hvlp", "standard_ed"] = Field(
        default="smooth", description="Foil roughness preset."
    )
    roughness_model: Literal["huray", "groisse", "hammerstad"] = Field(
        default="huray", description="Roughness model."
    )
    rq_um: float | None = Field(default=None, ge=0.0, description="RMS roughness Rq (um).")
    boundary_mode: Literal["open", "dowell_1d"] = Field(
        default="open", description="Domain BC mode."
    )
    element_order: Literal[1, 2] = Field(default=2, description="FEM order (1=P1, 2=P2).")
    min_skin_layers: int = Field(default=3, ge=1, le=12, description="Layers per skin depth.")
    include_fields: bool = Field(default=False, description="Include 2D J_z(x, z) map.")


class PowerAcLossResponse(McpOutputModel):
    """Structured output for `eprjphys_power_ac_loss`."""

    ok: bool = True
class PowerProbePointRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_probe_point`."""

    x_mm: float = Field(description="X (mm).")
    y_mm: float = Field(description="Y (mm).")
    z_mm: float | None = Field(
        default=None, description="Optional Z coordinate (mm) for 3D solid or interlayer query."
    )
    time_s: float | None = Field(default=None, description="Optional transient timestamp (s).")
    snapshot_index: int | None = Field(
        default=None, ge=0, description="Optional transient snapshot index."
    )
    volume_key: str | None = Field(
        default=None, description="Optional trial volume_key returned by thermal_solve."
    )
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerLineProfileRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_line_profile`."""

    x0_mm: float = Field(description="X0 (mm).")
    y0_mm: float = Field(description="Y0 (mm).")
    x1_mm: float = Field(description="X1 (mm).")
    y1_mm: float = Field(description="Y1 (mm).")
    layer: str | None = Field(default=None, description="Layer.")
    n_samples: int = Field(default=64, ge=2, le=512, description="Samples.")
    z_mm: float | None = Field(
        default=None, description="Optional Z coordinate (mm) for 3D solid or interlayer query."
    )
    time_s: float | None = Field(default=None, description="Optional transient timestamp (s).")
    snapshot_index: int | None = Field(
        default=None, ge=0, description="Optional transient snapshot index."
    )
    volume_key: str | None = Field(
        default=None, description="Optional trial volume_key returned by thermal_solve."
    )
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerCrossSectionRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_cross_section`."""

    x0_mm: float = Field(description="X0 (mm).")
    y0_mm: float = Field(description="Y0 (mm).")
    x1_mm: float = Field(description="X1 (mm).")
    y1_mm: float = Field(description="Y1 (mm).")
    n_samples: int = Field(default=32, ge=2, le=512, description="Samples.")
    z_mm: float | None = Field(
        default=None, description="Optional Z coordinate (mm) to include a horizontal Z slice."
    )
    time_s: float | None = Field(default=None, description="Optional transient timestamp (s).")
    snapshot_index: int | None = Field(
        default=None, ge=0, description="Optional transient snapshot index."
    )
    volume_key: str | None = Field(
        default=None, description="Optional trial volume_key returned by thermal_solve."
    )
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerThermalSpatialResponse(McpOutputModel):
    """Structured output for thermal spatial query tools."""

    ok: bool = True
    board_ref: str | None = None



class PowerVia3dRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_via_3d`."""

    via_index: int | None = Field(default=None, ge=0, description="Via idx.")
    net: str | None = Field(default=None, description="Via net.")
    assumed_plating_um: float | None = Field(default=None, gt=0.0, description="Plating (um).")
    assumed_barrel_s_m: float = Field(default=5.8e7, gt=0.0, description="Barrel S/m.")
    assume_nominal_copper: bool = Field(default=False, description="Nominal Cu.")
    current_a: float | None = Field(default=None, description="Current (A).")
    levels: list[int] = Field(default=[1, 2, 4], min_length=1, max_length=4, description="Levels.")
    unconnected_inner_pads: Literal["antipad", "nfp"] = Field(
        default="antipad", description="Inner pads."
    )
    coupled_thermal: bool = Field(default=False, description="Self-heat.")
    ambient_temp_c: float = Field(default=25.0, description="Ambient (C).")
    h_conv_w_per_m2k: float = Field(default=10.0, gt=0.0, description="Conv h.")
    fields: bool = Field(default=False, description="3D fields.")


class PowerVia3dResponse(McpOutputModel):
    """Structured output for `eprjphys_power_via_3d`."""

    ok: bool = True
    board_ref: str | None = None


class PowerThermalVolumeRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_volume`."""

    refdes: str | None = Field(default=None, description="Refdes.")
    pins: list[str] | None = Field(default=None, description="Pins.")
    bounds_mm: list[float] | None = Field(
        default=None, min_length=4, max_length=4, description="Box [x0,y0,x1,y1]."
    )
    side_mm: float = Field(default=6.0, gt=0.0, description="ROI side (mm).")
    power_w: float = Field(default=0.5, gt=0.0, description="Power (W).")
    ambient_c: float = Field(default=25.0, description="Ambient (C).")
    lateral_bc: Literal["adiabatic", "robin_25d", "dirichlet_25d"] = Field(
        default="robin_25d", description="Lateral BC."
    )
    emissivity: float = Field(default=0.85, ge=0.0, le=1.0, description="Emissivity.")
    include_radiation: bool = Field(default=True, description="Radiation.")
    include_vias: bool = Field(default=True, description="Vias.")
    assume_nominal_materials: bool = Field(default=False, description="Nominal mats.")
    levels: list[int] = Field(default=[1, 2, 3], min_length=1, max_length=4, description="Levels.")
    fields: bool = Field(default=False, description="3D fields.")


class PowerThermalVolumeResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_volume`."""

    ok: bool = True
    board_ref: str | None = None


class PowerStepContactRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_step_contact`."""

    refdes: str = Field(min_length=1, description="Refdes.")
    step_path: str | None = Field(
        default=None, description="STEP path.", json_schema_extra=path_extra()
    )
    pins: list[str] | None = Field(default=None, description="Pins.")
    solid_pins: dict[str, str] | None = Field(default=None, description="Solid->pin map.")
    bond_material: Literal["solder", "tim"] = Field(default="solder", description="Bond mat.")
    bond_thickness_um: float = Field(default=50.0, gt=0.0, description="Bond um.")
    bond_k_w_mk: float = Field(default=50.0, gt=0.0, description="Bond k.")
    void_fraction: float = Field(default=0.0, ge=0.0, lt=0.5, description="Void frac.")
    power_w: float = Field(default=1.0, gt=0.0, description="Power (W).")
    allow_partial_pins: bool = Field(default=False, description="Partial pins.")
    allow_curved_edges: bool = Field(default=True, description="Curved edges.")


class PowerStepContactResponse(McpOutputModel):
    """Structured output for `eprjphys_power_step_contact`."""

    ok: bool = True
    board_ref: str | None = None


class PowerMultiphysicsRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_multiphysics`."""

    workflow: str = Field(default="steady_thermal", description="Mode.")
    component_powers_w: dict[str, float] | None = Field(default=None, description="P(W).")
    heat_sources_json: str | None = Field(default=None, description="Heat.")
    ports_json: str | None = Field(default=None, description="Ports.")
    case_json: str | None = Field(default=None, description="Case.")
    nx: int = Field(default=24, description="X.")
    ny: int = Field(default=24, description="Y.")
    current_a: float | None = Field(default=None, description="I.")
    t_amb_c: float = Field(default=25.0, description="Amb.")
    t_init_c: float | None = Field(default=None, description="Init.")
    h_top_w_m2k: float = Field(default=18.0, description="h top.")
    h_bot_w_m2k: float = Field(default=18.0, description="h bot.")
    waveform: str = Field(default="step", description="Wave.")
    t_end_s: float = Field(default=12.0, description="End.")
    n_steps: int = Field(default=12, description="Steps.")
    time_scheme: str = Field(default="backward_euler", description="Scheme.")
    demo_synthetic: bool | None = Field(default=None, description="Demo.")
    allow_auto_ports: bool = Field(default=False, description="Auto.")
    memory_budget_mb: float = Field(default=2048.0, description="RAM.")
    low_precision_opt_in: bool = Field(default=False, description="Low.")


class PowerMultiphysicsResponse(McpOutputModel):
    """Structured output for `eprjphys_power_multiphysics`."""

    ok: bool = True
    board_ref: str | None = None


__all__ = [
    "ConductorRectSpec",
    "PadSinkSpec",
    "PowerAcLossRequest",
    "PowerAcLossResponse",
    "PowerAnalysisBaseRequest",
    "PowerCrossSectionRequest",
    "PowerFieldStudyResponse",
    "PowerHeatmapRequest",
    "PowerHeatmapResponse",
    "PowerLineProfileRequest",
    "PowerZprofileRequest",
    "PowerMarginsRequest",
    "PowerCrosstalkRequest",
    "PowerIntegrityResponse",
    "PowerPdntargetRequest",
    "PowerProbePointRequest",
    "PowerResistanceRequest",
    "PowerResistanceResponse",
    "PowerScreeningMixin",
    "PowerSolveRequest",
    "PowerSolveResponse",
    "PowerMultiphysicsRequest",
    "PowerMultiphysicsResponse",
    "PowerThermalCatalogRequest",
    "PowerThermalCatalogResponse",
    "PowerThermalSolveRequest",
    "PowerThermalSolveResponse",
    "PowerThermalSpatialResponse",
    "PowerTriageRequest",
    "PowerTriageResponse",
    "PowerViastudyRequest",
    "RoiBcModeLiteral",
    "ThermalTrialDeviceSpec",
    "PowerStepContactRequest",
    "PowerStepContactResponse",
    "PowerThermalVolumeRequest",
    "PowerThermalVolumeResponse",
    "PowerVia3dRequest",
    "PowerVia3dResponse",
]
