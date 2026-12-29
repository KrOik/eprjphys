"""Options passed to the board study dispatcher. Serialize only supplied settings."""

from typing import Annotated, Literal

from pydantic import Field, NonNegativeFloat, PositiveFloat, PositiveInt, model_validator

from .common import McpRequestModel


class StudyOptions(McpRequestModel):
    variant: str | None = Field(None, description="Assembly variant.")
    stackup_preset: str | None = Field(None, description="Stackup preset ID.")


class RankedStudy(StudyOptions):
    limit: PositiveInt | None = Field(
        None, serialization_alias="top_n", description="Max ranked findings."
    )


class ReadinessOptions(RankedStudy):
    category: Literal["all", "impedance", "channel", "power"] | None = Field(
        None, description="Check category."
    )
    include_layout: bool | None = Field(None, description="Include power layout checks.")


class InternalLink(McpRequestModel):
    ref: str = Field(min_length=1, description="Refdes.")
    pins: list[str | int] = Field(
        min_length=2, max_length=2, description="Two internally linked pins."
    )
    evidence: str = Field(min_length=1, description="Datasheet evidence.")

    @model_validator(mode="after")
    def distinct_pins(self):
        if len({str(pin).strip() for pin in self.pins}) != 2:
            raise ValueError("An internal link must connect two distinct pins.")
        return self


class HazardOptions(RankedStudy):
    width_mm: PositiveFloat | None = Field(None, description="Min copper width (mm).")
    internal_links: list[InternalLink] | None = Field(
        None, description="Confirmed internal pin links."
    )


class SourceTone(McpRequestModel):
    frequency_hz: PositiveFloat = Field(description="Frequency (Hz).")
    voltage_mv_rms: NonNegativeFloat | None = Field(None, description="RMS V (mV).")
    current_ma_rms: NonNegativeFloat | None = Field(None, description="RMS I (mA).")


class CouplingOptions(RankedStudy):
    profile: str | None = Field(None, description="Interface profile ID.")
    rise_ps: PositiveFloat | None = Field(None, description="Default rise time (ps).")
    threshold_pct: NonNegativeFloat | None = Field(
        None, description="Crosstalk threshold (%)."
    )
    refine: bool | None = Field(None, description="Refine coupling.")
    lossy: bool | None = Field(None, description="Model forward loss.")
    loss_tangent: NonNegativeFloat | None = Field(
        None, le=0.12, description="Dielectric loss tangent."
    )
    roughness: Literal["smooth", "hvlp", "standard_ed"] | None = Field(
        None, description="Foil roughness preset."
    )
    roughness_model: Literal["huray", "groisse", "hammerstad"] | None = Field(
        None, description="Roughness model."
    )
    rq_um: NonNegativeFloat | None = Field(
        None, description="RMS roughness (um)."
    )
    source_edges_ps: dict[str, PositiveFloat] | None = Field(
        None, description="Rise time (ps) by source net."
    )
    source_swings_mv: dict[str, PositiveFloat] | None = Field(
        None, description="Swing (mV) by source net."
    )
    source_tones: dict[str, SourceTone] | None = Field(
        None, description="Sine tone by net."
    )
    v_aggressor_v: PositiveFloat | None = Field(
        None, description="Default aggressor swing (V)."
    )
    max_spacing_mm: PositiveFloat | None = Field(
        None, description="Max coupling gap (mm)."
    )
    min_overlap_mm: NonNegativeFloat | None = Field(
        None, description="Min coupled length (mm)."
    )
    solver: Literal["auto", "formula", "closed_form", "fem", "fvm"] | None = Field(
        None, description="Coupling solver."
    )


class ExposureOptions(CouplingOptions):
    sources: list[str] | None = Field(None, description="Extra source nets.")
    radius_mm: PositiveFloat | None = Field(None, description="Search radius (mm).")


class SectionCandidate(McpRequestModel):
    width_mm: PositiveFloat = Field(description="Width (mm).")
    gap_mm: PositiveFloat = Field(description="Edge gap (mm).")


class TradeoffOptions(RankedStudy):
    pair: list[str] | None = Field(
        None,
        min_length=2,
        max_length=2,
        description="Differential pair nets.",
    )
    candidates: list[SectionCandidate] | None = Field(
        None, max_length=512, description="Candidate sections."
    )
    solver: Literal["formula", "field_2d"] | None = Field(None, description="Impedance solver.")
    target_ohm: PositiveFloat | None = Field(
        None, description="Target Zdiff (ohm)."
    )
    etch_delta_mm: NonNegativeFloat | None = Field(None, description="Etch delta (mm).")
    min_gap_mm: NonNegativeFloat | None = Field(None, description="Min fab gap (mm).")
    min_width_mm: NonNegativeFloat | None = Field(
        None, description="Min fab width (mm)."
    )
    max_span_mm: PositiveFloat | None = Field(None, description="Max pair span (mm).")


ProcessPercent = Annotated[float, Field(ge=0, lt=100)]


class ProcessTolerance(McpRequestModel):
    h_pct: ProcessPercent | None = Field(
        None, description="Height variation (%)."
    )
    er_pct: ProcessPercent | None = Field(None, description="Er variation (%).")
    t_pct: ProcessPercent | None = Field(None, description="Thickness variation (%).")
    width_pct: ProcessPercent | None = Field(None, description="Width variation (%).")


