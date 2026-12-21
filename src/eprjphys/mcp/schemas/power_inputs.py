"""Solver options for individual power integrity actions."""

from typing import Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat, PositiveInt

from .common import McpRequestModel
from .field_inputs import Mask
from .study_inputs import StudyOptions


class TargetOptions(StudyOptions):
    ripple_pct: PositiveFloat | None = Field(
        None, description="Allowed ripple as a percentage of nominal voltage."
    )
    step_a: PositiveFloat | None = Field(None, description="Load step in amperes.")
    points: int | None = Field(
        None, ge=3, le=32769, description="Logarithmic frequency sample count."
    )
    f_min_hz: PositiveFloat | None = Field(None, description="Minimum frequency in Hz.")
    f_max_hz: PositiveFloat | None = Field(None, description="Maximum frequency in Hz.")
    mask: Mask | None = Field(None, description="Ascending [Hz,ohm] limits.")
    source_r_ohm: PositiveFloat | None = Field(None, description="Source resistance in ohms.")
    source_l_nh: NonNegativeFloat | None = Field(None, description="Source inductance in nH.")


class LoopLeg(McpRequestModel):
    net: str = Field(description="Routed net.")
    start: str = Field(description="Starting reference.")
    end: str = Field(description="Ending reference.")
    start_pin: str | None = Field(None, description="Starting pad.")
    end_pin: str | None = Field(None, description="Ending pad.")
    length_mm: NonNegativeFloat | None = Field(None, description="Copper path length in mm.")
    weight: PositiveFloat | None = Field(None, description="Branch current fraction.")
    return_path: bool | None = Field(None, description="Ground return leg.")
    branch: str | None = Field(None, description="Parallel branch.")
    path_mm: list[tuple[float, float, str]] | None = Field(
        None, description="Recorded [x_mm,y_mm,layer] points."
    )
    widths_mm: list[float] | None = Field(None, description="Path widths in mm.")
    via_count: NonNegativeInt | None = Field(None, description="Vias traversed.")


class Switcher(McpRequestModel):
    net: str = Field(description="Switching node.")
    topology: Literal["buck", "boost"] | None = Field(None, description="Converter topology.")
    vin_v: PositiveFloat | None = Field(None, description="Input voltage in volts.")
    vout_v: PositiveFloat | None = Field(None, description="Output voltage in volts.")
    current_a: NonNegativeFloat | None = Field(None, description="Switching current in amperes.")
    frequency_hz: PositiveFloat | None = Field(None, description="Switching frequency in Hz.")
    rise_ns: PositiveFloat | None = Field(None, description="Rise time in ns.")
    fall_ns: PositiveFloat | None = Field(None, description="Fall time in ns.")
    inductance_h: PositiveFloat | None = Field(None, description="Inductance in henries.")
    phases: PositiveInt | None = Field(None, le=128, description="Phase count.")
    coss_pf: NonNegativeFloat | None = Field(None, description="Output capacitance in pF.")
    copper_pf: NonNegativeFloat | None = Field(
        None, description="Parasitic copper capacitance in pF."
    )
    qrr_nc: NonNegativeFloat | None = Field(None, description="Reverse recovery charge in nC.")
    dead_ns: NonNegativeFloat | None = Field(None, description="Dead time in ns.")
    loop_nh: PositiveFloat | None = Field(None, description="Loop inductance in nH.")
    loop_ohm: NonNegativeFloat | None = Field(None, description="Loop resistance in ohms.")
    shared_ohm: NonNegativeFloat | None = Field(
        None, description="Shared return resistance in ohms."
    )
    shielded: bool | None = Field(None, description="Inductor has shielding.")
    plane_images: bool | None = Field(
        None, description="Use magnetic images where continuous ground copper covers the loop."
    )
    turns: PositiveInt | None = Field(None, description="Winding count.")
    coil_radius_mm: PositiveFloat | None = Field(None, description="Coil radius in mm.")
    winding_axis: tuple[float, float, float] | None = Field(
        None, description="Winding direction vector."
    )
    coil_mm: tuple[float, float, float] | None = Field(
        None, description="Coil center [x,y,z] in mm."
    )
    hot_loops: list[LoopLeg] | None = Field(None, description="Commutation loop paths.")
    ripple_net: str | None = Field(None, description="Rail receiving ripple.")
    ripple_ref: str | None = Field(None, description="Load receiving ripple.")


