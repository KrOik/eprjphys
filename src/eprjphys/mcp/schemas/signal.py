"""Pydantic v2 request and response schemas for the `signal` MCP v2 domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import Field, model_validator

from eprjphys.mcp.schemas.common import BoardSourceMixin, McpOutputModel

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
        description="Net selection scope ('all_non_ground' or 'high_speed_only').",
    )
    nets: list[str] | None = Field(
        default=None,
        description="Explicit signal nets to evaluate return-path coverage on.",
    )
    ground_nets: list[str] | None = Field(
        default=None,
        description="Explicit reference ground nets.",
    )
    pixel_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Geodesic raster pixel pitch in mm.",
    )
    target_distance_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Target maximum return-path distance in mm.",
    )
    ground_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Maximum ground stitching via spacing radius in mm.",
    )
    power_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Maximum power pour transition radius in mm.",
    )
    f_max_mhz: float | None = Field(
        default=None,
        gt=0.0,
        description="Highest signal frequency of interest in MHz.",
    )
    rise_time_ns: float | None = Field(
        default=None,
        gt=0.0,
        description="Signal 10-90% edge rise time in ns.",
    )
    include_fields: bool | None = Field(
        default=None,
        description="Include spatial coverage distance maps in the output.",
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
        description="Optional subset of signal net names to scan.",
    )
    default_er: float = Field(
        default=4.2,
        gt=0.0,
        description="Fallback dielectric constant (Er) when stackup material omits Er.",
    )
    se_target_ohm: float = Field(
        default=50.0,
        gt=0.0,
        description="Target single-ended Z0 (or target impedance when solve_width=True) in Ohms.",
    )
    tolerance_pct: float = Field(
        default=10.0,
        gt=0.0,
        description="Allowed percentage deviation around target impedance.",
    )
    max_skew_ps: float = Field(
        default=15.0,
        ge=0.0,
        description="Maximum allowed intra-pair differential propagation skew in picoseconds.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum worst violations/pairs to return inline (1..200).",
    )
    stackup_preset: str | None = Field(
        default=None,
        description="Optional JLCPCB stackup preset ID (e.g. 'JLC04161H-7628').",
    )
    auto_detect_stackup: bool = Field(
        default=True,
        description="Automatically match board layer count and thickness to JLCPCB presets.",
    )
    include_soldermask: bool = Field(
        default=True,
        description="Account for outer-layer solder mask coating in Z0/Zdiff extraction.",
    )
    detect_cpwg: bool = Field(
        default=True,
        description="Detect coplanar ground pours adjacent to signal traces (CPWG).",
    )
    solver: ImpedanceSolverLiteral = Field(
        default="formula",
        description="Cross-section impedance solver mode ('auto', 'formula', or 'field_2d').",
    )
    include_fab_band: bool = Field(
        default=False,
        description="Include JLCPCB etch/thickness manufacturing tolerance band.",
    )
    calc_width_mm: float | None = Field(
        default=None,
        gt=0.0,
        description=(
            "Standalone calculator mode: trace width in mm to compute Z0/Zdiff without a board."
        ),
    )
    solve_width: bool = Field(
        default=False,
        description="Standalone calculator mode: synthesize trace width in mm for se_target_ohm.",
    )
    differential: bool = Field(
        default=False,
        description=(
            "Standalone calculator mode: compute or synthesize edge-coupled differential Zdiff."
        ),
    )
    spacing_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Standalone calculator mode: edge-to-edge pair spacing in mm.",
    )
    coplanar_gap_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="Standalone calculator mode: trace-to-ground coplanar pour gap in mm.",
    )
    signal_layer: int = Field(
        default=1,
        ge=1,
        description="Standalone calculator mode: 1-based copper layer index.",
    )
    topology: str | None = Field(
        default=None,
        description="Standalone calculator mode: explicit transmission-line topology override.",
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
        description="Optional path to power-intent.yaml.",
    )
    gnd_net: str | None = Field(
        default=None,
        description="Explicit ground net name to analyze (auto-detected if omitted).",
    )
    identify_only: bool = Field(
        default=False,
        description=(
            "When true, only identify candidate noise aggressors and sensitive victims without "
            "running the AC field sweep."
        ),
    )
    f_min_hz: float = Field(
        default=10000.0,
        gt=0.0,
        description="Lowest AC sweep frequency in Hz (default 10 kHz).",
    )
    f_max_hz: float = Field(
        default=300000000.0,
        gt=0.0,
        description="Highest AC sweep frequency in Hz (default 300 MHz).",
    )
    n_points: int = Field(
        default=33,
        ge=7,
        le=81,
        description="Number of log-spaced frequency points in the sweep (7..81).",
    )
    dx_mm: float = Field(
        default=1.5,
        gt=0.0,
        description="2.5D PEEC/FVM copper mesh cell pitch in mm.",
    )
    ambient_temp_c: float = Field(
        default=25.0,
        description="Copper operating temperature in Celsius.",
    )
    include_skin_effect: bool = Field(
        default=True,
        description="Include frequency-dependent AC skin-depth resistance R(f).",
    )
    include_inductance: bool = Field(
        default=True,
        description="Include partial self/loop inductance j*omega*L.",
    )
    include_plane_capacitance: bool = Field(
        default=True,
        description="Include parallel-plate inter-layer plane capacitance j*omega*C.",
    )
    include_decaps: bool = Field(
        default=True,
        description="Include mounted decoupling capacitor RLC shunts.",
    )
    include_trace_mutual: bool = Field(
        default=True,
        description="Include trace-to-plane mutual inductive coupling.",
    )
    max_ac_cells: int | None = Field(
        default=None,
        ge=500,
        le=30000,
        description="Maximum active AC mesh cells (500..30000).",
    )
    sweep_solver: SweepSolverLiteral | None = Field(
        default=None,
        description="Linear AC frequency-sweep solver ('auto', 'direct', or 'krylov').",
    )
    max_refinement_points: int | None = Field(
        default=None,
        ge=0,
        le=32,
        description="Adaptive resonance peak refinement budget (0..32).",
    )
    aggressors: list[Aggressor] | None = Field(
        default=None,
        description="Optional explicit aggressor port overrides.",
    )
    victims: list[Victim] | None = Field(
        default=None,
        description="Optional explicit victim receiver port overrides.",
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
