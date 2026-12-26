"""Inline design, manufacturing and placement checks. Lengths default to mm unless marked."""

from typing import Annotated, Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat

from .common import McpRequestModel

Pose = Annotated[list[float], Field(min_length=2, max_length=3)]
Pins = dict[str, str | None] | list[str]
Pair = Annotated[list[str], Field(min_length=2, max_length=2)]


class PadRules(McpRequestModel):
    same_net_gap_warn_mm: NonNegativeFloat | None = Field(
        None, description="Same-net gap warn (mm)."
    )
    short_error_mm: NonNegativeFloat | None = Field(
        None, description="Short error (mm)."
    )
    short_warn_mm: NonNegativeFloat | None = Field(
        None, description="Short warn (mm)."
    )
    pad_via_error_mm: NonNegativeFloat | None = Field(
        None, description="Min pad-via gap (mm)."
    )
    hole_pad_error_mm: NonNegativeFloat | None = Field(
        None, description="Min hole-pad gap (mm)."
    )
    hole_hole_error_mm: NonNegativeFloat | None = Field(
        None, description="Min hole-hole gap (mm)."
    )
    mask_dam_warn_mm: NonNegativeFloat | None = Field(
        None, description="Mask dam warn (mm)."
    )
    edge_error_mm: NonNegativeFloat | None = Field(
        None, description="Edge error (mm)."
    )
    edge_warn_mm: NonNegativeFloat | None = Field(
        None, description="Edge warn (mm)."
    )
    track_clear_error_mm: NonNegativeFloat | None = Field(
        None, description="Track clear error (mm)."
    )
    track_clear_warn_mm: NonNegativeFloat | None = Field(
        None, description="Track clear warn (mm)."
    )
    intra_error_mm: NonNegativeFloat | None = Field(
        None, description="Intra-part error (mm)."
    )
    intra_warn_mm: NonNegativeFloat | None = Field(
        None, description="Intra-part warn (mm)."
    )


class DfmRules(McpRequestModel):
    clearance_mm: NonNegativeFloat | None = Field(None, description="Clearance (mm).")
    track_width_mm: NonNegativeFloat | None = Field(None, description="Min track (mm).")
    edge_clearance_mm: NonNegativeFloat | None = Field(
        None, description="Edge clearance (mm)."
    )
    min_drill_mm: NonNegativeFloat | None = Field(None, description="Min drill (mm).")
    min_ring_mm: NonNegativeFloat | None = Field(None, description="Min annular ring (mm).")
    via_min_mm: NonNegativeFloat | None = Field(None, description="Min via pad (mm).")
    via_max_mm: PositiveFloat | None = Field(None, description="Max via pad (mm).")
    min_angle_deg: NonNegativeFloat | None = Field(
        None, le=180, description="Min track angle (deg)."
    )
    net_widths_mm: dict[str, PositiveFloat] | None = Field(
        None, description="Min width (mm) by net."
    )
    ground_nets: list[str] | None = Field(None, description="Ground nets.")
    clearance: NonNegativeFloat | None = Field(None, description="Clearance (mil).")
    track_width: PositiveFloat | dict[str, PositiveFloat] | None = Field(
        None, alias="trackWidth", description="Track width (mil)."
    )
    min_track: NonNegativeFloat | None = Field(
        None, alias="minTrack", description="Min track (mil)."
    )
    edge: NonNegativeFloat | None = Field(None, description="Edge clearance (mil).")
    min_drill: NonNegativeFloat | None = Field(
        None, alias="minDrill", description="Min drill (mil)."
    )
    min_ring: NonNegativeFloat | None = Field(
        None, alias="minRing", description="Min ring (mil)."
    )
    via_min: NonNegativeFloat | None = Field(
        None, alias="viaMin", description="Min via pad (mil)."
    )
    via_max: PositiveFloat | None = Field(
        None, alias="viaMax", description="Max via pad (mil)."
    )
    min_angle: NonNegativeFloat | None = Field(
        None, alias="minAngle", le=180, description="Min angle (deg)."
    )


class Row(McpRequestModel):
    name: str | None = Field(None, description="Row name.")
    refs: list[str] = Field(min_length=2, description="Components in row order.")
    axis: Literal["x", "y"] = Field(description="Alignment axis.")
    tolerance_mm: NonNegativeFloat | None = Field(None, description="Alignment tolerance in mm.")
    pitch_mm: PositiveFloat | None = Field(None, description="Expected pitch in mm.")


