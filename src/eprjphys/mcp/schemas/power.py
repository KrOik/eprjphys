"""Pydantic v2 request and response schemas for the `power` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import AliasChoices, Field, NonNegativeFloat, StrictFloat

from eprjphys.mcp.schemas.board import PadPairSpec, ProbeResponseDetail
from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
)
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

    intent_path: str | None = Field(default=None, description="Intent YAML.")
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

    output_html: str = Field(min_length=1, description="Output .html path.")


class PowerHeatmapResponse(McpOutputModel):
    """Structured output for `eprjphys_power_heatmap`."""

    ok: bool = True
    board_ref: str | None = None


class PowerPdntargetRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_pdn_target`."""

    intent_path: str | None = Field(default=None, description="Intent YAML.")
    config: TargetOptions | None = Field(default=None, description="Target options.")


class PowerIntegrityRequest(BoardSourceMixin):
    """Shared input schema for `zprofile`, `margins`, and `crosstalk` power integrity tools."""

    intent_path: str | None = Field(default=None, description="Intent YAML.")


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

    intent_path: str | None = Field(default=None, description="Power-intent YAML.")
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

    intent_path: str | None = Field(default=None, description="Intent YAML.")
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
    after_board_path: str | None = Field(default=None, min_length=1, description="2nd PCB path.")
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


class ThermalTrialDeviceSpec(McpRequestModel):
    """Device heat-source and JEDEC 2R override entry for `eprjphys_power_thermal_solve`."""

    refdes: str = Field(min_length=1, description="Refdes.")
    dissipation_w: float | None = Field(
        default=None, ge=0.0, le=100000.0, strict=True, description="Device heat (W)."
    )
    output_current_a: float | None = Field(
        default=None, ge=0.0, le=100000.0, strict=True, description="LDO Iout (A)."
    )
    operating_current_a: float | None = Field(
        default=None, gt=0, strict=True, description="Actual device load (A), RMS for I²R."
    )
    operating_voltage_v: float | None = Field(
        default=None, gt=0, strict=True, description="Voltage at a single-rail load (V)."
    )
    resistance_ohm: float | None = Field(
        default=None, gt=0, strict=True, description="Series resistance or RDS(on) (Ω)."
    )
    package_family: str | None = Field(default=None, description="Package family.")
    footprint_size_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Body [w, h] (mm)."
    )
    layer: str | None = Field(default=None, description="Layer.")
    theta_ja_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rja (C/W)."
    )
    theta_jb_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rjb (C/W)."
    )
    theta_jc_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rjc (C/W)."
    )
    heatsink_rth_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Heatsink Rth (C/W)."
    )
    tj_max_c: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Max Tj (C)."
    )
    pad_heat_only: bool = Field(default=False, description="Pad heat only.")
    use_package_model: bool = Field(default=False, description="Use a documented 2R model.")
    thermal_model_source: str | None = Field(
        default=None, max_length=512, description="Model source."
    )


class PowerThermalCatalogRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_catalog`."""

    intent_path: str | None = Field(default=None, description="Power-intent YAML.")


class PowerThermalCatalogResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_catalog`."""

    ok: bool = True
    board_ref: str | None = None


class PowerThermalSolveRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_thermal_solve`."""

    intent_path: str | None = Field(default=None, description="Intent YAML.")
    devices: list[ThermalTrialDeviceSpec] | None = Field(
        default=None, description="Selected heat sources. Omit for enabled catalog inputs."
    )
    ambient_temp_c: float = Field(default=25.0, ge=-40.0, le=150.0, description="Ambient (C).")
    dx_mm: float = Field(default=0.5, ge=0.05, le=5.0, description="Pitch (mm).")
    convection: Literal["horizontal", "vertical", "forced", "constant"] = Field(
        default="horizontal", description="Convection."
    )
    airflow: float | None = Field(
        default=None,
        ge=0.0,
        le=50.0,
        validation_alias=AliasChoices("airflow", "airflow_m_per_s"),
        description="Airflow (m/s).",
    )
    airflow_side: Literal["both", "top", "bottom"] = Field(
        default="both", description="Air side."
    )
    airflow_char_length_mm: float | None = Field(
        default=None, ge=1.0, le=2000.0, description="Char L (mm)."
    )
    h_conv_top_w_per_m2k: float | None = Field(
        default=None, ge=1.0, le=2000.0, description="Top h."
    )
    h_conv_bottom_w_per_m2k: float | None = Field(
        default=None, ge=1.0, le=2000.0, description="Bot h."
    )
    radiation: bool = Field(default=True, description="Radiation.")
    emissivity: float = Field(default=0.85, ge=0.0, le=1.0, description="Emissivity.")
    copper: bool = Field(default=True, description="Copper.")
    vias: bool = Field(default=True, description="Vias.")
    edge_cooling: bool = Field(default=True, description="Edge cooling.")
    connector_cooling: bool = Field(default=False, description="Conn cooling.")
    connector_conductance_w_per_k: dict[str, NonNegativeFloat] | None = Field(
        default=None, description="Conn G (W/K)."
    )
    small_board_convection: bool | None = Field(
        default=None, description="Plate correlation."
    )
    joule: bool = Field(default=False, strict=True, description="Add copper heat at current_a.")
    net: str | None = Field(default=None, description="Rail net.")
    voltage_v: float | None = Field(default=None, gt=0.0, description="Rail V.")
    current_a: float | None = Field(
        default=None, gt=0.0, strict=True, description="Actual rail current for Joule heat (A)."
    )
    source_refs: list[str] | None = Field(default=None, description="Sources.")
    sink_refs: list[str] | None = Field(default=None, description="Loads.")
    sink_currents: dict[str, StrictFloat] | None = Field(None, description="Sink I (A).")
    sink_weights: dict[str, StrictFloat] | None = Field(None, description="Sink weights.")
    mesh_check: bool = Field(default=False, description="Mesh check.")
    mesh_tolerance_c: float = Field(default=1.0, ge=0.01, le=5.0, description="Mesh tol (C).")
    all_layers: bool = Field(default=False, description="All layers.")
    include_fields: bool = Field(default=False, description="2D fields.")


class PowerThermalSolveResponse(McpOutputModel):
    """Structured output for `eprjphys_power_thermal_solve`."""

    ok: bool = True
    board_ref: str | None = None


__all__ = [
    "PadSinkSpec",
    "PowerAnalysisBaseRequest",
    "PowerFieldStudyResponse",
    "PowerHeatmapRequest",
    "PowerHeatmapResponse",
    "PowerZprofileRequest",
    "PowerMarginsRequest",
    "PowerCrosstalkRequest",
    "PowerIntegrityResponse",
    "PowerPdntargetRequest",
    "PowerResistanceRequest",
    "PowerResistanceResponse",
    "PowerScreeningMixin",
    "PowerSolveRequest",
    "PowerSolveResponse",
    "PowerThermalCatalogRequest",
    "PowerThermalCatalogResponse",
    "PowerThermalSolveRequest",
    "PowerThermalSolveResponse",
    "PowerTriageRequest",
    "PowerTriageResponse",
    "PowerViastudyRequest",
    "RoiBcModeLiteral",
    "ThermalTrialDeviceSpec",
]
