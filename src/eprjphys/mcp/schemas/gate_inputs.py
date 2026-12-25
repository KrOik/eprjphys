"""Validated CI and savepoint overrides."""

from typing import Any, Literal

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
    nets: list[str] | None = Field(None, description="Victim nets to review.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Crystal keepout in mm.")


class RuleOverrides(McpRequestModel):
    default_er: PositiveFloat | None = Field(None, description="Fallback relative permittivity.")
    se_target_ohm: PositiveFloat | None = Field(
        None, description="Single-ended impedance target in ohms."
    )
    dp_target_ohm: PositiveFloat | None = Field(
        None, description="Differential impedance target in ohms."
    )
    dp_override_protocol: bool | None = Field(
        None, description="Override protocol-specific targets."
    )
    tolerance_pct: NonNegativeFloat | None = Field(
        None, description="Impedance tolerance in percent."
    )
    max_skew_ps: NonNegativeFloat | None = Field(None, description="Pair skew limit in ps.")
    include_soldermask: bool | None = Field(None, description="Model solder mask.")
    detect_cpwg: bool | None = Field(None, description="Detect coplanar waveguides.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Crystal keepout in mm.")


class LayoutLimit(McpRequestModel):
    enabled: bool | None = Field(None, description="Enable the rule.")
    value: NonNegativeFloat | None = Field(None, description="Threshold in the rule's native unit.")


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
        None, description="Severity, defaults to error."
    )
    rule: str | None = Field(None, description="Host rule ID.")
    type: str | None = Field(None, description="Native violation type.")
    message: str | None = Field(None, description="Host finding text.")
    desc: str | None = Field(None, description="Short host description.")
    description: str | None = Field(None, description="Full host description.")
    net: str | None = Field(None, description="Affected net.")
    layer: str | None = Field(None, description="Affected layer.")
    x_mm: float | None = Field(None, description="X coordinate in mm.")
    y_mm: float | None = Field(None, description="Y coordinate in mm.")


class HostDrc(McpRequestModel):
    ok: bool | None = Field(None, description="Host check succeeded.")
    incomplete: bool | None = Field(None, description="Check did not finish.")
    count: NonNegativeInt | None = Field(None, description="Total findings.")
    errors: NonNegativeInt | None = Field(None, description="Error count.")
    warnings: NonNegativeInt | None = Field(None, description="Warning count.")
    violations: list[DrcViolation] | None = Field(None, description="Native findings.")
    waived_violations: list[DrcViolation] | None = Field(None, description="Waived findings.")


class Rail(McpRequestModel):
    net: str = Field(min_length=1, description="Rail net.")
    nominal_voltage_v: float | None = Field(None, description="Nominal voltage in volts.")
    max_current_a: NonNegativeFloat | None = Field(None, description="Operating load in amperes.")
    supply_limit_a: PositiveFloat | None = Field(
        None, description="Total available rail supply in A."
    )
    load_limits_a: dict[str, PositiveFloat] | None = Field(
        None, description="Input current limits in A by load reference."
    )
    source_refs: list[str] | None = Field(None, description="Source designators.")
    load_refs: list[str] | None = Field(None, description="Load designators.")
    max_ir_drop_mv: NonNegativeFloat | None = Field(None, description="Drop budget in mV.")
    confirmed: StrictBool | None = Field(None, description="Rail values confirmed by the designer.")
    note: str | None = Field(None, description="Rail notes.")
    decoupling_cap_refs: list[str] | None = Field(
        None, description="Decoupling capacitor designators."
    )
    sink_currents: dict[str, NonNegativeFloat] | None = Field(
        None, description="Current in amperes by sink."
    )
    sink_weights: dict[str, NonNegativeFloat] | None = Field(
        None, description="Relative weights by sink."
    )
    return_gnd_net: str | None = Field(None, description="Return ground net.")
    role_source: str | None = Field(None, description="Origin of assigned roles.")
    voltage_inferred: bool | None = Field(None, description="Voltage was inferred.")
    budget_explicit: bool | None = Field(None, description="Drop budget was explicitly supplied.")
    optional_load_refs: list[str] | None = Field(None, description="Optional load designators.")
    suggested_current_a: NonNegativeFloat | None = Field(
        None, description="Suggested operating current in amperes."
    )
    field_provenance: dict[str, Any] | None = Field(
        None, description="Per-field provenance metadata."
    )


