"""Options passed to the board study dispatcher. Serialize only supplied settings."""

from typing import Annotated, Literal

from pydantic import Field, NonNegativeFloat, PositiveFloat, PositiveInt, model_validator

from .common import McpRequestModel


class StudyOptions(McpRequestModel):
    variant: str | None = Field(None, description="Assembly variant to evaluate.")
    stackup_preset: str | None = Field(None, description="Override the board stackup preset.")


class RankedStudy(StudyOptions):
    limit: PositiveInt | None = Field(
        None, serialization_alias="top_n", description="Maximum ranked findings."
    )


class ReadinessOptions(RankedStudy):
    category: Literal["all", "impedance", "channel", "power"] | None = Field(
        None, description="Readiness checks to include."
    )
    include_layout: bool | None = Field(None, description="Include power layout checks.")


class InternalLink(McpRequestModel):
    ref: str = Field(min_length=1, description="Component designator.")
    pins: list[str | int] = Field(
        min_length=2, max_length=2, description="Two distinct internally connected pins."
    )
    evidence: str = Field(min_length=1, description="Evidence confirming the connection.")

    @model_validator(mode="after")
    def distinct_pins(self):
        if len({str(pin).strip() for pin in self.pins}) != 2:
            raise ValueError("An internal link must connect two distinct pins.")
        return self


class HazardOptions(RankedStudy):
    width_mm: PositiveFloat | None = Field(None, description="Minimum copper width in mm.")
    internal_links: list[InternalLink] | None = Field(
        None, description="Confirmed connections inside components."
    )


class SourceTone(McpRequestModel):
    frequency_hz: PositiveFloat = Field(description="Excitation frequency in Hz.")
    voltage_mv_rms: NonNegativeFloat | None = Field(None, description="RMS voltage in mV.")
    current_ma_rms: NonNegativeFloat | None = Field(None, description="RMS current in mA.")


class CouplingOptions(RankedStudy):
    profile: str | None = Field(None, description="Interface profile ID.")
    rise_ps: PositiveFloat | None = Field(None, description="Default edge rise time in ps.")
    threshold_pct: NonNegativeFloat | None = Field(
        None, description="Crosstalk warning threshold in percent."
    )
    refine: bool | None = Field(None, description="Refine coupling estimates.")
    lossy: bool | None = Field(None, description="Include forward propagation loss, default true.")
    loss_tangent: NonNegativeFloat | None = Field(
        None, le=0.12, description="Override the stack dielectric loss tangent."
    )
    roughness: Literal["smooth", "hvlp", "standard_ed"] | None = Field(
        None, description="Foil preset used for forward attenuation."
    )
    roughness_model: Literal["huray", "groisse", "hammerstad"] | None = Field(
        None, description="Copper surface loss law."
    )
    rq_um: NonNegativeFloat | None = Field(
        None, description="RMS roughness in µm for Groisse or Hammerstad."
    )
    source_edges_ps: dict[str, PositiveFloat] | None = Field(
        None, description="Rise time in ps by source net."
    )
    source_swings_mv: dict[str, PositiveFloat] | None = Field(
        None, description="Swing in mV by source net."
    )
    source_tones: dict[str, SourceTone] | None = Field(
        None, description="Sinusoidal excitation by net."
    )
    v_aggressor_v: PositiveFloat | None = Field(
        None, description="Default aggressor swing in volts."
    )
    max_spacing_mm: PositiveFloat | None = Field(
        None, description="Maximum separation for coupling in mm."
    )
    min_overlap_mm: NonNegativeFloat | None = Field(
        None, description="Minimum coupled length in mm."
    )
    solver: Literal["auto", "formula", "closed_form", "fem", "fvm"] | None = Field(
        None, description="Coupling solver."
    )


class ExposureOptions(CouplingOptions):
    sources: list[str] | None = Field(None, description="Additional source nets.")
    radius_mm: PositiveFloat | None = Field(None, description="Neighborhood radius in mm.")


class SectionCandidate(McpRequestModel):
    width_mm: PositiveFloat = Field(description="Trace width in mm.")
    gap_mm: PositiveFloat = Field(description="Edge-to-edge gap in mm.")


class TradeoffOptions(RankedStudy):
    pair: list[str] | None = Field(
        None,
        min_length=2,
        max_length=2,
        description="Differential pair, defaults to the two selected nets.",
    )
    candidates: list[SectionCandidate] | None = Field(
        None, max_length=512, description="Sections to compare against existing traces."
    )
    solver: Literal["formula", "field_2d"] | None = Field(None, description="Impedance solver.")
    target_ohm: PositiveFloat | None = Field(
        None, description="Target differential impedance in ohms."
    )
    etch_delta_mm: NonNegativeFloat | None = Field(None, description="Etch variation in mm.")
    min_gap_mm: NonNegativeFloat | None = Field(None, description="Minimum manufactured gap in mm.")
    min_width_mm: NonNegativeFloat | None = Field(
        None, description="Minimum manufactured width in mm."
    )
    max_span_mm: PositiveFloat | None = Field(None, description="Maximum total pair width in mm.")


ProcessPercent = Annotated[float, Field(ge=0, lt=100)]


class ProcessTolerance(McpRequestModel):
    h_pct: ProcessPercent | None = Field(
        None, description="Dielectric height variation in percent."
    )
    er_pct: ProcessPercent | None = Field(None, description="Permittivity variation in percent.")
    t_pct: ProcessPercent | None = Field(None, description="Copper thickness variation in percent.")
    width_pct: ProcessPercent | None = Field(None, description="Trace width variation in percent.")


