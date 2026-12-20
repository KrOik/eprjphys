"""AC injection ports and reversible via, copper and capacitor trials."""

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    model_validator,
)

from .common import McpRequestModel
from .remedy_inputs import CapacitorModel, PdnOptions, Segment

Point2 = Annotated[list[float], Field(min_length=2, max_length=2)]


def _ascending_mask(rows: list[list[float]]) -> list[list[float]]:
    if any(a[0] >= b[0] for a, b in zip(rows, rows[1:], strict=False)):
        raise ValueError("Mask frequencies must be strictly increasing.")
    return rows


Mask = Annotated[
    list[Annotated[list[PositiveFloat], Field(min_length=2, max_length=2)]],
    Field(min_length=1),
    AfterValidator(_ascending_mask),
]


class Contact(McpRequestModel):
    layer: str | None = Field(None, description="Copper layer, defaults to TopLayer.")
    x_mm: float = Field(description="X coordinate in mm.")
    y_mm: float = Field(description="Y coordinate in mm.")


class NoisePort(Contact):
    port_id: str | None = Field(None, description="Stable port identifier.")
    label: str | None = Field(None, description="Display label.")
    refdes: str | None = Field(None, description="Component reference.")
    pin: str | None = Field(None, description="Pad number.")
    associated_net: str | None = Field(None, description="Related signal or power net.")
    enabled: bool | None = Field(None, description="Include this port.")
    confidence: float | None = Field(None, ge=0, le=1, description="Confidence from 0 to 1.")
    reason: str | None = Field(None, description="Evidence for selecting this port.")


class Aggressor(NoisePort):
    kind: Literal["switching_power", "high_speed_io", "transient_load", "custom"] | None = Field(
        None, description="Source category."
    )
    waveform: Literal["trapezoid", "unit_ac", "single_tone"] | None = Field(
        None, description="Injection waveform."
    )
    current_peak_a: NonNegativeFloat | None = Field(None, description="Peak current in amperes.")
    fundamental_mhz: float | None = Field(
        None, ge=0.001, description="Fundamental in MHz as returned by port identification."
    )
    fundamental_hz: float | None = Field(None, ge=1000, description="Fundamental frequency in Hz.")
    rise_time_ns: float | None = Field(None, ge=0.05, description="Edge rise time in ns.")
    duty_cycle: float | None = Field(
        None, ge=0.05, le=0.95, description="Fraction of each period high."
    )
    trace_layer: str | None = Field(None, description="Layer of the injection path.")
    trace_path_mm: list[Point2] | None = Field(
        None, description="Injection polyline as [x,y] points in mm."
    )

    @model_validator(mode="after")
    def select_frequency_unit(self):
        if self.fundamental_hz is not None and self.fundamental_mhz is not None:
            raise ValueError("Supply fundamental_hz or fundamental_mhz.")
        return self


class Victim(NoisePort):
    kind: Literal["analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom"] | None = (
        Field(None, description="Receiver category.")
    )
    noise_budget_mv: float | None = Field(None, ge=0.1, description="Noise budget in mV.")


class Decap(Contact):
    refdes: str | None = Field(None, description="Capacitor reference.")
    power_net: str | None = Field(None, description="Supply net.")
    gnd_net: str | None = Field(None, description="Return net.")
    capacitance_f: PositiveFloat | None = Field(None, description="Capacitance in farads.")
    capacitance_nf: PositiveFloat | None = Field(None, description="Capacitance in nF.")
    esr_ohm: NonNegativeFloat | None = Field(None, description="Series resistance in ohms.")
    esr_mohm: NonNegativeFloat | None = Field(None, description="Series resistance in milliohms.")
    esl_h: NonNegativeFloat | None = Field(None, description="Series inductance in henries.")
    esl_nh: NonNegativeFloat | None = Field(None, description="Series inductance in nH.")
    mounting_esl_nh: NonNegativeFloat | None = Field(None, description="Mounting inductance in nH.")
    mounting_area_mm2: NonNegativeFloat | None = Field(
        None, description="Mounting loop area in square mm."
    )
    power_contact: tuple[str, float, float] | None = Field(
        None, description="Supply contact [layer,x_mm,y_mm]."
    )
    ground_contact: tuple[str, float, float] | None = Field(
        None, description="Return contact [layer,x_mm,y_mm]."
    )
    value: str | None = Field(None, description="Printed value.")
    footprint: str | None = Field(None, description="Footprint name.")

    @model_validator(mode="after")
    def select_units(self):
        for a, b in (
            ("capacitance_f", "capacitance_nf"),
            ("esr_ohm", "esr_mohm"),
            ("esl_h", "esl_nh"),
        ):
            if getattr(self, a) is not None and getattr(self, b) is not None:
                raise ValueError(f"Supply {a} or {b}.")
        return self


