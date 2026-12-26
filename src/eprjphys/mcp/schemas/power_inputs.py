"""Solver options for individual power integrity actions."""

from typing import Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat, PositiveInt

from .common import McpRequestModel
from .field_inputs import Mask
from .study_inputs import StudyOptions


class TargetOptions(StudyOptions):
    ripple_pct: PositiveFloat | None = Field(
        None, description="Allowed ripple (%)."
    )
    step_a: PositiveFloat | None = Field(None, description="Load step (A).")
    points: int | None = Field(
        None, ge=3, le=32769, description="Log sweep points."
    )
    f_min_hz: PositiveFloat | None = Field(None, description="Min freq (Hz).")
    f_max_hz: PositiveFloat | None = Field(None, description="Max freq (Hz).")
    mask: Mask | None = Field(None, description="Ascending [Hz, ohm] mask.")
    source_r_ohm: PositiveFloat | None = Field(None, description="Source R (ohm).")
    source_l_nh: NonNegativeFloat | None = Field(None, description="Source L (nH).")


class LoopLeg(McpRequestModel):
    net: str = Field(description="Net.")
    start: str = Field(description="Start refdes.")
    end: str = Field(description="End refdes.")
    start_pin: str | None = Field(None, description="Start pad.")
    end_pin: str | None = Field(None, description="End pad.")
    length_mm: NonNegativeFloat | None = Field(None, description="Length (mm).")
    weight: PositiveFloat | None = Field(None, description="Current fraction.")
    return_path: bool | None = Field(None, description="Ground return leg.")
    branch: str | None = Field(None, description="Branch ID.")
    path_mm: list[tuple[float, float, str]] | None = Field(
        None, description="[x_mm, y_mm, layer] points."
    )
    widths_mm: list[float] | None = Field(None, description="Widths (mm).")
    via_count: NonNegativeInt | None = Field(None, description="Via count.")


class Switcher(McpRequestModel):
    net: str = Field(description="Switch net.")
    topology: Literal["buck", "boost"] | None = Field(None, description="Topology.")
    vin_v: PositiveFloat | None = Field(None, description="Vin (V).")
    vout_v: PositiveFloat | None = Field(None, description="Vout (V).")
    current_a: NonNegativeFloat | None = Field(None, description="Switch I (A).")
    frequency_hz: PositiveFloat | None = Field(None, description="Switch freq (Hz).")
    rise_ns: PositiveFloat | None = Field(None, description="Rise time (ns).")
    fall_ns: PositiveFloat | None = Field(None, description="Fall time (ns).")
    inductance_h: PositiveFloat | None = Field(None, description="Inductance (H).")
    phases: PositiveInt | None = Field(None, le=128, description="Phases.")
    coss_pf: NonNegativeFloat | None = Field(None, description="Coss (pF).")
    copper_pf: NonNegativeFloat | None = Field(
        None, description="Copper C (pF)."
    )
    qrr_nc: NonNegativeFloat | None = Field(None, description="Qrr (nC).")
    dead_ns: NonNegativeFloat | None = Field(None, description="Dead time (ns).")
    loop_nh: PositiveFloat | None = Field(None, description="Loop L (nH).")
    loop_ohm: NonNegativeFloat | None = Field(None, description="Loop R (ohm).")
    shared_ohm: NonNegativeFloat | None = Field(
        None, description="Shared return R (ohm)."
    )
    shielded: bool | None = Field(None, description="Shielded inductor.")
    plane_images: bool | None = Field(
        None, description="Model ground-plane magnetic images."
    )
    turns: PositiveInt | None = Field(None, description="Turns.")
    coil_radius_mm: PositiveFloat | None = Field(None, description="Coil radius (mm).")
    winding_axis: tuple[float, float, float] | None = Field(
        None, description="Winding axis vector."
    )
    coil_mm: tuple[float, float, float] | None = Field(
        None, description="Coil center [x, y, z] (mm)."
    )
    hot_loops: list[LoopLeg] | None = Field(None, description="Commutation loops.")
    ripple_net: str | None = Field(None, description="Ripple rail.")
    ripple_ref: str | None = Field(None, description="Ripple load.")


