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

from eprjphys.orchestration.thermal_schemas import (
    ChassisContactInput,
    ThermalEdgeClampInput,
)

from .common import McpRequestModel
from .power_inputs import MarginOptions
from .study_inputs import ExposureOptions, HazardOptions


class Review(ExposureOptions, HazardOptions):
    nets: list[str] | None = Field(None, description="Victim nets.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Crystal keepout (mm).")


class RuleOverrides(McpRequestModel):
    default_er: PositiveFloat | None = Field(None, description="Er.")
    se_target_ohm: PositiveFloat | None = Field(None, description="SE Z0 (ohm).")
    dp_target_ohm: PositiveFloat | None = Field(None, description="Diff Z0 (ohm).")
    dp_override_protocol: bool | None = Field(None, description="Override protocol.")
    tolerance_pct: NonNegativeFloat | None = Field(None, description="Z tol (%).")
    max_skew_ps: NonNegativeFloat | None = Field(None, description="Max skew (ps).")
    include_soldermask: bool | None = Field(None, description="Soldermask.")
    detect_cpwg: bool | None = Field(None, description="CPWG.")
    xtal_clearance_mm: PositiveFloat | None = Field(None, description="Xtal keepout (mm).")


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
        None, description="Severity."
    )
    rule: str | None = Field(None, description="Rule.")
    type: str | None = Field(None, description="Type.")
    message: str | None = Field(None, description="Text.")
    desc: str | None = Field(None, description="Summary.")
    description: str | None = Field(None, description="Detail.")
    net: str | None = Field(None, description="Net.")
    layer: str | None = Field(None, description="Layer.")
    x_mm: float | None = Field(None, description="X (mm).")
    y_mm: float | None = Field(None, description="Y (mm).")


class HostDrc(McpRequestModel):
    ok: bool | None = Field(None, description="Passed.")
    incomplete: bool | None = Field(None, description="Incomplete.")
    count: NonNegativeInt | None = Field(None, description="Total.")
    errors: NonNegativeInt | None = Field(None, description="Errors.")
    warnings: NonNegativeInt | None = Field(None, description="Warnings.")
    violations: list[DrcViolation] | None = Field(None, description="Findings.")
    waived_violations: list[DrcViolation] | None = Field(None, description="Waived.")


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
    net: str = Field(min_length=1, description="Net.")
    nominal_voltage_v: float | None = Field(None, description="V.")
    max_current_a: NonNegativeFloat | None = Field(None, description="I (A).")
    supply_limit_a: PositiveFloat | None = Field(None, description="Supply cap (A).")
    load_limits_a: dict[str, PositiveFloat] | None = Field(None, description="Load caps (A).")
    source_refs: list[str] | None = Field(None, description="Sources.")
    load_refs: list[str] | None = Field(None, description="Loads.")
    max_ir_drop_mv: NonNegativeFloat | None = Field(None, description="Budget (mV).")
    confirmed: StrictBool | None = Field(None, description="Confirmed.")
    note: str | None = Field(None, description="Note.")
    decoupling_cap_refs: list[str] | None = Field(None, description="Decaps.")
    sink_currents: dict[str, NonNegativeFloat] | None = Field(None, description="Sink I (A).")
    sink_weights: dict[str, NonNegativeFloat] | None = Field(None, description="Weights.")
    return_gnd_net: str | None = Field(None, description="GND net.")
    role_source: str | None = Field(None, description="Origin.")
    voltage_inferred: bool | None = Field(None, description="Inferred V.")
    budget_explicit: bool | None = Field(None, description="Explicit budget.")
    optional_load_refs: list[str] | None = Field(None, description="Optional loads.")
    suggested_current_a: NonNegativeFloat | None = Field(None, description="Suggested I (A).")
    field_provenance: dict[str, FieldProvenance] | None = Field(None, description="Provenance.")


