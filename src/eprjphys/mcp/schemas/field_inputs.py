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

from .common import McpRequestModel, path_extra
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
    layer: str | None = Field(None, description="Layer (default TopLayer).")
    x_mm: float = Field(description="X (mm).")
    y_mm: float = Field(description="Y (mm).")


class NoisePort(Contact):
    port_id: str | None = Field(None, description="Port ID.")
    label: str | None = Field(None, description="Label.")
    refdes: str | None = Field(None, description="Refdes.")
    pin: str | None = Field(None, description="Pad.")
    associated_net: str | None = Field(None, description="Associated net.")
    enabled: bool | None = Field(None, description="Enable port.")
    confidence: float | None = Field(None, ge=0, le=1, description="Confidence (0..1).")
    reason: str | None = Field(None, description="Selection evidence.")


class Aggressor(NoisePort):
    kind: Literal["switching_power", "high_speed_io", "transient_load", "custom"] | None = Field(
        None, description="Source kind."
    )
    waveform: Literal["trapezoid", "unit_ac", "single_tone"] | None = Field(
        None, description="Waveform."
    )
    current_peak_a: NonNegativeFloat | None = Field(None, description="Peak I (A).")
    fundamental_mhz: float | None = Field(
        None, ge=0.001, description="Fundamental (MHz)."
    )
    fundamental_hz: float | None = Field(None, ge=1000, description="Fundamental (Hz).")
    rise_time_ns: float | None = Field(None, ge=0.05, description="Rise time (ns).")
    duty_cycle: float | None = Field(
        None, ge=0.05, le=0.95, description="High duty fraction."
    )
    trace_layer: str | None = Field(None, description="Trace layer.")
    trace_path_mm: list[Point2] | None = Field(
        None, description="Polyline [x, y] (mm)."
    )

    @model_validator(mode="after")
    def select_frequency_unit(self):
        if self.fundamental_hz is not None and self.fundamental_mhz is not None:
            raise ValueError("Supply fundamental_hz or fundamental_mhz.")
        return self


class Victim(NoisePort):
    kind: Literal["analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom"] | None = (
        Field(None, description="Receiver kind.")
    )
    noise_budget_mv: float | None = Field(None, ge=0.1, description="Noise budget (mV).")


class Decap(Contact):
    refdes: str | None = Field(None, description="Cap refdes.")
    power_net: str | None = Field(None, description="Supply net.")
    gnd_net: str | None = Field(None, description="Return net.")
    capacitance_f: PositiveFloat | None = Field(None, description="C (F).")
    capacitance_nf: PositiveFloat | None = Field(None, description="C (nF).")
    esr_ohm: NonNegativeFloat | None = Field(None, description="ESR (ohm).")
    esr_mohm: NonNegativeFloat | None = Field(None, description="ESR (mohm).")
    esl_h: NonNegativeFloat | None = Field(None, description="ESL (H).")
    esl_nh: NonNegativeFloat | None = Field(None, description="ESL (nH).")
    mounting_esl_nh: NonNegativeFloat | None = Field(None, description="Mounting L (nH).")
    mounting_area_mm2: NonNegativeFloat | None = Field(
        None, description="Loop area (mm^2)."
    )
    power_contact: tuple[str, float, float] | None = Field(
        None, description="Supply [layer, x, y]."
    )
    ground_contact: tuple[str, float, float] | None = Field(
        None, description="Return [layer, x, y]."
    )
    value: str | None = Field(None, description="Value.")
    footprint: str | None = Field(None, description="Footprint.")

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
        None, description="Single freq (Hz)."
    )
    frequencies_hz: list[NonNegativeFloat] | None = Field(
        None, min_length=1, max_length=81, description="Explicit freqs (Hz)."
    )
    f_min_hz: PositiveFloat | None = Field(None, description="Sweep start (Hz).")
    f_max_hz: PositiveFloat | None = Field(None, le=1e9, description="Sweep stop (Hz).")
    n_points: int | None = Field(None, ge=2, le=81, description="Log sweep points.")
    aggressors: list[Aggressor] | None = Field(None, description="Aggressor ports.")
    victims: list[Victim] | None = Field(None, description="Victim ports.")
    reference_point: Contact | None = Field(None, description="GND reference point.")
    include_skin_effect: bool | None = Field(
        None, description="Model skin effect."
    )
    include_inductance: bool | None = Field(None, description="Model inductance.")
    include_plane_capacitance: bool | None = Field(None, description="Model plane C.")
    include_trace_mutual: bool | None = Field(None, description="Model trace mutual L.")
    max_ac_cells: NonNegativeInt | None = Field(None, ge=500, description="Max AC cells.")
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
        None, description="Include routed decap sites."
    )
    frequency_hz: PositiveFloat | None = Field(
        None, le=1e9, description="Single freq (Hz)."
    )
    frequencies_hz: list[Annotated[PositiveFloat, Field(le=1e9)]] | None = Field(
        None, min_length=1, max_length=81, description="Explicit freqs (Hz)."
    )


