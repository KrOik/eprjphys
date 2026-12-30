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
        description="Net scope ('all_non_ground' or 'high_speed_only').",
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
        description="Max ground stitch radius (mm).",
    )
    power_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Max power pour transition radius (mm).",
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
        description="Include spatial distance maps.",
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
        description="Optional path to power-intent.yaml.",
        json_schema_extra=path_extra(),
    )
    nets: list[str] | None = Field(
        default=None,
        description="Optional list of target signal nets.",
    )


class SignalFabbandRequest(SignalStudyRequest):
    config: FabBandOptions | None = Field(
        None, description="Process tolerances, stackup comparison and field output."
    )


class SignalWaveformRequest(SignalStudyRequest):
    config: WaveformOptions | None = Field(
        None, description="Channel model, equalization, jitter and eye budgets."
    )


class SignalXtalkRequest(SignalStudyRequest):
    config: CouplingOptions | None = Field(
        None, description="Aggressor excitation and coupling thresholds."
    )


class SignalExposureRequest(SignalStudyRequest):
    config: ExposureOptions | None = Field(
        None, description="Exposure sources, search radius and coupling thresholds."
    )


class SignalTradeoffRequest(SignalStudyRequest):
    config: TradeoffOptions | None = Field(
        None, description="Differential-pair candidates and manufacturing limits."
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
        None, description="Lane model, connector networks and Touchstone export settings."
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
        description="Max inline violations/pairs.",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="JLCPCB stackup preset ID.",
    )
    auto_detect_stackup: bool = Field(
        default=True,
        description="Auto-match JLCPCB stackup preset.",
    )
    include_soldermask: bool = Field(
        default=True,
        description="Model outer solder mask.",
    )
    detect_cpwg: bool = Field(
        default=True,
        description="Detect coplanar ground pours (CPWG).",
    )
    solver: ImpedanceSolverLiteral = Field(
        default="formula",
        description="Cross-section solver.",
    )
    include_fab_band: bool = Field(
        default=False,
        description="Include JLCPCB fab tolerance band.",
    )
    calc_width_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Calculator mode: trace width (mm).",
    )
    solve_width: bool = Field(
        default=False,
        description="Calculator mode: solve width for se_target_ohm.",
    )
    differential: bool = Field(
        default=False,
        description="Calculator mode: differential Zdiff.",
    )
    spacing_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Calculator mode: pair gap (mm).",
    )
    coplanar_gap_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Calculator mode: CPWG ground gap (mm).",
    )
    signal_layer: int = Field(
        default=1,
        ge=1,
        description="Calculator mode: 1-based copper layer.",
    )
    topology: str | None = Field(
        default=None,
        description="Calculator mode: topology override.",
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
        description="Optional path to power-intent.yaml.",
        json_schema_extra=path_extra(),
    )
    config: LoopOptions | None = Field(
        None,
        description="Return ports, frequency sampling and reversible copper or capacitor edits.",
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
        description="Ground net name (auto-detected if omitted).",
    )
    identify_only: bool = Field(
        default=False,
        description="Only list candidate aggressor/victim ports without AC sweep.",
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
        description="Model inter-plane capacitance.",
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


__all__ = [
    "CoverageScopeLiteral",
    "ImpedanceSolverLiteral",
    "SignalCoverageRequest",
    "SignalCoverageResponse",
    "SignalFieldStudyResponse",
    "SignalGndnoiseRequest",
    "SignalGndnoiseResponse",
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