class Receiver(McpRequestModel):
    family: (
        Literal["cmos", "open_drain", "series", "parallel", "lvds", "analog", "undriven"] | None
    ) = Field(None, description="Receiver model.")
    driver: NonNegativeInt | None = Field(None, description="Driver node index.")
    receiver: NonNegativeInt | None = Field(None, description="Receiver node index.")
    vdd_v: PositiveFloat | None = Field(None, description="Supply in volts.")
    voh_v: float | None = Field(None, description="High output voltage.")
    vol_v: float | None = Field(None, description="Low output voltage.")
    vih_v: float | None = Field(None, description="High input threshold in volts.")
    vil_v: float | None = Field(None, description="Low input threshold in volts.")
    high_margin_mv: float | None = Field(None, description="High-state margin in mV.")
    low_margin_mv: float | None = Field(None, description="Low-state margin in mV.")
    high_ohm: PositiveFloat | None = Field(None, description="High-state drive resistance in ohms.")
    low_ohm: PositiveFloat | None = Field(None, description="Low-state drive resistance in ohms.")
    termination_ohm: PositiveFloat | None = Field(None, description="Termination in ohms.")
    input_pf: NonNegativeFloat | None = Field(None, description="Input capacitance in pF.")
    driver_ohm: PositiveFloat | None = Field(
        None, description="Drive resistance for states without high_ohm or low_ohm."
    )
    receiver_ohm: PositiveFloat | None = Field(None, description="Alias for termination_ohm.")
    receiver_pf: NonNegativeFloat | None = Field(None, description="Alias for input_pf.")
    height_mm: PositiveFloat | None = Field(None, description="Height over reference in mm.")
    split_nh: NonNegativeFloat | None = Field(None, description="Reference split inductance in nH.")
    loss_tangent: NonNegativeFloat | None = Field(None, description="Dielectric loss tangent.")


class Plating(McpRequestModel):
    drill_min_mm: NonNegativeFloat | None = Field(None, description="Minimum drill diameter in mm.")
    drill_max_mm: PositiveFloat | None = Field(None, description="Maximum drill diameter in mm.")
    plating_m: PositiveFloat | None = Field(None, description="Plating thickness in meters.")
    hole_type: str | None = Field(None, description="Via type.")
    fill_sigma_s_per_m: NonNegativeFloat | None = Field(
        None, description="Fill electrical conductivity in S/m."
    )
    fill_k_w_per_mk: NonNegativeFloat | None = Field(
        None, description="Fill thermal conductivity in W/(m K)."
    )


class LayerOverride(McpRequestModel):
    thickness_m: PositiveFloat | None = Field(None, description="Thickness in meters.")
    material: str | None = Field(None, description="Layer material.")
    permittivity: PositiveFloat | None = Field(None, description="Relative permittivity.")
    thermal_k_xy_w_per_mk: PositiveFloat | None = Field(
        None, description="In-plane conductivity in W/(m K)."
    )
    thermal_k_z_w_per_mk: PositiveFloat | None = Field(
        None, description="Through-plane conductivity in W/(m K)."
    )
    loss_tangent: NonNegativeFloat | None = Field(None, description="Dielectric loss tangent.")
    tcr_per_c: float | None = Field(
        None, description="Resistance temperature coefficient per degree Celsius."
    )
    coverage: NonNegativeFloat | None = Field(None, le=1, description="Fraction of layer covered.")


class MaterialOptions(McpRequestModel):
    via_rules: list[Plating] | None = Field(None, description="Via plating overrides.")
    layers: dict[str, LayerOverride] | None = Field(
        None, description="Material properties by layer name."
    )
    dx_mm: PositiveFloat | None = Field(None, description="Mesh pitch in mm.")
    scope_20mhz: bool | None = Field(None, description="Limit reported bandwidth to 20 MHz.")


