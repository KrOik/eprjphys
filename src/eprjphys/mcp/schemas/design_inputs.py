"""Inline design, manufacturing and placement checks. Lengths default to mm unless marked."""

from typing import Annotated, Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat

from .common import McpRequestModel

Pose = Annotated[list[float], Field(min_length=2, max_length=3)]
Pins = dict[str, str | None] | list[str]
Pair = Annotated[list[str], Field(min_length=2, max_length=2)]


class PadRules(McpRequestModel):
    same_net_gap_warn_mm: NonNegativeFloat | None = Field(
        None, description="Same-net gap warning threshold in mm."
    )
    short_error_mm: NonNegativeFloat | None = Field(
        None, description="Short error threshold in mm."
    )
    short_warn_mm: NonNegativeFloat | None = Field(
        None, description="Short warning threshold in mm."
    )
    pad_via_error_mm: NonNegativeFloat | None = Field(
        None, description="Minimum pad-to-via gap in mm."
    )
    hole_pad_error_mm: NonNegativeFloat | None = Field(
        None, description="Minimum hole-to-pad gap in mm."
    )
    hole_hole_error_mm: NonNegativeFloat | None = Field(
        None, description="Minimum hole-to-hole gap in mm."
    )
    mask_dam_warn_mm: NonNegativeFloat | None = Field(
        None, description="Solder mask dam warning threshold in mm."
    )
    edge_error_mm: NonNegativeFloat | None = Field(
        None, description="Edge clearance error threshold in mm."
    )
    edge_warn_mm: NonNegativeFloat | None = Field(
        None, description="Edge clearance warning threshold in mm."
    )
    track_clear_error_mm: NonNegativeFloat | None = Field(
        None, description="Track clearance error threshold in mm."
    )
    track_clear_warn_mm: NonNegativeFloat | None = Field(
        None, description="Track clearance warning threshold in mm."
    )
    intra_error_mm: NonNegativeFloat | None = Field(
        None, description="Intra-footprint error threshold in mm."
    )
    intra_warn_mm: NonNegativeFloat | None = Field(
        None, description="Intra-footprint warning threshold in mm."
    )


class DfmRules(McpRequestModel):
    clearance_mm: NonNegativeFloat | None = Field(None, description="Copper clearance in mm.")
    track_width_mm: NonNegativeFloat | None = Field(None, description="Minimum track width in mm.")
    edge_clearance_mm: NonNegativeFloat | None = Field(
        None, description="Board edge clearance in mm."
    )
    min_drill_mm: NonNegativeFloat | None = Field(None, description="Minimum drill diameter in mm.")
    min_ring_mm: NonNegativeFloat | None = Field(None, description="Minimum annular ring in mm.")
    via_min_mm: NonNegativeFloat | None = Field(None, description="Minimum via pad diameter in mm.")
    via_max_mm: PositiveFloat | None = Field(None, description="Maximum via pad diameter in mm.")
    min_angle_deg: NonNegativeFloat | None = Field(
        None, le=180, description="Minimum track angle in degrees."
    )
    net_widths_mm: dict[str, PositiveFloat] | None = Field(
        None, description="Minimum width in mm by net."
    )
    ground_nets: list[str] | None = Field(None, description="Ground pour nets.")
    clearance: NonNegativeFloat | None = Field(None, description="Copper clearance in mils.")
    track_width: PositiveFloat | dict[str, PositiveFloat] | None = Field(
        None, alias="trackWidth", description="Default or per-net track width in mils."
    )
    min_track: NonNegativeFloat | None = Field(
        None, alias="minTrack", description="Minimum track width in mils."
    )
    edge: NonNegativeFloat | None = Field(None, description="Edge clearance in mils.")
    min_drill: NonNegativeFloat | None = Field(
        None, alias="minDrill", description="Minimum drill in mils."
    )
    min_ring: NonNegativeFloat | None = Field(
        None, alias="minRing", description="Minimum annular ring in mils."
    )
    via_min: NonNegativeFloat | None = Field(
        None, alias="viaMin", description="Minimum via pad diameter in mils."
    )
    via_max: PositiveFloat | None = Field(
        None, alias="viaMax", description="Maximum via pad diameter in mils."
    )
    min_angle: NonNegativeFloat | None = Field(
        None, alias="minAngle", le=180, description="Minimum track angle in degrees."
    )


class Row(McpRequestModel):
    name: str | None = Field(None, description="Row name.")
    refs: list[str] = Field(min_length=2, description="Components in row order.")
    axis: Literal["x", "y"] = Field(description="Alignment axis.")
    tolerance_mm: NonNegativeFloat | None = Field(None, description="Alignment tolerance in mm.")
    pitch_mm: PositiveFloat | None = Field(None, description="Expected pitch in mm.")


class Position(McpRequestModel):
    pose_mm: Pose | None = Field(
        None, description="Position [x,y,optional angle] in mm and degrees."
    )
    pose_mil: Pose | None = Field(
        None, description="Position [x,y,optional angle] in mils and degrees."
    )
    x_mm: float | None = Field(None, description="X position in mm.")
    y_mm: float | None = Field(None, description="Y position in mm.")
    angle_deg: float | None = Field(None, description="Rotation in degrees.")
    tolerance_mm: NonNegativeFloat | None = Field(None, description="Position tolerance in mm.")
    angle_tolerance_deg: NonNegativeFloat | None = Field(
        None, description="Rotation tolerance in degrees."
    )


class FixedPosition(Position):
    ref: str = Field(description="Component designator.")


class Service(McpRequestModel):
    from_ref: str = Field(alias="from", description="Source reference.")
    to: str = Field(description="Service reference.")
    name: str | None = Field(None, description="Relationship name.")
    max_distance_mm: NonNegativeFloat = Field(description="Maximum separation in mm.")


class Edge(McpRequestModel):
    ref: str | None = Field(None, description="Single component reference.")
    refs: list[str] | None = Field(None, description="Component references.")
    edge: Literal["left", "right", "top", "bottom"] = Field(description="Board edge.")
    max_inset_mm: NonNegativeFloat = Field(description="Maximum distance from edge in mm.")


class LengthGroup(McpRequestModel):
    name: str | None = Field(None, description="Match group name.")
    nets: list[str] = Field(min_length=2, description="Nets to match.")
    tolerance_mm: NonNegativeFloat = Field(description="Maximum length difference in mm.")


class PlacementReview(McpRequestModel):
    mode: str | None = Field(None, description="Use placed-only to skip routing checks.")
    rows: list[Row] | None = Field(None, description="Alignment and pitch checks.")
    fixed: dict[str, Pose | Position] | list[FixedPosition] | None = Field(
        None, description="Required component positions."
    )
    fixed_tolerance_mm: NonNegativeFloat | None = Field(
        None, description="Default fixed position tolerance in mm."
    )
    fixed_angle_tolerance_deg: NonNegativeFloat | None = Field(
        None, description="Default rotation tolerance in degrees."
    )
    services: list[Service] | None = Field(None, description="Component proximity requirements.")
    edges: list[Edge] | None = Field(None, description="Board edge placement requirements.")
    length_groups: list[LengthGroup] | None = Field(None, description="Matched-length groups.")
    pair_max_skew_mm: NonNegativeFloat | None = Field(
        None, description="Maximum differential skew in mm."
    )
    pairs: list[Pair] | None = Field(None, description="Differential net pairs.")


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