class JointBudget(McpRequestModel):
    K: NonNegativeInt | None = Field(None, le=32, description="Max added vias.")
    W: NonNegativeInt | None = Field(None, le=32, description="Max widths/straps.")
    M: NonNegativeInt | None = Field(None, le=32, description="Max MLCC edits.")

    @model_validator(mode="after")
    def check_batch_size(self):
        if (self.K or 0) + (self.W or 0) + (self.M or 0) > 48:
            raise ValueError("The combined K, W and M budget cannot exceed 48.")
        return self


class JointTargets(McpRequestModel):
    drop_mv: PositiveFloat | None = Field(None, description="Max DC drop (mV).")
    pdn_mask: Mask | None = Field(None, description="Ascending [Hz, ohm] PDN mask.")
    loop_mask: Mask | None = Field(None, description="Ascending [Hz, ohm] loop mask.")
    transfer_mask: Mask | None = Field(None, description="Ascending [Hz, ohm] transfer mask.")


class JointVia(McpRequestModel):
    x_mm: float = Field(description="X (mm).")
    y_mm: float = Field(description="Y (mm).")
    net: str | None = Field(None, description="Via net.")
    drill_mm: PositiveFloat | None = Field(None, description="Drill (mm).")
    pad_mm: PositiveFloat | None = Field(None, description="Pad (mm).")
    start_layer: str | None = Field(None, description="Start layer.")
    end_layer: str | None = Field(None, description="End layer.")


class ViaTrial(JointVia):
    via_id: str | None = Field(None, description="Via ID.")
    patch_id: str | None = Field(None, description="Patch ID.")


class Width(McpRequestModel):
    trace_index: NonNegativeInt = Field(description="0-based trace index.")
    target_width_mm: PositiveFloat = Field(description="Target width (mm).")


class Strap(Contact):
    layer: str = Field(description="Copper layer.")
    net: str | None = Field(None, description="Net.")
    target_width_mm: PositiveFloat = Field(description="Strap width (mm).")


class Mlcc(McpRequestModel):
    refdes: str = Field(description="Cap refdes.")
    mpn: str = Field(description="Catalog MPN.")


class JointCandidates(McpRequestModel):
    vias: list[JointVia] | None = Field(None, max_length=128, description="Candidate vias.")
    widths: list[Width] | None = Field(None, max_length=128, description="Candidate widths.")
    straps: list[Strap] | None = Field(None, max_length=128, description="Candidate straps.")
    mlcc: list[Mlcc] | None = Field(
        None, max_length=128, description="Candidate MLCCs."
    )


class SinkOptions(McpRequestModel):
    sink_currents: dict[str, NonNegativeFloat] | None = Field(
        None, description="Sink currents (A)."
    )
    sink_weights: dict[str, NonNegativeFloat] | None = Field(
        None, description="Sink weights."
    )
    dx_mm: PositiveFloat | None = Field(None, description="Cell pitch (mm).")
    gnd_net: str | None = Field(None, description="Return net.")


