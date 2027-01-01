"""Pydantic v2 request and response schemas for the `signal` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import Field, model_validator

from eprjphys.mcp.schemas.common import BoardSourceMixin, McpOutputModel, path_extra

from .field_inputs import Aggressor, LoopOptions, Victim
from .study_inputs import (
    CouplingOptions,
    ExposureOptions,
    FabBandOptions,
    NetlistOptions,
    TradeoffOptions,
    WaveformOptions,
)

CoverageScopeLiteral = Literal["all_non_ground", "high_speed_only"]
ImpedanceSolverLiteral = Literal["auto", "formula", "field_2d"]
SweepSolverLiteral = Literal["auto", "direct", "krylov"]


class SignalCoverageRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_coverage`."""

    scope: CoverageScopeLiteral | None = Field(
        default=None,
        description="Net scope.",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Target signal nets.",
    )
    ground_nets: list[str] | None = Field(
        default=None,
        description="Reference ground nets.",
    )
    pixel_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Raster pitch (mm).",
    )
    target_distance_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Max return distance (mm).",
    )
    ground_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="GND r (mm).",
    )
    power_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="PWR r (mm).",
    )
    f_max_mhz: float | None = Field(
        default=None,
        gt=0.0,
        description="Max signal frequency (MHz).",
    )
    rise_time_ns: float | None = Field(
        default=None,
        gt=0.0,
        description="10-90% rise time (ns).",
    )
    include_fields: bool | None = Field(
        default=None,
        description="Dist maps.",
    )


class SignalCoverageResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_coverage`."""

    ok: bool = True
    board: str | None = None
    board_ref: str | None = None


class SignalStudyRequest(BoardSourceMixin):
    """Shared input schema for SI board studies (`fabband`, `waveform`, `xtalk`, etc.)."""

    intent_path: str | None = Field(
        default=None,
        description="Intent YAML.",
        json_schema_extra=path_extra(),
    )
    nets: list[str] | None = Field(
        default=None,
        description="Signal nets.",
    )


class SignalFabbandRequest(SignalStudyRequest):
    config: FabBandOptions | None = Field(
        None, description="Fabband opts."
    )


class SignalWaveformRequest(SignalStudyRequest):
    config: WaveformOptions | None = Field(
        None, description="Channel opts."
    )


class SignalXtalkRequest(SignalStudyRequest):
    config: CouplingOptions | None = Field(
        None, description="Xtalk opts."
    )


class SignalExposureRequest(SignalStudyRequest):
    config: ExposureOptions | None = Field(
        None, description="Exposure opts."
    )


class SignalTradeoffRequest(SignalStudyRequest):
    config: TradeoffOptions | None = Field(
        None, description="Tradeoff opts."
    )

    @model_validator(mode="after")
    def check_pair(self):
        pair = self.config.pair if self.config else None
        if pair is not None and self.nets is not None:
            raise ValueError("Select the pair once, with nets or config.pair.")
        selected = pair if pair is not None else self.nets
        if not selected or len(selected) != 2 or len(set(selected)) != 2:
            raise ValueError("Specify two distinct routed nets.")
        return self


class SignalNetlistRequest(SignalStudyRequest):
    config: NetlistOptions | None = Field(
        None, description="Netlist opts."
    )


class SignalStudyResponse(McpOutputModel):
    """Structured output for SI board studies."""

    ok: bool = True
    board: str | None = None
    study: str | None = None
    board_ref: str | None = None


class SignalImpedanceRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_impedance`."""

    board_source_alternatives = ("calc_width_mm", "solve_width")

    nets: list[str] | None = Field(
        default=None,
        description="Signal nets to scan.",
    )
    default_er: float = Field(
        default=4.2,
        gt=0.0,
        description="Fallback Er.",
    )
    se_target_ohm: float = Field(
        default=50.0,
        gt=0.0,
        description="Target Z0 (ohm).",
    )
    tolerance_pct: float = Field(
        default=10.0,
        gt=0.0,
        description="Impedance tolerance (%).",
    )
    max_skew_ps: float = Field(
        default=15.0,
        ge=0.0,
        description="Max intra-pair skew (ps).",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Max items.",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="JLCPCB stackup preset ID.",
    )
    auto_detect_stackup: bool = Field(
        default=True,
        description="Auto stackup.",
    )
    include_soldermask: bool = Field(
        default=True,
        description="Model outer solder mask.",
    )
    detect_cpwg: bool = Field(
        default=True,
        description="Detect CPWG.",
    )
    solver: ImpedanceSolverLiteral = Field(
        default="formula",
        description="Cross-section solver.",
    )
    include_fab_band: bool = Field(
        default=False,
        description="Fab band.",
    )
    calc_width_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Width (mm).",
    )
    solve_width: bool = Field(
        default=False,
        description="SE Z target.",
    )
    differential: bool = Field(
        default=False,
        description="Diff Z target.",
    )
    spacing_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Gap (mm).",
    )
    coplanar_gap_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="CPWG gap (mm).",
    )
    signal_layer: int = Field(
        default=1,
        ge=1,
        description="Layer (1-based).",
    )
    topology: str | None = Field(
        default=None,
        description="Topology.",
    )


class SignalImpedanceResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_impedance`."""

    ok: bool = True
    board_ref: str | None = None
    calculator_mode: str | None = None


class SignalLoopstudyRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_return_study`."""

    intent_path: str | None = Field(
        default=None,
        description="Intent YAML.",
        json_schema_extra=path_extra(),
    )
    config: LoopOptions | None = Field(
        None,
        description="Return opts.",
    )


class SignalFieldStudyResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_return_study`."""

    ok: bool = True
    board_ref: str | None = None


class SignalGndnoiseRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_ground_noise`."""

    intent_path: str | None = Field(
        default=None,
        description="Path to power-intent.yaml.",
        json_schema_extra=path_extra(),
    )
    gnd_net: str | None = Field(
        default=None,
        description="GND net.",
    )
    identify_only: bool = Field(
        default=False,
        description="List ports.",
    )
    f_min_hz: float = Field(
        default=10000.0,
        gt=0.0,
        description="Sweep start (Hz).",
    )
    f_max_hz: float = Field(
        default=300000000.0,
        gt=0.0,
        description="Sweep stop (Hz).",
    )
    n_points: int = Field(
        default=33,
        ge=7,
        le=81,
        description="Log sweep points.",
    )
    dx_mm: float = Field(
        default=1.5,
        gt=0.0,
        description="Mesh cell pitch (mm).",
    )
    ambient_temp_c: float = Field(
        default=25.0,
        description="Copper temp (C).",
    )
    include_skin_effect: bool = Field(
        default=True,
        description="Model AC skin effect.",
    )
    include_inductance: bool = Field(
        default=True,
        description="Model partial inductance.",
    )
    include_plane_capacitance: bool = Field(
        default=True,
        description="Plane C.",
    )
    include_decaps: bool = Field(
        default=True,
        description="Model mounted decaps.",
    )
    include_trace_mutual: bool = Field(
        default=True,
        description="Model trace-plane mutual L.",
    )
    max_ac_cells: int | None = Field(
        default=None,
        ge=500,
        le=30000,
        description="Max AC mesh cells.",
    )
    sweep_solver: SweepSolverLiteral | None = Field(
        default=None,
        description="Linear AC solver.",
    )
    max_refinement_points: int | None = Field(
        default=None,
        ge=0,
        le=32,
        description="Peak refinement budget.",
    )
    aggressors: list[Aggressor] | None = Field(
        default=None,
        description="Explicit aggressor ports.",
    )
    victims: list[Victim] | None = Field(
        default=None,
        description="Explicit victim ports.",
    )


class SignalGndnoiseResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_ground_noise`."""

    ok: bool = True
    board_ref: str | None = None


class SignalFoilAcRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_foil_ac`."""

    net: str = Field(min_length=1, description="Net.")
    frequency_hz: float = Field(default=1e7, ge=0.0, description="Freq (Hz).")
    current_rms_a: float = Field(default=1.0, gt=0.0, description="I RMS (A).")
    temp_c: float = Field(default=25.0, ge=-55.0, le=250.0, description="Temp (C).")
    roughness_model: Literal["huray", "groisse", "hammerstad", "smooth"] = Field(
        default="huray", description="Rough model."
    )
    roughness: Literal["smooth", "hvlp", "standard_ed"] = Field(
        default="hvlp", description="Foil preset."
    )
    include_nearby_conductors: bool = Field(default=True, description="Neighbors.")
    include_fields: bool = Field(default=False, description="2D fields.")
    include_convergence: bool = Field(default=False, description="Grid conv.")


class SignalFoilAcResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_foil_ac`."""

    ok: bool = True
    board_ref: str | None = None


class SignalIbisBoundaryRequest(BoardSourceMixin):
    """Input schema for `eprjphys_signal_ibis_boundary`."""

    board_source_alternatives = ("ibis_path", "ibis_text")

    net: str | None = Field(default=None, description="Net.")
    ibis_path: str | None = Field(
        default=None, description=".ibs path.", json_schema_extra=path_extra()
    )
    ibis_text: str | None = Field(default=None, description="IBIS text.")
    model_name: str | None = Field(default=None, description="Model name.")
    corners: list[Literal["min", "typ", "max"]] = Field(
        default=["min", "typ", "max"], min_length=1, description="Corners."
    )
    load_ohm: float = Field(default=50.0, gt=0.0, description="Load (ohm).")
    load_v: float = Field(default=0.0, description="Load V (V).")
    frequency_hz: float = Field(default=1e8, ge=0.0, description="Freq (Hz).")
    include_package: bool = Field(default=True, description="Pkg RLC.")
    temp_c: float = Field(default=20.0, description="Temp (C).")


class SignalIbisBoundaryResponse(McpOutputModel):
    """Structured output for `eprjphys_signal_ibis_boundary`."""

    ok: bool = True
    board_ref: str | None = None


__all__ = [
    "CoverageScopeLiteral",
    "ImpedanceSolverLiteral",
    "SignalCoverageRequest",
    "SignalCoverageResponse",
    "SignalFieldStudyResponse",
    "SignalFoilAcRequest",
    "SignalFoilAcResponse",
    "SignalGndnoiseRequest",
    "SignalGndnoiseResponse",
    "SignalIbisBoundaryRequest",
    "SignalIbisBoundaryResponse",
    "SignalImpedanceRequest",
    "SignalImpedanceResponse",
    "SignalLoopstudyRequest",
    "SignalFabbandRequest",
    "SignalWaveformRequest",
    "SignalXtalkRequest",
    "SignalExposureRequest",
    "SignalTradeoffRequest",
    "SignalNetlistRequest",
    "SignalStudyResponse",
    "SweepSolverLiteral",
]
