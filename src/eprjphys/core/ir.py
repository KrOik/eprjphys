"""EDA-neutral board geometry intermediate representation (IR).

All coordinates in the IR are normalized to right-handed Y-up millimeters (mm)
and copper/dielectric thicknesses to SI meters (m) so solvers stay independent
of JLC EDA or KiCad file quirks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

Point2D = tuple[float, float]


@dataclass(frozen=True, slots=True)
class StackupLayer:
    name: str
    index: int
    kind: str  # "copper" | "dielectric" | "solder_mask" | "silkscreen"
    thickness_m: float
    material: str = "copper"
    layer_id: int | None = None
    permittivity: float | None = None
    thermal_k_xy_w_per_mk: float | None = None
    thermal_k_z_w_per_mk: float | None = None
    loss_tangent: float | None = None
    color: str | None = None
    tcr_per_c: float | None = None
    coverage: float = 1.0
    assumed: tuple[str, ...] = ()
    # Raw conductor material and thickness in metres. None for a canonical, explicitly
    # constructed layer; an imported tuple containing None is *not* measured evidence.
    foil_record: tuple[str | None, float | None] | None = None


@dataclass(frozen=True, slots=True)
class ViaPlatingRule:
    drill_min_mm: float = 0
    drill_max_mm: float = 100
    plating_m: float = 20e-6
    hole_type: str = "through"
    fill_sigma_s_per_m: float = 0
    fill_k_w_per_mk: float = 0


# Nominal class 2 design assumptions. Fabrication drawings take precedence.
CLASS_2_PLATING = (ViaPlatingRule(), ViaPlatingRule(0, 0.15, 12e-6, "microvia"))


@dataclass(frozen=True, slots=True)
class ThermalEdgeClamp:
    start_mm: Point2D
    end_mm: Point2D
    strip_width_mm: float
    temperature_c: float
    layers: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.layers is not None and not isinstance(self.layers, tuple):
            object.__setattr__(self, "layers", tuple(str(layer) for layer in self.layers))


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
    # ARC facets and poured strokes are copper, never addressable LINE primitives.
    editable: bool = field(default=True, compare=False, repr=False)
    is_arc: bool = field(default=False, compare=False, repr=False)
    arc_id: int | None = field(default=None, compare=False, repr=False)
    arc_mid_mm: Point2D | None = field(default=None, compare=False, repr=False)
    arc_length_mm: float | None = field(default=None, compare=False, repr=False)

    @property
    def path_length_mm(self) -> float:
        if self.arc_length_mm is not None:
            return float(self.arc_length_mm)
        return math.hypot(self.end_mm[0] - self.start_mm[0], self.end_mm[1] - self.start_mm[1])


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
    hole_type: str = "through"
    fill_sigma_s_per_m: float = 0
    fill_k_w_per_mk: float = 0
    # Per-via solder-mask expansion (mm). Negative values tent the via; None
    # falls back to BoardDesignRules.via_solder_mask_expansion_mm.
    solder_mask_expansion_mm: float | None = None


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
    # Per-pad mask expansions (mm); None falls back to board rules
    # (BoardDesignRules.solder_mask_expansion_mm, JLC default 2 mil = 0.0508 mm).
    solder_mask_expansion_mm: float | None = None
    paste_mask_expansion_mm: float | None = None
    # Connectivity known, physical footprint missing (e.g. JLC PAD_NET at part origin).
    # Keep the pin for the netlist, never use its placeholder coordinates as a probe.
    is_placeholder: bool = False
    # A library VIA shares the PAD_NET transport with physical pins, but its ID
    # identifies a copper barrel or a drill, never a schematic terminal.
    is_footprint_via: bool = False

    @property
    def is_netlist_pin(self) -> bool:
        """Keep real terminal assignments, including unresolved PAD_NET placeholders."""
        return not self.is_footprint_via and not (
            self.drill_mm > 0 and not self.plated and not self.net
        )

    @property
    def is_conductive(self) -> bool:
        """Electrical pad eligibility, independent of whether a net has been assigned."""
        return (
            not self.is_placeholder
            and (not self.drill_mm or self.plated)
            and (bool(self.copper_polygons) or (self.width_mm > 0 and self.height_mm > 0))
        )


@dataclass(frozen=True, slots=True)
class KeepoutRegion:
    layer: str
    exterior_mm: tuple[Point2D, ...]
    reason: str = "keepout"
    prohibit_types: tuple[str, ...] = ()

    @property
    def blocks_placement(self) -> bool:
        """JLC COMPONENT and footprint prohibitions apply to bodies, unlike COPPER."""
        return not self.prohibit_types or any(
            t.upper() in {"COMPONENT", "FOOTPRINTS", "ALL", "*"} for t in self.prohibit_types
        )

    @property
    def blocks_tracks(self) -> bool:
        return not self.prohibit_types or any(
            t.upper() in {"TRACK", "TRACKS", "ALL", "*"} for t in self.prohibit_types
        )


@dataclass(frozen=True, slots=True)
class NetInfo:
    name: str
    is_power: bool = False
    is_ground: bool = False
    is_high_speed: bool = False
    # The importers also populate is_high_speed from names. A heuristic flag
    # must not override a schematic control pin as an explicit assignment would.
    high_speed_inferred: bool = field(default=False, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class FootprintGraphic:
    layer: str
    paths_mm: tuple[tuple[Point2D, ...], ...]
    width_mm: float
    filled: bool = False


@dataclass(frozen=True, slots=True)
class Model3DBinding:
    """Device 3D model metadata (``3D Model`` / ``3D Model Title`` / ``3D Model Transform``).

    Supports both JLC EDA metadata strings and KiCad footprint ``(model ...)``
    transforms (``offset_mm``, ``scale``, ``rotate_deg``).
    """

    uuid: str
    title: str = ""
    transform: str = ""
    path: str = ""
    offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotate_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class SilkscreenText:
    """Free silkscreen string; anchor is Y-up mm, ``origin`` is the EDA alignment code."""

    layer: str
    text: str
    x_mm: float
    y_mm: float
    font_size_mm: float
    angle_deg: float = 0.0
    origin: str = "L"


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
    attributes: dict[str, str] = field(default_factory=dict, hash=False)
    dnp: bool = False
    # Pin metadata is separate from searchable supplier attributes and physical nets.
    pin_functions: dict[str, str] = field(default_factory=dict, hash=False, repr=False)
    pin_types: dict[str, str] = field(default_factory=dict, hash=False, repr=False)
    model_3d: Model3DBinding | None = None


@dataclass(frozen=True, slots=True)
class NetClassSpec:
    name: str
    target_z0_ohm: float | None = None
    target_zdiff_ohm: float | None = None
    interface_profile: str | None = None
    nets: tuple[str, ...] = ()
    source_kind: str = "board"


@dataclass(frozen=True, slots=True)
class AssemblyVariantSpec:
    name: str
    dnp_refs: tuple[str, ...] = ()
    fitted_refs: tuple[str, ...] = ()
    fields: dict[str, dict[str, str]] = field(default_factory=dict, hash=False)


@dataclass(frozen=True, slots=True)
class BoardDesignRules:
    """Board-level manufacturing and DRC constraints parsed from EDA rules."""

    min_via_drill_mm: float | None = None
    default_via_drill_mm: float | None = None
    min_via_pad_mm: float | None = None
    default_via_pad_mm: float | None = None
    min_clearance_mm: float | None = None
    hole_clearance_mm: float | None = None
    min_trace_width_mm: float | None = None
    default_trace_width_mm: float | None = None
    source: str = "board"
    edge_clearance_mm: float | None = None
    min_annular_ring_mm: float | None = None
    solder_mask_expansion_mm: float | None = None
    via_solder_mask_expansion_mm: float | None = None
    min_track_angle_deg: float | None = None
    track_to_track_mm: float | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"source": self.source}
        for key in (
            "min_via_drill_mm",
            "default_via_drill_mm",
            "min_via_pad_mm",
            "default_via_pad_mm",
            "min_clearance_mm",
            "hole_clearance_mm",
            "min_trace_width_mm",
            "default_trace_width_mm",
            "edge_clearance_mm",
            "min_annular_ring_mm",
            "solder_mask_expansion_mm",
            "via_solder_mask_expansion_mm",
            "min_track_angle_deg",
            "track_to_track_mm",
        ):
            val = getattr(self, key)
            if val is not None:
                out[key] = round(float(val), 4)
        return out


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


@dataclass(slots=True, weakref_slot=True)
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

    net_classes: list[NetClassSpec] = field(default_factory=list)
    variants: list[AssemblyVariantSpec] = field(default_factory=list)
    design_rules: BoardDesignRules | None = None
    silkscreen_texts: list[SilkscreenText] = field(default_factory=list)
    # Verified legacy pad label -> unique native PCB NET spelling.
    net_aliases: dict[str, str] = field(default_factory=dict)
    superseded_pad_net_count: int = 0
    source_path: str | None = None

    def net_class(self, net: str) -> NetClassSpec | None:
        return next((c for c in self.net_classes if net in c.nets), None)

    def assembly(self, name: str) -> BoardGeometry:
        from dataclasses import replace

        spec = next((v for v in self.variants if v.name == name), None)
        if not spec:
            raise ValueError(f"Unknown assembly variant {name}")
        parts = []
        for part in self.components:
            fields = spec.fields.get(part.refdes, {})
            parts.append(
                replace(
                    part,
                    attributes=part.attributes | fields,
                    value=fields.get("Value", part.value),
                    dnp=part.refdes in spec.dnp_refs
                    or (part.dnp and part.refdes not in spec.fitted_refs),
                )
            )
        return replace(self, components=parts)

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


def copper_layer_z_mm(
    board: BoardGeometry,
    default_board_thickness_mm: float = 1.6,
) -> dict[str, float]:
    """Compute copper layer Z center coordinates (mm) from BoardGeometry stackup."""
    ordered = sorted(board.stackup, key=lambda item: item.index)
    copper_layers = [layer for layer in ordered if layer.kind == "copper"]
    has_dielectrics = any(layer.kind != "copper" for layer in ordered)

    if not copper_layers:
        return {}
    if not has_dielectrics:
        if len(copper_layers) == 1:
            return {copper_layers[0].name: 0.0}
        step = default_board_thickness_mm / float(len(copper_layers) - 1)
        return {layer.name: i * step for i, layer in enumerate(copper_layers)}

    z_cursor_mm = 0.0
    z_map: dict[str, float] = {}
    for layer in ordered:
        t_mm = layer.thickness_m * 1.0e3
        if layer.kind == "copper":
            z_map[layer.name] = z_cursor_mm + 0.5 * t_mm
        z_cursor_mm += t_mm
    return z_map


def layout_cache_inputs(board: BoardGeometry) -> dict[str, Any]:
    """Scope route and report changes to studies that actually include an audit."""
    return {
        "route_version": 2,
        "footprints": [
            (c.refdes, c.angle_deg, c.footprint_graphics)
            for c in sorted(board.components, key=lambda c: c.refdes)
        ],
        "special_lands": [
            (p.refdes, p.pin, p.plated, p.is_placeholder, p.drill_outline_mm)
            for p in board.pads
            if p.drill_outline_mm or p.is_placeholder or not p.plated
        ],
    }


def solver_cache_inputs(board: BoardGeometry) -> dict[str, Any]:
    """Solver inputs omitted or rounded by the shared copper geometry hash."""
    return {
        "components": [
            (
                c.refdes,
                c.layer,
                c.x_mm,
                c.y_mm,
                c.angle_deg,
                c.value,
                c.part_class,
                c.footprint,
                c.footprint_name,
                c.dnp,
                c.attributes,
                c.pin_functions,
                c.pin_types,
            )
            for c in board.components
        ],
        "drills": [
            (p.refdes, p.pin, p.layer, p.net, p.drill_outline_mm)
            for p in board.pads
            if p.drill_outline_mm
        ],
        "design_rules": board.design_rules,
        "stackup": board.stackup,
    }