class AcOptions(McpRequestModel):
    frequency_hz: PositiveFloat | None = Field(
        None, description="Single evaluation frequency in Hz."
    )
    frequencies_hz: list[NonNegativeFloat] | None = Field(
        None, min_length=1, max_length=81, description="Explicit frequency samples in Hz."
    )
    f_min_hz: PositiveFloat | None = Field(None, description="Sweep start in Hz.")
    f_max_hz: PositiveFloat | None = Field(None, le=1e9, description="Sweep stop in Hz.")
    n_points: int | None = Field(None, ge=2, le=81, description="Logarithmic sweep size.")
    aggressors: list[Aggressor] | None = Field(None, description="Explicit injection ports.")
    victims: list[Victim] | None = Field(None, description="Explicit receiver ports.")
    reference_point: Contact | None = Field(None, description="Ground reference location.")
    include_skin_effect: bool | None = Field(
        None, description="Model frequency-dependent conductor loss."
    )
    include_inductance: bool | None = Field(None, description="Include inductance.")
    include_plane_capacitance: bool | None = Field(None, description="Include plane capacitance.")
    include_trace_mutual: bool | None = Field(None, description="Include trace mutual coupling.")
    max_ac_cells: NonNegativeInt | None = Field(None, ge=500, description="AC grid cell budget.")
    sweep_solver: Literal["auto", "direct", "krylov"] | None = Field(
        None, description="Linear solver."
    )

    @model_validator(mode="after")
    def check_sampling(self):
        explicit = self.frequency_hz is not None or self.frequencies_hz is not None
        if self.frequency_hz is not None and self.frequencies_hz is not None:
            raise ValueError("Supply frequency_hz or frequencies_hz.")
        if explicit and any(v is not None for v in (self.f_min_hz, self.f_max_hz, self.n_points)):
            raise ValueError("Supply explicit frequencies or a sweep range.")
        if self.f_min_hz and self.f_max_hz and self.f_min_hz > self.f_max_hz:
            raise ValueError("f_min_hz must not exceed f_max_hz.")
        return self


class JointAcOptions(AcOptions):
    include_decaps: Literal[True] | None = Field(
        None, description="Joint trials use routed capacitor sites."
    )
    frequency_hz: PositiveFloat | None = Field(
        None, le=1e9, description="Single evaluation frequency in Hz."
    )
    frequencies_hz: list[Annotated[PositiveFloat, Field(le=1e9)]] | None = Field(
        None, min_length=1, max_length=81, description="Explicit frequencies in Hz."
    )


class JointBudget(McpRequestModel):
    K: NonNegativeInt | None = Field(None, le=32, description="Maximum added vias.")
    W: NonNegativeInt | None = Field(None, le=32, description="Maximum widths and straps.")
    M: NonNegativeInt | None = Field(None, le=32, description="Maximum capacitor edits.")

    @model_validator(mode="after")
    def check_batch_size(self):
        if (self.K or 0) + (self.W or 0) + (self.M or 0) > 48:
            raise ValueError("The combined K, W and M budget cannot exceed 48.")
        return self


class JointTargets(McpRequestModel):
    drop_mv: PositiveFloat | None = Field(None, description="Maximum DC voltage drop in mV.")
    pdn_mask: Mask | None = Field(None, description="Ascending [Hz,ohm] PDN limits.")
    loop_mask: Mask | None = Field(None, description="Ascending [Hz,ohm] loop limits.")
    transfer_mask: Mask | None = Field(None, description="Ascending [Hz,ohm] transfer limits.")


class JointVia(McpRequestModel):
    x_mm: float = Field(description="X coordinate in mm.")
    y_mm: float = Field(description="Y coordinate in mm.")
    net: str | None = Field(None, description="Via net.")
    drill_mm: PositiveFloat | None = Field(None, description="Drill diameter in mm.")
    pad_mm: PositiveFloat | None = Field(None, description="Pad diameter in mm.")
    start_layer: str | None = Field(None, description="Start copper layer.")
    end_layer: str | None = Field(None, description="End copper layer.")


