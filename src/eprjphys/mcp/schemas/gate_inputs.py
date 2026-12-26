"""Validated CI and savepoint overrides."""

from typing import Literal

from pydantic import (
    AliasChoices,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    RootModel,
    StrictBool,
)

from .common import McpRequestModel
from .power_inputs import MarginOptions
from .study_inputs import ExposureOptions, HazardOptions


class Review(ExposureOptions, HazardOptions):
    nets: list[str] | None = Field(None, description="Victim nets.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Crystal keepout (mm).")


class RuleOverrides(McpRequestModel):
    default_er: PositiveFloat | None = Field(None, description="Fallback Er.")
    se_target_ohm: PositiveFloat | None = Field(
        None, description="Single-ended Z0 target (ohm)."
    )
    dp_target_ohm: PositiveFloat | None = Field(
        None, description="Differential Zdiff target (ohm)."
    )
    dp_override_protocol: bool | None = Field(
        None, description="Override protocol targets."
    )
    tolerance_pct: NonNegativeFloat | None = Field(
        None, description="Impedance tolerance (%)."
    )
    max_skew_ps: NonNegativeFloat | None = Field(None, description="Pair skew limit (ps).")
    include_soldermask: bool | None = Field(None, description="Model solder mask.")
    detect_cpwg: bool | None = Field(None, description="Detect CPWG.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Crystal keepout (mm).")


class LayoutLimit(McpRequestModel):
    enabled: bool | None = Field(None, description="Enable rule.")
    value: NonNegativeFloat | None = Field(None, description="Rule threshold.")


LayoutCode = Literal[
    "LAY_PROTECTION_STUB",
    "LAY_PROTECTION_ORDER",
    "LAY_PROTECTION_RETURN",
    "LAY_DECOUPLING_MISSING",
    "LAY_DECOUPLING_OPEN",
    "LAY_DECOUPLING_LENGTH",
    "LAY_DECOUPLING_AREA",
    "LAY_FEEDBACK_LENGTH",
    "LAY_FEEDBACK_CLEARANCE",
    "LAY_SHUNT_SHARED",
    "LAY_THERMAL_VIAS",
    "LAY_POUR_NECK",
    "LAY_PAD_SPOKES",
    "LAY_SENSITIVE_CLEARANCE",
    "LAY_CRYSTAL_VIA",
    "LAY_CRYSTAL_NEXT_LAYER_VOID",
    "LAY_CRYSTAL_THIN_POUR",
    "BATTERY_B_MINUS_DIRECT_GND_SHORT",
    "EXTERNAL_PORT_MISSING_ESD_PROTECTION",
    "EXTERNAL_HEADER_UNPROTECTED_POWER",
    "LAY_ACUTE_ANGLE",
    "LAY_VIA_IN_PAD",
    "LAY_COPPER_EDGE_CLEARANCE",
    "LAY_TOMBSTONE_ASYMMETRY",
    "LAY_MOUNTING_HOLE_KEEPOUT",
    "LAY_COMPONENT_EDGE_CLEARANCE",
    "LAY_3W_CROSSTALK_SPACING",
    "LAY_20H_PLANE_PULLBACK",
    "LAY_HS_PLANE_SPLIT_CROSSING",
    "LAY_RETURN_VIA_DISTANCE",
    "LAY_HS_STUB_LENGTH",
    "LAY_DIFF_INTRA_SKEW",
]


class LayoutLimits(RootModel[dict[LayoutCode, StrictBool | NonNegativeFloat | LayoutLimit]]):
    """Map layout rule codes to enabled flags, thresholds or both."""


class DrcViolation(McpRequestModel):
    severity: Literal["error", "warning", "warn", "note", "info"] | None = Field(
        None, description="Severity (default error)."
    )
    rule: str | None = Field(None, description="Rule ID.")
    type: str | None = Field(None, description="Violation type.")
    message: str | None = Field(None, description="Finding text.")
    desc: str | None = Field(None, description="Short description.")
    description: str | None = Field(None, description="Full description.")
    net: str | None = Field(None, description="Net name.")
    layer: str | None = Field(None, description="Layer name.")
    x_mm: float | None = Field(None, description="X (mm).")
    y_mm: float | None = Field(None, description="Y (mm).")


class HostDrc(McpRequestModel):
    ok: bool | None = Field(None, description="Check succeeded.")
    incomplete: bool | None = Field(None, description="Check incomplete.")
    count: NonNegativeInt | None = Field(None, description="Total findings.")
    errors: NonNegativeInt | None = Field(None, description="Error count.")
    warnings: NonNegativeInt | None = Field(None, description="Warning count.")
    violations: list[DrcViolation] | None = Field(None, description="Findings.")
    waived_violations: list[DrcViolation] | None = Field(None, description="Waived findings.")