class Position(McpRequestModel):
    pose_mm: Pose | None = Field(
        None, description="Pose [x, y, deg] (mm)."
    )
    pose_mil: Pose | None = Field(
        None, description="Pose [x, y, deg] (mil)."
    )
    x_mm: float | None = Field(None, description="X (mm).")
    y_mm: float | None = Field(None, description="Y (mm).")
    angle_deg: float | None = Field(None, description="Angle (deg).")
    tolerance_mm: NonNegativeFloat | None = Field(None, description="Pos tolerance (mm).")
    angle_tolerance_deg: NonNegativeFloat | None = Field(
        None, description="Angle tolerance (deg)."
    )


class FixedPosition(Position):
    ref: str = Field(description="Refdes.")


class Service(McpRequestModel):
    from_ref: str = Field(alias="from", description="Source ref.")
    to: str = Field(description="Target ref.")
    name: str | None = Field(None, description="Name.")
    max_distance_mm: NonNegativeFloat = Field(description="Max distance (mm).")


class Edge(McpRequestModel):
    ref: str | None = Field(None, description="Refdes.")
    refs: list[str] | None = Field(None, description="Refdes list.")
    edge: Literal["left", "right", "top", "bottom"] = Field(description="Board edge.")
    max_inset_mm: NonNegativeFloat = Field(description="Max inset (mm).")


class LengthGroup(McpRequestModel):
    name: str | None = Field(None, description="Group name.")
    nets: list[str] = Field(min_length=2, description="Matched nets.")
    tolerance_mm: NonNegativeFloat = Field(description="Max delta (mm).")


class PlacementReview(McpRequestModel):
    mode: str | None = Field(None, description="'placed-only' skips routing.")
    rows: list[Row] | None = Field(None, description="Row checks.")
    fixed: dict[str, Pose | Position] | list[FixedPosition] | None = Field(
        None, description="Fixed positions."
    )
    fixed_tolerance_mm: NonNegativeFloat | None = Field(
        None, description="Default pos tolerance (mm)."
    )
    fixed_angle_tolerance_deg: NonNegativeFloat | None = Field(
        None, description="Default angle tolerance (deg)."
    )
    services: list[Service] | None = Field(None, description="Proximity checks.")
    edges: list[Edge] | None = Field(None, description="Edge checks.")
    length_groups: list[LengthGroup] | None = Field(None, description="Length groups.")
    pair_max_skew_mm: NonNegativeFloat | None = Field(
        None, description="Max pair skew (mm)."
    )
    pairs: list[Pair] | None = Field(None, description="Diff net pairs.")


class SymbolPin(McpRequestModel):
    num: str | int | None = Field(None, description="Pin number.")
    name: str | None = Field(None, description="Pin name.")
    dir: str | None = Field(None, description="Pin electrical direction.")


class Symbol(McpRequestModel):
    name: str | None = Field(None, description="Symbol name.")
    pins: list[SymbolPin | str] | None = Field(None, description="Symbol pins.")


class Unit(McpRequestModel):
    id: str = Field(description="Unit suffix.")
    pins: Pins | None = Field(None, description="Pin-to-net assignments.")


class PartRoles(McpRequestModel):
    roles: dict[str, str] | None = Field(None, description="Component role assignments.")
    pin_roles: dict[str, str | list[str]] | None = Field(None, description="Pin groups by role.")
    required_roles: list[str] | None = Field(None, description="Required pin roles.")


class RoleAssignment(PartRoles):
    ref: str = Field(description="Component reference.")


class Part(PartRoles):
    id: str | None = Field(None, description="Part designator.")
    ref: str | None = Field(None, description="Reference designator for intent assertions.")
    designator: str | None = Field(None, description="PCB designator.")
    pins: Pins | None = Field(None, description="Pin-to-net assignments.")
    value: str | float | None = Field(None, description="Component value.")
    polarity: dict[str, str] | str | None = Field(
        None, description="Pin polarities or positive pin."
    )
    role: str | None = Field(None, description="Circuit function.")
    symbol: Symbol | None = Field(None, description="Symbol definition.")
    symbol_pins: list[str] | None = Field(None, description="Ordered symbol pin names.")
    ic: str | bool | None = Field(None, description="IC symbol identifier or flag.")
    pinout_source: str | None = Field(None, description="Pin assignment evidence.")


