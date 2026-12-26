"""Pydantic v2 request and response schemas for the `power` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.schemas.board import PadPairSpec, ProbeResponseDetail
from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    IndexedBoardSourceMixin,
    McpOutputModel,
    McpRequestModel,
)
from eprjphys.solvers.pad_probes import DEFAULT_GRID_CELLS, MAX_GRID_CELLS, MAX_PAIRS, MAX_PARTS

from .field_inputs import TrialOptions
from .power_inputs import MarginOptions, NoiseOptions, ProfileOptions, TargetOptions

RoiBcModeLiteral = Literal["flux_matched", "dirichlet", "schur"]


class PadSinkSpec(McpRequestModel):
    """Current sink terminal specification (`REF.PIN` + Amps) for `eprjphys_power_resistance`."""

    pad: str = Field(min_length=1, description="Load pad label in REF.PIN format.")
    current_a: float = Field(
        ge=1e-9,
        le=1e6,
        description="Sink current drawn at this pad in Amps.",
    )


class PowerScreeningMixin(BoardSourceMixin):
    """Optional DC IR-drop and thermal screening budget limits."""

    max_ir_drop_mv: float | None = Field(
        default=None,
        gt=0.0,
        description="Max allowed DC drop (mV).",
    )
    drop_pct: float | None = Field(
        default=None,
        gt=0.0,
        description="Allowed drop (% of nominal V).",
    )
    max_trace_rise_c: float | None = Field(
        default=None,
        gt=0.0,
        description="Max trace temp rise (C).",
    )
    max_via_rise_c: float | None = Field(
        default=None,
        gt=0.0,
        description="Max via temp rise (C).",
    )
    max_density_a_mm2: float | None = Field(
        default=None,
        gt=0.0,
        description="Max current density (A/mm^2).",
    )


class PowerAnalysisBaseRequest(BoardSourceMixin):
    """Shared 2.5D DC IR / coupled electro-thermal solver parameters."""

    intent_path: str | None = Field(
        default=None,
        description="Path to power-intent.yaml.",
    )
    net: str | None = Field(
        default=None,
        description="Rail net (auto-selected if omitted).",
    )
    source_refs: list[str] | None = Field(
        default=None,
        description="Source refdes override.",
    )
    sink_refs: list[str] | None = Field(
        default=None,
        description="Load refdes override.",
    )
    voltage_v: float | None = Field(
        default=None,
        description="Nominal rail V.",
    )
    current_a: float | None = Field(
        default=None,
        description="Total load I (A).",
    )
    sink_currents: dict[str, float] | None = Field(
        default=None,
        description="Sink currents (A) by refdes.",
    )
    sink_weights: dict[str, float] | None = Field(
        default=None,
        description="Sink sharing weights.",
    )
    device_powers_w: dict[str, float] | None = Field(
        default=None,
        description="Device dissipation (W) by refdes.",
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="FVM mesh pitch (mm).",
    )
    coupled: bool = Field(
        default=False,
        description="Enable coupled electro-thermal solve.",
    )
    ambient_temp_c: float | None = Field(
        default=None,
        description="Ambient temp (C).",
    )
    skip_return_path: bool = Field(
        default=False,
        description="Skip return-path split scan.",
    )
    include_loop_gnd: bool = Field(
        default=False,
        description="Include return GND plane drop.",
    )
    gnd_net: str | None = Field(
        default=None,
        description="Return GND net.",
    )
    roi_zoom: bool = Field(
        default=False,
        description="Refine ROI mesh around hotspots.",
    )
    roi_bc_mode: RoiBcModeLiteral = Field(
        default="flux_matched",
        description="ROI boundary mode.",
    )
    calibrate_vias: bool = Field(
        default=False,
        description="Calibrate via contact resistance.",
    )
    port_radius_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Circular DC port radius (mm).",
    )
    roi_dx_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Refined ROI pitch (mm).",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="JLCPCB stackup preset ID.",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=200,
        description="Max inline hotspots/vias.",
    )


class PowerSolveRequest(PowerAnalysisBaseRequest, PowerScreeningMixin):
    """Input schema for `eprjphys_power_solve`."""


class PowerSolveResponse(McpOutputModel):
    """Structured output for `eprjphys_power_solve`."""

    ok: bool = True
    board_name: str | None = None
    target_net: str | None = None
    max_ir_drop_mv: float | None = None
    effective_resistance_mohm: float | None = None
    board_ref: str | None = None


class PowerHeatmapRequest(PowerAnalysisBaseRequest):
    """Input schema for `eprjphys_power_heatmap`."""

    output_html: str = Field(
        min_length=1,
        description="Destination path (.html or .htm) for the interactive offline heatmap report.",
    )


class PowerHeatmapResponse(McpOutputModel):
    """Structured output for `eprjphys_power_heatmap`."""

    ok: bool = True
    board_name: str | None = None
    target_net: str | None = None
    output_html: str | None = None
    board_ref: str | None = None


class PowerPdntargetRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_pdn_target`."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )
    config: TargetOptions | None = Field(
        default=None,
        description="Frequency sweep and per-load impedance limits.",
    )


class PowerIntegrityRequest(BoardSourceMixin):
    """Shared input schema for `zprofile`, `margins`, and `crosstalk` power integrity tools."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml.",
    )