class ViaTrial(JointVia):
    via_id: str | None = Field(None, description="Candidate identifier.")
    patch_id: str | None = Field(None, description="Original patch identifier.")


class Width(McpRequestModel):
    trace_index: NonNegativeInt = Field(description="Zero-based trace index.")
    target_width_mm: PositiveFloat = Field(description="Proposed width in mm.")


class Strap(Contact):
    layer: str = Field(description="Target copper layer.")
    net: str | None = Field(None, description="Target net.")
    target_width_mm: PositiveFloat = Field(description="Strap width in mm.")


class Mlcc(McpRequestModel):
    refdes: str = Field(description="Capacitor reference.")
    mpn: str = Field(description="Catalog part number.")


class JointCandidates(McpRequestModel):
    vias: list[JointVia] | None = Field(None, max_length=128, description="Candidate via sites.")
    widths: list[Width] | None = Field(None, max_length=128, description="Candidate trace widths.")
    straps: list[Strap] | None = Field(None, max_length=128, description="Candidate copper straps.")
    mlcc: list[Mlcc] | None = Field(
        None, max_length=128, description="Candidate capacitor substitutions."
    )


class SinkOptions(McpRequestModel):
    sink_currents: dict[str, NonNegativeFloat] | None = Field(
        None, description="Sink current in amperes by designator."
    )
    sink_weights: dict[str, NonNegativeFloat] | None = Field(
        None, description="Relative current weight by designator."
    )
    dx_mm: PositiveFloat | None = Field(None, description="Cell pitch in mm.")
    gnd_net: str | None = Field(None, description="Return net.")


class JointSynthesis(SinkOptions):
    budget: JointBudget = Field(description="Edit counts by type, at most 48 combined.")
    targets: JointTargets | None = Field(None, description="DC and AC limits.")
    weights: (
        dict[
            Literal["dc", "loop", "transfer", "pdn", "antiresonance"],
            Annotated[float, Field(ge=0, le=1e6)],
        ]
        | None
    ) = Field(None, description="Objective weights.")
    ac: JointAcOptions | None = Field(None, description="Return impedance sampling and ports.")
    pdn: PdnOptions | None = Field(None, description="PDN sweep options.")
    catalog: dict[str, CapacitorModel] | None = Field(
        None, description="Capacitor models by part number."
    )
    candidates: JointCandidates | None = Field(None, description="Explicit candidates by family.")
    auto_limit: NonNegativeInt | None = Field(
        None, ge=1, le=64, description="Automatic candidate limit."
    )
    via_source: Literal["field", "stitch", "hybrid"] | None = Field(
        None, description="Via proposal method."
    )
    include_return_dc: bool | None = Field(None, description="Include ground return in DC drop.")
    temp_c: float | None = Field(None, description="Temperature in Celsius.")
    max_exact_sets: NonNegativeInt | None = Field(
        None, le=10000, description="Exhaustive search budget."
    )
    swap_passes: NonNegativeInt | None = Field(
        None, le=20, description="Maximum improvement passes."
    )
    include_curves: bool | None = Field(None, description="Return impedance curves.")
    include_singleton_summary: bool | None = Field(
        None, description="Summarize individual candidates."
    )
    singleton_top_n: NonNegativeInt | None = Field(
        None, le=64, description="Maximum individual summaries."
    )


class CopperCell(Contact):
    layer: str = Field(description="Copper layer.")
    net: str | None = Field(None, description="Study net.")
    scale: PositiveFloat | None = Field(None, description="Conductance scale.")


class WidenGeometry(McpRequestModel):
    start_mm: Point2 | None = Field(None, description="Original start [x,y] in mm.")
    end_mm: Point2 | None = Field(None, description="Original end [x,y] in mm.")
    x_mm: float | None = Field(None, description="Trace probe X in mm.")
    y_mm: float | None = Field(None, description="Trace probe Y in mm.")
    segments_mm: list[Segment] | None = Field(
        None, description="Trace segments as endpoint pairs in mm."
    )
    target_width_mm: PositiveFloat | None = Field(None, description="Proposed width in mm.")