class JointSynthesis(SinkOptions):
    budget: JointBudget = Field(description="Edit counts (K+W+M <= 48).")
    targets: JointTargets | None = Field(None, description="DC/AC targets.")
    weights: (
        dict[
            Literal["dc", "loop", "transfer", "pdn", "antiresonance"],
            Annotated[float, Field(ge=0, le=1e6)],
        ]
        | None
    ) = Field(None, description="Objective weights.")
    ac: JointAcOptions | None = Field(None, description="AC ports and sweep.")
    pdn: PdnOptions | None = Field(None, description="PDN options.")
    catalog: dict[str, CapacitorModel] | None = Field(
        None, description="Capacitor catalog by MPN."
    )
    candidates: JointCandidates | None = Field(None, description="Explicit candidates.")
    auto_limit: NonNegativeInt | None = Field(
        None, ge=1, le=64, description="Auto candidate cap."
    )
    via_source: Literal["field", "stitch", "hybrid"] | None = Field(
        None, description="Via source."
    )
    include_return_dc: bool | None = Field(None, description="Include return DC drop.")
    temp_c: float | None = Field(None, description="Temp (C).")
    max_exact_sets: NonNegativeInt | None = Field(
        None, le=10000, description="Exact search cap."
    )
    swap_passes: NonNegativeInt | None = Field(
        None, le=20, description="Swap passes."
    )
    include_curves: bool | None = Field(None, description="Include Z curves.")
    include_singleton_summary: bool | None = Field(
        None, description="Include singleton summary."
    )
    singleton_top_n: NonNegativeInt | None = Field(
        None, le=64, description="Max singleton rows."
    )


class CopperCell(Contact):
    layer: str = Field(description="Copper layer.")
    net: str | None = Field(None, description="Net.")
    scale: PositiveFloat | None = Field(None, description="Conductance scale.")


class WidenGeometry(McpRequestModel):
    start_mm: Point2 | None = Field(None, description="Start [x, y] (mm).")
    end_mm: Point2 | None = Field(None, description="End [x, y] (mm).")
    x_mm: float | None = Field(None, description="Probe X (mm).")
    y_mm: float | None = Field(None, description="Probe Y (mm).")
    segments_mm: list[Segment] | None = Field(
        None, description="Endpoint pairs (mm)."
    )
    target_width_mm: PositiveFloat | None = Field(None, description="Target width (mm).")


class WidenPatch(WidenGeometry):
    kind: Literal["widen_trace"] | None = Field(None, description="Edit kind.")
    patch_id: str | None = Field(None, description="Patch ID.")
    layer: str | None = Field(None, description="Copper layer.")
    net: str | None = Field(None, description="Net.")
    params: WidenGeometry | None = Field(None, description="Trace geometry.")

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
        None,
        description="Fallback power-intent path.",
        json_schema_extra=path_extra(),
    )
    net: str | None = Field(None, description="Rail net.")
    source_refs: list[str] | None = Field(None, description="Source refdes.")
    sink_refs: list[str] | None = Field(None, description="Load refdes.")
    current_a: PositiveFloat | None = Field(None, description="Current (A).")
    voltage_v: float | None = Field(None, description="Voltage (V).")
    ambient_temp_c: float | None = Field(None, description="Ambient temp (C).")
    candidate_vias: list[ViaTrial] | None = Field(None, description="Via trials (mm).")
    candidate_patches: list[WidenPatch] | None = Field(None, description="Widen edits.")
    copper_cells: list[CopperCell] | None = Field(None, description="Copper scaling cells.")
    joint_synthesis: JointSynthesis | None = Field(
        None, description="Joint search options."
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
        None, description="Cut foreign via antipads."
    )
    antipad_clearance_mm: NonNegativeFloat | None = Field(
        None, description="Antipad clearance (mm)."
    )
    default_board_thickness_mm: float | None = Field(
        None, ge=0.2, description="Fallback thickness (mm)."
    )
    max_refinement_points: NonNegativeInt | None = Field(
        None, le=32, description="Adaptive freq budget."
    )
    full_sweep: bool | None = Field(
        None, description="Run full sweep."
    )
    include_fields: bool | None = Field(None, description="Include fields.")
    include_dc: bool | None = Field(None, description="Include DC.")
    include_decaps: bool | None = Field(None, description="Model decaps.")
    decaps: list[Decap] | None = Field(None, description="Explicit decaps.")
    cursor_freq_hz: NonNegativeFloat | None = Field(
        None, description="Field report freq (Hz)."
    )
    capacitance_f: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised C (F) by refdes."
    )
    capacitance_nf: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised C (nF) by refdes."
    )
    esr_mohm: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised ESR (mohm) by refdes."
    )
    esl_nh: dict[str, NonNegativeFloat] | None = Field(
        None, description="Revised total ESL (nH) by refdes."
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