class Device(McpRequestModel):
    refdes: str = Field(min_length=1, description="Refdes.")
    dissipation_w: NonNegativeFloat | None = Field(None, description="P (W).")
    estimated_dissipation_w: NonNegativeFloat | None = Field(None, description="Est P (W).")
    power_source: str | None = Field(None, description="P source.")
    power_confidence: str | None = Field(None, description="P confidence.")
    power_basis: str | None = Field(None, description="P basis.")
    theta_ja_c_per_w: NonNegativeFloat | None = Field(None, description="Rja (C/W).")
    thermal_source: str | None = Field(None, description="Th source.")
    thermal_basis: str | None = Field(None, description="Th basis.")
    confirmed: StrictBool | None = Field(None, description="Confirmed.")
    note: str | None = Field(None, description="Note.")
    layer: str | None = Field(None, description="Layer.")
    footprint_size_mm: tuple[PositiveFloat, PositiveFloat] | None = Field(
        None, description="[w, h] (mm)."
    )
    package_family: str | None = Field(None, description="Package.")
    theta_jb_c_per_w: NonNegativeFloat | None = Field(None, description="Rjb (C/W).")
    theta_jc_c_per_w: NonNegativeFloat | None = Field(None, description="Rjc (C/W).")
    heatsink_rth_c_per_w: NonNegativeFloat | None = Field(None, description="Sink Rth (C/W).")
    heatsink_fin_density_per_cm: NonNegativeFloat | None = Field(None, description="Fin /cm.")
    heatsink_conductivity_w_per_mk: PositiveFloat | None = Field(None, description="Fin k.")
    heatsink_fin_height_mm: NonNegativeFloat | None = Field(None, description="Fin H (mm).")
    tj_max_c: float | None = Field(None, description="Max Tj (C).")
    thermal_model_source: str | None = Field(None, description="Model basis.")
    field_provenance: dict[str, FieldProvenance] | None = Field(None, description="Provenance.")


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
    is_a: PositiveFloat | None = Field(None, description="Is (A).")
    n: PositiveFloat | None = Field(None, description="n.")
    rs: NonNegativeFloat | None = Field(None, description="Rs (ohm).")
    bv: PositiveFloat | None = Field(None, description="BV (V).")
    ibv: PositiveFloat | None = Field(None, description="IBV (A).")
    cjo: NonNegativeFloat | None = Field(None, description="Cjo (F).")
    vj: PositiveFloat | None = Field(None, description="Vj (V).")
    m: float | None = Field(None, description="m.")
    fc: float | None = Field(None, description="fc.")
    tt: NonNegativeFloat | None = Field(None, description="tt (s).")


class Package(McpRequestModel):
    text: str = Field(description="Touchstone.")
    ports: PositiveInt | None = Field(None, description="Ports.")
    roles: list[str] | None = Field(None, description="Roles.")
    ball_pins: list[str] | None = Field(None, description="Ball pins.")


class IntentCapacitor(McpRequestModel):
    nominal_f: PositiveFloat = Field(description="C (F).")
    rated_v: PositiveFloat | None = Field(None, description="Rated V.")
    dielectric: str | None = Field(None, description="Dielectric.")
    tolerance: float | str | None = Field(None, description="Tol.")
    esr_ohm: NonNegativeFloat | None = Field(None, description="ESR (ohm).")
    esl_h: NonNegativeFloat | None = Field(None, description="ESL (H).")
    bias_curve: list[tuple[float, float]] | None = Field(None, description="[V, ratio].")
    temperature_curve: list[tuple[float, float]] | None = Field(None, description="[C, ratio].")
    aging_pct_decade: NonNegativeFloat | None = Field(None, description="Aging (%/dec).")
    hours: PositiveFloat | None = Field(None, description="Hours.")
    kappa_rated: float | None = Field(None, description="Kappa.")
    spice: str | None = Field(None, description="SPICE.")
    part: str | None = Field(None, description="MPN.")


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


class ThermalEnvironment(McpRequestModel):
    convection: Literal["horizontal", "vertical", "forced", "constant", "vacuum"] | None = Field(
        None, description="Convection mode."
    )
    airflow_m_per_s: NonNegativeFloat | None = Field(None, description="Airflow (m/s).")
    airflow_side: Literal["both", "top", "bottom"] | None = Field(
        None, description="Airflow side."
    )
    airflow_char_length_mm: PositiveFloat | None = Field(None, description="Char length (mm).")
    h_conv_top_w_per_m2k: NonNegativeFloat | None = Field(None, description="Top h (W/m^2K).")
    h_conv_bottom_w_per_m2k: NonNegativeFloat | None = Field(None, description="Bottom h (W/m^2K).")
    radiation: StrictBool | None = Field(None, description="Radiation.")
    emissivity: float | None = Field(None, ge=0.0, le=1.0, description="Emissivity.")
    radiation_sink_temp_c: float | None = Field(
        None, ge=-270.0, le=500.0, description="Radiation sink temp (C)."
    )
    edge_cooling: StrictBool | None = Field(None, description="Edge cooling.")
    connector_cooling: StrictBool | None = Field(None, description="Connector cooling.")
    connector_conductance_w_per_k: dict[str, NonNegativeFloat] | None = Field(
        None, description="Connector G (W/K)."
    )
    small_board_convection: StrictBool | None = Field(None, description="Plate correlation.")
    edge_clamps: list[ThermalEdgeClampInput] | None = Field(
        None, description="Dirichlet edge clamps."
    )
    chassis_contacts: list[ChassisContactInput] | None = Field(
        None, description="Chassis contacts."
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
    thermal_env: ThermalEnvironment | None = Field(None, description="Thermal BCs.")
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