class Device(McpRequestModel):
    refdes: str = Field(min_length=1, description="Component designator.")
    dissipation_w: NonNegativeFloat | None = Field(None, description="Power dissipation in watts.")
    estimated_dissipation_w: NonNegativeFloat | None = Field(
        None, description="Auto-estimated dissipation in watts."
    )
    power_source: str | None = Field(None, description="Dissipation provenance source.")
    power_confidence: str | None = Field(None, description="Dissipation provenance confidence.")
    power_basis: str | None = Field(None, description="Dissipation derivation basis.")
    theta_ja_c_per_w: NonNegativeFloat | None = Field(
        None, description="Junction-to-ambient thermal resistance in C/W."
    )
    thermal_source: str | None = Field(None, description="Thermal model provenance source.")
    thermal_basis: str | None = Field(None, description="Thermal model derivation basis.")
    confirmed: StrictBool | None = Field(None, description="Designer confirmed device values.")
    note: str | None = Field(None, description="Device notes.")
    layer: str | None = Field(None, description="Mounted copper layer.")
    footprint_size_mm: tuple[PositiveFloat, PositiveFloat] | None = Field(
        None, description="Footprint width and height in mm."
    )
    package_family: str | None = Field(None, description="Package family.")
    theta_jb_c_per_w: NonNegativeFloat | None = Field(
        None, description="Junction-to-board thermal resistance in C/W."
    )
    theta_jc_c_per_w: NonNegativeFloat | None = Field(
        None, description="Junction-to-case thermal resistance in C/W."
    )
    heatsink_rth_c_per_w: NonNegativeFloat | None = Field(
        None, description="Heatsink resistance in C/W."
    )
    tj_max_c: float | None = Field(None, description="Maximum junction temperature in Celsius.")
    field_provenance: dict[str, Any] | None = Field(
        None, description="Per-field provenance metadata."
    )


class Phase(McpRequestModel):
    refdes: str = Field(description="Phase designator.")
    pins: list[str] | None = Field(None, description="Current injection pins.")
    resistance_ohm: NonNegativeFloat | None = Field(None, description="Series resistance in ohms.")
    offset_v: float | None = Field(None, description="Voltage offset in volts.")