class WidenPatch(WidenGeometry):
    kind: Literal["widen_trace"] | None = Field(None, description="Trace edit type.")
    patch_id: str | None = Field(None, description="Original edit identifier.")
    layer: str | None = Field(None, description="Copper layer.")
    net: str | None = Field(None, description="Target net.")
    params: WidenGeometry | None = Field(None, description="Nested trace geometry.")

    @model_validator(mode="after")
    def check_trace(self):
        geometry = self.params.model_dump(exclude_none=True) if self.params else {}
        geometry.update(self.model_dump(exclude_none=True, exclude={"params"}))
        if "target_width_mm" not in geometry:
            raise ValueError("Trace widening requires target_width_mm.")
        if not (
            geometry.get("segments_mm")
            or {"start_mm", "end_mm"} <= geometry.keys()
            or {"x_mm", "y_mm"} <= geometry.keys()
        ):
            raise ValueError("Supply trace endpoints, segments_mm or an x_mm and y_mm probe.")
        return self


class TrialOptions(SinkOptions):
    intent_path: str | None = Field(
        None, description="Fallback power intent path when omitted at the top level."
    )
    net: str | None = Field(None, description="Rail net.")
    source_refs: list[str] | None = Field(None, description="Source designators.")
    sink_refs: list[str] | None = Field(None, description="Load designators.")
    current_a: PositiveFloat | None = Field(None, description="Applied current in amperes.")
    voltage_v: float | None = Field(None, description="Supply voltage in volts.")
    ambient_temp_c: float | None = Field(None, description="Ambient temperature in Celsius.")
    candidate_vias: list[ViaTrial] | None = Field(None, description="Explicit via sites in mm.")
    candidate_patches: list[WidenPatch] | None = Field(None, description="Trace widening edits.")
    copper_cells: list[CopperCell] | None = Field(None, description="Local copper scaling edits.")
    joint_synthesis: JointSynthesis | None = Field(
        None, description="Joint search instead of explicit edits."
    )

    @model_validator(mode="after")
    def check_edits(self):
        if self.joint_synthesis is not None and any(
            v is not None for v in (self.candidate_vias, self.candidate_patches, self.copper_cells)
        ):
            raise ValueError("Supply joint_synthesis.candidates or explicit edits, not both.")
        return self


class LoopOptions(TrialOptions, AcOptions):
    subtract_foreign_via_antipads: bool | None = Field(
        None, description="Cut antipads for vias on other nets."
    )
    antipad_clearance_mm: NonNegativeFloat | None = Field(
        None, description="Antipad clearance in mm."
    )
    default_board_thickness_mm: float | None = Field(
        None, ge=0.2, description="Fallback board thickness in mm."
    )
    max_refinement_points: NonNegativeInt | None = Field(
        None, le=32, description="Adaptive frequency point budget."
    )
    full_sweep: bool | None = Field(
        None, description="Sweep frequencies instead of a single sample."
    )
    include_fields: bool | None = Field(None, description="Include field arrays.")
    include_dc: bool | None = Field(None, description="Include the DC solution.")
    include_decaps: bool | None = Field(None, description="Model decoupling capacitors.")
    decaps: list[Decap] | None = Field(None, description="Explicit decoupling elements.")
    cursor_freq_hz: NonNegativeFloat | None = Field(
        None, description="Frequency at which to report fields."
    )
    capacitance_f: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised capacitance in farads by reference."
    )
    capacitance_nf: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised capacitance in nF by reference."
    )

    @model_validator(mode="after")
    def check_loop_mode(self):
        if self.joint_synthesis is not None:
            ignored = (
                self.model_fields_set
                - TrialOptions.model_fields.keys()
                - JointAcOptions.model_fields.keys()
            )
            if ignored:
                raise ValueError(f"Unsupported joint settings: {', '.join(sorted(ignored))}.")
            return self
        if self.full_sweep is False and self.frequency_hz is None:
            raise ValueError("Single-frequency mode requires frequency_hz.")
        if self.frequency_hz is not None and (self.full_sweep or self.include_fields):
            raise ValueError(
                "Single frequency_hz is incompatible with full_sweep or include_fields."
            )
        if self.n_points is not None and self.n_points < 7:
            raise ValueError("A return sweep needs 7..81 frequency points.")
        if (self.capacitance_f or {}).keys() & (self.capacitance_nf or {}).keys():
            raise ValueError("Specify capacitance in only one unit per component.")
        return self