class PowerZprofileRequest(PowerIntegrityRequest):
    config: ProfileOptions | None = Field(
        None, description="Load probe, material properties and impedance sweep."
    )


class PowerMarginsRequest(PowerIntegrityRequest):
    config: MarginOptions | None = Field(
        None, description="Voltage tolerance, transient loads and switching ripple."
    )


class PowerCrosstalkRequest(PowerIntegrityRequest):
    config: NoiseOptions | None = Field(
        None, description="Switching sources, victim nets and receiver models."
    )


class PowerIntegrityResponse(McpOutputModel):
    """Structured output for `pdntarget`, `zprofile`, `margins`, and `crosstalk`."""

    ok: bool = True
    board_ref: str | None = None


class PowerTriageRequest(PowerScreeningMixin):
    """Input schema for `eprjphys_power_scan`."""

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
        description="Run coupled 2.5D electro-thermal solve per rail.",
    )
    ambient_temp_c: float = Field(
        default=25.0,
        description="Ambient temperature in Celsius.",
    )
    include_loop_gnd: bool = Field(
        default=False,
        description="Include ground return plane loop IR drop per rail.",
    )
    max_rails: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="Maximum number of candidate power rails to scan (1..100).",
    )


class PowerTriageResponse(McpOutputModel):
    """Structured output for `eprjphys_power_scan`."""

    ok: bool = True
    board_name: str | None = None
    scanned_count: int | None = None
    rails: list[dict[str, Any]] | None = None
    board_ref: str | None = None


class PowerViastudyRequest(BoardSourceMixin):
    """Input schema for `eprjphys_power_via_study`."""

    intent_path: str | None = Field(
        default=None,
        description="Optional path to power-intent.yaml (overrides config.intent_path).",
    )
    config: TrialOptions | None = Field(
        None, description="DC rail, explicit via or copper edits, or a joint edit search."
    )


class PowerFieldStudyResponse(McpOutputModel):
    """Structured output for `eprjphys_power_via_study`."""

    ok: bool = True
    board_ref: str | None = None


class PowerResistanceRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_power_resistance`."""

    response_detail: ProbeResponseDetail = Field(
        default="compact",
        description="Detail tier ('changes' needs second board).",
    )
    after_board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Second PCB path for comparison.",
    )
    after_board_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Second c_* handle for comparison.",
    )
    after_pcb_index: int | None = Field(
        default=None,
        ge=1,
        description="1-based PCB index on after_board_path.",
    )
    pairs: list[PadPairSpec] | None = Field(
        default=None,
        max_length=MAX_PAIRS,
        description="Independent REF.PIN pairs.",
    )
    current_a: float | None = Field(
        default=None,
        ge=1e-9,
        le=1e6,
        description="Test current per pair (A).",
    )
    sources: list[str] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Equipotential source REF.PIN pads.",
    )
    sinks: list[PadSinkSpec] | None = Field(
        default=None,
        max_length=MAX_PARTS,
        description="Simultaneous sink REF.PIN pads and currents.",
    )
    dx_mm: float = Field(
        default=0.15,
        ge=0.001,
        le=10.0,
        description="FVM mesh pitch (mm).",
    )
    grid_origin_mm: list[float] | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        description="Shared grid origin [x_mm, y_mm].",
    )
    port_radius_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Circular contact radius (mm).",
    )
    check_dx_mm: float | None = Field(
        default=None,
        ge=0.001,
        le=10.0,
        description="Finer mesh pitch (mm) for sensitivity check.",
    )
    max_grid_cells: int = Field(
        default=DEFAULT_GRID_CELLS,
        ge=1,
        le=MAX_GRID_CELLS,
        description="Max cells per grid.",
    )
    temp_c: float = Field(
        default=25.0,
        ge=-100.0,
        le=250.0,
        description="Copper temp (C).",
    )


class PowerResistanceResponse(McpOutputModel):
    """Structured output for `eprjphys_power_resistance`."""

    ok: bool = True
    board_name: str | None = None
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
    "PowerTriageRequest",
    "PowerTriageResponse",
    "PowerViastudyRequest",
    "RoiBcModeLiteral",
]