class Regulator(McpRequestModel):
    refdes: str = Field(description="Regulator designator.")
    output_net: str = Field(description="Regulated net.")
    voltage_v: float = Field(description="Output setpoint in volts.")
    kind: Literal["source", "ldo", "switcher", "isolated"] | None = Field(
        None, description="Regulator type."
    )
    input_net: str | None = Field(None, description="Input net.")
    input_ground_net: str | None = Field(None, description="Input return net.")
    output_ground_net: str | None = Field(None, description="Output return net.")
    efficiency_pct: PositiveFloat | None = Field(
        None, le=100, description="Conversion efficiency in percent."
    )
    efficiency_curve: list[tuple[float, float]] | None = Field(
        None, description="[load amperes, efficiency percent] samples."
    )
    quiescent_current_a: NonNegativeFloat | None = Field(
        None, description="Quiescent current in amperes."
    )
    dropout_v: NonNegativeFloat | None = Field(None, description="Dropout in volts.")
    input_range_v: tuple[float, float] | None = Field(
        None, description="Minimum and maximum input voltage."
    )
    dc_accuracy_pct_or_v: str | float | None = Field(
        None, description="Accuracy in percent or volts."
    )
    load_line_ohm: NonNegativeFloat | None = Field(None, description="Load line in ohms.")
    loop_bandwidth_hz: PositiveFloat | None = Field(None, description="Loop bandwidth in Hz.")
    sense_pins: list[str] | None = Field(None, description="Remote sense pins.")
    ground_sense_pins: list[str] | None = Field(None, description="Remote ground sense pins.")
    mesh_sense_points: list[list[str]] | None = Field(None, description="Mesh sense pin groups.")
    phases: list[Phase] | None = Field(None, description="Parallel regulator phases.")
    iout_max_a: PositiveFloat | None = Field(None, description="Maximum rated output current in A.")
    field_provenance: dict[str, Any] | None = Field(
        None, description="Per-field provenance metadata."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed regulator values.")


class LoadStep(McpRequestModel):
    step_a: PositiveFloat = Field(description="Current step in amperes.")
    slew_a_per_us: PositiveFloat = Field(description="Slew in A/us.")


class PinGroup(McpRequestModel):
    pins: list[str] = Field(description="Load pins.")
    current_a: NonNegativeFloat = Field(description="Group current in amperes.")
    ground_pins: list[str] | None = Field(None, description="Return pins.")


class Load(McpRequestModel):
    refdes: str = Field(description="Load designator.")
    net: str = Field(description="Supply net.")
    current_a: NonNegativeFloat | None = Field(None, description="Load current in amperes.")
    ground_net: str | None = Field(None, description="Return net.")
    pin_groups: list[PinGroup] | None = Field(None, description="Current allocation by pin group.")
    total_tolerance: float | list[float] | str | None = Field(
        None, description="Total voltage tolerance."
    )
    dc_tolerance: float | list[float] | str | None = Field(
        None, description="DC voltage tolerance."
    )
    ac_tolerance: float | list[float] | str | None = Field(
        None, description="AC voltage tolerance."
    )
    load_step: LoadStep | None = Field(None, description="Transient load.")
    field_provenance: dict[str, Any] | None = Field(
        None, description="Per-field provenance metadata."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed load values.")


class PowerLink(McpRequestModel):
    refdes: str = Field(description="Device reference.")
    input_net: str = Field(description="Input net.")
    output_net: str = Field(description="Output net.")


class SeriesLink(PowerLink):
    resistance_ohm: NonNegativeFloat | None = Field(None, description="Series resistance in ohms.")
    esl_h: NonNegativeFloat | None = Field(None, description="Series inductance in henries.")
    spice: str | None = Field(None, description="SPICE model key.")
    diode: str | None = Field(None, description="Diode model key.")
    field_provenance: dict[str, Any] | None = Field(
        None, description="Per-field provenance metadata."
    )
    confirmed: StrictBool | None = Field(None, description="Designer confirmed link values.")


class Converter(PowerLink):
    efficiency: PositiveFloat | None = Field(
        None, le=1, description="Conversion efficiency fraction."
    )
    quiescent_current_a: NonNegativeFloat | None = Field(
        None, description="Quiescent current in amperes."
    )


class Diode(McpRequestModel):
    is_a: PositiveFloat | None = Field(None, description="Saturation current in amperes.")
    n: PositiveFloat | None = Field(None, description="Emission coefficient.")
    rs: NonNegativeFloat | None = Field(None, description="Series resistance in ohms.")
    bv: PositiveFloat | None = Field(None, description="Breakdown voltage.")
    ibv: PositiveFloat | None = Field(None, description="Breakdown current in amperes.")
    cjo: NonNegativeFloat | None = Field(None, description="Junction capacitance in farads.")
    vj: PositiveFloat | None = Field(None, description="Junction potential in volts.")
    m: float | None = Field(None, description="Grading coefficient.")
    fc: float | None = Field(None, description="Forward bias depletion coefficient.")
    tt: NonNegativeFloat | None = Field(None, description="Transit time in seconds.")


class Package(McpRequestModel):
    text: str = Field(description="Touchstone text.")
    ports: PositiveInt | None = Field(None, description="Number of ports.")
    roles: list[str] | None = Field(None, description="Port functions in order.")
    ball_pins: list[str] | None = Field(None, description="Ball pin names in port order.")


class IntentCapacitor(McpRequestModel):
    nominal_f: PositiveFloat = Field(description="Nominal capacitance in farads.")
    rated_v: PositiveFloat | None = Field(None, description="Rated voltage in volts.")
    dielectric: str | None = Field(None, description="Dielectric code.")
    tolerance: float | str | None = Field(None, description="Capacitance tolerance.")
    esr_ohm: NonNegativeFloat | None = Field(
        None, description="Equivalent series resistance in ohms."
    )
    esl_h: NonNegativeFloat | None = Field(
        None, description="Equivalent series inductance in henries."
    )
    bias_curve: list[tuple[float, float]] | None = Field(
        None, description="Bias versus capacitance ratio."
    )
    temperature_curve: list[tuple[float, float]] | None = Field(
        None, description="Temperature versus capacitance ratio."
    )
    aging_pct_decade: NonNegativeFloat | None = Field(
        None, description="Aging loss per decade in percent."
    )
    hours: PositiveFloat | None = Field(None, description="Elapsed hours.")
    kappa_rated: float | None = Field(None, description="Capacitance ratio at rated voltage.")
    spice: str | None = Field(None, description="SPICE model.")
    part: str | None = Field(None, description="Part identifier.")


class ComponentModels(McpRequestModel):
    capacitors: dict[str, IntentCapacitor] | None = Field(
        None, description="Capacitor models by reference."
    )
    diodes: dict[str, Diode] | None = Field(None, description="Named diode models.")
    packages: dict[str, Package] | None = Field(None, description="Package networks by reference.")
    spice: dict[str, str] | None = Field(None, description="Named SPICE netlists.")


class SafetyLimits(McpRequestModel):
    max_trace_rise_c: PositiveFloat | None = Field(
        None, description="Trace temperature rise in Celsius."
    )
    max_via_rise_c: PositiveFloat | None = Field(
        None, description="Via temperature rise in Celsius."
    )
    max_density_a_mm2: PositiveFloat | None = Field(
        None, description="Maximum current density in A/mm²."
    )


class Inference(McpRequestModel):
    model_config = ConfigDict(
        extra="allow",
        allow_inf_nan=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )

    method: str | None = Field(None, description="Inference method.")
    coverage: dict[str, NonNegativeInt] | None = Field(None, description="Coverage counts.")
    load_flow_a: dict[str, dict[str, float]] | None = Field(
        None, description="Load current estimates per rail."
    )
    primary_probe: tuple[str, str] | None = Field(None, description="Suggested [net,reference].")


class IntentAnalysis(MarginOptions):
    # Native power-intent.yaml files store this field as top_k.
    limit: PositiveInt | None = Field(
        None,
        validation_alias=AliasChoices("limit", "top_k"),
        serialization_alias="top_k",
        description="Number of automatically selected victim nets.",
    )
    inference: Inference | None = Field(None, description="Auto-drafted rail evidence.")
    safe_current_envelope: SafetyLimits | None = Field(
        None, description="Current screening limits."
    )


class GateIntent(McpRequestModel):
    schema_version: str | int | float | None = Field(
        None, description="Power intent schema version."
    )
    ambient_temp_c: float | None = Field(None, description="Ambient temperature in Celsius.")
    ground_nets: list[str] | None = Field(None, description="Ground net names.")
    rails: list[Rail] | None = Field(None, description="Rail sources, loads and limits.")
    stackup_preset: str | None = Field(None, description="Stackup preset ID.")
    devices: list[Device] | None = Field(None, description="Device thermal parameters.")


class FullIntent(GateIntent):
    provenance: list[str] | None = Field(None, description="Evidence for supplied values.")
    dismissed_items: dict[str, str] | None = Field(
        None, description="Dismissed hints by ID with justification."
    )
    c_at_bias: dict[str, float] | None = Field(
        None, description="Effective capacitance by designator."
    )
    regulators: list[Regulator] | None = Field(None, description="Regulator and source models.")
    loads: list[Load] | None = Field(None, description="Load groups.")
    series_links: list[SeriesLink] | None = Field(
        None, description="Passive or nonlinear rail links."
    )
    models: ComponentModels | None = Field(None, description="Electrical component models.")
    analysis: IntentAnalysis | None = Field(None, description="Power analysis defaults.")
    bucks: list[Converter] | None = Field(None, description="Buck converters.")
    boosts: list[Converter] | None = Field(None, description="Boost converters.")