class ElectricalPart(McpRequestModel):
    id: str = Field(min_length=1, description="Part designator.")
    pins: Pins | None = Field(None, description="Pin-to-net assignments.")
    value: str | float | None = Field(None, description="Component value.")
    symbol: Symbol | None = Field(None, description="Symbol definition.")
    ic: str | None = Field(None, description="IC symbol name.")
    pin_dirs: dict[str, str] | None = Field(
        None, alias="pinDirs", description="Electrical directions by pin."
    )
    bridge: str | None = Field(None, description="Set to ok for a permitted bridge.")
    units: list[Unit] | None = Field(None, description="Multi-unit symbols.")
    multi_unit_base: str | None = Field(
        None, alias="multiUnitBase", description="Shared package reference."
    )


class Polarity(McpRequestModel):
    ref: str = Field(description="Polarized component reference.")
    plus_pin: str | None = Field(None, description="Positive pin number.")
    polarity: dict[str, str] | str | None = Field(
        None, description="Pin polarities or positive pin."
    )
    role: str | None = Field(None, description="Component function.")


class DecouplingRequirement(McpRequestModel):
    net: str = Field(description="Supply net.")
    gnd: str | None = Field(None, description="Ground net.")
    min_caps: NonNegativeInt | None = Field(None, description="Minimum number of decouplers.")


class Decoupling(McpRequestModel):
    all_up: bool | None = Field(None, description="Check every positive supply.")
    nets: list[DecouplingRequirement] | None = Field(
        None, description="Per-rail decoupling limits."
    )


class ValueBounds(McpRequestModel):
    min: str | float | None = Field(None, description="Minimum value.")
    max: str | float | None = Field(None, description="Maximum value.")


class ValueRange(ValueBounds):
    ref: str = Field(description="Component reference.")


class Divider(McpRequestModel):
    top: str = Field(description="Upper resistor reference.")
    bottom: str = Field(description="Lower resistor reference.")
    input: str | None = Field(None, description="Input net.")
    output: str | None = Field(None, description="Output net.")
    ratio: PositiveFloat | None = Field(None, description="Expected divider ratio.")
    tol: NonNegativeFloat | None = Field(None, description="Ratio tolerance.")
    vref: float | None = Field(None, description="Reference voltage in volts.")
    vout: float | None = Field(None, description="Target output in volts.")
    vtol: NonNegativeFloat | None = Field(None, description="Relative voltage tolerance.")
    vtol_pct: NonNegativeFloat | None = Field(None, description="Voltage tolerance in percent.")


class SupplyNet(McpRequestModel):
    power: Literal["up", "down"] | None = Field(None, description="Supply direction.")


class Expectation(McpRequestModel):
    mode: str | None = Field(None, description="Use placed-only to skip routing checks.")
    pairs: list[Pair] | None = Field(None, description="Differential net pairs.")
    decoupling: Decoupling | list[DecouplingRequirement] | None = Field(
        None, description="Required decoupling."
    )
    value_range: dict[str, ValueBounds] | list[ValueRange] | None = Field(
        None, description="Component value checks."
    )
    divider: Divider | list[Divider] | None = Field(None, description="Voltage divider checks.")
    polarity: list[Polarity] | None = Field(None, description="Polarity checks.")
    roles: list[RoleAssignment] | None = Field(
        None, description="Required component and pin roles."
    )


class Circuit(McpRequestModel):
    powers: dict[str, Literal["up", "down"] | bool] | list[str] | None = Field(
        None, description="Supply directions by net or positive supply names."
    )
    ground_nets: list[str] | None = Field(None, description="Ground names.")
    nets: dict[str, SupplyNet] | None = Field(None, description="Per-net settings.")
    parts: list[Part] | None = Field(None, description="Component declarations.")
    expect: Expectation | None = Field(None, description="Electrical expectations.")


class DesignIntent(Circuit, Expectation):
    """Power, component and electrical expectations."""


class ElectricalDesign(McpRequestModel):
    name: str | None = Field(None, description="Design name.")
    parts: list[ElectricalPart] | None = Field(
        None, description="Schematic component declarations."
    )
    powers: dict[str, str | bool] | list[str] | None = Field(
        None, description="Supply names or properties by net."
    )
    nets: dict[str, SupplyNet] | None = Field(None, description="Net supply directions.")
