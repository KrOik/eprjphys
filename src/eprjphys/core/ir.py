"""EDA-neutral board geometry intermediate representation (IR).

All coordinates in the IR are normalized to right-handed Y-up millimeters (mm)
and copper/dielectric thicknesses to SI meters (m) so solvers stay independent
of JLC EDA or KiCad file quirks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Point2D = tuple[float, float]


@dataclass(frozen=True, slots=True)
class StackupLayer:
    name: str
    index: int
    kind: str  # "copper" | "dielectric"
    thickness_m: float
    material: str = "copper"
    layer_id: int | None = None
    permittivity: float | None = None
    thermal_k_xy_w_per_mk: float | None = None
    thermal_k_z_w_per_mk: float | None = None
    loss_tangent: float | None = None
    color: str | None = None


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
    is_tht_pad: bool = False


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
    drill_mm: float = 0.0
    plated: bool = True
    copper_polygons: tuple[CopperPolygon, ...] = ()
    drill_outline_mm: tuple[Point2D, ...] = ()


@dataclass(frozen=True, slots=True)
class KeepoutRegion:
    layer: str
    exterior_mm: tuple[Point2D, ...]
    reason: str = "keepout"
    prohibit_types: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NetInfo:
    name: str
    is_power: bool = False
    is_ground: bool = False
    is_high_speed: bool = False


@dataclass(frozen=True, slots=True)
class FootprintGraphic:
    layer: str
    paths_mm: tuple[tuple[Point2D, ...], ...]
    width_mm: float
    filled: bool = False


@dataclass(frozen=True, slots=True)
class Component:
    refdes: str
    component_id: str
    layer: str
    x_mm: float
    y_mm: float
    angle_deg: float = 0.0
    footprint: str = ""
    value: str = ""
    part_class: str = ""
    footprint_name: str = ""
    footprint_graphics: tuple[FootprintGraphic, ...] = ()


@dataclass(frozen=True, slots=True)
class BoardOutline:
    exterior_mm: tuple[Point2D, ...]
    cutouts_mm: tuple[tuple[Point2D, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class PourRegion:
    pour_id: str
    net: str
    layer: str
    exterior_mm: tuple[Point2D, ...]
    name: str = ""
    order: int = 0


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
    components: list[Component] = field(default_factory=list)
    outline: BoardOutline | None = None
    pours: list[PourRegion] = field(default_factory=list)
    layer_id_to_name: dict[int, str] = field(default_factory=dict)
    # Non-fatal, deterministic parser diagnostics (e.g. ambiguous unit inference).
    parse_warnings: list[str] = field(default_factory=list)
    # Optional stackup preset ID (from EDA preferenceConfig or explicit preset application).
    stackup_preset: str | None = None
    # Optional stackup auto-detection metadata (preset_id, confidence, matched_features, warnings).
    stackup_detection: dict[str, Any] | None = None

    def copper_layers(self) -> list[StackupLayer]:
        return sorted(
            (layer for layer in self.stackup if layer.kind == "copper"),
            key=lambda item: item.index,
        )

    def ordered_stackup(self) -> list[StackupLayer]:
        return sorted(self.stackup, key=lambda item: item.index)

    def layer_name_to_id(self) -> dict[str, int]:
        return {name: lid for lid, name in self.layer_id_to_name.items()}

    def resolve_layer_name(self, layer_id: int) -> str | None:
        return self.layer_id_to_name.get(layer_id)

    def traces_on_net(self, net: str) -> list[TraceSegment]:
        return [t for t in self.traces if t.net == net]

    def vias_on_net(self, net: str) -> list[Via]:
        return [v for v in self.vias if v.net == net]

    def pads_on_net(self, net: str) -> list[Pad]:
        return [p for p in self.pads if p.net == net]

    def polygons_on_layer(self, layer: str, net: str | None = None) -> list[CopperPolygon]:
        return [
            p
            for p in self.polygons
            if p.layer == layer and (net is None or p.net == net)
        ]

    def net_to_refs(self) -> dict[str, list[str]]:
        """Build a deterministic net -> sorted unique component refdes map from pads."""
        mapping: dict[str, set[str]] = {}
        for pad in self.pads:
            if pad.net and pad.refdes:
                mapping.setdefault(pad.net, set()).add(pad.refdes)
        return {net: sorted(refs) for net, refs in sorted(mapping.items())}

    def bounding_box_mm(self) -> tuple[float, float, float, float] | None:
        """Return (min_x, min_y, max_x, max_y) in mm from outline or copper geometry."""
        xs: list[float] = []
        ys: list[float] = []
        if self.outline and self.outline.exterior_mm:
            for x, y in self.outline.exterior_mm:
                xs.append(x)
                ys.append(y)
        else:
            for poly in self.polygons:
                for x, y in poly.exterior_mm:
                    xs.append(x)
                    ys.append(y)
            for trace in self.traces:
                xs.extend((trace.start_mm[0], trace.end_mm[0]))
                ys.extend((trace.start_mm[1], trace.end_mm[1]))
            for via in self.vias:
                xs.append(via.x_mm)
                ys.append(via.y_mm)
            for pad in self.pads:
                xs.append(pad.x_mm)
                ys.append(pad.y_mm)
        if not xs:
            return None
        return (min(xs), min(ys), max(xs), max(ys))