class FieldProvenance(McpRequestModel):
    model_config = ConfigDict(
        extra="allow",
        allow_inf_nan=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )

    value: StrictBool | int | float | str | list[StrictBool | int | float | str] | None = Field(
        None, description="Value."
    )
    source: str | None = Field(None, description="Source.")
    confidence: str | None = Field(None, description="Confidence.")
    basis: str | None = Field(None, description="Basis.")


class Rail(McpRequestModel):
    net: str = Field(min_length=1, description="Rail net.")
    nominal_voltage_v: float | None = Field(None, description="Nominal V.")
    max_current_a: NonNegativeFloat | None = Field(None, description="Load current (A).")
    supply_limit_a: PositiveFloat | None = Field(
        None, description="Supply limit (A)."
    )
    load_limits_a: dict[str, PositiveFloat] | None = Field(
        None, description="Current limits (A) by load."
    )
    source_refs: list[str] | None = Field(None, description="Source refdes.")
    load_refs: list[str] | None = Field(None, description="Load refdes.")
    max_ir_drop_mv: NonNegativeFloat | None = Field(None, description="Drop budget (mV).")
    confirmed: StrictBool | None = Field(None, description="Designer confirmed.")
    note: str | None = Field(None, description="Notes.")
    decoupling_cap_refs: list[str] | None = Field(
        None, description="Decap refdes."
    )
    sink_currents: dict[str, NonNegativeFloat] | None = Field(
        None, description="Sink currents (A)."
    )
    sink_weights: dict[str, NonNegativeFloat] | None = Field(
        None, description="Sink weights."
    )
    return_gnd_net: str | None = Field(None, description="Return GND net.")
    role_source: str | None = Field(None, description="Role origin.")
    voltage_inferred: bool | None = Field(None, description="Voltage inferred.")
    budget_explicit: bool | None = Field(None, description="Explicit drop budget.")
    optional_load_refs: list[str] | None = Field(None, description="Optional load refdes.")
    suggested_current_a: NonNegativeFloat | None = Field(
        None, description="Suggested current (A)."
    )
    field_provenance: dict[str, FieldProvenance] | None = Field(
        None, description="Field provenance."
    )


class Device(McpRequestModel):
    refdes: str = Field(min_length=1, description="Refdes.")
    dissipation_w: NonNegativeFloat | None = Field(None, description="Dissipation (W).")
    estimated_dissipation_w: NonNegativeFloat | None = Field(
        None, description="Estimated dissipation (W)."
    )
    power_source: str | None = Field(None, description="Power source.")
    power_confidence: str | None = Field(None, description="Power confidence.")
    power_basis: str | None = Field(None, description="Power basis.")
    theta_ja_c_per_w: NonNegativeFloat | None = Field(
        None, description="Theta JA (C/W)."
    )
    thermal_source: str | None = Field(None, description="Thermal source.")
    thermal_basis: str | None = Field(None, description="Thermal basis.")
    confirmed: StrictBool | None = Field(None, description="Designer confirmed.")
    note: str | None = Field(None, description="Notes.")
    layer: str | None = Field(None, description="Mounted layer.")
    footprint_size_mm: tuple[PositiveFloat, PositiveFloat] | None = Field(
        None, description="[width, height] (mm)."
    )
    package_family: str | None = Field(None, description="Package family.")
    theta_jb_c_per_w: NonNegativeFloat | None = Field(
        None, description="Theta JB (C/W)."
    )
    theta_jc_c_per_w: NonNegativeFloat | None = Field(
        None, description="Theta JC (C/W)."
    )
    heatsink_rth_c_per_w: NonNegativeFloat | None = Field(
        None, description="Heatsink Rth (C/W)."
    )
    tj_max_c: float | None = Field(None, description="Max Tj (C).")
    field_provenance: dict[str, FieldProvenance] | None = Field(
        None, description="Field provenance."
    )


class Phase(McpRequestModel):
    refdes: str = Field(description="Phase refdes.")
    pins: list[str] | None = Field(None, description="Injection pins.")
    resistance_ohm: NonNegativeFloat | None = Field(None, description="Series R (ohm).")
    offset_v: float | None = Field(None, description="Offset (V).")