class NoiseOptions(MaterialOptions):
    switch_net: str | None = Field(None, description="Single switching net.")
    switchers: list[Switcher] | None = Field(None, description="Explicit switching sources.")
    scan_radius_mm: PositiveFloat | None = Field(None, description="Search radius in mm.")
    supply_nets: list[str] | None = Field(None, description="Supply nets for victim ranking.")
    harmonics: PositiveInt | None = Field(None, le=2048, description="Harmonics to evaluate.")
    victims: list[str] | None = Field(None, description="Explicit victim nets.")
    limit: PositiveInt | None = Field(
        None,
        serialization_alias="top_k",
        description="Number of automatically selected victim nets.",
    )
    receivers: dict[str, Receiver] | None = Field(
        None, description="Receiver models by victim net."
    )
    field_height_mm: PositiveFloat | None = Field(
        None, description="Near-field sample height in mm."
    )


class ProfileOptions(MaterialOptions):
    net: str | None = Field(None, description="Supply net.")
    load_ref: str | None = Field(None, description="Load designator.")
    source_ref: str | None = Field(None, description="Source designator.")
    ground_net: str | None = Field(None, description="Return net.")
    current_a: PositiveFloat | None = Field(None, description="Load current in amperes.")
    voltage_v: PositiveFloat | None = Field(None, description="Rail voltage in volts.")
    step_a: PositiveFloat | None = Field(None, description="Load step in amperes.")
    slew_a_per_us: PositiveFloat | None = Field(None, description="Step slew in A/us.")
    total_tolerance: float | list[float] | str | None = Field(
        None, description="Total voltage tolerance."
    )
    ac_tolerance: float | list[float] | str | None = Field(None, description="AC tolerance.")
    dc_tolerance: float | list[float] | str | None = Field(None, description="DC tolerance.")
    loop_bandwidth_hz: PositiveFloat | None = Field(
        None, description="Regulator loop bandwidth in Hz."
    )
    load_line_ohm: NonNegativeFloat | None = Field(None, description="Load line in ohms.")
    dc_accuracy_pct_or_v: float | str | None = Field(
        None, description="Regulator accuracy in percent or volts."
    )
    ideal_return: bool | None = Field(None, description="Assume an ideal ground path.")
    large_pad_as_copper: bool | None = Field(
        None, description="Include large pads in the copper mesh."
    )
    mesh_backend: str | None = Field(None, description="Mesh backend, e.g. tri_p1.")
    via_grading: NonNegativeInt | None = Field(None, description="Mesh grading near vias.")
    solver: str | None = Field(None, description="DC linear solver.")
    thermal: bool | None = Field(None, description="Enable thermal coupling.")
    frequency_hz: tuple[PositiveFloat, PositiveFloat] | None = Field(
        None, description="[start,stop] in Hz."
    )
    points_per_decade: int | None = Field(None, ge=2, le=1000, description="Sweep density.")
    anchors_per_decade: int | None = Field(None, ge=1, le=24, description="Anchor point density.")
    infer_supply_pins: bool | None = Field(None, description="Infer supply pins.")
    probe_pins: list[str] | None = Field(None, description="Supply probe pins.")
    probe_ground_pins: list[str] | None = Field(None, description="Return probe pins.")
    vrm_r_ohm: NonNegativeFloat | None = Field(None, description="Regulator resistance in ohms.")
    vrm_l_h: NonNegativeFloat | None = Field(None, description="Regulator inductance in henries.")
    near_rail: bool | None = Field(None, description="Use coarse near-rail evaluation.")
    phase_margin_deg: float | None = Field(None, description="Phase margin in degrees.")
    mask: Mask | None = Field(None, description="Ascending [Hz,ohm] target limits.")
    mask_upper_hz: PositiveFloat | None = Field(
        None, description="Upper frequency for mask checks."
    )


class Ripple(McpRequestModel):
    full: list[float] = Field(description="Full-band ripple in mV.")
    scope: list[float] = Field(description="20 MHz ripple in mV.")


class MarginOptions(ProfileOptions, NoiseOptions):
    ripple_mv: list[float] | dict[str, list[float] | Ripple] | None = Field(
        None, description="Ripple samples in mV or per REF.NET samples."
    )