class Receiver(McpRequestModel):
    family: (
        Literal["cmos", "open_drain", "series", "parallel", "lvds", "analog", "undriven"] | None
    ) = Field(None, description="Receiver family.")
    driver: NonNegativeInt | None = Field(None, description="Driver node index.")
    receiver: NonNegativeInt | None = Field(None, description="Receiver node index.")
    vdd_v: PositiveFloat | None = Field(None, description="Vdd (V).")
    voh_v: float | None = Field(None, description="Voh (V).")
    vol_v: float | None = Field(None, description="Vol (V).")
    vih_v: float | None = Field(None, description="Vih (V).")
    vil_v: float | None = Field(None, description="Vil (V).")
    high_margin_mv: float | None = Field(None, description="High margin (mV).")
    low_margin_mv: float | None = Field(None, description="Low margin (mV).")
    high_ohm: PositiveFloat | None = Field(None, description="High drive R (ohm).")
    low_ohm: PositiveFloat | None = Field(None, description="Low drive R (ohm).")
    termination_ohm: PositiveFloat | None = Field(None, description="Termination (ohm).")
    input_pf: NonNegativeFloat | None = Field(None, description="Input C (pF).")
    driver_ohm: PositiveFloat | None = Field(
        None, description="Fallback drive R (ohm)."
    )
    receiver_ohm: PositiveFloat | None = Field(None, description="Alias for termination_ohm.")
    receiver_pf: NonNegativeFloat | None = Field(None, description="Alias for input_pf.")
    height_mm: PositiveFloat | None = Field(None, description="Height over reference (mm).")
    split_nh: NonNegativeFloat | None = Field(None, description="Split L (nH).")
    loss_tangent: NonNegativeFloat | None = Field(None, description="Loss tangent.")


class Plating(McpRequestModel):
    drill_min_mm: NonNegativeFloat | None = Field(None, description="Min drill (mm).")
    drill_max_mm: PositiveFloat | None = Field(None, description="Max drill (mm).")
    plating_m: PositiveFloat | None = Field(None, description="Plating thickness (m).")
    hole_type: str | None = Field(None, description="Via type.")
    fill_sigma_s_per_m: NonNegativeFloat | None = Field(
        None, description="Fill sigma (S/m)."
    )
    fill_k_w_per_mk: NonNegativeFloat | None = Field(
        None, description="Fill k (W/mK)."
    )


class LayerOverride(McpRequestModel):
    thickness_m: PositiveFloat | None = Field(None, description="Thickness (m).")
    material: str | None = Field(None, description="Material.")
    permittivity: PositiveFloat | None = Field(None, description="Er.")
    thermal_k_xy_w_per_mk: PositiveFloat | None = Field(
        None, description="In-plane k (W/mK)."
    )
    thermal_k_z_w_per_mk: PositiveFloat | None = Field(
        None, description="Through-plane k (W/mK)."
    )
    loss_tangent: NonNegativeFloat | None = Field(None, description="Loss tangent.")
    tcr_per_c: float | None = Field(
        None, description="TCR (1/C)."
    )
    coverage: NonNegativeFloat | None = Field(None, le=1, description="Coverage fraction.")


class MaterialOptions(McpRequestModel):
    via_rules: list[Plating] | None = Field(None, description="Via plating rules.")
    layers: dict[str, LayerOverride] | None = Field(
        None, description="Layer material overrides."
    )
    dx_mm: PositiveFloat | None = Field(None, description="Mesh pitch (mm).")
    scope_20mhz: bool | None = Field(None, description="Limit BW to 20 MHz.")


