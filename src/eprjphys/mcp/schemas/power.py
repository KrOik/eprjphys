"""Pydantic v2 request and response schemas for the `power` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import Field, NonNegativeFloat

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

    max_ir_drop_mv: float | None = Field(default=None, gt=0.0, description="Max drop (mV).")
    drop_pct: float | None = Field(default=None, gt=0.0, description="Max drop (%).")
    max_trace_rise_c: float | None = Field(default=None, gt=0.0, description="Max trace dT (C).")
    max_via_rise_c: float | None = Field(default=None, gt=0.0, description="Max via dT (C).")
    max_density_a_mm2: float | None = Field(default=None, gt=0.0, description="Max J (A/mm^2).")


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
        default=None, description="Device P (W)."
    )
    dx_mm: float = Field(default=0.5, gt=0.0, description="Pitch (mm).")
    coupled: bool = Field(default=False, description="Coupled thermal.")
    ambient_temp_c: float | None = Field(
        default=None, ge=-40.0, le=150.0, description="Ambient (C)."
    )
    skip_return_path: bool = Field(default=False, description="Skip return scan.")
    include_loop_gnd: bool = Field(default=False, description="Loop GND drop.")
    gnd_net: str | None = Field(default=None, description="GND net.")
    roi_zoom: bool = Field(default=False, description="Refine ROI.")
    roi_bc_mode: RoiBcModeLiteral = Field(default="flux_matched", description="ROI BC.")
    calibrate_vias: bool = Field(default=False, description="Calibrate vias.")
    port_radius_mm: float | None = Field(default=None, gt=0.0, description="Port R (mm).")
    roi_dx_mm: float | None = Field(default=None, gt=0.0, description="ROI pitch (mm).")
    stackup_preset: str | None = Field(default=None, description="Stackup ID.")
    limit: int = Field(default=10, ge=1, le=200, description="Max rows.")


class PowerSolveRequest(PowerAnalysisBaseRequest, PowerScreeningMixin):
    """Input schema for `eprjphys_power_solve`."""

    convection: Literal["horizontal", "vertical", "forced", "constant"] | None = Field(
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
        description="Detail ('changes' needs 2nd PCB).",
    )
    after_board_path: str | None = Field(
        default=None, min_length=1, description="2nd PCB path.", json_schema_extra=path_extra()
    )
    after_board_ref: str | None = Field(default=None, min_length=1, description="2nd c_* ref.")
    after_pcb_index: int | None = Field(default=None, ge=1, description="2nd PCB index.")
    pairs: list[PadPairSpec] | None = Field(
        default=None, max_length=MAX_PAIRS, description="REF.PIN pairs."
    )
    current_a: float | None = Field(default=None, ge=1e-9, le=1e6, description="Pair I (A).")
    sources: list[str] | None = Field(
        default=None, max_length=MAX_PARTS, description="Source pads."
    )
    sinks: list[PadSinkSpec] | None = Field(
        default=None, max_length=MAX_PARTS, description="Sink pads."
    )
    dx_mm: float = Field(default=0.15, ge=0.001, le=10.0, description="Pitch (mm).")
    grid_origin_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Origin [x, y] (mm)."
    )
    port_radius_mm: float | None = Field(default=None, gt=0.0, description="Port R (mm).")
    check_dx_mm: float | None = Field(
        default=None, ge=0.001, le=10.0, description="Check pitch (mm)."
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


class PowerThermalSolveRequest(ThermalSolveOptions, BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_solve`."""

    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerThermalSolveResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_solve`."""

    ok: bool = True
    board_ref: str | None = None


class PowerProbePointRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_probe_point`."""

    x_mm: float = Field(description="Board X coordinate (mm).")
    y_mm: float = Field(description="Board Y coordinate (mm).")
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerLineProfileRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_line_profile`."""

    x0_mm: float = Field(description="Start X coordinate (mm).")
    y0_mm: float = Field(description="Start Y coordinate (mm).")
    x1_mm: float = Field(description="End X coordinate (mm).")
    y1_mm: float = Field(description="End Y coordinate (mm).")
    layer: str | None = Field(default=None, description="Copper layer name (defaults to top).")
    n_samples: int = Field(default=64, ge=2, le=512, description="Number of samples (2..512).")
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerCrossSectionRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_cross_section`."""

    x0_mm: float = Field(description="Start X coordinate (mm).")
    y0_mm: float = Field(description="Start Y coordinate (mm).")
    x1_mm: float = Field(description="End X coordinate (mm).")
    y1_mm: float = Field(description="End Y coordinate (mm).")
    n_samples: int = Field(default=32, ge=2, le=512, description="Number of samples (2..512).")
    intent_path: str | None = Field(
        default=None, description="Intent YAML.", json_schema_extra=path_extra()
    )


class PowerThermalSpatialResponse(McpOutputModel):
    """Structured output for thermal spatial query tools."""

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
]
