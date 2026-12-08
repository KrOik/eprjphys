"""EDA-neutral board geometry intermediate representation (IR).

All coordinates in the IR are normalized to millimeters (mm) and copper
thicknesses to SI meters (m) so solvers stay independent of JLC EDA or KiCad
file quirks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

Point2D = tuple[float, float]


@dataclass(frozen=True, slots=True)
class StackupLayer:
    name: str
    index: int
    kind: str  # "copper" | "dielectric"
    thickness_m: float
    material: str = "copper"


@dataclass(frozen=True, slots=True)
class CopperPolygon:
    net: str
    layer: str
    exterior_mm: tuple[Point2D, ...]
    holes_mm: tuple[tuple[Point2D, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class TraceSegment:
    net: str
    layer: str
    start_mm: Point2D
    end_mm: Point2D
    width_mm: float


@dataclass(frozen=True, slots=True)
class Via:
    net: str
    x_mm: float
    y_mm: float
    drill_mm: float
    pad_mm: float
    start_layer: str
    end_layer: str
    plating_m: float = 20.0e-6


@dataclass(frozen=True, slots=True)
class Pad:
    refdes: str
    pin: str
    net: str
    layer: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float


@dataclass(frozen=True, slots=True)
class KeepoutRegion:
    layer: str
    exterior_mm: tuple[Point2D, ...]
    reason: str = "keepout"


@dataclass(frozen=True, slots=True)
class NetInfo:
    name: str
    is_power: bool = False
    is_ground: bool = False
    is_high_speed: bool = False


@dataclass(slots=True)
class BoardGeometry:
    """Canonical board representation consumed by all deterministic solvers."""

    name: str
    source_eda: str = "jlc-eprj3"
    stackup: list[StackupLayer] = field(default_factory=list)
    nets: dict[str, NetInfo] = field(default_factory=dict)
    polygons: list[CopperPolygon] = field(default_factory=list)
    traces: list[TraceSegment] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    pads: list[Pad] = field(default_factory=list)
    keepouts: list[KeepoutRegion] = field(default_factory=list)

    def copper_layers(self) -> list[StackupLayer]:
        return sorted(
            (layer for layer in self.stackup if layer.kind == "copper"),
            key=lambda item: item.index,
        )

    def traces_on_net(self, net: str) -> list[TraceSegment]:
        return [t for t in self.traces if t.net == net]

    def polygons_on_layer(self, layer: str, net: str | None = None) -> list[CopperPolygon]:
        return [
            p
            for p in self.polygons
            if p.layer == layer and (net is None or p.net == net)
        ]