class ImpedanceOptions(RankedStudy):
    solver: Literal["auto", "formula", "field_2d"] | None = Field(
        None, description="Impedance solver."
    )
    backend: Literal["auto", "fem", "fvm"] | None = Field(None, description="Field solver backend.")
    resolution: int | None = Field(None, ge=3, le=60, description="Field mesh resolution.")
    tolerance_pct: NonNegativeFloat | None = Field(
        None, description="Allowed impedance deviation in percent."
    )
    se_target_ohm: PositiveFloat | None = Field(None, description="Single-ended target in ohms.")
    include_soldermask: bool | None = Field(None, description="Model the solder mask.")


class FabBandOptions(ImpedanceOptions):
    process: ProcessTolerance | None = Field(None, description="Symmetric process tolerances.")
    compare: bool | None = Field(None, description="Compare stackups.")
    fields: bool | None = Field(None, description="Include solved cross-section fields.")


class ReceiverSettings(McpRequestModel):
    rise_ps: PositiveFloat | None = Field(None, description="Rise time in ps.")
    equalization: Literal["off", "auto"] | None = Field(
        None, description="Receiver equalization mode."
    )
    ctle_max_db: NonNegativeFloat | None = Field(
        None, le=24, description="Maximum CTLE boost in dB."
    )
    dfe_taps: int | None = Field(None, ge=0, le=16, description="DFE tap count.")
    dfe_limit: NonNegativeFloat | None = Field(None, le=1, description="DFE tap magnitude limit.")
    rj_ps: NonNegativeFloat | None = Field(None, description="RMS random jitter in ps.")
    dj_ps: NonNegativeFloat | None = Field(
        None, description="Peak-to-peak deterministic jitter in ps."
    )
    eye_ber: float | None = Field(None, ge=1e-30, lt=0.5, description="Target bit error rate.")
    max_scd21_db: float | None = Field(None, description="Differential to common-mode limit in dB.")
    max_sdc21_db: float | None = Field(None, description="Common to differential-mode limit in dB.")


class ProfileOverrides(ReceiverSettings):
    rate_gbps: PositiveFloat | None = Field(None, description="Lane rate in Gbit/s.")
    tx_ohm: PositiveFloat | None = Field(None, description="Source resistance in ohms.")
    rx_ohm: PositiveFloat | None = Field(None, description="Load resistance in ohms.")
    rx_pf: NonNegativeFloat | None = Field(None, description="Load capacitance in pF.")
    swing_mv: PositiveFloat | None = Field(None, description="Voltage swing in mV.")
    max_loss_db: float | None = Field(None, description="Insertion loss budget in dB.")
    min_return_db: float | None = Field(None, description="Minimum return loss in dB.")
    max_skew_ps: NonNegativeFloat | None = Field(None, description="Maximum lane skew in ps.")
    min_eye_mv: NonNegativeFloat | None = Field(None, description="Minimum eye height in mV.")
    min_eye_ui: NonNegativeFloat | None = Field(
        None, le=1, description="Minimum eye width in unit intervals."
    )


class ConnectorEnd(McpRequestModel):
    side: Literal["input", "output"] | None = Field(
        None, description="Connector end, defaults to output."
    )
    touchstone: str | None = Field(
        None, description="Inline Touchstone data overriding loss and delay."
    )
    loss_db: NonNegativeFloat | None = Field(None, description="Insertion loss in dB.")
    delay_ps: NonNegativeFloat | None = Field(None, description="Propagation delay in ps.")


class ChannelOptions(ImpedanceOptions):
    profile: str | None = Field(None, description="Interface profile ID.")
    profile_overrides: ProfileOverrides | None = Field(
        None, description="Override selected interface assumptions."
    )
    series_resistance_overrides: dict[str, NonNegativeFloat] | None = Field(
        None, description="Series resistance in ohms by designator."
    )
    default_series_resistance_ohm: NonNegativeFloat | None = Field(
        None, description="Fallback series resistance in ohms."
    )
    roughness: Literal["smooth", "hvlp", "standard_ed"] | None = Field(
        None, description="Copper foil preset."
    )
    roughness_model: Literal["huray", "groisse", "hammerstad"] | None = Field(
        None, description="Surface loss law, default Huray."
    )
    rq_um: NonNegativeFloat | None = Field(
        None, description="Override the preset RMS roughness in µm for Groisse or Hammerstad."
    )
    backdrill_to_layer: str | None = Field(None, description="Layer at which backdrilling stops.")
    points: int | None = Field(None, ge=33, le=32769, description="Frequency samples.")
    f_max_hz: PositiveFloat | None = Field(None, le=1e12, description="Upper frequency in Hz.")
    ref: PositiveFloat | None = Field(None, description="Reference impedance in ohms.")
    connector_ends: list[ConnectorEnd] | None = Field(
        None, description="Cascaded input and output networks."
    )


class WaveformOptions(ChannelOptions, ReceiverSettings):
    spectrum: bool | None = Field(None, description="Include lane spectra.")


class NetlistOptions(ChannelOptions):
    max_scd21_db: float | None = Field(None, description="Differential to common-mode limit in dB.")
    max_sdc21_db: float | None = Field(None, description="Common to differential-mode limit in dB.")
    version: Literal["1.1", "2.0"] | None = Field(None, description="Touchstone version.")
    rise_ps: PositiveFloat | None = Field(
        None, description="Rise time in ps for automatic bandwidth selection."
    )