class ImpedanceOptions(RankedStudy):
    solver: Literal["auto", "formula", "field_2d"] | None = Field(
        None, description="Impedance solver."
    )
    backend: Literal["auto", "fem", "fvm"] | None = Field(None, description="Field backend.")
    resolution: int | None = Field(None, ge=3, le=60, description="Mesh resolution.")
    tolerance_pct: NonNegativeFloat | None = Field(
        None, description="Impedance tolerance (%)."
    )
    se_target_ohm: PositiveFloat | None = Field(None, description="SE target (ohm).")
    include_soldermask: bool | None = Field(None, description="Model solder mask.")


class FabBandOptions(ImpedanceOptions):
    process: ProcessTolerance | None = Field(None, description="Process tolerances.")
    compare: bool | None = Field(None, description="Compare stackups.")
    fields: bool | None = Field(None, description="Include 2D fields.")


class ReceiverSettings(McpRequestModel):
    rise_ps: PositiveFloat | None = Field(None, description="Rise time (ps).")
    equalization: Literal["off", "auto"] | None = Field(
        None, description="RX equalization."
    )
    ctle_max_db: NonNegativeFloat | None = Field(
        None, le=24, description="Max CTLE (dB)."
    )
    dfe_taps: int | None = Field(None, ge=0, le=16, description="DFE taps.")
    dfe_limit: NonNegativeFloat | None = Field(None, le=1, description="DFE tap limit.")
    rj_ps: NonNegativeFloat | None = Field(None, description="RMS RJ (ps).")
    dj_ps: NonNegativeFloat | None = Field(
        None, description="Peak-to-peak DJ (ps)."
    )
    eye_ber: float | None = Field(None, ge=1e-30, lt=0.5, description="Target BER.")
    max_scd21_db: float | None = Field(None, description="Max SCD21 (dB).")
    max_sdc21_db: float | None = Field(None, description="Max SDC21 (dB).")


class ProfileOverrides(ReceiverSettings):
    rate_gbps: PositiveFloat | None = Field(None, description="Rate (Gbit/s).")
    tx_ohm: PositiveFloat | None = Field(None, description="TX R (ohm).")
    rx_ohm: PositiveFloat | None = Field(None, description="RX R (ohm).")
    rx_pf: NonNegativeFloat | None = Field(None, description="RX C (pF).")
    swing_mv: PositiveFloat | None = Field(None, description="Swing (mV).")
    max_loss_db: float | None = Field(None, description="Loss budget (dB).")
    min_return_db: float | None = Field(None, description="Min return loss (dB).")
    max_skew_ps: NonNegativeFloat | None = Field(None, description="Max skew (ps).")
    min_eye_mv: NonNegativeFloat | None = Field(None, description="Min eye height (mV).")
    min_eye_ui: NonNegativeFloat | None = Field(
        None, le=1, description="Min eye width (UI)."
    )


class ConnectorEnd(McpRequestModel):
    side: Literal["input", "output"] | None = Field(
        None, description="Connector end."
    )
    touchstone: str | None = Field(
        None, description="Inline Touchstone data."
    )
    loss_db: NonNegativeFloat | None = Field(None, description="Loss (dB).")
    delay_ps: NonNegativeFloat | None = Field(None, description="Delay (ps).")


class ChannelOptions(ImpedanceOptions):
    profile: str | None = Field(None, description="Interface profile ID.")
    profile_overrides: ProfileOverrides | None = Field(
        None, description="Profile overrides."
    )
    series_resistance_overrides: dict[str, NonNegativeFloat] | None = Field(
        None, description="Series R (ohm) by refdes."
    )
    default_series_resistance_ohm: NonNegativeFloat | None = Field(
        None, description="Fallback series R (ohm)."
    )
    roughness: Literal["smooth", "hvlp", "standard_ed"] | None = Field(
        None, description="Foil preset."
    )
    roughness_model: Literal["huray", "groisse", "hammerstad"] | None = Field(
        None, description="Roughness model."
    )
    rq_um: NonNegativeFloat | None = Field(
        None, description="RMS roughness (um)."
    )
    backdrill_to_layer: str | None = Field(None, description="Backdrill stop layer.")
    points: int | None = Field(None, ge=33, le=32769, description="Freq samples.")
    f_max_hz: PositiveFloat | None = Field(None, le=1e12, description="Max freq (Hz).")
    ref: PositiveFloat | None = Field(None, description="Reference Z0 (ohm).")
    connector_ends: list[ConnectorEnd] | None = Field(
        None, description="Connector end models."
    )


class WaveformOptions(ChannelOptions, ReceiverSettings):
    spectrum: bool | None = Field(False, description="Include spectra.")


class NetlistOptions(ChannelOptions):
    max_scd21_db: float | None = Field(None, description="Max SCD21 (dB).")
    max_sdc21_db: float | None = Field(None, description="Max SDC21 (dB).")
    version: Literal["1.1", "2.0"] | None = Field(None, description="Touchstone version.")
    rise_ps: PositiveFloat | None = Field(
        None, description="Rise time (ps)."
    )