class Regulator(McpRequestModel):
    refdes: str = Field(description="Regulator refdes.")
    output_net: str = Field(description="Regulated net.")
    voltage_v: float = Field(description="Output setpoint (V).")
    kind: Literal["source", "ldo", "switcher", "isolated"] | None = Field(
        None, description="Regulator type."
    )
    input_net: str | None = Field(None, description="Input net.")
    input_ground_net: str | None = Field(None, description="Input return net.")
    output_ground_net: str | None = Field(None, description="Output return net.")
    efficiency_pct: PositiveFloat | None = Field(
        None, le=100, description="Efficiency (%)."
    )
    efficiency_curve: list[tuple[float, float]] | None = Field(
        None, description="[A, %] samples."
    )
    quiescent_current_a: NonNegativeFloat | None = Field(
        None, description="Iq (A)."
    )
    dropout_v: NonNegativeFloat | None = Field(None, description="Dropout (V).")
    input_range_v: tuple[float, float] | None = Field(
        None, description="[min, max] Vin (V)."
    )
    dc_accuracy_pct_or_v: str | float | None = Field(
        None, description="Accuracy (% or V)."
    )
    load_line_ohm: NonNegativeFloat | None = Field(None, description="Load line (ohm).")
    loop_bandwidth_hz: PositiveFloat | None = Field(None, description="Loop BW (Hz).")
    sense_pins: list[str] | None = Field(None, description="Sense pins.")
    ground_sense_pins: list[str] | None = Field(None, description="GND sense pins.")
    mesh_sense_points: list[list[str]] | None = Field(None, description="Mesh sense groups.")
    phases: list[Phase] | None = Field(None, description="Parallel phases.")
    iout_max_a: PositiveFloat | None = Field(None, description="Max Iout (A).")
    field_provenance: dict[str, FieldProvenance] | None = Field(
        None, description="Field provenance."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed.")


class LoadStep(McpRequestModel):
    step_a: PositiveFloat = Field(description="Step (A).")
    slew_a_per_us: PositiveFloat = Field(description="Slew (A/us).")


class PinGroup(McpRequestModel):
    pins: list[str] = Field(description="Load pins.")
    current_a: NonNegativeFloat = Field(description="Current (A).")
    ground_pins: list[str] | None = Field(None, description="Return pins.")


class Load(McpRequestModel):
    refdes: str = Field(description="Load refdes.")
    net: str = Field(description="Supply net.")
    current_a: NonNegativeFloat | None = Field(None, description="Current (A).")
    ground_net: str | None = Field(None, description="Return net.")
    pin_groups: list[PinGroup] | None = Field(None, description="Pin groups.")
    total_tolerance: float | list[float] | str | None = Field(
        None, description="Total V tolerance."
    )
    dc_tolerance: float | list[float] | str | None = Field(
        None, description="DC V tolerance."
    )
    ac_tolerance: float | list[float] | str | None = Field(
        None, description="AC V tolerance."
    )
    load_step: LoadStep | None = Field(None, description="Transient step.")
    field_provenance: dict[str, FieldProvenance] | None = Field(
        None, description="Field provenance."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed.")


class PowerLink(McpRequestModel):
    refdes: str = Field(description="Refdes.")
    input_net: str = Field(description="Input net.")
    output_net: str = Field(description="Output net.")


class SeriesLink(PowerLink):
    resistance_ohm: NonNegativeFloat | None = Field(None, description="Series R (ohm).")
    esl_h: NonNegativeFloat | None = Field(None, description="Series L (H).")
    spice: str | None = Field(None, description="SPICE model key.")
    diode: str | None = Field(None, description="Diode model key.")
    field_provenance: dict[str, FieldProvenance] | None = Field(
        None, description="Field provenance."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed.")


class Converter(PowerLink):
    efficiency: PositiveFloat | None = Field(
        None, le=1, description="Efficiency (0..1)."
    )
    quiescent_current_a: NonNegativeFloat | None = Field(
        None, description="Iq (A)."
    )


class Diode(McpRequestModel):
    is_a: PositiveFloat | None = Field(None, description="Saturation current (A).")
    n: PositiveFloat | None = Field(None, description="Emission coeff.")
    rs: NonNegativeFloat | None = Field(None, description="Series R (ohm).")
    bv: PositiveFloat | None = Field(None, description="Breakdown V.")
    ibv: PositiveFloat | None = Field(None, description="Breakdown I (A).")
    cjo: NonNegativeFloat | None = Field(None, description="Junction C (F).")
    vj: PositiveFloat | None = Field(None, description="Junction V.")
    m: float | None = Field(None, description="Grading coeff.")
    fc: float | None = Field(None, description="Depletion coeff.")
    tt: NonNegativeFloat | None = Field(None, description="Transit time (s).")


class Package(McpRequestModel):
    text: str = Field(description="Touchstone text.")
    ports: PositiveInt | None = Field(None, description="Port count.")
    roles: list[str] | None = Field(None, description="Port roles.")
    ball_pins: list[str] | None = Field(None, description="Ball pins in port order.")


class IntentCapacitor(McpRequestModel):
    nominal_f: PositiveFloat = Field(description="Nominal C (F).")
    rated_v: PositiveFloat | None = Field(None, description="Rated V.")
    dielectric: str | None = Field(None, description="Dielectric.")
    tolerance: float | str | None = Field(None, description="Tolerance.")
    esr_ohm: NonNegativeFloat | None = Field(
        None, description="ESR (ohm)."
    )
    esl_h: NonNegativeFloat | None = Field(
        None, description="ESL (H)."
    )
    bias_curve: list[tuple[float, float]] | None = Field(
        None, description="[V, C_ratio] points."
    )
    temperature_curve: list[tuple[float, float]] | None = Field(
        None, description="[C, C_ratio] points."
    )
    aging_pct_decade: NonNegativeFloat | None = Field(
        None, description="Aging (%/decade)."
    )
    hours: PositiveFloat | None = Field(None, description="Elapsed hours.")
    kappa_rated: float | None = Field(None, description="C ratio at rated V.")
    spice: str | None = Field(None, description="SPICE model.")
    part: str | None = Field(None, description="Part ID.")


class ComponentModels(McpRequestModel):
    capacitors: dict[str, IntentCapacitor] | None = Field(
        None, description="Capacitors by refdes."
    )
    diodes: dict[str, Diode] | None = Field(None, description="Diode models.")
    packages: dict[str, Package] | None = Field(None, description="Packages by refdes.")
    spice: dict[str, str] | None = Field(None, description="SPICE netlists.")


class SafetyLimits(McpRequestModel):
    max_trace_rise_c: PositiveFloat | None = Field(
        None, description="Max trace rise (C)."
    )
    max_via_rise_c: PositiveFloat | None = Field(
        None, description="Max via rise (C)."
    )
    max_density_a_mm2: PositiveFloat | None = Field(
        None, description="Max J (A/mm^2)."
    )


class Inference(McpRequestModel):
    model_config = ConfigDict(
        extra="allow",
        allow_inf_nan=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )

    method: str | None = Field(None, description="Method.")
    coverage: dict[str, NonNegativeInt] | None = Field(None, description="Coverage counts.")
    load_flow_a: dict[str, dict[str, float]] | None = Field(
        None, description="Load flow (A) per rail."
    )
    primary_probe: tuple[str, str] | None = Field(None, description="Suggested [net, ref].")


class IntentAnalysis(MarginOptions):
    # Native power-intent.yaml files store this field as top_k.
    limit: PositiveInt | None = Field(
        None,
        validation_alias=AliasChoices("limit", "top_k"),
        serialization_alias="top_k",
        description="Auto victim net limit.",
    )
    inference: Inference | None = Field(None, description="Inferred rail evidence.")
    safe_current_envelope: SafetyLimits | None = Field(
        None, description="Current limits."
    )


class GateIntent(McpRequestModel):
    schema_version: str | int | float | None = Field(
        None, description="Schema version."
    )
    ambient_temp_c: float | None = Field(None, description="Ambient temp (C).")
    ground_nets: list[str] | None = Field(None, description="Ground nets.")
    rails: list[Rail] | None = Field(None, description="Rails.")
    stackup_preset: str | None = Field(None, description="Stackup preset ID.")
    devices: list[Device] | None = Field(None, description="Device thermals.")


class FullIntent(GateIntent):
    provenance: list[str] | None = Field(None, description="Provenance notes.")
    dismissed_items: dict[str, str] | None = Field(
        None, description="Dismissed hints by ID."
    )
    c_at_bias: dict[str, float] | None = Field(
        None, description="Effective C (F) by refdes."
    )
    regulators: list[Regulator] | None = Field(None, description="Regulators.")
    loads: list[Load] | None = Field(None, description="Load groups.")
    series_links: list[SeriesLink] | None = Field(
        None, description="Series links."
    )
    models: ComponentModels | None = Field(None, description="Component models.")
    analysis: IntentAnalysis | None = Field(None, description="Analysis defaults.")
    bucks: list[Converter] | None = Field(None, description="Buck converters.")
    boosts: list[Converter] | None = Field(None, description="Boost converters.")