class NoiseOptions(MaterialOptions):
    switch_net: str | None = Field(None, description="Switch net.")
    switchers: list[Switcher] | None = Field(None, description="Switching sources.")
    scan_radius_mm: PositiveFloat | None = Field(None, description="Scan radius (mm).")
    supply_nets: list[str] | None = Field(None, description="Supply nets.")
    harmonics: PositiveInt | None = Field(None, le=2048, description="Harmonic count.")
    victims: list[str] | None = Field(None, description="Victim nets.")
    limit: PositiveInt | None = Field(
        None,
        serialization_alias="top_k",
        description="Auto victim net limit.",
    )
    receivers: dict[str, Receiver] | None = Field(
        None, description="Receivers by victim net."
    )
    field_height_mm: PositiveFloat | None = Field(
        None, description="Sample height (mm)."
    )


class ProfileOptions(MaterialOptions):
    net: str | None = Field(None, description="Supply net.")
    load_ref: str | None = Field(None, description="Load refdes.")
    source_ref: str | None = Field(None, description="Source refdes.")
    ground_net: str | None = Field(None, description="Return net.")
    current_a: PositiveFloat | None = Field(None, description="Load I (A).")
    voltage_v: PositiveFloat | None = Field(None, description="Rail V.")
    step_a: PositiveFloat | None = Field(None, description="Step I (A).")
    slew_a_per_us: PositiveFloat | None = Field(None, description="Slew (A/us).")
    total_tolerance: float | list[float] | str | None = Field(
        None, description="Total V tolerance."
    )
    ac_tolerance: float | list[float] | str | None = Field(None, description="AC tolerance.")
    dc_tolerance: float | list[float] | str | None = Field(None, description="DC tolerance.")
    loop_bandwidth_hz: PositiveFloat | None = Field(
        None, description="VRM loop BW (Hz)."
    )
    load_line_ohm: NonNegativeFloat | None = Field(None, description="Load line (ohm).")
    dc_accuracy_pct_or_v: float | str | None = Field(
        None, description="DC accuracy (% or V)."
    )
    ideal_return: bool | None = Field(None, description="Ideal ground return.")
    large_pad_as_copper: bool | None = Field(
        None, description="Mesh large pads as copper."
    )
    mesh_backend: str | None = Field(None, description="Mesh backend.")
    via_grading: NonNegativeInt | None = Field(None, description="Via mesh grading.")
    solver: str | None = Field(None, description="DC linear solver.")
    thermal: bool | None = Field(None, description="Thermal coupling.")
    frequency_hz: tuple[PositiveFloat, PositiveFloat] | None = Field(
        None, description="[start, stop] (Hz)."
    )
    points_per_decade: int | None = Field(None, ge=2, le=1000, description="Points/decade.")
    anchors_per_decade: int | None = Field(None, ge=1, le=24, description="Anchors/decade.")
    infer_supply_pins: bool | None = Field(None, description="Infer supply pins.")
    probe_pins: list[str] | None = Field(None, description="Supply probe pins.")
    probe_ground_pins: list[str] | None = Field(None, description="Return probe pins.")
    vrm_r_ohm: NonNegativeFloat | None = Field(None, description="VRM R (ohm).")
    vrm_l_h: NonNegativeFloat | None = Field(None, description="VRM L (H).")
    near_rail: bool | None = Field(None, description="Coarse near-rail mode.")
    phase_margin_deg: float | None = Field(None, description="Phase margin (deg).")
    mask: Mask | None = Field(None, description="Ascending [Hz, ohm] mask.")
    mask_upper_hz: PositiveFloat | None = Field(
        None, description="Max mask freq (Hz)."
    )


class Ripple(McpRequestModel):
    full: list[float] = Field(description="Full-band ripple (mV).")
    scope: list[float] = Field(description="20 MHz ripple (mV).")


class MarginOptions(ProfileOptions, NoiseOptions):
    ripple_mv: list[float] | dict[str, list[float] | Ripple] | None = Field(
        None, description="Ripple samples (mV)."
    )
